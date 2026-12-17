"""REFORM-00 B2：UrlFetcher 的原始字节入口、总时限与代理出口。

快照器不再自带网络逻辑，而是复用 fetch_url 的"解析→校验→固定 IP→逐跳复验"
机制；这里验证该机制新增的三件事，且旧语义不变：

* ``fetch_raw`` 返回 (status, headers, body, final_url)，每条策略与 ``fetch`` 相同；
* 响应体读取受总时限约束（慢速滴流不能无限占用）；
* 经出口代理时，CONNECT / 绝对形式请求行指向的是**已校验的 IP**，不是主机名——
  重绑定回答无法把代理引向别的地址。

全部用例只连本机环回上的受控服务，不出网。
"""

from __future__ import annotations

import http.server
import pathlib
import select
import socket
import socketserver
import sys
import threading
import time
import unittest
from urllib.parse import urlsplit

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from flowagent.core.contracts import AgentError  # noqa: E402
from flowagent.tools.general.fetch import MAX_REDIRECTS, UrlFetcher  # noqa: E402


class FakeResolver:
    def __init__(self, addresses) -> None:
        self.addresses = list(addresses)
        self.seen: list[str] = []

    def __call__(self, host: str, port: int) -> list[str]:
        self.seen.append(host)
        return list(self.addresses)


class FakeTransport:
    def __init__(self, responses) -> None:
        self.responses = list(responses)
        self.calls: list[tuple] = []

    def __call__(self, scheme: str, host: str, ip: str, port: int, target: str):
        self.calls.append((scheme, host, ip, port, target))
        if not self.responses:
            raise AssertionError("no canned response left")
        return self.responses.pop(0)


class _Quiet:
    def log_message(self, *args):  # noqa: N802
        pass


class _OriginServer(socketserver.ThreadingTCPServer):
    """受控源站：任何路径都回 ``body``（挂在实例上，测试之间不串扰）。"""

    allow_reuse_address = True

    def __init__(self, body: bytes = b"ORIGIN-BODY") -> None:
        self.body = body
        self.hits: list[str] = []
        super().__init__(("127.0.0.1", 0), _Origin)


class _Origin(_Quiet, http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):  # noqa: N802
        pass

    def do_GET(self):  # noqa: N802
        self.server.hits.append(self.path)
        body = self.server.body
        self.send_response(200)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class _ChunkedOrigin(_Quiet, socketserver.StreamRequestHandler):
    """HTTP/1.1 分块响应——覆盖真实传输层的分块读取路径。"""

    def handle(self) -> None:
        self.rfile.readline()
        while self.rfile.readline() not in (b"\r\n", b"\n", b""):
            pass
        self.wfile.write(b"HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\n"
                         b"Transfer-Encoding: chunked\r\nConnection: close\r\n\r\n"
                         b"5\r\nhello\r\n6\r\n world\r\n0\r\n\r\n")
        self.wfile.flush()


class _DripOrigin(_Quiet, socketserver.StreamRequestHandler):
    """不声明长度的慢速滴流：每 50ms 一个字节，直到被叫停。"""
    stop = threading.Event()

    def handle(self) -> None:
        self.rfile.readline()
        while self.rfile.readline() not in (b"\r\n", b"\n", b""):
            pass
        self.wfile.write(b"HTTP/1.0 200 OK\r\nContent-Type: text/html\r\n"
                         b"Connection: close\r\n\r\n")
        self.wfile.flush()
        for _ in range(600):  # 至多 30s，测试清理时由 stop 提前结束
            if type(self).stop.is_set():
                break
            try:
                self.wfile.write(b"x")
                self.wfile.flush()
            except OSError:
                break
            time.sleep(0.05)


class _FakeProxy(socketserver.ThreadingTCPServer):
    """记录被要求连接的目标的 HTTP 代理（绝对形式 GET 与 CONNECT 都支持）。"""

    allow_reuse_address = True

    def __init__(self) -> None:
        self.targets: list[str] = []
        self.request_lines: list[str] = []
        self.header_log: list[dict[str, str]] = []
        super().__init__(("127.0.0.1", 0), _ProxyHandler)


