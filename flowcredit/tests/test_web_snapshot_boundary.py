"""REFORM-00：网站快照器的两条边界。

B1 落盘边界——目标网页给出的 href/src 只能决定快照目录*之内*的相对位置；
越界、编码歧义、符号链接、与既有文件冲突的路径一律拒绝并如实记录。
B2 网络边界——默认只访问公网目标；本地/私网站点必须由操作员显式授权
（``FCODE_AUDIT_ALLOW_HOSTS``）；重定向逐跳复验；响应大小与总时限有上限。

全部用例使用临时目录、合成页面与本机环回服务器，不接触任何真实文件，
也不向任何外部站点发请求。
"""

from __future__ import annotations

import hashlib
import http.server
import json
import os
import pathlib
import socket
import socketserver
import shutil
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock
from urllib.parse import urlsplit

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "viewer"))

import web_snapshot  # noqa: E402
from web_snapshot import snapshot_url  # noqa: E402

ATTACKER = b"/* attacker-controlled bytes */\n"
ORIGINAL = b"ORIGINAL"


def _serve(routes: dict) -> tuple[socketserver.TCPServer, list[str]]:
    """起一个只认 ``routes`` 的环回站点；返回 (server, 命中路径列表)。"""
    hits: list[str] = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            hits.append(self.path)
            route = routes.get(self.path)
            status, location, body = 200, "", b""
            if route is None:
                status = 404
            elif isinstance(route, tuple):
                status, location = route
            else:
                body = route
            self.send_response(status)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            if location:
                self.send_header("Location", location)
            self.end_headers()
            if body:
                self.wfile.write(body)

        def log_message(self, *args):  # noqa: N802
            pass

    server = socketserver.TCPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, hits


def _tree(root: pathlib.Path) -> dict[str, str]:
    """目录快照：文件 → 内容哈希，目录 → 'dir'，符号链接 → 目标。"""
    found: dict[str, str] = {}
    for path in sorted(root.rglob("*")):
        rel = str(path.relative_to(root))
        if path.is_symlink():
            found[rel] = "symlink:" + os.readlink(path)
        elif path.is_dir():
            found[rel] = "dir"
        else:
            found[rel] = hashlib.sha256(path.read_bytes()).hexdigest()
    return found


class _BoundaryCase(unittest.TestCase):
    """公共夹具：隔离的授权/代理环境 + 一台环回站点。"""

    allow_hosts = "127.0.0.1"

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        env = {"FCODE_AUDIT_ALLOW_HOSTS": self.allow_hosts}
        patcher = mock.patch.dict(os.environ, env, clear=False)
        patcher.start()
        self.addCleanup(patcher.stop)
        for name in ("FCODE_AUDIT_PROXY", "HTTPS_PROXY", "https_proxy",
                     "HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy"):
            os.environ.pop(name, None)
        sleep = mock.patch("time.sleep")
        sleep.start()
        self.addCleanup(sleep.stop)
        self.root = pathlib.Path(self._tmp.name)
        self.port_holder: list[socketserver.TCPServer] = []

    def site(self, routes: dict) -> tuple[str, list[str]]:
        server, hits = _serve(routes)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return f"http://127.0.0.1:{server.server_address[1]}", hits

    def refusals(self, summary: dict) -> list[dict]:
        return list(summary.get("boundary", {}).get("refused", []))

    def settle(self, out: pathlib.Path) -> dict[str, str]:
        """先建好快照目录再拍目录快照，返回"之前"。"""
        out.mkdir(parents=True, exist_ok=True)
        return _tree(self.root)

    def changed_outside(self, before: dict[str, str], out: pathlib.Path) -> set[str]:
        """快照目录之外（连同它的锚点/差异兄弟文件之外）发生变化的项目。"""
        prefix = str(out.relative_to(self.root))
        siblings = {f"{prefix}.anchor.json", f"{prefix}.snapshot-diff.json"}
        after = _tree(self.root)
        return {rel for rel in set(before) | set(after)
                if before.get(rel) != after.get(rel)
                and not rel.startswith(prefix + "/") and rel not in siblings}


# --------------------------------------------------------------------- B1


