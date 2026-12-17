"""P1：网站靶子的治理化快照器。

把"操作员手工 curl"变成宿主的类型化步骤。治理语义：

1. **robots 合规先行**：先取 /robots.txt，解析 Disallow 前缀；目标路径被拒则
   快照拒绝（fail-closed），合规结论写进溯源；
2. **低请求量**：落地页 1 次 + 同源静态资源（≤ max_assets，js/css/mjs），单轮、
   无递归、无深度爬取；每次失败如实记录，不静默；
3. **HTTP 层事实**：落地页与各资源的响应头全量入快照（headers.json）——
   web 攻击面最大的一块（CSP/HSTS/XFO/...）从此进审计范围；OWASP Secure
   Headers 基准的缺项判定写进溯源摘要；
4. **溯源自动入链**：PROVENANCE.md（人话）+ headers.json（事实）落在快照
   目录里，审计 manifest 会对目录全量哈希——溯源随链，不需要人手写。

网络访问不自带逻辑：复用 fetch_url 的策略引擎（flowagent.tools.general.fetch 的
UrlFetcher——解析→校验→固定 IP→逐跳复验），快照器只负责授权范围与上限。
外部扫描刀（retire/gitleaks）见 web_scanners.py。
"""

from __future__ import annotations

import json
import os
import re
from html.parser import HTMLParser
import shutil
import subprocess
import time
import urllib.robotparser
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urljoin, urlsplit

__all__ = ["snapshot_url", "SECURITY_HEADERS"]

# 隐私姿态：默认 UA 用通用浏览器串——对外不主动声称审计者身份（保护操作员
# 隐私）；但仍然尊重 robots、低请求量、不伪造他人身份/登录态。审计记录对
# 操作员全透明（PROVENANCE 里如实写出口与 UA 策略）。可用 FCODE_AUDIT_UA 覆盖。
DEFAULT_UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
              "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/127.0.0.0 Safari/537.36")


def audit_user_agent() -> str:
    return os.environ.get("FCODE_AUDIT_UA", "").strip() or DEFAULT_UA


def audit_proxy() -> str:
    """出口代理（http://[user:pass@]host[:port]）。空 = 直连。egress 策略属于宿主参数。

    经代理时 CONNECT / 绝对形式请求行指向的是已校验的 IP（见 UrlFetcher）。
    socks5 从未被 urllib 支持过，现在会得到明确的 FETCH_PROXY_UNSUPPORTED。
    """
    return (os.environ.get("FCODE_AUDIT_PROXY", "").strip()
            or os.environ.get("HTTPS_PROXY", "").strip()
            or os.environ.get("https_proxy", "").strip()
            or "")


def audit_allow_hosts() -> tuple[str, ...]:
    """操作员显式授权的非公网目标：``host``（全部端口）或 ``host:port``，逗号分隔。

    私网/环回/链路本地地址默认拒绝；审计本地站点是保留的能力，但必须显式授权。
    条目原样交给 UrlFetcher，由它按**每一跳**的 host 与 port 判定——对某个端口的
    授权不会顺带放开同一主机的其它端口。
    """
    raw = os.environ.get("FCODE_AUDIT_ALLOW_HOSTS", "")
    return tuple(item.strip().lower() for item in re.split(r"[,;\s]+", raw) if item.strip())


def _browser_headers(kind: str = "document") -> dict[str, str]:
    """浏览器级请求头（保真模式）：与普通 Chrome 的 GET 一致。

    不做的事：不伪造他人身份/会话，不做 TLS 指纹对抗。目的有二——
    保护操作员隐私，且避免目标按"审计特征流量"返回差异内容导致审计失真。
    """
    common = {
        "User-Agent": audit_user_agent(),
        "Accept-Language": "en-US,en;q=0.9",
        "sec-ch-ua": '"Chromium";v="127", "Not)A;Brand";v="99"',
        "sec-ch-ua-mobile": "?0",
        "sec-ch-ua-platform": '"macOS"',
    }
    if kind == "document":
        return {
            **common,
            "Accept": ("text/html,application/xhtml+xml,application/xml;q=0.9,"
                       "image/avif,image/webp,*/*;q=0.8"),
            "Upgrade-Insecure-Requests": "1",
            "Sec-Fetch-Dest": "document",
            "Sec-Fetch-Mode": "navigate",
            "Sec-Fetch-Site": "none",
            "Sec-Fetch-User": "?1",
        }
    accept = ("text/css,*/*;q=0.1" if kind == "style"
              else "*/*")
    dest = "style" if kind == "style" else "script"
    return {
        **common,
        "Accept": accept,
        "Sec-Fetch-Dest": dest,
        "Sec-Fetch-Mode": "no-cors",
        "Sec-Fetch-Site": "same-origin",
    }