class _ProxyHandler(_Quiet, socketserver.StreamRequestHandler):
    def handle(self) -> None:
        server = self.server
        first = self.rfile.readline().decode("latin-1").strip()
        if not first:
            return
        headers: dict[str, str] = {}
        while True:
            line = self.rfile.readline()
            if line in (b"\r\n", b"\n", b""):
                break
            name, _, value = line.decode("latin-1").partition(":")
            headers[name.strip().lower()] = value.strip()
        method, target, _version = first.split(" ")
        upstream = None
        if method == "CONNECT":
            server.targets.append(target)
            host, _, port = target.rpartition(":")
            upstream = socket.create_connection((host, int(port)), timeout=5)
            self.wfile.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
            self.wfile.flush()
            self._pipe(upstream)
            return
        server.request_lines.append(first)
        server.header_log.append(headers)
        parsed = urlsplit(target)
        server.targets.append(parsed.netloc)
        upstream = socket.create_connection((parsed.hostname, parsed.port or 80), timeout=5)
        lines = [f"{method} {parsed.path or '/'} HTTP/1.1"]
        lines += [f"{name}: {value}" for name, value in headers.items()
                  if not name.startswith("proxy-")]
        upstream.sendall(("\r\n".join(lines) + "\r\n\r\n").encode("latin-1"))
        upstream.settimeout(5)
        while True:
            chunk = upstream.recv(65536)
            if not chunk:
                break
            self.wfile.write(chunk)
        self.wfile.flush()

    def _pipe(self, upstream: socket.socket) -> None:
        peers = (self.connection, upstream)
        readable = [p.fileno() for p in peers]
        while True:
            ready, _, _ = select.select(readable, [], [], 5)
            if not ready:
                break
            for fileno in ready:
                source = peers[0] if fileno == readable[0] else peers[1]
                sink = peers[1] if source is peers[0] else peers[0]
                data = source.recv(65536)
                if not data:
                    return
                sink.sendall(data)


class FetchRawPolicyTests(unittest.TestCase):
    """用假的解析器/传输层验证 fetch_raw 与 fetch 共用同一套策略。"""

    def test_redirect_target_is_revalidated_before_dispatch(self) -> None:
        transport = FakeTransport([
            (302, {"Location": "https://private.target/inner"}, b""),
            (200, {"Content-Type": "text/css"}, b"body{}"),
        ])

        def resolve(host: str, port: int) -> list[str]:
            return {"public.example": ["93.184.216.34"]}.get(host, ["127.0.0.1"])

        fetcher = UrlFetcher(resolver=resolve, transport=transport)
        with self.assertRaises(AgentError) as ctx:
            fetcher.fetch_raw("https://public.example/x")
        self.assertEqual(ctx.exception.code, "FETCH_HOST_DENIED")
        self.assertEqual(len(transport.calls), 1, "重定向目标必须在发出前被拒")

    def test_raw_result_keeps_bytes_and_headers_without_text_extraction(self) -> None:
        body = b"console.log(1);\n"
        transport = FakeTransport([(200, {"Content-Type": "text/javascript"}, body)])
        fetcher = UrlFetcher(resolver=FakeResolver(["93.184.216.34"]), transport=transport)
        status, headers, data, final = fetcher.fetch_raw("http://cdn.example/app.js?v=2")
        self.assertEqual((status, data, final), (200, body, "http://cdn.example/app.js?v=2"))
        self.assertEqual(headers["Content-Type"], "text/javascript")
        self.assertEqual(transport.calls[0][2], "93.184.216.34", "连的是已校验的 IP")

    def test_raw_cap_and_redirect_limit_match_fetch(self) -> None:
        fetcher = UrlFetcher(resolver=FakeResolver(["93.184.216.34"]),
                             transport=FakeTransport([(200, {}, b"x" * 9)]), max_bytes=8)
        with self.assertRaises(AgentError) as ctx:
            fetcher.fetch_raw("https://big.example/x")
        self.assertEqual(ctx.exception.code, "FETCH_TOO_LARGE")

        hop = (302, {"Location": "https://loop.example/next"}, b"")
        looper = UrlFetcher(resolver=FakeResolver(["93.184.216.34"]),
                            transport=FakeTransport([hop] * (MAX_REDIRECTS + 1)))
        with self.assertRaises(AgentError) as ctx:
            looper.fetch_raw("https://loop.example/")
        self.assertEqual(ctx.exception.code, "FETCH_REDIRECT_LIMIT")

    def test_port_scoped_authorization_does_not_carry_over_to_other_ports(self) -> None:
        answers = {"intranet.test": ["127.0.0.1"], "other.test": ["10.0.0.9"]}
        transport = FakeTransport([
            (302, {"Location": "http://intranet.test:8642/inner"}, b""),
            (200, {"Content-Type": "text/html"}, b"<html>ok</html>"),
        ])
        fetcher = UrlFetcher(resolver=lambda h, p: answers[h],
                             allow_hosts=("intranet.test:3000",), transport=transport)
        with self.assertRaises(AgentError) as ctx:
            fetcher.fetch_raw("http://intranet.test:3000/start")
        self.assertEqual(ctx.exception.code, "FETCH_HOST_DENIED")
        self.assertEqual(len(transport.calls), 1, "对 3000 端口的授权不能带过 8642")
        # 只写主机名（不带端口）才放开该主机的全部端口
        opener = UrlFetcher(resolver=lambda h, p: answers[h], allow_hosts=("intranet.test",),
                            transport=FakeTransport([
                                (302, {"Location": "http://intranet.test:8642/inner"}, b""),
                                (200, {"Content-Type": "text/html"}, b"<html>ok</html>"),
                            ]))
        status, _headers, body, final = opener.fetch_raw("http://intranet.test:3000/start")
        self.assertEqual((status, body, final), (200, b"<html>ok</html>", "http://intranet.test:8642/inner"))

    def test_fetch_still_refuses_unsupported_content_types(self) -> None:
        fetcher = UrlFetcher(resolver=FakeResolver(["93.184.216.34"]),
                             transport=FakeTransport([(200, {"Content-Type": "image/png"}, b"\x89PNG")]))
        with self.assertRaises(AgentError) as ctx:
            fetcher.fetch("https://cdn.example/logo.png")
        self.assertEqual(ctx.exception.code, "FETCH_CONTENT_TYPE")


