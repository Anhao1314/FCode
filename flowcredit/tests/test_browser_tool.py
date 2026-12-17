"""Loopback browser inspection: URL policy, graceful absence, real sidecar."""

from __future__ import annotations

import functools
import os
import http.server
import pathlib
import socketserver
import sys
import tempfile
import threading
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from flowagent.core.contracts import AgentError  # noqa: E402
from flowagent.tools.general.browser import BrowserRunner, validate_browser_url  # noqa: E402
from flowagent.tools.general.tools import GENERAL_TOOLS, build_general_tools  # noqa: E402


class BrowserPolicyTests(unittest.TestCase):
    """URL 策略：环回是必要条件，宿主授权是充分条件。

    旧断言把 ``localhost:8642``（控制台自己）当作合法预览目标——这正是
    REFORM-00C §2 修掉的洞：读控制台 API 与读一个静态预览不是一回事。
    """

    def test_loopback_urls_are_allowed_when_the_host_authorizes_them(self) -> None:
        with mock.patch.dict(os.environ, {"FCODE_BROWSER_ALLOW_ORIGINS": "loopback"}, clear=False):
            for url in (
                "http://127.0.0.1:5173/",
                "http://localhost:8080/index.html",
                "http://[::1]:3000/",
            ):
                self.assertEqual(validate_browser_url(url), url)

    def test_the_console_origin_is_refused_even_with_the_loopback_class(self) -> None:
        with mock.patch.dict(os.environ, {"FCODE_BROWSER_ALLOW_ORIGINS": "loopback"}, clear=False):
            with self.assertRaises(AgentError) as error:
                validate_browser_url("http://localhost:8642/index.html")
        self.assertEqual(error.exception.code, "BROWSER_ORIGIN_DENIED")

    def test_no_authorization_means_no_browser_target(self) -> None:
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("FCODE_BROWSER_ALLOW_ORIGINS", None)
            with self.assertRaises(AgentError) as error:
                validate_browser_url("http://127.0.0.1:5173/")
        self.assertEqual(error.exception.code, "BROWSER_ORIGIN_DENIED")

    def test_external_credentials_and_file_urls_are_refused(self) -> None:
        with mock.patch.dict(os.environ, {"FCODE_BROWSER_ALLOW_ORIGINS": "loopback"}, clear=False):
            for url, code in (
                ("https://example.com/", "BROWSER_URL_DENIED"),
                ("http://user:pass@127.0.0.1/", "BROWSER_URL_DENIED"),
                ("file:///etc/passwd", "BROWSER_URL_DENIED"),
                ("http://10.0.0.1/", "BROWSER_URL_DENIED"),
                ("", "BROWSER_URL_INVALID"),
            ):
                with self.assertRaises(AgentError) as error:
                    validate_browser_url(url)
                self.assertEqual(error.exception.code, code, url)

    def test_missing_node_degrades_instead_of_failing(self) -> None:
        # 授权先于能力探测：未授权的目标连"能不能打开浏览器"都不必问。
        with mock.patch.dict(os.environ, {"FCODE_BROWSER_ALLOW_ORIGINS": "loopback"}, clear=False):
            with tempfile.TemporaryDirectory() as tmp:
                runner = BrowserRunner(pathlib.Path(tmp), node="/definitely/missing/node")
                result = runner.inspect("http://127.0.0.1:9/")
            self.assertFalse(result["available"])
            self.assertFalse(result["ok"])
            self.assertEqual(result["error"]["code"], "BROWSER_UNAVAILABLE")

    def test_tool_is_registered_as_read_and_present_in_general_catalogue(self) -> None:
        self.assertIn("browser_inspect", GENERAL_TOOLS)
        with tempfile.TemporaryDirectory() as tmp:
            from flowagent.tools.general.fetch import UrlFetcher
            from flowagent.tools.general.sandbox import WorkspaceSandbox

            specs = build_general_tools(WorkspaceSandbox(pathlib.Path(tmp)), UrlFetcher())
            spec = next(item for item in specs if item.name == "browser_inspect")
            self.assertEqual(spec.effect, "read")
            self.assertEqual(spec.params[0].name, "url")


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *_args) -> None:  # noqa: D401 - silence test server
        return