# 反自动化挑战标记：命中 = 目标部署了 bot 防护。按治理口径**如实记录**
# （覆盖受限的事实），绝不尝试破解。
CHALLENGE_MARKERS = (
    "cf-chl", "captcha", "just a moment", "attention required",
    "enable javascript and cookies", "challenge-platform", "turnstile",
    "verify you are human",
)


def detect_challenge(status: int | None, body: bytes) -> str:
    """返回命中的挑战标记（空串 = 无挑战）。挑战是审计事实，不是要打败的敌人。"""
    if status in (403, 429, 503):
        return f"http-{status}"
    text = body[:20000].decode("utf-8", errors="ignore").lower()
    return next((marker for marker in CHALLENGE_MARKERS if marker in text), "")


_PAGE_RE = re.compile(r'href\s*=\s*["\'](/[^"\'#?]*)(?:[?#][^"\']*)?["\']', re.I)
SKIP_PREFIXES = ("/api/", "/account", "/login", "/logout", "/signin",
                 "/signup", "/auth", "/_next/", "/static/")


class _LinkScan(HTMLParser):
    """只认 <a href> 的站内路径——<link href> 的 CSS/字体资源不是页面种子。"""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.paths: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag != "a":
            return
        for name, value in attrs:
            if name.lower() != "href" or not value:
                continue
            href = value.strip()
            if not href.startswith("/") or href.startswith("//"):
                return
            clean = href.split("#")[0].split("?")[0].rstrip("/") or "/"
            if clean not in self.paths:
                self.paths.append(clean)


def _same_origin_links(body: bytes, *, cap: int = 12) -> list[str]:
    """落地页里的同源 <a href> 路径（深度 1 种子；去重、去查询串）。

    不做前缀过滤——分类交给抓取循环（每个跳过都带原因记录，覆盖声明才诚实）。
    """
    scan = _LinkScan()
    try:
        scan.feed(body.decode("utf-8", errors="ignore"))
    except Exception:  # noqa: BLE001 — 畸形 HTML 不阻断
        pass
    return scan.paths[:cap]


# ---------------------------------------------------------- 落盘边界（B1）
# 目标网页给出的 href/src 只能决定快照目录*之内*的相对位置。下面是页面与资产
# 两条写入路径共用的唯一入口：不合法就拒绝并如实记录，绝不"换个别的地方写"。


class SnapshotPathRefused(ValueError):
    """网页给出的路径不能安全落盘。"""


_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f\\]")


def safe_member(out: Path, path: str) -> Path:
    """站内路径 → 快照目录内的落盘路径；任何歧义都抛 SnapshotPathRefused。

    拒绝而不是规范化：``..``、反斜杠、控制字符、需要二次解码的百分号编码、
    空路径段、指向目录外的符号链接、与既有文件/目录冲突——一律拒绝。返回值
    一定位于 ``out`` 之内。
    """
    root = out.resolve()
    if not isinstance(path, str) or not path.startswith("/") or path.startswith("//"):
        raise SnapshotPathRefused("not a single-slash site path")
    if len(path) > 1024 or _CONTROL_CHARS.search(path):
        raise SnapshotPathRefused("control character or backslash")
    try:
        decoded = unquote(path, errors="strict")
        decoded_twice = unquote(decoded, errors="strict")
    except UnicodeDecodeError as error:
        raise SnapshotPathRefused("percent-encoding is not valid UTF-8") from error
    if decoded_twice != decoded or _CONTROL_CHARS.search(decoded):
        raise SnapshotPathRefused("ambiguous percent-encoding")
    segments = decoded[1:].split("/")
    if any(segment in ("", ".", "..") for segment in segments):
        raise SnapshotPathRefused("empty, '.' or '..' path segment")
    target = out.joinpath(*segments)
    resolved = target.resolve()
    if resolved != root and root not in resolved.parents:
        raise SnapshotPathRefused("escapes the snapshot directory")
    if target.is_symlink():
        raise SnapshotPathRefused("symlink inside the snapshot directory")
    if target.is_dir():
        raise SnapshotPathRefused("a directory already exists there")
    for parent in target.parents:
        if parent == out:
            break
        if parent.exists() and not parent.is_dir():
            raise SnapshotPathRefused("a parent is a regular file")
    return target


