"""Chat + MCP: host-approved tools enter the same registry, gate and approval path."""

from __future__ import annotations

import json
import pathlib
import sys
import tempfile
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "viewer"))

from flowagent.chat import ChatProviderConfig, ChatService  # noqa: E402
from flowagent.chat_tools import approval_required, remember_key  # noqa: E402
from flowagent.tools.base import EFFECT_READ, EFFECT_WRITE, Param, ToolSpec  # noqa: E402


def _config() -> ChatProviderConfig:
    return ChatProviderConfig(
        key="fake", label="Fake", model="fake-model", base_url="", api_key="k",
        input_price_microusd_per_mtok=1000, output_price_microusd_per_mtok=2000,
        min_interval_seconds=0.0, max_completion_tokens=256,
        supports_tools=True, price_as_of="2026-12-06", price_source="test",
    )


class FakeMcpBridge:
    def __init__(self, specs=()):
        self._specs = list(specs)

    def specs(self):
        return list(self._specs)


class McpChatInjectionTests(unittest.TestCase):
    def _specs(self, calls):
        search = ToolSpec(
            "mcp__web__search", "search the web", EFFECT_READ,
            (Param("query", "string"),),
            lambda args: calls["search"].append(args["query"]) or {"results": ["finch"]},
        )
        click = ToolSpec(
            "mcp__web__click", "click a page", EFFECT_WRITE,
            (Param("target", "string"),),
            lambda args: calls["click"].append(args["target"]) or {"clicked": True},
        )
        return [search, click]

    def test_context_refreshes_when_the_bridge_appears_and_write_needs_approval(self) -> None:
        calls = {"search": [], "click": []}
        bridge = FakeMcpBridge(self._specs(calls))
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            workspace = root / "ws"
            workspace.mkdir()
            service = ChatService(root / "chat.sqlite", None, workspace_root=workspace)
            before = set(service._tool_context()["registry"].names)
            service.mcp_provider = lambda: bridge
            context = service._tool_context()
            names = set(context["registry"].names)
            defs = {item["function"]["name"] for item in context["tool_defs"]}

        self.assertNotIn("mcp__web__search", before)
        self.assertIn("mcp__web__search", names)
        self.assertIn("mcp__web__click", names)
        self.assertIn("mcp__web__search", defs)
        self.assertIn("mcp__web__click", defs)
        self.assertTrue(approval_required(
            name="mcp__web__click", match_key="", remembered=set(),
            approval_mode="consequential", mcp_write=True,
        ))
        self.assertFalse(approval_required(
            name="mcp__web__search", match_key="", remembered=set(),
            approval_mode="consequential", mcp_write=False,
        ))
        self.assertFalse(approval_required(
            name="mcp__web__click", match_key="", remembered=set(),
            approval_mode="off", mcp_write=True,
        ))
        self.assertEqual(remember_key("mcp__web__click", {"target": "x"}), "")

    def test_read_only_mcp_runs_and_consequential_mcp_is_gated_in_the_tool_loop(self) -> None:
        calls = {"search": [], "click": []}
        bridge = FakeMcpBridge(self._specs(calls))

        class ScriptedProvider:
            def __init__(self) -> None:
                self.requests: list[list[dict]] = []

            def stream(self, messages, tools=None):  # noqa: ANN001, ANN201
                self.requests.append(json.loads(json.dumps(messages)))
                if len(self.requests) == 1:
                    yield {"tool_calls": [
                        {"id": "call_search", "name": "mcp__web__search",
                         "arguments": json.dumps({"query": "finch"})},
                        {"id": "call_click", "name": "mcp__web__click",
                         "arguments": json.dumps({"target": "result-1"})},
                    ]}
                else:
                    yield {"delta": "查到了"}

        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            workspace = root / "ws"
            workspace.mkdir()
            service = ChatService(root / "chat.sqlite", None, workspace_root=workspace)
            service.mcp_provider = lambda: bridge
            provider = ScriptedProvider()
            approvals: list[dict] = []

            def decide(thread_id, approval_id, payload, timeout=300.0):
                approvals.append({"name": payload.get("name"), "arguments": payload.get("arguments")})
                return {"allow": False, "reason": "test denied"}

            with mock.patch.object(service, "_provider", return_value=(_config(), provider)), \
                    mock.patch.object(service, "request_tool_approval", side_effect=decide):
                events = list(service.send(thread_id=None, text="查官网", model="fake-model"))

        self.assertEqual(calls["search"], ["finch"])
        self.assertEqual(calls["click"], [])
        self.assertEqual([item["name"] for item in approvals], ["mcp__web__click"])
        results = {event["call_id"]: event for event in events if event.get("type") == "tool_result"}
        self.assertEqual(results["call_search"]["status"], "ok")
        self.assertEqual(results["call_search"]["result"], {"results": ["finch"]})
        self.assertEqual(results["call_click"]["status"], "error")
        self.assertEqual(results["call_click"]["error"]["code"], "OPERATOR_DENIED")
        self.assertEqual(len(provider.requests), 2)


if __name__ == "__main__":
    unittest.main()
