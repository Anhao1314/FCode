"""Regression tests for the chat workspace-listing crash and orphan tool calls.

The 2026-12-14 preview crash came from ``ls_workspace`` returning a 27 MB
inventory for the repository root and persisting it verbatim into the SQLite
event chain (SIGBUS during a WAL write).  A separate provider 400 came from
tool messages whose assistant ``tool_calls`` entry was dropped on denial or
parse failure.  These tests lock down both host-side guards.
"""

from __future__ import annotations

import json
import os
import pathlib
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from flowagent.chat import ChatProviderConfig, ChatService  # noqa: E402
from flowagent.chat_answer import MAX_CHAIN_RESULT_CHARS  # noqa: E402
from flowagent.chat_tools import MAX_RESULT_CHARS  # noqa: E402
from flowagent.tools.general.sandbox import MAX_LS_ENTRIES, WorkspaceSandbox  # noqa: E402


def _service(tmp: pathlib.Path, workspace: pathlib.Path) -> ChatService:
    (workspace / "README.md").write_text("# Demo\nhello agent\n", encoding="utf-8")
    return ChatService(tmp / "chat.sqlite", None, workspace_root=workspace)


def _tool_config() -> ChatProviderConfig:
    return ChatProviderConfig(
        key="fake", label="Fake", model="fake-model", base_url="", api_key="k",
        input_price_microusd_per_mtok=1000,
        output_price_microusd_per_mtok=2000,
        min_interval_seconds=0.0, max_completion_tokens=8,
        supports_tools=True, price_as_of="2026-12-06", price_source="test",
    )


def _wait_pending(service: ChatService, deadline: float = 5.0) -> tuple[str, str]:
    end = time.monotonic() + deadline
    while time.monotonic() < end:
        with service._approvals_cv:
            for approval_id, record in service._approvals.items():
                if record["decision"] is None:
                    return approval_id, record["thread_id"]
        time.sleep(0.05)
    raise AssertionError("no pending approval appeared")