def _write_member(target: Path, data: bytes) -> None:
    """先写临时文件再原子替换：不穿透既有文件的 inode，也不留半截文件。"""
    target.parent.mkdir(parents=True, exist_ok=True)
    part = target.with_name(f".{target.name}.part-{os.getpid()}")
    try:
        part.write_bytes(data)
        os.replace(part, target)
    finally:
        if part.exists():
            part.unlink()


def _page_target(out: Path, path: str) -> Path:
    target = safe_member(out, path)
    # 统一落成 .html：web 事实扫描只认 *.html，无扩展名的干净路由
    # 会漏掉页面级事实（且保持路径语义）。
    if target.suffix.lower() not in (".html", ".htm"):
        target = target.with_suffix(".html")
    return target


_HOST_NAME = re.compile(r"^[A-Za-z0-9._-]+$")


def snapshot_dir_name(url: str) -> str:
    """URL → 快照目录名。目录名同样由目标决定：只接受主机名（与端口）的规范形态。"""
    parsed = urlsplit(str(url or ""))
    if parsed.scheme not in ("http", "https") or not parsed.netloc or "@" in parsed.netloc:
        raise ValueError("target must be an http(s) URL without userinfo")
    try:
        host = (parsed.hostname or "").encode("idna").decode("ascii").lower().rstrip(".")
        port = parsed.port
    except (UnicodeError, ValueError) as error:
        raise ValueError(f"target host is not a valid hostname: {error}") from error
    name = host.replace(":", "-")   # IPv6 字面量的冒号（[::1] → --1）
    if not name or name.startswith(".") or ".." in name or not _HOST_NAME.match(name):
        raise ValueError(f"target host is not a valid directory name: {parsed.hostname!r}")
    return f"{name}-{port}" if port else name


def anchor_path(snapshot_dir: Path) -> Path:
    """锚点 = 密文外的兄弟文件（只含哈希，加密快照仍可 diff）。"""
    return snapshot_dir.with_name(snapshot_dir.name + ".anchor.json")


def read_anchor(snapshot_dir: Path) -> dict[str, Any] | None:
    path = anchor_path(snapshot_dir)
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def diff_anchors(old: dict[str, Any], new: dict[str, Any]) -> dict[str, Any]:
    """两级变化视图的内容层：页面/资产哈希对比。只报路径与哈希，不含内容。"""
    old_pages = old.get("pages") or {}
    new_pages = new.get("pages") or {}
    changed = sorted(p for p in (set(old_pages) & set(new_pages))
                     if old_pages[p] != new_pages[p])
    added = sorted(set(new_pages) - set(old_pages))
    removed = sorted(set(old_pages) - set(new_pages))
    old_assets = int((old.get("assets") or {}).get("count") or 0)
    new_assets = int((new.get("assets") or {}).get("count") or 0)
    old_bytes = int((old.get("assets") or {}).get("bytes") or 0)
    new_bytes = int((new.get("assets") or {}).get("bytes") or 0)
    return {
        "since": str(old.get("fetched_at") or ""),
        "pages_changed": changed,
        "pages_added": added,
        "pages_removed": removed,
        "assets_delta": new_assets - old_assets,
        "bytes_delta": new_bytes - old_bytes,
        "changed": bool(changed or added or removed
                        or new_assets != old_assets or new_bytes != old_bytes),
    }