class SnapshotWriteBoundaryTests(_BoundaryCase):
    def test_asset_traversal_cannot_overwrite_outside_file(self) -> None:
        """攻击者字节不能落到快照目录之外——哪怕落点是一个已存在的真实文件。"""
        out = self.root / "a" / "b" / "c" / "host"          # 模拟 <repo>/workspace-general/web/<host>
        victim = self.root / "a" / "victim" / "app.js"       # 模拟仓库里的 viewer/app.js
        victim.parent.mkdir(parents=True)
        victim.write_bytes(ORIGINAL)
        ups = len(out.relative_to(self.root).parts) - 1
        src = "/" + "../" * ups + "victim/app.js"
        url, hits = self.site({"/": f'<script src="{src}"></script>'.encode(),
                               "/victim/app.js": ATTACKER})
        before = self.settle(out)

        summary = snapshot_url(url, out, runtime=False)

        self.assertEqual(victim.read_bytes(), ORIGINAL, "目录外的文件被改写了")
        self.assertEqual(self.changed_outside(before, out), set(), "快照目录之外不得有任何变化")
        refused = [row for row in self.refusals(summary) if row.get("kind") == "asset"]
        self.assertEqual(len(refused), 1, summary["boundary"])
        recorded = json.loads((out / "headers.json").read_text(encoding="utf-8"))["assets"]
        self.assertIn("INVALID_PATH", recorded[0].get("error", ""), recorded)
        self.assertFalse(any("app.js" in path for path in hits), "被拒绝的路径不应被请求")

    def test_page_link_traversal_is_refused(self) -> None:
        out = self.root / "a" / "b" / "c" / "host"
        victim = self.root / "a" / "victim" / "page.html"
        victim.parent.mkdir(parents=True)
        victim.write_bytes(ORIGINAL)
        ups = len(out.relative_to(self.root).parts) - 1
        href = "/" + "../" * ups + "victim/page"
        url, hits = self.site({"/": f'<html><a href="{href}">x</a></html>'.encode(),
                               "/victim/page": ATTACKER})
        before = self.settle(out)

        summary = snapshot_url(url, out, runtime=False)

        self.assertEqual(victim.read_bytes(), ORIGINAL)
        self.assertEqual(self.changed_outside(before, out), set(), "快照目录之外不得有任何变化")
        self.assertIn("invalid-path", json.dumps(summary["pages"]["skipped"], ensure_ascii=False))
        self.assertFalse(any("victim" in path for path in hits))

    def test_ambiguous_encodings_are_refused_not_relocated(self) -> None:
        out = self.root / "a" / "b" / "c" / "host"
        ups = len(out.relative_to(self.root).parts) - 1
        encoded = "/" + "%2e%2e/" * ups + "victim/app.js"
        backslash = "/" + "..\\" * ups + "victim/app.js"
        doubled = "/" + "%252e%252e/" * ups + "victim/app.js"
        slash = "/..%2F" + "..%2F" * (ups - 1) + "victim/app.js"
        page = "".join(f'<script src="{p}"></script>' for p in (encoded, backslash, doubled, slash))
        url, hits = self.site({"/": page.encode()})
        before = self.settle(out)

        summary = snapshot_url(url, out, runtime=False)

        self.assertEqual(self.changed_outside(before, out), set(), "快照目录之外不得有任何变化")
        refused = [row for row in self.refusals(summary) if row.get("kind") == "asset"]
        self.assertEqual(len(refused), 4, summary["boundary"])
        self.assertFalse(any("victim" in path for path in hits))

    def test_protocol_relative_asset_is_not_requested(self) -> None:
        """``//host/x.js`` 是跨源地址——既不是站内路径，也不该被请求或落盘。"""
        out = self.root / "snap"
        url, hits = self.site({"/app.js": ATTACKER})
        port = url.split(":")[-1]
        url, hits = self.site({"/": f'<script src="//127.0.0.1:{port}/app.js"></script>'.encode(),
                               "/app.js": ATTACKER})

        summary = snapshot_url(url, out, runtime=False)

        self.assertNotIn("/app.js", hits)
        self.assertEqual(summary["assets"]["requested"], 0)
        self.assertFalse((out / f"127.0.0.1:{port}").exists())

    def test_symlink_inside_snapshot_is_not_followed(self) -> None:
        out = self.root / "snap"
        outside = self.root / "outside"
        out.mkdir(parents=True)
        outside.mkdir()
        (out / "link").symlink_to(outside, target_is_directory=True)
        url, _ = self.site({"/": b'<script src="/link/app.js"></script>', "/link/app.js": ATTACKER})

        summary = snapshot_url(url, out, runtime=False)

        self.assertEqual(list(outside.iterdir()), [], "写入穿过了符号链接")
        self.assertEqual(len(self.refusals(summary)), 1, summary.get("boundary"))

    def test_asset_under_an_existing_file_is_skipped_not_fatal(self) -> None:
        """页面的父目录位置若已被一个普通文件占住，资产无法落盘——如实跳过，不崩。"""
        out = self.root / "snap"
        url, _ = self.site({"/": b'<script src="/docs/app.js"></script>',
                            "/docs": ATTACKER})
        out.mkdir(parents=True)
        (out / "docs").write_bytes(ORIGINAL)  # 既有普通文件挡在资产路径的父目录位置

        summary = snapshot_url(url, out, runtime=False)

        self.assertEqual(summary["landing"]["status"], 200)
        self.assertEqual((out / "docs").read_bytes(), ORIGINAL, "既有文件不得被改动")
        self.assertEqual(len(self.refusals(summary)), 1, summary.get("boundary"))

    def test_landing_page_cannot_be_clobbered_by_case_variant(self) -> None:
        out = self.root / "snap"
        landing = b"<html><a href='/INDEX.HTML'>home</a><a href='/index.html'>home2</a></html>"
        url, _ = self.site({"/": landing, "/INDEX.HTML": ATTACKER, "/index.html": ATTACKER})

        snapshot_url(url, out, runtime=False)

        self.assertEqual((out / "index.html").read_bytes(), landing)
        # 大小写不敏感的文件系统上 exists() 会命中 index.html，所以按目录项名判断
        self.assertNotIn("INDEX.HTML", {entry.name for entry in out.iterdir()})

    def test_refusals_are_recorded_for_the_operator(self) -> None:
        out = self.root / "snap"
        out = self.root / "snap"
        url, _ = self.site({"/": b'<a href="/../secret">s</a><script src="/../x.js"></script>',
                            "/x.js": ATTACKER})
        before = self.settle(out)

        summary = snapshot_url(url, out, runtime=False)

        self.assertEqual(self.changed_outside(before, out), set(), "快照目录之外不得有任何变化")
        self.assertEqual(len(self.refusals(summary)), 2, summary.get("boundary"))
        provenance = (out / "PROVENANCE.md").read_text(encoding="utf-8")
        self.assertIn("拒绝", provenance)

    def test_normal_nested_paths_still_land_inside_the_root(self) -> None:
        out = self.root / "snap"
        page = (b'<html><head><script src="/assets/js/app.js"></script>'
                b'<link href="/assets/css/site.css" rel="stylesheet"></head>'
                b'<body><a href="/docs/setup">s</a><a href="/blog/2026/summary">b</a></body></html>')
        url, hits = self.site({"/": page, "/assets/js/app.js": b"console.log(1)",
                               "/assets/css/site.css": b"body{}",
                               "/docs/setup": b"<html>setup</html>",
                               "/blog/2026/summary": b"<html>summary</html>"})

        summary = snapshot_url(url, out, runtime=False)

        self.assertEqual((out / "assets" / "js" / "app.js").read_bytes(), b"console.log(1)")
        self.assertEqual((out / "assets" / "css" / "site.css").read_bytes(), b"body{}")
        self.assertEqual((out / "docs" / "setup.html").read_bytes(), b"<html>setup</html>")
        self.assertEqual((out / "blog" / "2026" / "summary.html").read_bytes(), b"<html>summary</html>")
        self.assertEqual(summary["assets"]["fetched"], 2)
        self.assertEqual(self.refusals(summary), [])
        self.assertIn("/docs/setup", hits)
        self.assertIn("/blog/2026/summary", hits)


