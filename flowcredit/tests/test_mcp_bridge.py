"""The MCP bridge: import, classify, call — and fail honestly.

Every test launches the deterministic fake server (``fixtures/mcp_fake_server.py``)
as a real subprocess, so the JSON-RPC framing, the reader thread and the
process-death paths are exercised exactly as they run in production. No
network is touched; stdio is the whole transport.
"""

from __future__ import annotations

import json
import pathlib
import sys
import tempfile
import time
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from flowagent.core.contracts import AgentError  # noqa: E402
from flowagent.tools.base import validate_arguments  # noqa: E402
from flowagent.tools.mcp.bridge import McpBridge, params_from_schema, tool_full_name  # noqa: E402
from flowagent.tools.mcp.client import McpStdioClient  # noqa: E402
from flowagent.tools.mcp.config import McpServerConfig, load_mcp_config  # noqa: E402

FAKE_SERVER = pathlib.Path(__file__).resolve().parent / "fixtures" / "mcp_fake_server.py"


def _server_config(name: str = "fake", **overrides) -> McpServerConfig:
    defaults = dict(
        name=name,
        command=sys.executable,
        args=(str(FAKE_SERVER),),
        timeout=5.0,
    )
    defaults.update(overrides)
    return McpServerConfig(**defaults)


class McpConfigTests(unittest.TestCase):
    def test_missing_file_means_no_servers(self) -> None:
        self.assertEqual(load_mcp_config("/nonexistent/mcp.json"), {})

    def test_servers_are_loaded_with_classification(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = pathlib.Path(tmp) / "mcp.json"
            path.write_text(json.dumps({
                "servers": {
                    "weather": {
                        "command": "python3",
                        "args": ["-m", "weather"],
                        "readonlyTools": ["get_forecast"],
                        "env": {"TOKEN": "env:WEATHER_TOKEN"},
                    }
                }
            }), encoding="utf-8")
            config = load_mcp_config(path)["weather"]
        self.assertEqual(config.readonly_tools, ("get_forecast",))
        self.assertEqual(config.env["TOKEN"], "env:WEATHER_TOKEN")

    def test_bad_names_and_shapes_are_refused(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = pathlib.Path(tmp) / "mcp.json"
            path.write_text(json.dumps({"servers": {"Bad Name": {"command": "x"}}}), encoding="utf-8")
            with self.assertRaises(AgentError) as ctx:
                load_mcp_config(path)
            self.assertEqual(ctx.exception.code, "MCP_CONFIG_INVALID")


class McpClientTests(unittest.TestCase):
    def test_handshake_and_tool_roundtrip(self) -> None:
        client = McpStdioClient(_server_config())
        try:
            client.start()
            self.assertTrue(client.alive())
            self.assertEqual(client.server_info.get("name"), "fake")
            tools = client.list_tools()
            self.assertEqual({tool["name"] for tool in tools},
                             {"echo", "add", "blob", "Docs-Search", "external_ref", "slow", "fail", "die"})
            result = client.call_tool("echo", {"text": "hi"})
            self.assertEqual(result["content"][0]["text"], "echo: hi")
        finally:
            client.stop()

    def test_unlaunchable_command_is_a_confirmed_connect_failure(self) -> None:
        client = McpStdioClient(_server_config(command="/nonexistent/binary"))
        with self.assertRaises(AgentError) as ctx:
            client.start()
        self.assertEqual(ctx.exception.code, "MCP_CONNECT_FAILED")


class McpBridgeTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.config_path = pathlib.Path(self._tmp.name) / "mcp.json"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _bridge(self, **entry_overrides) -> McpBridge:
        entry = {
            "command": sys.executable,
            "args": [str(FAKE_SERVER)],
            "timeout": 5.0,
            **entry_overrides,
        }
        self.config_path.write_text(json.dumps({"servers": {"fake": entry}}), encoding="utf-8")
        bridge = McpBridge(self.config_path)
        bridge.connect()
        return bridge

    def test_tools_import_under_namespaced_names_with_host_classification(self) -> None:
        bridge = self._bridge(readonlyTools=["echo"])
        try:
            statuses = bridge.statuses()
            self.assertTrue(statuses[0]["connected"])
            imported = set(statuses[0]["tools"])
            # blob's nested object now imports with its own schema attached;
            # the tool name is normalised, the wire name is not.
            self.assertEqual(imported, {"mcp__fake__echo", "mcp__fake__add", "mcp__fake__blob",
                                        "mcp__fake__docs_search", "mcp__fake__slow",
                                        "mcp__fake__fail", "mcp__fake__die"})
            # An external $ref cannot be resolved offline: refused, visibly.
            refused = {item["tool"]: item["reason"] for item in statuses[0]["refused"]}
            self.assertIn("external_ref", refused)
            self.assertIn("$ref", refused["external_ref"])

            echo = bridge.specs_map()["mcp__fake__echo"]
            self.assertEqual(echo.effect, "read")  # host said readonly
            add = bridge.specs_map()["mcp__fake__add"]
            self.assertEqual(add.effect, "write")  # default consequential
            self.assertEqual(bridge.approval_names(),
                             ("mcp__fake__add", "mcp__fake__blob", "mcp__fake__docs_search",
                              "mcp__fake__slow", "mcp__fake__fail", "mcp__fake__die"))
        finally:
            bridge.disconnect()

    def test_imported_schema_is_enforced_by_the_same_gate_validator(self) -> None:
        bridge = self._bridge()
        try:
            add = bridge.specs_map()["mcp__fake__add"]
            self.assertEqual(validate_arguments(add, {"a": 1, "b": 2}), {"a": 1, "b": 2})
            with self.assertRaises(AgentError) as ctx:
                validate_arguments(add, {"a": 1, "b": 2, "extra": True})
            self.assertEqual(ctx.exception.code, "TOOL_ARGUMENTS_INVALID")
            with self.assertRaises(AgentError):
                validate_arguments(add, {"a": "one", "b": 2})
        finally:
            bridge.disconnect()

    def test_nested_schema_imports_and_the_call_round_trips(self) -> None:
        """嵌套参数走完整条链：导入 → 网关校验 → 真调用 → 结果回来。"""
        bridge = self._bridge()
        try:
            blob = bridge.specs_map()["mcp__fake__blob"]
            payload = {"kind": "task", "tags": ["a", "b"], "detail": {"priority": 3}}
            checked = validate_arguments(blob, {"payload": payload})
            self.assertEqual(checked["payload"], payload)
            result = blob.handler(checked)
            self.assertIn('"kind": "task"', result["text"])
            self.assertIn('"priority": 3', result["text"])

            # 网关按提供方的 schema 拒绝：枚举越界 / 未知字段 / 缺必填。
            for bad in (
                {"payload": {"kind": "other"}},
                {"payload": {"kind": "note", "surprise": 1}},
                {"payload": {"kind": "note", "detail": {"priority": 9}}},
                {},
            ):
                with self.subTest(bad=bad), self.assertRaises(AgentError) as ctx:
                    validate_arguments(blob, bad)
                self.assertEqual(ctx.exception.code, "TOOL_ARGUMENTS_INVALID")

            # 整数值的浮点归一成整数再上线（证据链不能哈希浮点）。
            normalized = validate_arguments(blob, {"payload": {"kind": "note", "detail": {"priority": 4.0}}})
            self.assertEqual(normalized["payload"]["detail"]["priority"], 4)
        finally:
            bridge.disconnect()

    def test_hyphenated_and_capitalised_tool_names_are_normalised(self) -> None:
        bridge = self._bridge()
        try:
            spec = bridge.specs_map()["mcp__fake__docs_search"]
            # 模型看到归一后的名字；server 收到的仍是原名（"Docs-Search"）。
            result = spec.handler(validate_arguments(spec, {"query": "x", "files": ["a.py"]}))
            self.assertEqual(result["text"], "search: x in a.py")
        finally:
            bridge.disconnect()

    def test_call_returns_receipt_text_and_latency(self) -> None:
        bridge = self._bridge()
        try:
            result = bridge.call("fake", "add", {"a": 20, "b": 22})
            self.assertEqual(result["text"], "42")
            self.assertFalse(result["is_error"])
            self.assertGreaterEqual(result["latency_ms"], 0)
        finally:
            bridge.disconnect()

    def test_server_side_iserror_is_a_confirmed_tool_failure(self) -> None:
        bridge = self._bridge()
        try:
            with self.assertRaises(AgentError) as ctx:
                bridge.call("fake", "fail", {"message": "nope"})
            self.assertEqual(ctx.exception.code, "MCP_TOOL_ERROR")
            self.assertIn("nope", ctx.exception.message)
        finally:
            bridge.disconnect()

    def test_call_timeout_is_an_unknown_outcome(self) -> None:
        bridge = self._bridge(timeout=0.6)
        try:
            with self.assertRaises(AgentError) as ctx:
                bridge.call("fake", "slow", {"seconds": 5})
            self.assertEqual(ctx.exception.code, "MCP_TIMEOUT")
            self.assertEqual(ctx.exception.details.get("outcome"), "unknown")
        finally:
            bridge.disconnect()

    def test_process_death_marks_the_server_unavailable_and_further_calls_refuse(self) -> None:
        bridge = self._bridge(timeout=0.8)
        try:
            with self.assertRaises(AgentError) as ctx:
                bridge.call("fake", "die", {})
            self.assertIn(ctx.exception.code, ("MCP_TIMEOUT", "MCP_SERVER_LOST"))
            self.assertEqual(ctx.exception.details.get("outcome"), "unknown")
            # Honest availability: the server is now reported lost, and a
            # later call fails pre-dispatch (confirmed, not unknown).
            status = next(s for s in bridge.statuses() if s["server"] == "fake")
            self.assertFalse(status["connected"])
            with self.assertRaises(AgentError) as ctx2:
                bridge.call("fake", "echo", {"text": "late"})
            self.assertEqual(ctx2.exception.code, "MCP_SERVER_UNAVAILABLE")
        finally:
            bridge.disconnect()

    def test_one_bad_server_does_not_hide_a_good_one(self) -> None:
        self.config_path.write_text(json.dumps({"servers": {
            "broken": {"command": "/nonexistent/binary"},
            "fake": {"command": sys.executable, "args": [str(FAKE_SERVER)], "timeout": 5.0},
        }}), encoding="utf-8")
        bridge = McpBridge(self.config_path)
        bridge.connect()
        try:
            statuses = {s["server"]: s for s in bridge.statuses()}
            self.assertFalse(statuses["broken"]["connected"])
            self.assertTrue(statuses["fake"]["connected"])
        finally:
            bridge.disconnect()


class SchemaMappingTests(unittest.TestCase):
    def test_supported_types_map_and_unsupported_refuse(self) -> None:
        params = params_from_schema({
            "type": "object",
            "required": ["q"],
            "properties": {
                "q": {"type": "string"},
                "n": {"type": "integer"},
                "f": {"type": "number"},
                "b": {"type": "boolean"},
                "tags": {"type": "array", "items": {"type": "string"}},
                "mode": {"type": "string", "enum": ["fast", "slow"]},
            },
        })
        assert params is not None
        kinds = {param.name: (param.kind, param.required) for param in params}
        self.assertEqual(kinds["q"], ("string", True))
        self.assertEqual(kinds["n"], ("integer", False))
        self.assertEqual(kinds["b"], ("boolean", False))
        self.assertEqual(params[-1].enum, ("fast", "slow"))
        # 嵌套结构不再被拒绝：参数带原始 schema 导入，由网关按同一份 schema 校验。
        nested = params_from_schema({"type": "object", "properties": {"o": {"type": "object"}}})
        assert nested is not None and nested[0].schema == {"type": "object"}
        numeric = params_from_schema({"type": "object", "properties": {
            "a": {"type": "array", "items": {"type": "number"}}}})
        assert numeric is not None and numeric[0].schema["items"]["type"] == "number"
        # 顶层 union 与外部 $ref 仍然拒绝（前者没有命名参数可调用，后者无法离线解析）。
        self.assertIsNone(params_from_schema({"oneOf": []}))
        with self.assertRaises(AgentError) as ctx:
            params_from_schema({"type": "object", "properties": {
                "x": {"$ref": "https://example.test/s.json"}}})
        self.assertEqual(ctx.exception.code, "MCP_SCHEMA_REFUSED")

    def test_local_defs_ref_is_inlined_and_enforced(self) -> None:
        schema = {
            "$defs": {
                "Decision": {
                    "type": "object",
                    "required": ["name", "kind"],
                    "properties": {
                        "name": {"type": "string"},
                        "kind": {"type": "string", "enum": ["predicate", "choice"]},
                    },
                }
            },
            "type": "object",
            "required": ["questions"],
            "properties": {
                "questions": {
                    "type": "array",
                    "items": {"$ref": "#/$defs/Decision"},
                }
            },
        }
        params = params_from_schema(schema)
        self.assertIsNotNone(params)
        assert params is not None
        self.assertEqual(params[0].name, "questions")
        self.assertNotIn("$ref", params[0].schema["items"])
        self.assertEqual(params[0].schema["items"]["properties"]["kind"]["enum"],
                         ["predicate", "choice"])

        from flowagent.tools.json_schema import validate_value
        good = [{"name": "risk", "kind": "predicate"}]
        self.assertEqual(validate_value(good, params[0].schema, root=params[0].schema), good)
        with self.assertRaises(Exception):
            validate_value([{"name": "risk", "kind": "other"}],
                           params[0].schema, root=params[0].schema)

        # Recursive local refs are refused rather than silently inlined forever.
        with self.assertRaises(AgentError) as ctx:
            params_from_schema({
                "$defs": {"Node": {"type": "object", "properties": {
                    "next": {"$ref": "#/$defs/Node"}}}},
                "type": "object",
                "properties": {"root": {"$ref": "#/$defs/Node"}},
            })
        self.assertEqual(ctx.exception.code, "MCP_SCHEMA_REFUSED")


if __name__ == "__main__":
    unittest.main()