MAX_ASSETS_DEFAULT = 40
FETCH_TIMEOUT = 25
# 网络边界：单次响应、单次抓取（含重定向）、整次快照的上限。
SNAPSHOT_MAX_BYTES = 8 * 1024 * 1024
SNAPSHOT_FETCH_TOTAL_TIMEOUT = 60.0
SNAPSHOT_DEADLINE_SECONDS = 180.0
SNAPSHOT_TOTAL_BYTES = 64 * 1024 * 1024
_POLICY_DENIALS = ("FETCH_HOST_DENIED", "FETCH_URL_DENIED", "FETCH_PROXY_UNSUPPORTED")
_AUTHORIZATION_HINT = ("私网/环回/链路本地目标默认不可访问；审计本地站点须操作员显式授权，"
                       "例如 FCODE_AUDIT_ALLOW_HOSTS=127.0.0.1:3000")

# OWASP Secure Headers 基准（应存在的安全响应头）——缺项判定写进溯源。
SECURITY_HEADERS = (
    "content-security-policy",
    "strict-transport-security",
    "x-frame-options",
    "x-content-type-options",
    "referrer-policy",
    "permissions-policy",
)

# 站内资产：单个 "/" 开头（"//host/x.js" 是跨源地址，不属于本快照范围）。
_ASSET_RE = re.compile(r'(?:src|href)\s*=\s*["\'](/(?!/)[^"\']+\.(?:js|mjs|css))(?:\?[^"\']*)?["\']', re.I)


def _denied_by_policy(error: str) -> bool:
    return error.split(":", 1)[0] in _POLICY_DENIALS


def _fetch(
    url: str,
    *,
    timeout: float = FETCH_TIMEOUT,
    kind: str = "document",
    budget: float | None = None,
) -> tuple[int | None, dict[str, str], bytes, str]:
    """一次受控 GET，策略全部来自 fetch_url 的 UrlFetcher。

    返回 (status, headers, body, error)。status=None 表示没有拿到响应，error 写明原因
    （策略拒绝 / 超限 / 超时 / 传输失败），调用方据此给出明确结果，不静默。
    """
    total = min(SNAPSHOT_FETCH_TOTAL_TIMEOUT, budget) if budget else SNAPSHOT_FETCH_TOTAL_TIMEOUT
    try:
        from flowagent.core.contracts import AgentError
        from flowagent.tools.general.fetch import UrlFetcher

        fetcher = UrlFetcher(
            timeout=timeout, max_bytes=SNAPSHOT_MAX_BYTES,
            allow_hosts=audit_allow_hosts(), proxy=audit_proxy() or None,
            total_timeout=total, headers=_browser_headers(kind),
        )
        status, headers, body, _final_url = fetcher.fetch_raw(url)
    except AgentError as error:
        return None, {}, b"", f"{error.code}: {error.message}"[:300]
    except Exception as error:  # noqa: BLE001 — 策略引擎缺席就拒绝，不降级到裸网络
        return None, {}, b"", f"FETCH_POLICY_UNAVAILABLE: {type(error).__name__}: {error}"[:200]
    return status, {k.lower(): v for k, v in headers.items()}, body, ""


def _robots_allowed(url: str) -> dict[str, Any]:
    """robots.txt 合规判定。取不到 robots.txt = 允许（公开约定），如实记录。

    例外：目标被网络策略拒绝不是"取不到"，直接拒绝快照并指出授权方式。
    """
    parsed = urlsplit(url)
    robots_url = f"{parsed.scheme}://{parsed.netloc}/robots.txt"
    status, _headers, body, error = _fetch(robots_url, timeout=15)
    if _denied_by_policy(error):
        raise ValueError(f"目标网络地址被拒绝：{error}。{_AUTHORIZATION_HINT}")
    record: dict[str, Any] = {"url": robots_url, "status": status, "path_allowed": True}
    if status != 200 or not body:
        record["note"] = "robots.txt 不可读——按公开约定允许，已如实记录"
        return record
    parser = urllib.robotparser.RobotFileParser()
    parser.parse(body.decode("utf-8", errors="replace").splitlines())
    record["path_allowed"] = parser.can_fetch(audit_user_agent(), url)
    return record


def _runtime_env() -> dict[str, str]:
    """浏览器辅助进程只拿到它需要的变量（不继承宿主的模型凭据等其它环境）。"""
    keep = ("PATH", "HOME", "TMPDIR", "LANG", "FCODE_AUDIT_PROXY", "FCODE_AUDIT_UA",
            "FCODE_AUDIT_ALLOW_HOSTS", "PLAYWRIGHT_BROWSERS_PATH")
    return {name: os.environ[name] for name in keep if os.environ.get(name)}


