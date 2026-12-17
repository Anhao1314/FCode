"""R1: bounded tool execution, bounded persistence and bounded chat results."""

from __future__ import annotations

import json
import os
import pathlib
import sys
import tempfile
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from flowagent.chat import ChatService  # noqa: E402
from flowagent.domains.general import GENERAL_DOMAIN  # noqa: E402
from flowagent.memory.context import (  # noqa: E402
    RAW_MAX_CHARS,
    default_summarize,
    raw_summarize,
)
from flowagent.tools.base import ToolSpec  # noqa: E402
from flowagent.tools.bounds import (  # noqa: E402
    MAX_TOOL_RESULT_CHARS,
    bound_result,
    estimate_json_chars,
)
from flowagent.tools.general.sandbox import (  # noqa: E402
    MAX_LS_ENTRIES,
    WorkspaceSandbox,
)
from flowagent.tools.registry import ToolRegistry  # noqa: E402


class SandboxBoundTests(unittest.TestCase):
    def test_inventory_is_capped_with_reason_and_prunes_internal_paths(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp) / "ws"
            sandbox = WorkspaceSandbox(root)
            sandbox.ensure()
            (root / ".git" / "config").write_text("secret", encoding="utf-8")
            (root / "__pycache__").mkdir()
            (root / "__pycache__" / "x.pyc").write_bytes(b"cache")
            for index in range(MAX_LS_ENTRIES + 40):
                (root / f"f{index:04d}.txt").write_text("x", encoding="utf-8")
            result = sandbox.ls_inventory()
            self.assertEqual(result["count"], MAX_LS_ENTRIES)
            self.assertTrue(result["truncated"])
            self.assertEqual(result["truncated_reason"], "entry_limit")
            paths = {entry["path"] for entry in result["entries"]}
            self.assertNotIn(".git/config", paths)
            self.assertNotIn("__pycache__/x.pyc", paths)
            # Time bound is source-level and honest.
            zero = sandbox.ls_inventory(max_seconds=0)
            self.assertTrue(zero["truncated"])
            self.assertEqual(zero["truncated_reason"], "time_limit")

    def test_read_file_full_cap_and_streamed_line_range(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp) / "ws"
            root.mkdir()
            sandbox = WorkspaceSandbox(root)
            lines = "".join(f"line-{i:05d}\n" for i in range(250_000))
            (root / "big.txt").write_text(lines, encoding="utf-8")
            self.assertGreater(len(lines), 128 * 1024)
            world = GENERAL_DOMAIN.create_world(spec={"mode": "open"}, sandbox=sandbox)
            tools = {spec.name: spec for spec in GENERAL_DOMAIN.build_tools(world)}
            registry = ToolRegistry(GENERAL_DOMAIN.build_tools(world))
            self.assertIn("read_file", tools)
            from flowagent.core.contracts import AgentError

            with self.assertRaises(AgentError) as raised:
                registry.execute("read_file", {"path": "big.txt"})
            self.assertEqual(raised.exception.code, "READ_FILE_TOO_LARGE")
            obs = registry.execute(
                "read_file", {"path": "big.txt", "offset": 100, "limit": 3},
            )
            self.assertEqual(obs.result["start_line"], 100)
            self.assertEqual(obs.result["end_line"], 102)
            self.assertEqual(obs.result["content"].splitlines()[0], "line-00099")
            self.assertEqual(obs.result["total_lines"], 250_000)
            self.assertEqual(len(obs.result["sha256"]), 64)
            self.assertEqual(len(obs.result["file_sha256"]), 64)

    def test_search_and_find_do_not_call_full_hashed_ls(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp) / "ws"
            sandbox = WorkspaceSandbox(root)
            sandbox.ensure()
            (root / "src").mkdir()
            (root / "src" / "a.py").write_text("hello needle\n", encoding="utf-8")
            (root / "src" / "b.py").write_text("other\n", encoding="utf-8")
            world = GENERAL_DOMAIN.create_world(spec={"mode": "open"}, sandbox=sandbox)
            registry = ToolRegistry(GENERAL_DOMAIN.build_tools(world))
            with mock.patch.object(sandbox, "ls", side_effect=AssertionError("full ls called")):
                found = registry.execute("find_files", {"pattern": "*.py"})
                grepped = registry.execute("grep_workspace", {"pattern": "needle"})
            self.assertEqual(found.result["count"], 2)
            self.assertEqual(grepped.result["count"], 1)
            self.assertEqual(grepped.result["matches"][0]["path"], "src/a.py")


