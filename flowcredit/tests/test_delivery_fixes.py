"""DELIVERY-02 regressions: what the approval shows is what executes, and a
long write keeps its identity/evidence facts through every size bound.

Defect A (append preview): the approval card used to diff only the raw chunk
as if it replaced the file. Preview and handler now share one content rule
(``WorkspaceSandbox.effective_write_content``); the approval records the
file's pre-state hash, and a write whose target drifted during the approval
wait is refused instead of silently executing against other content.

Defect B (long write): a generic scalar wrapper replaced a 6000-char write's
record with ``{truncated, chars, preview}``, so the approval lost its diff and
the post-write file receipt disappeared. The bound now keeps identity/evidence
fields and only shortens free text (diff), within the same 2000/4000/16000
budgets.
"""

from __future__ import annotations

import json
import os
import pathlib
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "viewer"))

from flowagent.chat import ChatService  # noqa: E402
from flowagent.chat_answer import _bounded_result, _bounded_value  # noqa: E402
from flowagent.chat_tools import approval_preview  # noqa: E402
from flowagent.tools.general.sandbox import MAX_WRITE_CHARS, WorkspaceSandbox  # noqa: E402


def _events_payload(event: dict) -> dict:
    payload = event.get("payload") or {}
    return payload.get("detail") if isinstance(payload.get("detail"), dict) else payload