def _capture_runtime(url: str, out: Path) -> dict[str, Any]:
    """运行时证据（fail-soft）：node + playwright 可用时采集网络清单/console/
    storage 键名；任何缺失如实降级，不阻断快照与审计。

    浏览器是第二条网络通路：页面发起的请求同样受授权范围约束（拦截在
    web_runtime.mjs 里，策略与 _allowed_hosts 相同），被拦截的来源如实入证。"""
    script = Path(__file__).resolve().parent / "web_runtime.mjs"
    node = shutil.which("node")
    if node is None or not script.is_file():
        return {"status": "unavailable", "reason": "node or web_runtime.mjs missing"}
    target = out / "runtime-evidence.json"
    try:
        proc = subprocess.run(
            [node, str(script), url, str(target)],
            capture_output=True, text=True, timeout=90, env=_runtime_env(),
        )
        if target.is_file():
            doc = json.loads(target.read_text(encoding="utf-8"))
            blocked = {str(row.get("origin") or "") for row in doc.get("blocked_requests") or []}
            return {
                "status": str(doc.get("status") or "ok"),
                "origins": sorted({row.get("origin") for row in doc.get("requests") or [] if row.get("origin")}),
                "blocked_origins": sorted(origin for origin in blocked if origin)[:12],
                "console_errors": len(doc.get("console_errors") or []),
                "reason": str(doc.get("reason") or "")[:160],
            }
        return {"status": "error", "reason": (proc.stderr or "no output")[:160]}
    except Exception as error:  # noqa: BLE001 — 运行时证据是增强面，不是前提
        return {"status": "error", "reason": f"{type(error).__name__}: {error}"[:160]}


