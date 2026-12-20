"""The flat MCP adapter for ego lite: schema import, protocol and safety gates.

No ego lite app is needed here: a fake ``ego-browser`` executable emits the
same marker line the real CLI writes to stderr. Real-app smoke tests are kept
out of the unit suite; the bridge import is the load-bearing assertion.
"""

from __future__ import annotations

import io
import json
import pathlib
import stat
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from flowagent.tools.mcp.bridge import McpBridge, params_from_schema  # noqa: E402
from flowagent.tools.mcp.client import McpStdioClient  # noqa: E402
from flowagent.tools.mcp.config import McpServerConfig  # noqa: E402
from flowagent.tools.mcp.ego_server import TOOLS, handle_call, serve  # noqa: E402


def _fake_ego(path: pathlib.Path) -> pathlib.Path:
    script = path / "ego-browser-fake"
    source = f"""#!{sys.executable}
import json
import sys

if len(sys.argv) < 3 or sys.argv[1] != "nodejs":
    print("unsupported fake invocation", file=sys.stderr)
    raise SystemExit(2)
script = sys.argv[sys.argv.index("-e") + 1] if "-e" in sys.argv else ""
if "emit({{spaces:" in script:
    payload = {{"spaces": [{{"name": "demo", "ownership": "agent", "recentTabTitles": ["Demo Page"]}}]}}
elif "page.fill" in script:
    payload = {{"space": "demo", "page": "p1", "url": "http://127.0.0.1:1/", "title": "Test",
               "receipt": {{}}, "truncated": False, "snapshot": "textbox [ref=1]\\n text \\"hello\\""}}
elif "page.click" in script:
    payload = {{"space": "demo", "page": "p1", "url": "http://127.0.0.1:1/", "title": "Test",
               "receipt": {{"popups": []}}, "truncated": False, "snapshot": "button \\"Go\\""}}
elif "page.goto" in script:
    payload = {{"space": "demo", "page": "p1", "url": "https://example.com/", "title": "Example",
               "truncated": False, "snapshot": "heading \\"Example\\""}}
else:
    payload = {{"space": "demo", "page": "p1", "url": "https://example.com/", "title": "Example",
               "truncated": False, "snapshot": "heading \\"Example\\""}}
print("__EGO_JSON__" + json.dumps(payload), file=sys.stderr)
"""
    script.write_text(source, encoding="utf-8")
    script.chmod(script.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return script


class EgoAdapterTests(unittest.TestCase):
    def test_tools_are_flat_and_importable_with_read_write_split(self) -> None:
        self.assertEqual({tool["name"] for tool in TOOLS},
                         {"list_spaces", "snapshot", "navigate", "click", "fill"})
        for tool in TOOLS:
            schema = tool["inputSchema"]
            self.assertEqual(schema["type"], "object")
            self.assertFalse(schema.get("additionalProperties", True))
            params = params_from_schema(schema)
            self.assertIsNotNone(params, tool["name"])
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            binary = _fake_ego(root)
            config = root / "mcp.json"
            config.write_text(json.dumps({"servers": {"ego": {
                "command": sys.executable,
                "args": ["-B", str(ROOT / "scripts" / "ego_mcp.py")],
                "env": {"EGO_BROWSER_BIN": str(binary)},
                "timeout": 20,
                "readonlyTools": ["list_spaces", "snapshot"],
            }}}), encoding="utf-8")
            bridge = McpBridge(config)
            bridge.connect()
            try:
                status = bridge.statuses()[0]
                self.assertTrue(status["connected"])
                self.assertEqual(len(status["tools"]), 5)
                self.assertEqual(status["refused"], [])
                specs = {spec.name: spec.effect for spec in bridge.specs()}
                self.assertEqual(specs["mcp__ego__list_spaces"], "read")
                self.assertEqual(specs["mcp__ego__snapshot"], "read")
                for name in ("navigate", "click", "fill"):
                    self.assertEqual(specs[f"mcp__ego__{name}"], "write")
            finally:
                bridge.disconnect()

    def test_cli_client_calls_tools_and_hides_stderr_marker_noise(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            binary = _fake_ego(root)
            config = McpServerConfig(
                name="ego", command=sys.executable,
                args=("-B", str(ROOT / "scripts" / "ego_mcp.py")),
                env={"EGO_BROWSER_BIN": str(binary)}, cwd=str(ROOT), timeout=20,
            )
            client = McpStdioClient(config, cwd=ROOT)
            client.start()
            try:
                names = {tool["name"] for tool in client.list_tools()}
                self.assertEqual(names, {"list_spaces", "snapshot", "navigate", "click", "fill"})
                spaces = client.call_tool("list_spaces", {})
                self.assertFalse(spaces.get("isError"))
                self.assertIn('"demo"', spaces["content"][0]["text"])
                snap = client.call_tool("snapshot", {"space": "demo", "max_chars": 2000})
                self.assertFalse(snap.get("isError"))
                self.assertIn("title=Example", snap["content"][0]["text"])
                self.assertIn('heading "Example"', snap["content"][0]["text"])
            finally:
                client.stop()

    def test_argument_checks_and_tool_errors_are_confirmed(self) -> None:
        for name, args, needle in (
            ("snapshot", {}, "space must be a string"),
            ("snapshot", {"space": "demo", "scope": "all"}, "scope must be"),
            ("navigate", {"space": "demo", "url": "file:///etc/passwd"}, "http or https"),
            ("navigate", {"space": "demo", "url": "https://u:p@example.com/"}, "credentials"),
            ("snapshot", {"space": "demo", "extra": 1}, "unknown argument"),
            ("fill", {"space": "demo", "target": "#x", "text": "ok", "page": "bad label!"}, "page must be"),
        ):
            with self.subTest(name=name, args=args):
                result = handle_call(name, args)
                self.assertTrue(result.get("isError"))
                self.assertIn(needle, result["content"][0]["text"])

    def test_stdio_loop_handles_initialize_list_ping_and_unknown_method(self) -> None:
        requests = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
            {"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
            {"jsonrpc": "2.0", "id": 3, "method": "ping", "params": {}},
            {"jsonrpc": "2.0", "id": 4, "method": "nope", "params": {}},
        ]
        stdin = io.StringIO("\n".join(json.dumps(item) for item in requests) + "\n")
        stdout = io.StringIO()
        serve(stdin, stdout)
        replies = [json.loads(line) for line in stdout.getvalue().splitlines() if line.strip()]
        self.assertEqual([reply["id"] for reply in replies], [1, 2, 3, 4])
        self.assertEqual(replies[0]["result"]["serverInfo"]["name"], "ego-wrapper")
        self.assertEqual(len(replies[1]["result"]["tools"]), 5)
        self.assertEqual(replies[2]["result"], {})
        self.assertEqual(replies[3]["error"]["code"], -32601)


if __name__ == "__main__":
    unittest.main()