class RealTransportTests(unittest.TestCase):
    """真实 http.client 传输层 × 本机环回受控服务。"""

    def setUp(self) -> None:
        self._servers: list[socketserver.TCPServer] = []

    def tearDown(self) -> None:
        _DripOrigin.stop.set()   # 先叫停滴流处理器：server_close() 会等它退出
        for server in self._servers:
            server.server_close()

    def _start(self, server: socketserver.TCPServer) -> int:
        self._servers.append(server)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        return server.server_address[1]

    def _loopback(self, host: str = "origin.test", **kwargs) -> UrlFetcher:
        return UrlFetcher(resolver=lambda _h, _p: ["127.0.0.1"], allow_hosts=(host,), **kwargs)

    def test_plain_and_chunked_bodies_are_read_completely(self) -> None:
        port = self._start(_OriginServer())
        status, headers, body, _final = self._loopback().fetch_raw(f"http://origin.test:{port}/a.js")
        self.assertEqual((status, body), (200, b"ORIGIN-BODY"))
        chunked_port = self._start(socketserver.ThreadingTCPServer(("127.0.0.1", 0), _ChunkedOrigin))
        status, _headers, body, _final = self._loopback().fetch_raw(
            f"http://origin.test:{chunked_port}/chunked")
        self.assertEqual((status, body), (200, b"hello world"))

    def test_body_cap_is_enforced_while_reading(self) -> None:
        big = self._start(_OriginServer(b"y" * (200 * 1024)))
        with self.assertRaises(AgentError) as ctx:
            self._loopback(max_bytes=64 * 1024).fetch_raw(f"http://origin.test:{big}/big")
        self.assertEqual(ctx.exception.code, "FETCH_TOO_LARGE")
        # 恰好等于上限的响应体完整读回
        edge = self._start(_OriginServer(b"z" * (64 * 1024)))
        _status, _headers, body, _final = self._loopback(max_bytes=64 * 1024).fetch_raw(
            f"http://origin.test:{edge}/edge")
        self.assertEqual(len(body), 64 * 1024)

    def test_total_timeout_bounds_a_slow_drip_body(self) -> None:
        _DripOrigin.stop.clear()
        port = self._start(socketserver.ThreadingTCPServer(("127.0.0.1", 0), _DripOrigin))
        started = time.monotonic()
        with self.assertRaises(AgentError) as ctx:
            self._loopback("drip.test", total_timeout=0.5, timeout=5).fetch_raw(
                f"http://drip.test:{port}/")
        self.assertEqual(ctx.exception.code, "FETCH_TIMEOUT")
        self.assertEqual(ctx.exception.details.get("outcome"), "unknown")
        self.assertLess(time.monotonic() - started, 4.0)