class AppendPreviewTests(unittest.TestCase):
    """The approval preview diffs the content the write will really produce."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = pathlib.Path(tmp.name)
        self.ws = self.root / "ws"
        self.ws.mkdir()
        self.sandbox = WorkspaceSandbox(self.ws)

    def _preview(self, arguments: dict) -> dict:
        return approval_preview({"sandbox": self.sandbox}, "write_file", arguments)

    def test_append_preview_matches_the_executed_file(self) -> None:
        (self.ws / "README.md").write_text("# Demo\nhello agent\n", encoding="utf-8")
        preview = self._preview({"path": "README.md", "content": "tail", "append": True})
        self.assertEqual(preview["append"], True)
        self.assertEqual(preview["chunk_chars"], 4)
        self.assertEqual(preview["content_chars"], len("# Demo\nhello agent\ntail"))
        self.assertEqual(preview["additions"], 1)
        self.assertEqual(preview["removals"], 0, "append must not show the original lines as removed")
        self.assertNotIn("-hello agent", preview["diff"])
        self.assertIn("+tail", preview["diff"])
        prepared = self.sandbox.effective_write_content("README.md", "tail", append=True)
        self.assertEqual(preview["content_sha256"], prepared["sha256_after"])
        self.assertTrue(preview["sha256_before"])
        self.assertEqual(preview["created"], False)

    def test_literal_concatenation_without_trailing_newline_is_shown_as_is(self) -> None:
        (self.ws / "note.md").write_text("# Demo\nhello agent", encoding="utf-8")
        preview = self._preview({"path": "note.md", "content": "tail", "append": True})
        self.assertEqual(preview["content_chars"], len("# Demo\nhello agenttail"))
        self.assertEqual((preview["additions"], preview["removals"]), (1, 1))
        self.assertIn("-hello agent", preview["diff"])
        self.assertIn("+hello agenttail", preview["diff"])

    def test_append_to_a_missing_file_creates_it(self) -> None:
        preview = self._preview({"path": "new.md", "content": "fresh\n", "append": True})
        self.assertEqual(preview["created"], True)
        self.assertEqual(preview["additions"], 1)
        self.assertEqual(preview["removals"], 0)
        self.assertIsNone(preview.get("sha256_before"))

    def test_append_over_the_write_cap_is_refused_in_the_preview_too(self) -> None:
        (self.ws / "big.txt").write_text("a" * (MAX_WRITE_CHARS - 10), encoding="utf-8")
        preview = self._preview({"path": "big.txt", "content": "b" * 100, "append": True})
        self.assertIn("preview_error", preview)
        self.assertIn("65536", preview["preview_error"])
        with self.assertRaises(Exception) as caught:
            self.sandbox.effective_write_content("big.txt", "b" * 100, append=True)
        self.assertEqual(getattr(caught.exception, "code", ""), "SANDBOX_WRITE_DENIED")

    def test_append_of_a_whole_oversized_file_is_refused_like_execution(self) -> None:
        (self.ws / "huge.txt").write_text("x" * (MAX_WRITE_CHARS + 1), encoding="utf-8")
        preview = self._preview({"path": "huge.txt", "content": "more", "append": True})
        self.assertIn("too large to append", preview["preview_error"])
        self.assertIn("edit_file", preview["preview_error"])


class StructuredBoundTests(unittest.TestCase):
    """The 2000/4000/16000 bounds shrink free text, never the identity facts."""

    def setUp(self) -> None:
        self.record = {
            "path": "big.txt", "bytes": 6000, "sha256_before": None,
            "sha256_after": "a" * 64, "commit": "abc1234", "changed": True,
            "diff": "@@ -0,0 +1 @@\n+" + "x" * 5998 + "\n",
            "truncated": False, "computed": True,
        }

    def test_a_bounded_record_keeps_path_bytes_and_flags_inside_the_budget(self) -> None:
        for limit in (2000, 4000):
            with self.subTest(limit=limit):
                bounded, text, truncated = _bounded_value(self.record, limit)
                self.assertTrue(truncated)
                self.assertLessEqual(len(text), limit)
                parsed = json.loads(text)
                self.assertEqual(parsed["path"], "big.txt")
                self.assertEqual(parsed["bytes"], 6000)
                self.assertIs(parsed["changed"], True)
                self.assertEqual(parsed["sha256_after"], "a" * 64)
                self.assertEqual(parsed["commit"], "abc1234")
                self.assertIs(parsed["truncated"], True)
                self.assertEqual(parsed["original_chars"], len(json.dumps(self.record, ensure_ascii=False)))
                self.assertGreater(len(parsed["diff"]), 100, "the diff text is shortened, not dropped")

    def test_a_record_that_fits_is_returned_unchanged(self) -> None:
        small = {"path": "small.txt", "bytes": 5, "changed": True, "diff": "+hello", "truncated": False}
        bounded, text, truncated = _bounded_value(small, 2000)
        self.assertIs(bounded, small)
        self.assertIs(truncated, False)
        self.assertEqual(json.loads(text)["path"], "small.txt")

    def test_result_projections_and_model_text_are_valid_json_within_budget(self) -> None:
        preview, stored, model_text, flag = _bounded_result(self.record)
        self.assertTrue(flag, "the chain notices that a projection was bounded")
        self.assertLessEqual(len(json.dumps(preview, ensure_ascii=False)), 4000)
        self.assertLessEqual(len(json.dumps(stored, ensure_ascii=False)), 16000)
        self.assertEqual(stored["diff"], self.record["diff"], "16000 fits the whole 6000-char record")
        self.assertLessEqual(len(model_text), 4000)
        self.assertEqual(json.loads(model_text)["path"], "big.txt")
        self.assertIs(json.loads(model_text)["changed"], True)


class ChatApprovalFlowTests(unittest.TestCase):
    """Through the real ChatService generator: approval preview, write, receipt."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = pathlib.Path(tmp.name)
        self.ws = self.root / "ws"
        self.ws.mkdir()
        self.chat = ChatService(self.root / "chat.sqlite", None, workspace_root=self.ws)

    def _pending(self, calls: list[dict]):
        events = self.chat.send(thread_id=None, model="mock", text="write")
        self.addCleanup(events.close)
        with patch.dict(os.environ, FCODE_CHAT_MOCK_TOOLS=json.dumps(calls)):
            start = next(events)
            gate = next(e for e in events if e["type"] == "tool_approval")
        return events, start["thread_id"], gate

    def test_append_is_approved_and_executed_with_one_meaning(self) -> None:
        (self.ws / "README.md").write_text("# Demo\nhello agent\n", encoding="utf-8")
        events, thread_id, gate = self._pending([
            {"name": "write_file", "arguments": {"path": "README.md", "content": "tail", "append": True}}])
        preview = gate["preview"]
        self.assertEqual((preview["additions"], preview["removals"]), (1, 0))
        self.assertTrue(self.chat.decide_tool(thread_id, gate["approval_id"], True)["allow"])
        rest = list(events)
        result = next(e for e in rest if e["type"] == "tool_result")
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["result"]["path"], "README.md")
        self.assertEqual(result["result"]["bytes"], len("# Demo\nhello agent\ntail"))
        self.assertEqual((self.ws / "README.md").read_text(encoding="utf-8"), "# Demo\nhello agent\ntail")
        # The executed record's diff is the one the approval showed.
        self.assertEqual(result["result"]["diff"], preview["diff"])

    def test_a_file_changed_during_the_approval_wait_is_not_silently_overwritten(self) -> None:
        (self.ws / "README.md").write_text("# Demo\nhello agent\n", encoding="utf-8")
        events, thread_id, gate = self._pending([
            {"name": "write_file", "arguments": {"path": "README.md", "content": "tail", "append": True}}])
        # The operator edits the file while the approval card is open.
        (self.ws / "README.md").write_text("# Changed\nby operator\n", encoding="utf-8")
        self.assertTrue(self.chat.decide_tool(thread_id, gate["approval_id"], True)["allow"])
        rest = list(events)
        result = next(e for e in rest if e["type"] == "tool_result")
        self.assertEqual(result["status"], "error")
        self.assertEqual(result["error"]["code"], "TOOL_PRECONDITION_CHANGED")
        self.assertEqual((self.ws / "README.md").read_text(encoding="utf-8"), "# Changed\nby operator\n",
                         "a drifted target must not be written under the stale approval")

    def test_a_long_write_keeps_its_diff_and_receipt_facts(self) -> None:
        content = "a" * 5999 + "\n"
        events, thread_id, gate = self._pending([
            {"name": "write_file", "arguments": {"path": "big.txt", "content": content}}])
        preview = gate["preview"]
        self.assertLessEqual(len(json.dumps(preview, ensure_ascii=False)), 2000)
        self.assertEqual(preview["path"], "big.txt")
        self.assertEqual(preview["content_chars"], 6000)
        self.assertEqual(preview["additions"], 1)
        self.assertTrue(preview["truncated"], "the approval diff is shortened and says so")
        self.assertIn("+a", preview["diff"])
        self.assertTrue(self.chat.decide_tool(thread_id, gate["approval_id"], True)["allow"])
        rest = list(events)
        done = rest[-1]
        self.assertEqual(done["type"], "done")
        result = next(e for e in rest if e["type"] == "tool_result")
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["result"]["path"], "big.txt")
        self.assertEqual(result["result"]["bytes"], 6000)
        self.assertIs(result["result"]["changed"], True)
        self.assertTrue(result["result"]["truncated"])
        self.assertLessEqual(len(json.dumps(result["result"], ensure_ascii=False)), 4000)
        self.assertEqual((self.ws / "big.txt").read_text(encoding="utf-8"), content)

        # The model-facing tool message is valid JSON with the facts intact.
        message = done["message"]
        tool_call = message["tool_calls"][0]
        parsed = json.loads(tool_call["content"])
        self.assertEqual(parsed["path"], "big.txt")
        self.assertEqual(parsed["bytes"], 6000)

        # Replay (reload) keeps the receipt-bearing result and the write record.
        snapshot = self.chat.get_thread(thread_id)
        last = snapshot["messages"][-1]
        blocks = [b for b in last["blocks"] if b["type"] == "tool"]
        self.assertEqual(blocks[0]["result"]["path"], "big.txt")
        self.assertEqual(blocks[0]["result"]["bytes"], 6000)

        # The chain flags the bounded projection and stores the full record.
        chain = [_events_payload(e) for e in self.chat.store.events(thread_id)
                 if e.get("type") == "chat_tool_result"]
        stored = next(item for item in chain if item.get("status") == "ok")
        self.assertIs(stored.get("result_truncated"), True)
        self.assertEqual(stored["result"]["path"], "big.txt")
        self.assertEqual(stored["result"]["bytes"], 6000)