class PersistenceBoundTests(unittest.TestCase):
    def test_registry_bounds_unexpected_huge_tool_result(self) -> None:
        spec = ToolSpec(
            name="huge", summary="huge", effect="read", params=(),
            handler=lambda _args: {"blob": "x" * (MAX_TOOL_RESULT_CHARS + 50_000)},
        )
        obs = ToolRegistry([spec]).execute("huge", {})
        self.assertTrue(obs.result["truncated"])
        self.assertIn("preview", obs.result)
        self.assertLess(len(json.dumps(obs.result)), 20_000)
        self.assertGreater(estimate_json_chars({"blob": "x" * 200_000}), MAX_TOOL_RESULT_CHARS)
        bounded, truncated = bound_result({"blob": "x" * 300_000})
        self.assertTrue(truncated)
        self.assertTrue(bounded["truncated"])

    def test_memory_summarizers_bound_nested_strings_and_first_scalar(self) -> None:
        huge = "y" * (RAW_MAX_CHARS * 3)
        raw = raw_summarize({"nested": {"inner": [huge]},"top": huge})
        self.assertLess(len(json.dumps(raw)), 20_000)
        self.assertNotIn(huge, json.dumps(raw))
        self.assertEqual(raw["nested"]["inner"][0]["chars"], len(huge))
        default = default_summarize({"items": ["z" * 1000, "short"]})
        self.assertLessEqual(len(default["items"]["first"]), 240)


class ChatPersistenceBoundTests(unittest.TestCase):
    def test_large_chat_tool_result_chain_payload_is_bounded(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            workspace = root / "ws"
            workspace.mkdir()
            (workspace / "big.txt").write_text("x" * 70_000, encoding="utf-8")
            service = ChatService(root / "chat.sqlite", None, workspace_root=workspace)
            old = os.environ.get("FCODE_CHAT_MOCK_TOOLS")
            os.environ["FCODE_CHAT_MOCK_TOOLS"] = json.dumps(
                [{"name": "read_file", "arguments": {"path": "big.txt"}}])
            try:
                events = list(service.send(thread_id=None, text="读大文件", model="mock"))
            finally:
                if old is None:
                    os.environ.pop("FCODE_CHAT_MOCK_TOOLS", None)
                else:
                    os.environ["FCODE_CHAT_MOCK_TOOLS"] = old
            thread_id = events[0]["thread_id"]
            result_event = next(e for e in events if e["type"] == "tool_result")
            self.assertTrue(result_event["result"]["truncated"])
            self.assertLess(len(json.dumps(result_event)), 10_000)
            chain_event = next(e for e in service.store.events(thread_id)
                               if e["type"] == "chat_tool_result")
            detail = chain_event["payload"]["detail"]
            self.assertTrue(detail["result_truncated"])
            self.assertTrue(detail["result"]["truncated"])
            self.assertLess(len(json.dumps(chain_event)), 20_000)
            service.store.verify_chain(thread_id)

    def test_ls_workspace_with_many_files_stays_bounded_in_chat_chain(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            workspace = root / "ws"
            workspace.mkdir()
            (workspace / ".git").mkdir()
            for index in range(MAX_LS_ENTRIES + 120):
                (workspace / f"file-{index:04d}.txt").write_text("x", encoding="utf-8")
            service = ChatService(root / "chat.sqlite", None, workspace_root=workspace)
            old = os.environ.get("FCODE_CHAT_MOCK_TOOLS")
            os.environ["FCODE_CHAT_MOCK_TOOLS"] = json.dumps(
                [{"name": "ls_workspace", "arguments": {}}])
            try:
                events = list(service.send(thread_id=None, text="列目录", model="mock"))
            finally:
                if old is None:
                    os.environ.pop("FCODE_CHAT_MOCK_TOOLS", None)
                else:
                    os.environ["FCODE_CHAT_MOCK_TOOLS"] = old
            thread_id = events[0]["thread_id"]
            chain_event = next(e for e in service.store.events(thread_id)
                               if e["type"] == "chat_tool_result")
            self.assertLess(len(json.dumps(chain_event)), 20_000)
            self.assertTrue(chain_event["payload"]["detail"]["result_truncated"])
            service.store.verify_chain(thread_id)


if __name__ == "__main__":
    unittest.main()
