"""fetch_url: a model-addressable web read, SSRF-guarded end to end.

Unlike the host-configured connectors (where the model only names a source),
``fetch_url`` accepts a URL the model chose — so the guard must hold for
*arbitrary* destinations:

* **Resolve-then-pin.** The hostname is resolved, every address is checked
  against the private/loopback policy, and the connection is then made to the
  *validated IP* — never re-resolved. A DNS rebinding answer that flips
  between the check and the connect has nothing to flip: the checked address
  is the connected address. TLS keeps SNI and certificate verification on the
  original hostname while the socket talks to the pinned IP.
* **Bounded.** 30-second timeout, 1 MiB body cap, at most three redirects,
  each hop re-validated from scratch.
* **Honest.** A pre-dispatch refusal (bad scheme, private address) is a
  confirmed denial. A dispatched call that times out or dies mid-flight is an
  *unknown outcome* — the request left, no answer returned — and is marked as
  such so the runtime never retries it.

One policy, two callers: the ``fetch_url`` tool (``fetch`` — text for the
model) and the host's website snapshotter (``fetch_raw`` — bytes and headers).
``fetch_raw`` additionally accepts an optional wall-clock budget for the whole
call and an http egress proxy; through a proxy the CONNECT / absolute-form
request still names the validated IP, so the proxy cannot be steered to a
different address.
"""

from __future__ import annotations

import base64
import hashlib
import http.client
import ipaddress
import socket
import ssl
import time
from datetime import datetime, timezone
from typing import Any, Callable, Mapping
from urllib.parse import unquote, urlsplit, urlunsplit

from ...core.contracts import AgentError
from ..connectors import _extract, _kind_for

__all__ = ["UrlFetcher", "FETCH_MAX_BYTES", "FETCH_TIMEOUT_SECONDS", "MAX_REDIRECTS"]

FETCH_MAX_BYTES = 1024 * 1024
FETCH_TIMEOUT_SECONDS = 30.0
FETCH_TOTAL_TIMEOUT_SECONDS = 60.0
FETCH_MAX_TEXT_CHARS = 64_000
FETCH_MAX_TITLE_CHARS = 500
MAX_REDIRECTS = 3
_REDIRECT_STATUSES = (301, 302, 303, 307, 308)
_READ_CHUNK = 64 * 1024


class _ProxyTunnelError(OSError):
    """The egress proxy did not let the request leave: nothing was dispatched."""


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    """HTTPS to a pinned IP; SNI and certificate checks stay on the hostname.

    Through an egress proxy the TCP connection goes to the proxy and the
    CONNECT names the *validated IP*, so a rebinding answer cannot steer the
    proxy to a different address.
    """

    def __init__(self, host: str, ip: str, port: int, timeout: float,
                 proxy: str | None = None, proxy_auth: str = "") -> None:
        if proxy:
            split = urlsplit(proxy)
            netloc, netloc_port = split.hostname or "", split.port or 80
        else:
            netloc, netloc_port = ip, port
        super().__init__(netloc, netloc_port, timeout=timeout,
                         context=ssl.create_default_context())
        self._sni_host = host
        self._proxied = bool(proxy)
        if proxy:
            self.set_tunnel(ip, port,
                            headers={"Proxy-Authorization": proxy_auth} if proxy_auth else None)

    def connect(self) -> None:  # noqa: D102 - see http.client
        try:
            sock = socket.create_connection((self.host, self.port), self.timeout)
        except OSError as error:
            if not self._proxied:
                raise
            raise _ProxyTunnelError(f"cannot reach the egress proxy: {error}") from error
        try:
            if self._tunnel_host:
                self.sock = sock
                try:
                    self._tunnel()
                except (OSError, http.client.HTTPException) as error:
                    raise _ProxyTunnelError(str(error)) from error
            self.sock = self._context.wrap_socket(sock, server_hostname=self._sni_host)
        except BaseException:
            sock.close()
            raise