class ChatErrorReplayTests(unittest.TestCase):
    """A failed turn keeps the blocks it already produced (reload evidence)."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = pathlib.Path(tmp.name)
        self.ws = self.root / "ws"
        self.ws.mkdir()
        self.chat = ChatService(self.root / "chat.sqlite", None, workspace_root=self.ws)

    def test_stream_error_after_a_write_keeps_the_write_block_on_reload(self) -> None:
        from flowagent.chat_provider import ChatProviderConfig

        class FailingFollowup:
            name = "offline-broken"
            supports_tools = True

            def stream(self, messages, tools=None, call_id=""):
                if messages[-1].get("role") == "user":
                    yield {"tool_calls": [{
                        "id": "call_broken_0", "name": "write_file",
                        "arguments": json.dumps({"path": "kept.txt", "content": "ok"}),
                    }]}
                    yield {"usage": {"prompt_tokens": 12, "completion_tokens": 4, "total_tokens": 16},
                           "finish_reason": "tool_calls"}
                    return
                yield {"delta": "partial "}
                raise ValueError("follow-up stream broke")

        config = ChatProviderConfig(key="mock", label="Fake", model="fake", supports_tools=True)
        events = self.chat.send(thread_id=None, model="mock", text="write a file")
        self.addCleanup(events.close)
        with patch.object(self.chat, "_provider", return_value=(config, FailingFollowup())):
            start = next(events)
            gate = next(e for e in events if e["type"] == "tool_approval")
            self.assertTrue(self.chat.decide_tool(start["thread_id"], gate["approval_id"], True)["allow"])
            rest = list(events)
        self.assertEqual(rest[-1]["type"], "error")
        self.assertEqual((self.ws / "kept.txt").read_text(encoding="utf-8"), "ok")
        last = self.chat.get_thread(start["thread_id"])["messages"][-1]
        self.assertEqual(last["status"], "error")
        self.assertEqual(last["error"]["code"], "CHAT_STREAM_FAILED")
        self.assertEqual(last["text"], "partial ")
        blocks = last.get("blocks") or []
        self.assertEqual([b.get("name") for b in blocks if b.get("type") == "tool"], ["write_file"])
        tool_block = next(b for b in blocks if b.get("type") == "tool")
        self.assertEqual(tool_block["status"], "ok")
        self.assertEqual(tool_block["result"]["path"], "kept.txt")
        self.chat.store.verify_chain(start["thread_id"])


class WorkApprovalPreconditionTests(unittest.TestCase):
    """The Work run approval gate applies the same append/pre-state truth."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = pathlib.Path(tmp.name)
        self.ws = self.root / "ws"
        self.ws.mkdir()
        self.sandbox = WorkspaceSandbox(self.ws)

    def _control(self):
        import threading
        from types import SimpleNamespace

        from console_runtime import RunControl
        from flowagent.core.plan import Plan
        from flowagent.runtime.budget import BudgetLimits
        from flowagent.runtime.control import RoundControl, ToolControl

        class Harness:
            def __init__(self) -> None:
                self.events: list[tuple[str, dict]] = []

            def record(self, task, event, detail):
                self.events.append((event, detail))
                return task

            def transition(self, task, status, event, detail):
                task.status = status
                self.events.append((event, detail))
                return task

        def preview(tool, arguments):
            try:
                prepared = self.sandbox.effective_write_content(
                    str(arguments["path"]), str(arguments["content"]),
                    append=bool(arguments.get("append")),
                )
            except Exception as error:  # noqa: BLE001 — a preview refusal is a fact
                message = str(error)
                return {"path": arguments.get("path"), "append": bool(arguments.get("append")),
                        "preview_error": message, "error": message}
            return {"path": prepared["path"], "append": bool(arguments.get("append")),
                    "created": prepared["created"], "sha256_before": prepared["sha256_before"],
                    "content_sha256": prepared["sha256_after"],
                    "precondition": prepared["precondition"]}

        run = SimpleNamespace(
            id="run-work", approval="consequential", pending=None,
            lock=threading.Lock(), bump=lambda: None,
        )
        task = SimpleNamespace(status="planned")
        harness = Harness()
        runtime = SimpleNamespace(
            Plan=Plan, BudgetLimits=BudgetLimits, RoundControl=RoundControl, ToolControl=ToolControl,
        )
        control = RunControl(run, harness, runtime, ("write_file",), 30, preview=preview)
        return control, task, harness

    def test_drift_during_work_approval_is_refused(self) -> None:
        (self.ws / "README.md").write_text("# Demo\nhello agent\n", encoding="utf-8")
        control, task, harness = self._control()
        step = {"tool": "write_file", "arguments": {
            "path": "README.md", "content": "tail", "append": True}}
        _, approval = control.prepare_approval(round_no=1, task=task, step=step)
        self.assertEqual(approval["preview"]["append"], True)
        self.assertTrue(approval["preview"]["sha256_before"])
        # Operator edits the file while the approval card is waiting.
        (self.ws / "README.md").write_text("# Changed\nby operator\n", encoding="utf-8")
        task, allowed, flag = control.apply_approval_response(
            round_no=1, task=task, step=step, response={"allow": True})
        self.assertFalse(allowed)
        self.assertEqual(flag["code"], "TOOL_PRECONDITION_CHANGED")
        self.assertEqual(harness.events[-1][0], "approval_denied")
        self.assertEqual((self.ws / "README.md").read_text(encoding="utf-8"),
                         "# Changed\nby operator\n")

    def test_unchanged_target_is_allowed(self) -> None:
        (self.ws / "README.md").write_text("# Demo\nhello agent\n", encoding="utf-8")
        control, task, _ = self._control()
        step = {"tool": "write_file", "arguments": {
            "path": "README.md", "content": "tail", "append": True}}
        control.prepare_approval(round_no=1, task=task, step=step)
        task, allowed, flag = control.apply_approval_response(
            round_no=1, task=task, step=step, response={"allow": True})
        self.assertTrue(allowed)
        self.assertIsNone(flag)


if __name__ == "__main__":
    unittest.main()