# --------------------------------------------------------------------- B2


class SnapshotNetworkBoundaryTests(_BoundaryCase):
    """默认只访问公网目标；本地/私网站点必须由操作员显式授权，授权按 host[:port] 生效。"""

    allow_hosts = ""

    def authorize(self, url: str) -> None:
        os.environ["FCODE_AUDIT_ALLOW_HOSTS"] = f"127.0.0.1:{urlsplit(url).port}"

    def test_private_target_is_refused_without_explicit_authorization(self) -> None:
        out = self.root / "snap"
        url, hits = self.site({"/": b"<html>ok</html>", "/robots.txt": b"User-agent: *\n"})
        with self.assertRaises(ValueError) as caught:
            snapshot_url(url, out, runtime=False)
        self.assertIn("FCODE_AUDIT_ALLOW_HOSTS", str(caught.exception))
        self.assertEqual(hits, [], "被拒绝的目标不应收到任何请求（包括 robots.txt）")
        self.assertFalse(out.exists() and any(out.iterdir()))

    def test_explicit_authorization_opens_only_the_named_host_and_port(self) -> None:
        url_a, hits_a = self.site({"/": b"<html>a</html>"})
        url_b, hits_b = self.site({"/": b"<html>b</html>"})
        self.authorize(url_a)

        summary = snapshot_url(url_a, self.root / "a", runtime=False)

        self.assertEqual(summary["landing"]["status"], 200)
        self.assertIn("/robots.txt", hits_a)
        self.assertEqual(summary["network"]["allowed_hosts"], [f"127.0.0.1:{url_a.rsplit(':', 1)[1]}"])
        self.assertTrue(summary["network"]["address_pinned"])
        with self.assertRaises(ValueError):
            snapshot_url(url_b, self.root / "b", runtime=False)
        self.assertEqual(hits_b, [], "未授权的端口不应被触达")

    def test_redirect_to_unauthorized_target_is_refused(self) -> None:
        victim_url, victim_hits = self.site({"/": b"<html>SECRET</html>",
                                             "/robots.txt": b"User-agent: *\n"})
        target_url, _target_hits = self.site({"/": (302, victim_url),
                                              "/robots.txt": b"User-agent: *\n"})
        self.authorize(target_url)
        with self.assertRaises(ValueError) as caught:
            snapshot_url(target_url, self.root / "snap", runtime=False)
        self.assertIn("FETCH_HOST_DENIED", str(caught.exception))
        self.assertEqual(victim_hits, [], "重定向目标不应被触达")

    def test_oversized_response_is_refused_and_not_written(self) -> None:
        big = b"/*" + b"x" * (8 * 1024 * 1024)
        url, _ = self.site({"/": b'<script src="/big.js"></script>', "/big.js": big})
        self.authorize(url)

        summary = snapshot_url(url, self.root / "snap", runtime=False)

        self.assertFalse((self.root / "snap" / "big.js").exists())
        recorded = json.loads((self.root / "snap" / "headers.json").read_text(encoding="utf-8"))["assets"]
        self.assertIn("FETCH_TOO_LARGE", recorded[0].get("error", ""), recorded)
        self.assertEqual(summary["assets"]["fetched"], 0)

    def test_slow_drip_response_hits_the_total_time_limit(self) -> None:
        stop = threading.Event()

        class Drip(http.server.BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                if self.path == "/robots.txt":
                    body = b"User-agent: *\n"
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.end_headers()
                for _ in range(600):  # 至多 30s；清理时由 stop 提前结束
                    if stop.is_set():
                        break
                    try:
                        self.wfile.write(b"x")
                        self.wfile.flush()
                    except OSError:
                        break
                    stop.wait(0.05)   # 不用 time.sleep：基类为了加速把它替换掉了

            def log_message(self, *args):  # noqa: N802
                pass

        server = socketserver.TCPServer(("127.0.0.1", 0), Drip)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.addCleanup(stop.set)
        url = f"http://127.0.0.1:{server.server_address[1]}/"
        self.authorize(url)
        outcome: list = []

        def run() -> None:
            try:
                snapshot_url(url, self.root / "snap", runtime=False)
            except Exception as error:  # noqa: BLE001 — 记录后由主线程断言
                outcome.append(error)

        limit = mock.patch.object(web_snapshot, "SNAPSHOT_FETCH_TOTAL_TIMEOUT", 1.0, create=True)
        with limit:
            started = time.monotonic()
            worker = threading.Thread(target=run, daemon=True)
            worker.start()
            worker.join(10)
            elapsed = time.monotonic() - started
        stop.set()
        self.assertFalse(worker.is_alive(), "慢速滴流把快照卡住了（超过 10s）")
        self.assertLess(elapsed, 6)
        self.assertEqual(len(outcome), 1, outcome)
        self.assertIn("FETCH_TIMEOUT", str(outcome[0]))

    def test_unreachable_landing_reports_an_explicit_reason(self) -> None:
        probe = socket.socket()
        probe.bind(("127.0.0.1", 0))
        url = f"http://127.0.0.1:{probe.getsockname()[1]}/"
        probe.close()
        self.authorize(url)
        with self.assertRaises(ValueError) as caught:
            snapshot_url(url, self.root / "snap", runtime=False)
        self.assertRegex(str(caught.exception), r"FETCH_[A-Z_]+")


def _chromium_available() -> bool:
    cache = pathlib.Path.home() / "Library" / "Caches" / "ms-playwright"
    override = os.environ.get("PLAYWRIGHT_BROWSERS_PATH")
    root = pathlib.Path(override) if override else cache
    return ((ROOT / "viewer" / "node_modules" / "playwright-core" / "index.js").is_file()
            and root.is_dir()
            and any(root.glob("chromium*"))
            and shutil.which("node") is not None)


@unittest.skipUnless(_chromium_available(), "playwright-core / Chromium 不可用：运行时证据边界 NOT_RUN")
class RuntimeCaptureBoundaryTests(_BoundaryCase):
    """浏览器辅助进程是第二条网络通路：页面发起的请求同样受授权范围约束。"""

    def test_page_requests_to_unauthorized_hosts_are_blocked(self) -> None:
        png = bytes.fromhex("89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4890000000d49444154789c6360000000020001e221bc330000000049454e44ae426082")
        victim_url, victim_hits = self.site({"/pixel": png})
        target_url, target_hits = self.site({
            "/": (f'<html><body><img src="/self.png"><img src="{victim_url}/pixel">'
                  "</body></html>").encode(),
            "/robots.txt": b"User-agent: *\n",
            "/self.png": png,
        })
        os.environ["FCODE_AUDIT_ALLOW_HOSTS"] = f"127.0.0.1:{target_url.rsplit(':', 1)[1]}"

        summary = snapshot_url(target_url, self.root / "snap", runtime=True)

        runtime = summary["runtime"]
        self.assertEqual(runtime["status"], "ok", runtime)
        self.assertIn("/self.png", target_hits, "已授权目标自身的资源应被放行")
        self.assertEqual(victim_hits, [], "未授权的本地端口被浏览器辅助进程访问了")
        self.assertEqual(runtime.get("blocked_origins"), [f"http://127.0.0.1:{victim_url.rsplit(':', 1)[1]}"])


class SnapshotDirNameTests(unittest.TestCase):
    """宿主把 URL 变成快照目录名的那一段（gov_bots._run_auditor）同样由目标决定。"""

    def _name(self, url: str) -> str | None:
        func = getattr(web_snapshot, "snapshot_dir_name", None)
        if func is None:
            self.fail("web_snapshot.snapshot_dir_name 尚未实现")
        return func(url)

    def test_plain_host_and_port(self) -> None:
        self.assertEqual(self._name("https://example.com/a/b?x=1"), "example.com")
        self.assertEqual(self._name("http://127.0.0.1:3000/"), "127.0.0.1-3000")

    def test_directory_escape_shapes_are_refused(self) -> None:
        for url in ("http://../x", "http://../../viewer/app.js", "http://user:pw@example.com/",
                    "http://exa mple.com/", "http://./", "ftp://example.com/"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                self._name(url)

    def test_names_never_contain_path_separators_or_dot_segments(self) -> None:
        for url in ("https://[::1]:8000/", "https://例え.テスト/", "https://EXAMPLE.com/"):
            with self.subTest(url=url):
                name = self._name(url)
                self.assertNotIn("/", name)
                self.assertNotIn("..", name)
                self.assertNotIn(os.sep, name)
                self.assertNotIn(name, (".", "..", ""))


if __name__ == "__main__":
    unittest.main()
