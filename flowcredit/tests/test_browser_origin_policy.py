"""REFORM-00C §2：browser_inspect 的治理缺口。

问题不是"外部网站可达"——环回检查一直是好的。问题是**环回不等于被授权**：
``browser_inspect`` 在对话里被当作只读工具（不审批），而浏览器能打开任意本地
端口，包括控制台自己的 ``/api/runs``。读另一个服务的数据并把它交给模型，是一个
副作用；宿主必须知道。

本轮不新增网络体系：授权来自宿主环境（``FCODE_BROWSER_ALLOW_ORIGINS``，精确
origin 或 ``loopback`` 类），审批走既有的 ``approval_required`` / ``approval_match_key``。

全部离线：只起一个本地 HTTP 服务当"预览"，不访问任何真实外部站点。
"""

from __future__ import annotations

import http.server
import json
import os
import pathlib
import sys
import tempfile
import threading
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from flowagent.chat_tools import (  # noqa: E402
    NETWORK_TOOLS,
    READ_TOOLS,
    approval_required,
    remember_key,
)
from flowagent.core.contracts import AgentError  # noqa: E402
from flowagent.tools.general.browser import (  # noqa: E402
    browser_policy,
    validate_browser_url,
)

WS = "/repos/acme"
PREVIEW = "http://127.0.0.1:5173"
CONSOLE = "http://127.0.0.1:8642"


def _validate(url: str, origins: str | None = None):
    env = {} if origins is None else {"FCODE_BROWSER_ALLOW_ORIGINS": origins}
    with mock.patch.dict(os.environ, env, clear=False):
        if origins is None:
            os.environ.pop("FCODE_BROWSER_ALLOW_ORIGINS", None)
        return validate_browser_url(url)


class OriginAuthorizationTests(unittest.TestCase):
    """目标范围：入口 URL 必须有宿主授权，且控制台自身永不作为目标。"""

    def test_loopback_alone_is_not_authorization(self) -> None:
        """修复前的行为：任何环回端口都放行。"""
        with self.assertRaises(AgentError) as error:
            _validate(PREVIEW + "/")
        self.assertEqual(error.exception.code, "BROWSER_ORIGIN_DENIED")
        self.assertNotIn("Traceback", error.exception.message)

    def test_the_console_own_origin_is_refused_even_under_the_loopback_class(self) -> None:
        with self.assertRaises(AgentError) as error:
            _validate(CONSOLE + "/api/runs", "loopback")
        self.assertEqual(error.exception.code, "BROWSER_ORIGIN_DENIED")
        self.assertIn("console", error.exception.message.lower())

    def test_an_exact_authorized_origin_still_works(self) -> None:
        self.assertEqual(_validate(PREVIEW + "/", PREVIEW), PREVIEW + "/")
        with self.assertRaises(AgentError):
            _validate("http://127.0.0.1:5174/", PREVIEW)

    def test_the_loopback_class_admits_other_dev_servers(self) -> None:
        for url in ("http://127.0.0.1:3000/", "http://localhost:8080/x", "http://[::1]:5173/"):
            self.assertEqual(_validate(url, "loopback"), url)

    def test_external_and_credentialed_urls_stay_refused(self) -> None:
        for url in ("https://example.com/", "http://user:pass@127.0.0.1:5173/",
                    "file:///etc/passwd", "http://10.0.0.1:5173/"):
            with self.assertRaises(AgentError):
                _validate(url, "loopback")

    def test_subresources_are_held_to_the_same_rule(self) -> None:
        """入口 URL 过了，页面自己也不能去读别的环回服务。"""
        with mock.patch.dict(os.environ, {"FCODE_BROWSER_ALLOW_ORIGINS": PREVIEW}, clear=False):
            policy = browser_policy()
        self.assertEqual(policy["origins"], [PREVIEW])
        self.assertFalse(policy["loopback"])
        self.assertIn(8642, policy["deny_ports"])
        with mock.patch.dict(os.environ, {"FCODE_BROWSER_ALLOW_ORIGINS": "loopback"}, clear=False):
            self.assertTrue(browser_policy()["loopback"])


class ChatApprovalTests(unittest.TestCase):
    """browser_inspect 不再是免审批的只读工具；记忆粒度是 origin。"""

    def test_browser_inspect_is_a_network_read_not_a_read(self) -> None:
        self.assertNotIn("browser_inspect", READ_TOOLS)
        self.assertIn("browser_inspect", NETWORK_TOOLS)

    def test_it_requires_approval_in_the_consequential_mode(self) -> None:
        key = remember_key("browser_inspect", {"url": PREVIEW + "/"}, workspace=WS)
        self.assertTrue(approval_required(
            name="browser_inspect", match_key=key, remembered=set(),
            approval_mode="consequential",
        ))
        self.assertFalse(approval_required(
            name="browser_inspect", match_key=key, remembered=set(), approval_mode="off",
        ))

    def test_a_remembered_origin_covers_only_that_origin(self) -> None:
        first = remember_key("browser_inspect", {"url": PREVIEW + "/"}, workspace=WS)
        other = remember_key("browser_inspect", {"url": "http://127.0.0.1:3001/"}, workspace=WS)
        remembered = {first}
        self.assertFalse(approval_required(
            name="browser_inspect", match_key=first, remembered=remembered,
            approval_mode="consequential",
        ))
        self.assertTrue(approval_required(
            name="browser_inspect", match_key=other, remembered=remembered,
            approval_mode="consequential",
        ), "记住 :5173 不能覆盖 :3001")
        self.assertNotEqual(
            remember_key("browser_inspect", {"url": CONSOLE + "/"}, workspace=WS),
            first, "不同端口必须是不同的键",
        )


class _Preview(http.server.BaseHTTPRequestHandler):
    hits = 0

    def do_GET(self) -> None:  # noqa: N802
        type(self).hits += 1
        body = b"<html><body><h1>preview</h1></body></html>"
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args) -> None:  # noqa: ANN002 - silence
        pass


class IsolatedPreviewTests(unittest.TestCase):
    """真起一个本地预览：未授权的目标不产生请求，授权后照常可用。"""

    @classmethod
    def setUpClass(cls) -> None:
        cls.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Preview)
        cls.port = cls.server.server_port
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()

    def test_unauthorized_target_never_reaches_the_server(self) -> None:
        before = _Preview.hits
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("FCODE_BROWSER_ALLOW_ORIGINS", None)
            with self.assertRaises(AgentError):
                validate_browser_url(f"http://127.0.0.1:{self.port}/")
        self.assertEqual(_Preview.hits, before, "被拒绝的目标不应该被请求")

    def test_authorized_preview_still_works(self) -> None:
        import urllib.request

        origin = f"http://127.0.0.1:{self.port}"
        with mock.patch.dict(os.environ, {"FCODE_BROWSER_ALLOW_ORIGINS": origin}, clear=False):
            validate_browser_url(origin + "/")
            with urllib.request.urlopen(origin + "/", timeout=5) as response:
                self.assertIn(b"preview", response.read())
        self.assertGreaterEqual(_Preview.hits, 1)


if __name__ == "__main__":
    unittest.main()