"""R2: Chat tool-message protocol is an invariant, not a branch accident."""

from __future__ import annotations

import json
import os
import pathlib
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "viewer"))

from flowagent.chat import ChatProviderConfig, ChatService  # noqa: E402
from flowagent.chat_protocol import (  # noqa: E402
    repair_tool_protocol,
    tool_protocol_violations,
)
from flowagent.core.context_budget import ContextBudget, fit_chat_history  # noqa: E402


def _config() -> ChatProviderConfig:
    return ChatProviderConfig(
        key="fake", label="Fake", model="fake-model", base_url="", api_key="k",
        input_price_microusd_per_mtok=1000, output_price_microusd_per_mtok=2000,
        min_interval_seconds=0.0, max_completion_tokens=8,
        supports_tools=True, price_as_of="2026-12-06", price_source="test",
    )


def _service(root: pathlib.Path, workspace: pathlib.Path) -> ChatService:
    workspace.mkdir(parents=True, exist_ok=True)
    (workspace / "README.md").write_text("# Demo\nhello agent\n", encoding="utf-8")
    return ChatService(root / "chat.sqlite", None, workspace_root=workspace)


def _wait_pending(service: ChatService, deadline: float = 5.0) -> tuple[str, str]:
    end = time.monotonic() + deadline
    while time.monotonic() < end:
        with service._approvals_cv:
            for approval_id, record in service._approvals.items():
                if record["decision"] is None:
                    return approval_id, record["thread_id"]
        time.sleep(0.05)
    raise AssertionError("no pending approval appeared")


class ProtocolRepairTests(unittest.TestCase):
    def test_detects_and_repairs_both_orphan_directions(self) -> None:
        invalid = [
            {"role": "system", "content": "s"},
            {"role": "user", "content": "u"},
            {"role": "assistant", "content": "", "tool_calls": [
                {"id": "a", "type": "function",
                 "function": {"name": "ls_workspace", "arguments": "{}"}},
            ]},
            # Missing tool response for "a" and an orphan tool message.
            {"role": "tool", "tool_call_id": "orphan", "content": "bad"},
            {"role": "assistant", "content": "done"},
        ]
        self.assertGreaterEqual(len(tool_protocol_violations(invalid)), 2)
        repaired = repair_tool_protocol(invalid)
        self.assertEqual(tool_protocol_violations(repaired), [])
        self.assertEqual(repaired[2]["tool_calls"][0]["id"], "a")
        self.assertEqual(repaired[3]["role"], "tool")
        self.assertEqual(repaired[3]["tool_call_id"], "a")
        self.assertIn("TOOL_OUTCOME_UNKNOWN", repaired[3]["content"])
        self.assertNotIn("orphan", json.dumps(repaired))

    def test_drops_duplicate_call_ids_within_an_assistant_group(self) -> None:
        messages = [
            {"role": "assistant", "content": "", "tool_calls": [
                {"id": "dup", "type": "function",
                 "function": {"name": "ls_workspace", "arguments": "{}"}},
                {"id": "dup", "type": "function",
                 "function": {"name": "read_file", "arguments": "{}"}},
            ]},
            {"role": "tool", "tool_call_id": "dup", "content": "ok"},
        ]
        rebuilt = repair_tool_protocol(messages)
        self.assertEqual(len(rebuilt[0]["tool_calls"]), 1)
        self.assertEqual(tool_protocol_violations(rebuilt), [])