class BrowserSidecarTests(unittest.TestCase):
    """真实 sidecar 用例：这些测试自己起本地预览并显式授权 loopback 类。

    授权是宿主给的（环境变量），不是测试对安全策略的猜测；控制台端口仍然
    被拒绝，由 BrowserPolicyTests 覆盖。
    """

    def setUp(self) -> None:
        patcher = mock.patch.dict(os.environ, {"FCODE_BROWSER_ALLOW_ORIGINS": "loopback"}, clear=False)
        patcher.start()
        self.addCleanup(patcher.stop)
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = pathlib.Path(self._tmp.name)
        self.workspace = self.root / "workspace"
        self.workspace.mkdir()
        (self.workspace / "index.html").write_text(
            "<!doctype html><html><head><meta charset='utf-8'><title>Preview OK</title></head>"
            "<body><h1>Hello FixAccept</h1>"
            "<button id='go' onclick=\"document.getElementById('out').textContent='已点击'\">提交</button>"
            "<a href='/next'>下一节</a><input id='q' name='q'>"
            "<div id='out'></div></body></html>",
            encoding="utf-8",
        )
        handler = functools.partial(_QuietHandler, directory=str(self.workspace))
        self.server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.runner = BrowserRunner(
            self.workspace, artifact_root=self.root / "artifacts",
        )
        self.addCleanup(self.runner.close)
        available, reason = self.runner.availability()
        if not available:
            self.skipTest(reason)

    def test_inspect_returns_dom_text_elements_and_screenshot(self) -> None:
        port = self.server.server_address[1]
        result = self.runner.inspect(f"http://127.0.0.1:{port}/", full_page=True)
        self.assertTrue(result["available"], result)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["title"], "Preview OK")
        self.assertIn("Hello FixAccept", result["text"])
        self.assertIn("提交", [item["text"] for item in result["elements"]])
        shot = result["screenshot"]
        self.assertIsNotNone(shot)
        self.assertTrue(shot["path"].endswith(".png"))
        self.assertGreater(shot["bytes"], 0)
        self.assertTrue((self.root / "artifacts" / shot["path"]).is_file())
        self.assertIn("/api/browser/artifact?path=", shot["url"])
        dom = result["dom"]
        self.assertIsNotNone(dom)
        self.assertGreater(dom["bytes"], 0)

    def test_click_returns_before_and_after_evidence(self) -> None:
        port = self.server.server_address[1]
        result = self.runner.act(
            f"http://127.0.0.1:{port}/", action="click", selector="#go",
        )
        self.assertTrue(result["ok"], result)
        self.assertIn("已点击", result["text"])
        self.assertIsNotNone(result["before"])
        self.assertIsNotNone(result["after"])
        self.assertTrue((self.root / "artifacts" / result["before"]["path"]).is_file())
        self.assertTrue((self.root / "artifacts" / result["after"]["path"]).is_file())
        self.assertNotEqual(result["before"]["path"], result["after"]["path"])
        self.assertTrue(result["diff"]["changed"])
        self.assertIn("已点击", result["dom_diff"])

    def test_fill_updates_the_element_value(self) -> None:
        port = self.server.server_address[1]
        result = self.runner.act(
            f"http://127.0.0.1:{port}/", action="fill", selector="#q", text="hello browser",
        )
        self.assertTrue(result["ok"], result)
        values = [item["text"] for item in result["elements"]]
        self.assertIn("hello browser", values)

    def test_session_keeps_page_state_across_tool_calls(self) -> None:
        port = self.server.server_address[1]
        url = f"http://127.0.0.1:{port}/"
        opened = self.runner.inspect(url)
        self.assertTrue(opened["ok"], opened)
        clicked = self.runner.act(action="click", selector="#go")
        self.assertTrue(clicked["ok"], clicked)
        filled = self.runner.act(action="fill", selector="#q", text="kept")
        self.assertTrue(filled["ok"], filled)
        inspected = self.runner.inspect(url)
        self.assertTrue(inspected["ok"], inspected)
        self.assertIn("已点击", inspected["text"])
        self.assertIn("kept", [item["text"] for item in inspected["elements"]])

    def test_missing_selector_is_explicit_and_keeps_before_shot(self) -> None:
        port = self.server.server_address[1]
        result = self.runner.act(
            f"http://127.0.0.1:{port}/", action="click", selector="#nope",
        )
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"]["code"], "BROWSER_SELECTOR_NOT_FOUND")
        self.assertIsNotNone(result["before"])
        self.assertTrue((self.root / "artifacts" / result["before"]["path"]).is_file())

    def test_browser_act_is_write_effect_and_approval_tool(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            from flowagent.domains.general import APPROVAL_TOOLS
            from flowagent.tools.general.fetch import UrlFetcher
            from flowagent.tools.general.sandbox import WorkspaceSandbox

            specs = build_general_tools(WorkspaceSandbox(pathlib.Path(tmp)), UrlFetcher())
            spec = next(item for item in specs if item.name == "browser_act")
            self.assertEqual(spec.effect, "write")
            self.assertIn("browser_act", APPROVAL_TOOLS)
            with self.assertRaises(AgentError):
                self.runner.act("http://127.0.0.1:1/", action="drag", selector="#x")


if __name__ == "__main__":
    unittest.main()