class UrlFetcher:
    """Fetches one URL per call under the SSRF policy above."""

    def __init__(
        self,
        *,
        timeout: float = FETCH_TIMEOUT_SECONDS,
        max_bytes: int = FETCH_MAX_BYTES,
        allow_hosts: tuple[str, ...] = (),
        resolver: Callable[[str, int], list[str]] | None = None,
        transport: Callable[..., tuple[int, dict[str, str], bytes]] | None = None,
        headers: Mapping[str, str] | None = None,
        total_timeout: float | None = FETCH_TOTAL_TIMEOUT_SECONDS,
        proxy: str | None = None,
    ) -> None:
        self.timeout = float(timeout)
        self.max_bytes = int(max_bytes)
        #: Hosts the host explicitly opened to private addresses (fixtures,
        #: intranet feeds). ``host`` or ``host:port``; exact names or
        #: dot-suffixes; never a wildcard.
        self.allow_hosts = tuple(allow_hosts)
        self._resolver = resolver or self._resolve_dns
        self._transport = transport or self._request
        #: Extra request headers. ``Host`` is never taken from here — it
        #: always follows the validated URL.
        self.headers = {str(key): str(value) for key, value in dict(headers or {}).items()}
        #: Wall-clock budget for one ``fetch_raw`` call, redirects and body
        #: included. ``None`` = only the per-socket timeout applies.
        self.total_timeout = float(total_timeout) if total_timeout else None
        if total_timeout is None:
            self.total_timeout = None
        self.proxy = proxy or None
        self._proxy_auth = self._validate_proxy(proxy)
        self._deadline: float | None = None
        self._hop_timeout = self.timeout

    # ------------------------------------------------------------------ public

    def fetch(self, url: str) -> dict[str, Any]:
        started = time.monotonic()
        status, headers, data, final_url = self.fetch_raw(url)
        host = urlsplit(final_url).hostname or ""
        return self._result(final_url, host, status, headers, data, started)

    def fetch_raw(self, url: str) -> tuple[int, dict[str, str], bytes, str]:
        """Validated GET returning ``(status, headers, body, final_url)``.

        Same policy as :meth:`fetch` — every hop re-validated and pinned, the
        body capped, refusals raised as ``AgentError`` — but without the
        text extraction, so host callers get the bytes and every header.
        """
        deadline = (time.monotonic() + self.total_timeout) if self.total_timeout else None
        self._deadline = deadline
        current = url
        for _ in range(MAX_REDIRECTS + 1):
            if deadline is None:
                self._hop_timeout = self.timeout
            else:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise AgentError(
                        "FETCH_TIMEOUT",
                        f"{url!r} exceeded its {self.total_timeout:.0f}s total time limit; "
                        "outcome unknown, not retried",
                        details={"outcome": "unknown"},
                    )
                self._hop_timeout = min(self.timeout, remaining)
            scheme, host, port, target = self._validate(current)
            ip = self._pick_address(host, port, target)
            status, headers, data = self._dispatch(scheme, host, ip, port, target)
            if len(data) > self.max_bytes:
                raise AgentError(
                    "FETCH_TOO_LARGE",
                    f"{host!r} exceeded the {self.max_bytes}-byte cap",
                )
            if status in _REDIRECT_STATUSES:
                location = headers.get("Location") or headers.get("location")
                if not location:
                    return status, headers, data, current
                current = self._join_redirect(current, location)
                continue
            return status, headers, data, current
        raise AgentError("FETCH_REDIRECT_LIMIT", f"{url!r} exceeded {MAX_REDIRECTS} redirects")

    # --------------------------------------------------------------- validation

    def _validate(self, url: str) -> tuple[str, str, int, str]:
        parsed = urlsplit(url)
        if parsed.scheme not in ("http", "https"):
            raise AgentError("FETCH_URL_DENIED", "only http/https URLs are fetchable")
        host = parsed.hostname
        if not host:
            raise AgentError("FETCH_URL_DENIED", "the URL has no hostname")
        try:
            port = parsed.port or (443 if parsed.scheme == "https" else 80)
        except ValueError as error:
            raise AgentError("FETCH_URL_DENIED", f"invalid port: {error}") from error
        if not 1 <= port <= 65535:
            raise AgentError("FETCH_URL_DENIED", f"invalid port {port}")
        target = parsed.path or "/"
        if parsed.query:
            target = f"{target}?{parsed.query}"
        return parsed.scheme, host, port, target

    @staticmethod
    def _validate_proxy(proxy: str | None) -> str:
        """``http://[user:pass@]host[:port]`` only; returns the Basic auth header value."""
        if not proxy:
            return ""
        split = urlsplit(proxy)
        if split.scheme != "http" or not split.hostname:
            raise AgentError(
                "FETCH_PROXY_UNSUPPORTED",
                "only http:// egress proxies are supported",
            )
        if split.username is None:
            return ""
        raw = f"{unquote(split.username)}:{unquote(split.password or '')}"
        return "Basic " + base64.b64encode(raw.encode("utf-8")).decode("ascii")

    def _pick_address(self, host: str, port: int, target: str) -> str:
        """Resolve, check *every* address, and pin the first public one."""
        try:
            addresses = list(dict.fromkeys(self._resolver(host, port)))
        except (socket.gaierror, OSError) as error:
            # Nothing was dispatched: this is a confirmed failure, not unknown.
            raise AgentError("FETCH_UNRESOLVED", f"cannot resolve {host!r}: {error}") from error
        if not addresses:
            raise AgentError("FETCH_UNRESOLVED", f"{host!r} has no addresses")
        if not self._host_allowed(host, port):
            for raw in addresses:
                address = ipaddress.ip_address(raw)
                if not address.is_global:
                    raise AgentError(
                        "FETCH_HOST_DENIED",
                        f"{host!r} resolves to the non-public address {raw}; "
                        "private/loopback destinations are refused",
                    )
        return addresses[0]

    def _host_allowed(self, host: str, port: int) -> bool:
        """Explicitly opened hosts. An entry is ``host`` (every port) or
        ``host:port``; exact names or dot-suffixes, never a wildcard.

        Evaluated per hop with that hop's host *and* port, so an authorization
        for ``intranet:3000`` does not carry over to a redirect to ``:8642``.
        """
        lowered = host.lower()
        wanted = str(port)
        for entry in self.allow_hosts:
            item = entry.lower()
            entry_host, entry_port = item, ""
            if item.startswith("["):                       # [IPv6] or [IPv6]:port
                end = item.find("]")
                if end < 0:
                    continue
                entry_host, rest = item[1:end], item[end + 1:]
                entry_port = rest[1:] if rest.startswith(":") else ""
            elif ":" in item:
                entry_host, _, entry_port = item.rpartition(":")
                if not entry_port.isdigit():
                    continue                               # malformed entry: no effect
            if entry_port and entry_port != wanted:
                continue
            if lowered == entry_host or lowered.endswith("." + entry_host):
                return True
        return False

    @staticmethod
    def _resolve_dns(host: str, port: int) -> list[str]:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        return [info[4][0] for info in infos]

    # ---------------------------------------------------------------- dispatch

    def _dispatch(self, scheme: str, host: str, ip: str, port: int, target: str):
        try:
            return self._transport(scheme, host, ip, port, target)
        except AgentError:
            raise
        except _ProxyTunnelError as error:
            # Confirmed: the proxy never let the request leave.
            raise AgentError(
                "FETCH_PROXY_REFUSED",
                f"the egress proxy refused the tunnel for {host!r}: {error}",
            ) from error
        except (TimeoutError, socket.timeout) as error:
            raise AgentError(
                "FETCH_TIMEOUT",
                f"{host!r} timed out after {self.timeout:.0f}s; the request was dispatched, "
                "no answer returned — outcome unknown, not retried",
                details={"outcome": "unknown"},
            ) from error
        except (http.client.HTTPException, OSError) as error:
            raise AgentError(
                "FETCH_UNKNOWN",
                f"transport to {host!r} failed mid-flight: {error}; outcome unknown, not retried",
                details={"outcome": "unknown"},
            ) from error

    @staticmethod
    def _bracket(host: str) -> str:
        return f"[{host}]" if ":" in host and not host.startswith("[") else host

    def _request(self, scheme: str, host: str, ip: str, port: int, target: str):
        authority = self._bracket(host) if port in (80, 443) else f"{self._bracket(host)}:{port}"
        request_headers = {
            "Accept": "text/html, application/json, text/plain, text/csv, application/xml;q=0.9, */*;q=0.1",
            "User-Agent": "fcode-fetch/1",
            **self.headers,
            "Host": authority,
        }
        if self._proxy_auth:
            request_headers["Proxy-Authorization"] = self._proxy_auth
        proxy_split = urlsplit(self.proxy) if self.proxy else None
        if scheme == "https":
            connection: http.client.HTTPConnection = _PinnedHTTPSConnection(
                host, ip, port, self._hop_timeout,
                proxy=self.proxy, proxy_auth=self._proxy_auth)
            request_target = target
        elif proxy_split is not None:
            connection = http.client.HTTPConnection(
                self._bracket(proxy_split.hostname or ""),
                proxy_split.port or 80, timeout=self._hop_timeout)
            # 绝对形式请求行指向已校验的 IP；Host 仍是真实主机。
            request_target = f"http://{self._bracket(ip)}:{port}{target}"
        else:
            connection = http.client.HTTPConnection(ip, port, timeout=self._hop_timeout)
            request_target = target
        try:
            if proxy_split is not None and scheme != "https":
                try:
                    connection.connect()
                except OSError as error:
                    raise _ProxyTunnelError(f"cannot reach the egress proxy: {error}") from error
            connection.request("GET", request_target, headers=request_headers)
            response = connection.getresponse()
            return int(response.status), {k: v for k, v in response.getheaders()}, self._read_body(response)
        finally:
            connection.close()

    def _read_body(self, response: http.client.HTTPResponse) -> bytes:
        """Read up to ``max_bytes + 1`` bytes in bounded chunks.

        One ``read(max + 1)`` would block until that many bytes arrive, so a
        slow-drip server could hold the call open indefinitely; chunked reads
        let the total deadline (when one is set) actually interrupt it.
        """
        data = bytearray()
        while len(data) <= self.max_bytes:
            chunk = response.read1(min(_READ_CHUNK, self.max_bytes + 1 - len(data)))
            if not chunk:
                break
            data += chunk
            if self._deadline is not None and time.monotonic() > self._deadline:
                raise TimeoutError("total time limit exceeded while reading the response body")
        return bytes(data)

    # ------------------------------------------------------------------ result

    def _result(
        self,
        url: str,
        host: str,
        status: int,
        headers: dict[str, str],
        data: bytes,
        started: float,
    ) -> dict[str, Any]:
        if len(data) > self.max_bytes:
            raise AgentError(
                "FETCH_TOO_LARGE",
                f"{host!r} exceeded the {self.max_bytes}-byte cap",
            )
        content_type = headers.get("Content-Type") or headers.get("content-type") or ""
        charset = "utf-8"
        for part in content_type.split(";"):
            if part.strip().startswith("charset="):
                charset = part.strip().split("=", 1)[1].strip("\"' ") or "utf-8"
        kind = _kind_for(content_type)
        if kind is None:
            raise AgentError(
                "FETCH_CONTENT_TYPE",
                f"{host!r} returned unsupported content type {content_type!r}",
            )
        title, text = _extract(data, kind, charset)
        text_truncated = len(text) > FETCH_MAX_TEXT_CHARS
        if text_truncated:
            text = text[:FETCH_MAX_TEXT_CHARS]
        return {
            "url": url[:4096],
            "host": host[:255],
            "status": int(status),
            "content_type": content_type[:200],
            "sha256": hashlib.sha256(data).hexdigest(),
            "bytes": len(data),
            "title": title[:FETCH_MAX_TITLE_CHARS],
            "text": text,
            **({"text_truncated": True} if text_truncated else {}),
            "content_truth": "not-verified",
            "retrieved_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "latency_ms": int((time.monotonic() - started) * 1000),
        }

    @staticmethod
    def _join_redirect(base: str, location: str) -> str:
        if not location:
            raise AgentError("FETCH_URL_DENIED", "redirect without a Location header")
        split = urlsplit(location)
        if split.scheme:
            if split.scheme not in ("http", "https"):
                raise AgentError("FETCH_URL_DENIED", f"redirect to {split.scheme!r} refused")
            return urlunsplit(split)
        root = urlsplit(base)
        return urlunsplit((root.scheme, root.netloc, split.path or "/", split.query, ""))