class LiveLoopProtocolTests(unittest.TestCase):
    def test_mixed_status_multi_tool_round_stays_paired(self) -> None:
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
            service = _service(root, root / "ws")
            (root / "ws" / "scripts").mkdir()
            (root / "ws" / "scripts" / "x.py").write_text("print('x')\n", encoding="utf-8")
            provider = ScriptedProvider()
            events: list[dict] = []
            errors: list[BaseException] = []

            def run() -> None:
                try:
                    events.extend(service.send(
                        thread_id=None, text="检查", model="fake-model",
                    ))
                except BaseException as error:  # noqa: BLE001
                    errors.append(error)

            import threading
            worker = threading.Thread(target=run)
            try:
                with mock.patch.object(service, "_provider",
                                       return_value=(_config(), provider)):
                    worker.start()
                    approval_id, thread_id = _wait_pending(service)
                    service.decide_tool(thread_id, approval_id, allow=False)
                    worker.join(10)
                self.assertFalse(worker.is_alive())
                self.assertEqual(errors, [])
                self.assertNotIn("error", [event["type"] for event in events])
                self.assertEqual(len(provider.requests), 2)
                second = provider.requests[1]
                self.assertEqual(tool_protocol_violations(second), [])
                self.assertEqual(
                    [m["role"] for m in second if m["role"] == "tool"],
                    ["tool", "tool", "tool", "tool"],
                )
                service.store.verify_chain(thread_id)
                # Next-turn replay is protocol-valid too.
                replay = service._prompt_messages(thread_id)
                self.assertEqual(tool_protocol_violations(replay), [])
            finally:
                if "thread_id" in locals():
                    service.cancel_thread_approvals(thread_id)

    def test_approval_timeout_has_own_code_and_stays_paired(self) -> None:
        class Provider:
            def __init__(self) -> None:
                self.requests: list[list[dict]] = []

            def stream(self, messages, tools=None):  # noqa: ANN001, ANN201
                self.requests.append(json.loads(json.dumps(messages)))
                if len(self.requests) == 1:
                    yield {"tool_calls": [{
                        "id": "call_write", "name": "write_file",
                        "arguments": json.dumps({"path": "x.txt", "content": "x"}),
                    }]}
                else:
                    yield {"delta": "已超时"}

        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            service = _service(root, root / "ws")
            provider = Provider()
            with mock.patch.object(service, "_provider",
                                   return_value=(_config(), provider)), \
                    mock.patch.object(service, "request_tool_approval",
                                      return_value={"allow": False, "reason": "timeout"}):
                events = list(service.send(
                    thread_id=None, text="写文件", model="fake-model",
                ))
            result = next(event for event in events if event["type"] == "tool_result")
            self.assertEqual(result["status"], "error")
            self.assertEqual(result["error"]["code"], "APPROVAL_TIMEOUT")
            self.assertEqual(len(provider.requests), 2)
            self.assertEqual(tool_protocol_violations(provider.requests[1]), [])
            self.assertFalse((root / "ws" / "x.txt").exists())

    def test_duplicate_provider_call_ids_are_normalized(self) -> None:
        class Provider:
            def __init__(self) -> None:
                self.requests: list[list[dict]] = []

            def stream(self, messages, tools=None):  # noqa: ANN001, ANN201
                self.requests.append(json.loads(json.dumps(messages)))
                if len(self.requests) == 1:
                    yield {"tool_calls": [
                        {"id": "dup", "name": "ls_workspace", "arguments": "{}"},
                        {"id": "dup", "name": "read_file",
                         "arguments": json.dumps({"path": "README.md"})},
                    ]}
                else:
                    yield {"delta": "ok"}

        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            service = _service(root, root / "ws")
            provider = Provider()
            with mock.patch.object(service, "_provider",
                                   return_value=(_config(), provider)):
                events = list(service.send(
                    thread_id=None, text="看文件", model="fake-model",
                ))
            self.assertNotIn("error", [event["type"] for event in events])
            second = provider.requests[1]
            self.assertEqual(tool_protocol_violations(second), [])
            assistant = next(m for m in second
                             if m.get("role") == "assistant" and m.get("tool_calls"))
            ids = [call["id"] for call in assistant["tool_calls"]]
            self.assertEqual(len(ids), 2)
            self.assertEqual(len(set(ids)), 2)

    def test_compaction_preserves_tool_pair_groups(self) -> None:
        messages = [
            {"role": "system", "content": "system"},
            {"role": "user", "content": "do it"},
            {"role": "assistant", "content": "old " * 200},
            {"role": "assistant", "content": "", "tool_calls": [
                {"id": "c1", "type": "function",
                 "function": {"name": "ls_workspace", "arguments": "{}"}},
            ]},
            {"role": "tool", "tool_call_id": "c1", "content": "result"},
            {"role": "assistant", "content": "final"},
        ]
        budget = ContextBudget(window_tokens=240, output_tokens=32, margin_tokens=16)
        fitted = fit_chat_history(messages, [], budget)
        self.assertEqual(tool_protocol_violations(fitted), [])
        ids = [m.get("tool_call_id") for m in fitted if m.get("role") == "tool"]
        calls = [
            call["id"] for m in fitted if m.get("role") == "assistant"
            for call in (m.get("tool_calls") or [])
        ]
        self.assertEqual(sorted(ids), sorted(calls))


if __name__ == "__main__":
    unittest.main()