def snapshot_url(
    url: str,
    out_dir: Path | str,
    *,
    max_assets: int = MAX_ASSETS_DEFAULT,
    max_pages: int = 3,
    runtime: bool = True,
) -> dict[str, Any]:
    """治理化快照：把一个 http(s) URL 变成审计管线可用的本地靶子目录。

    返回摘要（也写进快照目录的 headers.json / PROVENANCE.md）。
    robots 拒绝 / 非 http(s) / 落地页不可达 → ValueError，不产出半成品目录。
    """
    url = str(url or "").strip()
    parsed = urlsplit(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc or "@" in parsed.netloc:
        raise ValueError(f"target must be an http(s) URL without userinfo, got: {url[:120]!r}")

    deadline = time.monotonic() + SNAPSHOT_DEADLINE_SECONDS
    robots = _robots_allowed(url)
    if not robots["path_allowed"]:
        raise ValueError(f"robots.txt 拒绝该路径：{url}")

    status, headers, body, error = _fetch(url, budget=deadline - time.monotonic())
    if _denied_by_policy(error):
        raise ValueError(f"目标网络地址被拒绝：{error}。{_AUTHORIZATION_HINT}")
    challenge = detect_challenge(status, body)
    if challenge:
        raise ValueError(
            f"目标返回反自动化挑战（{challenge}）——审计覆盖受限，如实失败而非破解。url={url}")
    if status != 200 or not body:
        raise ValueError(f"落地页不可达：{error or f'HTTP {status}'} for {url}")

    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    fetched_bytes = len(body)
    _write_member(out / "index.html", body)

    # 部署锚点：重爬前先读旧锚点（密文外的兄弟文件，含哈希不含内容）。
    previous_anchor = read_anchor(out)
    fetched_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    robots_parser = urllib.robotparser.RobotFileParser()
    robots_allowed_paths: list[str] = []
    robots_skipped: list[dict[str, str]] = []
    refused: list[dict[str, str]] = []
    robots_status, _rh, robots_body, _robots_error = _fetch(robots["url"], timeout=15)
    if robots_status == 200 and robots_body:
        robots_parser.parse(robots_body.decode("utf-8", errors="replace").splitlines())

    def path_allowed(path: str) -> bool:
        if not robots_body:
            return True
        return robots_parser.can_fetch(audit_user_agent(), urljoin(url, path))

    # 子页面（深度 1）：落地页链接 + 逐路径 robots + 限速；上限 max_pages。
    pages_crawled = [out / "index.html"]
    page_bytes = body
    if max_pages > 1:
        # 检查全部候选（跳过的都记录原因），只抓够 max_pages。
        for path in _same_origin_links(body):
            if any(path.startswith(prefix) for prefix in SKIP_PREFIXES):
                robots_skipped.append({"path": path, "reason": "sensitive-prefix"})
                continue
            # 路径先过边界再发请求：不合法的路径既不请求也不落盘。
            try:
                target = _page_target(out, path)
            except SnapshotPathRefused as error:
                refused.append({"kind": "page", "path": path[:160],
                                "reason": f"invalid-path: {error}"})
                robots_skipped.append({"path": path[:160], "reason": f"invalid-path: {error}"})
                continue
            if len(target.relative_to(out).parts) == 1 and target.name.lower() == "index.html":
                continue  # 落地页不被站内链接覆写（大小写不敏感的文件系统同理）
            if not path_allowed(path):
                robots_skipped.append({"path": path, "reason": "robots"})
                continue
            if len(pages_crawled) >= max_pages:
                robots_skipped.append({"path": path, "reason": "page-cap"})
                continue
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                robots_skipped.append({"path": path, "reason": "deadline"})
                break
            time.sleep(0.8)  # 限速：低请求量承诺不变
            status_p, _h, body_p, error_p = _fetch(urljoin(url, path), kind="document", budget=remaining)
            challenge_p = detect_challenge(status_p, body_p)
            if challenge_p:
                robots_skipped.append({"path": path, "reason": f"challenge:{challenge_p}"})
                break
            if status_p != 200 or not body_p:
                robots_skipped.append({"path": path, "reason": f"http-{status_p}" if status_p is not None
                                       else (error_p.split(":", 1)[0] or "unreachable")})
                continue
            try:
                _write_member(target, body_p)
            except OSError as error:
                robots_skipped.append({"path": path, "reason": f"write-failed: {type(error).__name__}"})
                continue
            pages_crawled.append(target)

    assets: list[dict[str, Any]] = []
    seen: set[str] = set()
    for path in _ASSET_RE.findall(body.decode("utf-8", errors="replace"))[: max_assets + 8]:
        try:
            target = safe_member(out, path)
        except SnapshotPathRefused as error:
            refused.append({"kind": "asset", "path": path[:160],
                            "reason": f"invalid-path: {error}"})
            assets.append({"url": path, "status": None, "bytes": 0, "content_type": "",
                           "error": f"INVALID_PATH: {error}"})
            continue
        asset_url = urljoin(url, path)
        if asset_url in seen or len(seen) >= max_assets:
            continue
        seen.add(asset_url)
        asset_kind = "style" if asset_url.split("?")[0].endswith(".css") else "script"
        entry: dict[str, Any] = {
            "url": asset_url, "status": None, "bytes": 0, "content_type": "",
        }
        assets.append(entry)
        if fetched_bytes >= SNAPSHOT_TOTAL_BYTES:
            entry["error"] = f"TOTAL_CAP: snapshot exceeds {SNAPSHOT_TOTAL_BYTES} bytes; remaining assets not requested"
            break
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            entry["error"] = f"DEADLINE: snapshot exceeds {SNAPSHOT_DEADLINE_SECONDS:.0f}s; remaining assets not requested"
            break
        asset_status, asset_headers, asset_body, asset_error = _fetch(
            asset_url, kind=asset_kind, budget=remaining)
        entry.update({"status": asset_status, "bytes": len(asset_body),
                      "content_type": asset_headers.get("content-type", "")})
        if asset_error:
            entry["error"] = asset_error
        if asset_status == 200 and asset_body:
            fetched_bytes += len(asset_body)
            try:
                _write_member(target, asset_body)
            except OSError as error:
                entry["error"] = f"WRITE_FAILED: {type(error).__name__}"

    missing_security_headers = [h for h in SECURITY_HEADERS if h not in headers]
    fetched_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    runtime_summary = _capture_runtime(url, out) if runtime else {"status": "skipped"}
    summary = {
        "source_url": url,
        "runtime": runtime_summary,
        "fetched_at": fetched_at,
        "user_agent": audit_user_agent(),
        "egress": "proxy" if audit_proxy() else "direct",
        "mode": "fidelity（浏览器级请求头；不破解挑战、不伪造身份）",
        "robots": robots,
        "landing": {"status": status, "bytes": len(body)},
        # 落盘边界的事实：被拒绝的路径数与原因（未请求、未落盘）。
        "boundary": {"refused": refused[:40], "refused_paths": len(refused)},
        # 网络边界的事实：授权范围与上限（策略引擎：flowagent 的 UrlFetcher）。
        "network": {
            "allowed_hosts": list(audit_allow_hosts()),
            "address_pinned": True,
            "max_response_bytes": SNAPSHOT_MAX_BYTES,
            "fetch_total_timeout_s": SNAPSHOT_FETCH_TOTAL_TIMEOUT,
        },
        "assets": {"requested": len(seen), "fetched": sum(1 for a in assets if a["status"] == 200)},
        "security_headers": {
            "present": [h for h in SECURITY_HEADERS if h in headers],
            "missing": missing_security_headers,
        },
        "pages": {
            "crawled": [str(p.relative_to(out)) for p in pages_crawled],
            "skipped": robots_skipped[:8],
            "discovered": len(_same_origin_links(body)),
        },
        "note": "只覆盖本快照内的客户端静态资源；传输层与运行时行为以 headers.json/后续证据为准",
    }
    anchor = {
        "source_url": url,
        "fetched_at": fetched_at,
        "pages": {
            str(p.relative_to(out)): __import__("hashlib").sha256(p.read_bytes()).hexdigest()
            for p in pages_crawled
        },
        "assets": {"count": len(seen), "bytes": sum(int(a.get("bytes") or 0) for a in assets)},
    }
    anchor_path(out).write_text(
        json.dumps(anchor, ensure_ascii=False, indent=1), encoding="utf-8")
    if previous_anchor:
        change = diff_anchors(previous_anchor, anchor)
        (out.with_name(out.name + ".snapshot-diff.json")).write_text(
            json.dumps(change, ensure_ascii=False, indent=1), encoding="utf-8")
        summary["change_since_last"] = change
    (out / "headers.json").write_text(
        json.dumps({"source_url": url, "landing_headers": headers, "assets": assets}, ensure_ascii=False, indent=1),
        encoding="utf-8",
    )
    (out / "PROVENANCE.md").write_text(
        "# 快照来源说明（宿主自动生成）\n\n"
        f"- 来源 URL：{url}\n- 抓取时间：{fetched_at}（UTC）\n"
        f"- 抓取方式：落地页 1 次 + 同源静态资源 {len(seen)} 次（单轮、无递归）\n"
        f"- robots：{'允许' if robots['path_allowed'] else '拒绝'}（{robots['url']}，HTTP {robots['status']}）\n"
        f"- 出口：{'代理' if audit_proxy() else '直连'}；UA：{audit_user_agent()[:60]}…（对目标低调，对本记录透明）\n"
        f"- 网络边界：仅公网目标，地址解析后固定连接；每次响应 ≤ {SNAPSHOT_MAX_BYTES // (1024 * 1024)} MiB，"
        f"单次抓取 ≤ {SNAPSHOT_FETCH_TOTAL_TIMEOUT:.0f}s；显式授权的非公网目标：{', '.join(audit_allow_hosts()) or '无'}\n"
        f"- 安全响应头缺项：{', '.join(missing_security_headers) or '无'}\n"
        f"- 页面覆盖：抓取 {len(pages_crawled)} 页"
        f"（发现 {len(_same_origin_links(body))} 条站内链接，跳过 {len(robots_skipped)} 条："
        f"{', '.join(sorted({s['reason'] for s in robots_skipped})) or '无'}）\n"
        f"- 落盘边界：拒绝的不合法路径 {len(refused)} 条（未请求、未落盘，详见 headers.json）\n"
        "- 用途：本地静态安全审计；非内容采集、非模型训练\n"
        "- 范围声明：只覆盖快照内的客户端静态资源，不代表服务端安全状况\n",
        encoding="utf-8",
    )
    return summary