class BoundedWorkspaceInventoryTests(unittest.TestCase):
    def test_short_inventory_preserves_host_truncation(self):
        from flowagent.tools.general.summaries import summarize_ls_workspace
        entries = [{"path": "one.py"}]
        for flag in (True, False):
            result = summarize_ls_workspace({"entries": entries, "truncated": flag})
            self.assertEqual(result["truncated"], flag)

    def test_ls_inventory_caps_entries_and_reports_truncation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            workspace = root / "ws"
            workspace.mkdir()
            (workspace / ".git").mkdir()
            (workspace / ".git" / "config").write_text("[core]\n", encoding="utf-8")
            (workspace / "__pycache__").mkdir()
            (workspace / "__pycache__" / "x.pyc").write_bytes(b"cache")
            outside = root / "outside.txt"
            outside.write_text("secret", encoding="utf-8")
            (workspace / "link.txt").symlink_to(outside)
            for index in range(8):
                (workspace / f"f{index}.txt").write_text(f"file {index}\n", encoding="utf-8")

            sandbox = WorkspaceSandbox(workspace)
            bounded = sandbox.ls_inventory(max_entries=3)
            self.assertEqual(bounded["count"], 3)
            self.assertTrue(bounded["truncated"])
            self.assertIn("truncated", bounded["note"])
            self.assertEqual(
                [entry["path"] for entry in bounded["entries"]],
                ["f0.txt", "f1.txt", "f2.txt"],
            )
            self.assertNotIn(".git/config", {entry["path"] for entry in bounded["entries"]})
            self.assertEqual(len(sandbox.ls(limit=2)), 2)
            full = {entry["path"] for entry in sandbox.ls()}
            self.assertEqual(full, {f"f{index}.txt" for index in range(8)})
            self.assertTrue(all("link.txt" not in entry for entry in full))

    def test_default_ls_workspace_tool_inventory_is_bounded(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace = pathlib.Path(tmp) / "ws"
            workspace.mkdir()
            for index in range(MAX_LS_ENTRIES + 12):
                (workspace / f"f{index:04d}.txt").write_text("x", encoding="utf-8")
            sandbox = WorkspaceSandbox(workspace)
            result = sandbox.ls_inventory()
            self.assertEqual(result["count"], MAX_LS_ENTRIES)
            self.assertTrue(result["truncated"])
            self.assertEqual(len(result["entries"]), MAX_LS_ENTRIES)


class ToolCallPairingTests(unittest.TestCase):
    def test_reasoning_boundaries_match_stream_and_replay(self):
        class Scripted:
            calls = 0

            def stream(self, messages, tools=None):
                self.calls += 1
                yield {"reasoning": "查🔎" if self.calls == 1 else "核对"}
                if self.calls == 1:
                    yield {"tool_calls": [{"id": "list", "name": "ls_workspace", "arguments": "{}"}]}
                else:
                    yield {"delta": "完成"}

        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            (root / "ws").mkdir()
            service = _service(root, root / "ws")
            with mock.patch.object(service, "_provider", return_value=(_tool_config(), Scripted())):
                events = list(service.send(thread_id=None, text="查看工作区", model="fake-model"))
            done = next(e for e in events if e["type"] == "done")
            self.assertEqual(next(e for e in events if e["type"] == "tool_call")["reasoning_end"], 2)
            saved = service.get_thread(done["thread_id"])["messages"][-1]
            for message in (done["message"], saved):
                self.assertEqual(message["reasoning"], "查🔎核对")
                self.assertEqual(message["blocks"][0]["reasoning_end"], 2)

    def test_denied_malformed_and_gate_refused_calls_remain_paired(self) -> None:
        class ScriptedProvider:
            def __init__(self) -> None:
                self.requests: list[list[dict]] = []

            def stream(self, messages, tools=None):  # noqa: ANN001, ANN201
                self.requests.append(json.loads(json.dumps(messages)))
                if len(self.requests) == 1:
                    yield {"tool_calls": [
                        {"id": "call_ls", "name": "ls_workspace", "arguments": "{}"},
                        {"id": "call_bad", "name": "read_file", "arguments": "{"},
                        {"id": "call_gate", "name": "not_a_tool", "arguments": "{}"},
                        {"id": "call_denied", "name": "run_command",
                         "arguments": json.dumps({"command": "python3",
                                                  "args": ["scripts/x.py"]})},
                    ]}
                else:
                    yield {"delta": "检查完成"}

        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            (root / "ws").mkdir()
            (root / "ws" / "scripts").mkdir()
            (root / "ws" / "scripts" / "x.py").write_text("print('x')\n", encoding="utf-8")
            service = _service(root, root / "ws")
            provider = ScriptedProvider()
            collected: list[dict] = []
            errors: list[BaseException] = []

            def run() -> None:
                try:
                    collected.extend(service.send(thread_id=None, text="检查一下",
                                                   model="fake-model"))
                except BaseException as error:  # noqa: BLE001
                    errors.append(error)

            worker = threading.Thread(target=run)
            try:
                with mock.patch.object(service, "_provider",
                                       return_value=(_tool_config(), provider)):
                    worker.start()
                    approval_id, thread_id = _wait_pending(service)
                    decision = service.decide_tool(thread_id, approval_id, allow=False)
                    self.assertEqual(decision["allow"], False)
                    worker.join(10)
                self.assertFalse(worker.is_alive(), "拒绝审批后对话流应继续结束")
                self.assertEqual(errors, [])
                kinds = [event["type"] for event in collected]
                self.assertNotIn("error", kinds)
                self.assertIn("done", kinds)
                self.assertEqual(len(provider.requests), 2)

                second = provider.requests[1]
                assistant_ids: set[str] = set()
                tool_ids: list[str] = []
                for message in second:
                    if message.get("role") == "assistant" and message.get("tool_calls"):
                        assistant_ids.update(call["id"] for call in message["tool_calls"])
                    if message.get("role") == "tool":
                        tool_ids.append(message["tool_call_id"])
                self.assertEqual(
                    assistant_ids,
                    {"call_ls", "call_bad", "call_gate", "call_denied"},
                )
                self.assertEqual(
                    sorted(tool_ids),
                    sorted(["call_ls", "call_bad", "call_gate", "call_denied"]),
                )
                for message in second:
                    if message.get("role") == "tool":
                        self.assertIn(message["tool_call_id"], assistant_ids)
                self.assertTrue(service.store.events(thread_id))
                service.store.verify_chain(thread_id)
            finally:
                if "thread_id" in locals():
                    service.cancel_thread_approvals(thread_id)


class BoundedChatResultPersistenceTests(unittest.TestCase):
    def setUp(self) -> None:
        patcher = mock.patch.dict(os.environ, {"FCODE_CHAT_MOCK_DELAY": "0"}, clear=False)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_large_tool_result_is_bounded_in_chain_and_sse(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            (root / "ws").mkdir()
            service = _service(root, root / "ws")
            (root / "ws" / "big.txt").write_text("x" * 120_000, encoding="utf-8")
            old = os.environ.get("FCODE_CHAT_MOCK_TOOLS")
            os.environ["FCODE_CHAT_MOCK_TOOLS"] = json.dumps(
                [{"name": "read_file", "arguments": {"path": "big.txt"}}])
            try:
                events = list(service.send(thread_id=None, text="读一下大文件",
                                           model="mock"))
            finally:
                if old is None:
                    os.environ.pop("FCODE_CHAT_MOCK_TOOLS", None)
                else:
                    os.environ["FCODE_CHAT_MOCK_TOOLS"] = old

            thread_id = events[0]["thread_id"]
            result_event = next(event for event in events if event["type"] == "tool_result")
            self.assertEqual(result_event["status"], "ok")
            preview = result_event["result"]
            self.assertTrue(preview["truncated"])
            # DELIVERY-02: a bounded structured record keeps its identity facts
            # and shortens only free text — no opaque {truncated, chars, preview}.
            self.assertEqual(preview["path"], "big.txt")
            self.assertEqual(preview["bytes"], 120_000)
            self.assertLessEqual(len(json.dumps(preview, ensure_ascii=False)), MAX_RESULT_CHARS)
            self.assertIn("x" * 100, preview["content"])
            self.assertLess(len(preview["content"]), 120_000)
            sse_text = json.dumps(result_event, ensure_ascii=False, default=str)
            self.assertLess(len(sse_text), MAX_RESULT_CHARS + 1500)

            chain = list(service.store.events(thread_id))
            chain_event = next(event for event in chain
                               if event["type"] == "chat_tool_result")
            detail = chain_event["payload"]["detail"]
            self.assertEqual(detail["status"], "ok")
            self.assertTrue(detail["result_truncated"])
            self.assertTrue(detail["result"]["truncated"])
            self.assertEqual(detail["result"]["path"], "big.txt")
            self.assertEqual(len(detail["result"]["sha256"]), 64)
            self.assertLessEqual(
                len(json.dumps(detail["result"], ensure_ascii=False)),
                MAX_CHAIN_RESULT_CHARS,
            )
            self.assertTrue(detail["result_hash"])
            chain_text = json.dumps(chain_event, ensure_ascii=False, default=str)
            self.assertLess(len(chain_text), MAX_CHAIN_RESULT_CHARS + 2500)
            service.store.verify_chain(thread_id)

            thread = service.get_thread(thread_id)
            tool_block = next(block for block in thread["messages"][-1]["blocks"]
                              if block["type"] == "tool")
            self.assertTrue(tool_block["result"]["truncated"])
            self.assertLess(len(json.dumps(tool_block, ensure_ascii=False, default=str)),
                            MAX_RESULT_CHARS + 1500)

    def test_ls_workspace_turn_with_many_files_stays_small_in_chain(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            workspace = root / "ws"
            workspace.mkdir()
            (workspace / ".git").mkdir()
            (workspace / ".git" / "config").write_text("[core]\n", encoding="utf-8")
            for index in range(MAX_LS_ENTRIES + 25):
                (workspace / f"file-{index:04d}.txt").write_text("x", encoding="utf-8")
            service = _service(root, workspace)
            old = os.environ.get("FCODE_CHAT_MOCK_TOOLS")
            os.environ["FCODE_CHAT_MOCK_TOOLS"] = json.dumps(
                [{"name": "ls_workspace", "arguments": {}}])
            try:
                events = list(service.send(thread_id=None, text="列一下工作区",
                                           model="mock"))
            finally:
                if old is None:
                    os.environ.pop("FCODE_CHAT_MOCK_TOOLS", None)
                else:
                    os.environ["FCODE_CHAT_MOCK_TOOLS"] = old

            thread_id = events[0]["thread_id"]
            chain_event = next(event for event in service.store.events(thread_id)
                               if event["type"] == "chat_tool_result")
            chain_text = json.dumps(chain_event, ensure_ascii=False, default=str)
            self.assertLess(len(chain_text), MAX_CHAIN_RESULT_CHARS + 2500)
            service.store.verify_chain(thread_id)


if __name__ == "__main__":
    unittest.main()