class ProxyEgressTests(unittest.TestCase):
    """出口代理不能成为绕过地址校验的通道。"""

    def setUp(self) -> None:
        self.origin = _OriginServer()
        threading.Thread(target=self.origin.serve_forever, daemon=True).start()
        self.proxy = _FakeProxy()
        threading.Thread(target=self.proxy.serve_forever, daemon=True).start()
        self.origin_port = self.origin.server_address[1]
        self.proxy_url = f"http://127.0.0.1:{self.proxy.server_address[1]}"

    def tearDown(self) -> None:
        self.origin.server_close()
        self.proxy.server_close()

    def _fetcher(self, host: str = "example.test", **kwargs) -> UrlFetcher:
        """经假代理抓取；解析结果恒为环回（任何用例都不触达非环回地址）。"""
        return UrlFetcher(resolver=FakeResolver(["127.0.0.1"]), allow_hosts=(host,),
                          proxy=self.proxy_url, **kwargs)

    def test_plain_http_through_proxy_targets_the_pinned_ip(self) -> None:
        fetcher = self._fetcher(headers={"User-Agent": "audit-ua/1", "Host": "evil.test"})
        status, headers, body, final = fetcher.fetch_raw(
            f"http://example.test:{self.origin_port}/page")
        self.assertEqual((status, body), (200, b"ORIGIN-BODY"))
        self.assertEqual(self.proxy.targets, [f"127.0.0.1:{self.origin_port}"],
                         "代理被要求连接的必须是已校验的 IP，不是主机名")
        self.assertEqual(self.proxy.request_lines,
                         [f"GET http://127.0.0.1:{self.origin_port}/page HTTP/1.1"])
        sent = self.proxy.header_log[0]
        self.assertEqual(sent["host"], f"example.test:{self.origin_port}", "Host 不可被自定义头覆盖")
        self.assertEqual(sent["user-agent"], "audit-ua/1")

    def test_rebinding_answer_is_refused_before_the_proxy_is_contacted(self) -> None:
        fetcher = UrlFetcher(resolver=FakeResolver(["10.0.0.5"]), proxy=self.proxy_url)
        with self.assertRaises(AgentError) as ctx:
            fetcher.fetch_raw("http://public.test/page")
        self.assertEqual(ctx.exception.code, "FETCH_HOST_DENIED")
        self.assertEqual(self.proxy.targets, [], "被拒绝的目标不应触达代理")

    def test_redirect_through_proxy_is_revalidated_per_hop(self) -> None:
        class Redirecting(_Origin):
            def do_GET(self):  # noqa: N802
                if self.path == "/start":
                    self.send_response(302)
                    self.send_header(
                        "Location", f"http://other.test:{self.server.server_address[1]}/end")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                super().do_GET()

        second = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Redirecting)
        threading.Thread(target=second.serve_forever, daemon=True).start()
        self.addCleanup(second.server_close)
        port = second.server_address[1]
        # 首跳主机被显式授权（解析到环回）；重定向目标未授权 → 发出前拒绝
        fetcher = UrlFetcher(resolver=FakeResolver(["127.0.0.1"]), allow_hosts=("public.test",),
                             proxy=self.proxy_url)
        with self.assertRaises(AgentError) as ctx:
            fetcher.fetch_raw(f"http://public.test:{port}/start")
        self.assertEqual(ctx.exception.code, "FETCH_HOST_DENIED")
        self.assertEqual(self.proxy.targets, [f"127.0.0.1:{port}"], "只有已校验的首跳触达了代理")

    def test_unsupported_proxy_scheme_is_a_confirmed_refusal(self) -> None:
        with self.assertRaises(AgentError) as ctx:
            UrlFetcher(proxy="socks5://127.0.0.1:1080")
        self.assertEqual(ctx.exception.code, "FETCH_PROXY_UNSUPPORTED")
        self.assertNotIn("outcome", ctx.exception.details or {})
        self.assertEqual(self.proxy.targets, [])

    def test_without_proxy_option_the_tool_still_connects_directly(self) -> None:
        fetcher = UrlFetcher(resolver=FakeResolver(["127.0.0.1"]), allow_hosts=("example.test",))
        status, _headers, body, _final = fetcher.fetch_raw(f"http://example.test:{self.origin_port}/direct")
        self.assertEqual((status, body), (200, b"ORIGIN-BODY"))
        self.assertEqual(self.proxy.targets, [], "fetch_url 工具不使用出口代理")


if __name__ == "__main__":
    unittest.main()
