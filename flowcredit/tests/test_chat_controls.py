"""Operator controls must bind to exactly one live chat turn."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "viewer"))
from flowagent.chat import ChatService
from console_post_chat import post_chat_tool_decision


class ChatControls(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.ws = self.root / "ws"
        self.ws.mkdir()
        self.chat = ChatService(self.root / "chat.sqlite", None, workspace_root=self.ws)

    def pending(self, *paths, thread=None):
        calls = [{"name": "write_file", "arguments": {"path": path, "content": "ok"}}
                 for path in paths]
        events = self.chat.send(thread_id=thread, model="mock", text="write")
        self.addCleanup(events.close)
        with patch.dict(os.environ, FCODE_CHAT_MOCK_TOOLS=json.dumps(calls)):
            start = next(events)
            gate = next(e for e in events if e["type"] == "tool_approval")
        return events, start["thread_id"], start["assistant_id"], gate["approval_id"]

    def test_published_approval_is_live_and_single_use(self):
        events, tid, aid, key = self.pending("one.md")
        self.assertIsNone(self.chat.decide_tool("wrong", key, True))
        self.assertTrue(self.chat.decide_tool(tid, key, True)["allow"])
        self.assertIsNone(self.chat.decide_tool(tid, key, False))
        self.assertEqual(list(events)[-1]["type"], "done")
        self.assertEqual((self.ws / "one.md").read_text(), "ok")
        self.assertFalse(self.chat.stop_turn(tid, aid))
        self.assertFalse(self.chat._approvals)

    def test_parallel_calls_with_same_provider_id_are_independent(self):
        a, ta, _, ka = self.pending("a.md")
        b, tb, _, kb = self.pending("b.md")
        self.assertNotEqual(ka, kb)
        self.assertIsNone(self.chat.decide_tool(ta, kb, True))
        self.assertIsNotNone(self.chat.decide_tool(ta, ka, False))
        self.assertIsNotNone(self.chat.decide_tool(tb, kb, True))
        self.assertEqual(list(b)[-1]["type"], "done")
        self.assertEqual(list(a)[-1]["type"], "done")
        self.assertFalse((self.ws / "a.md").exists())
        self.assertTrue((self.ws / "b.md").exists())

    def test_stop_ends_turn_without_followup_or_next_tool(self):
        events, tid, aid, key = self.pending("first.md", "next.md")
        self.assertFalse(self.chat.stop_turn("wrong", aid))
        self.assertFalse(self.chat.stop_turn(tid, "other"))
        self.assertTrue(self.chat.stop_turn(tid, aid))
        self.assertIsNone(self.chat.decide_tool(tid, key, True))
        rest = list(events)
        self.assertEqual([e["type"] for e in rest], ["tool_result", "stopped"])
        self.assertEqual(rest[0]["error"]["code"], "APPROVAL_CANCELLED")
        self.assertFalse(self.chat._approvals)
        self.assertFalse(list(self.ws.iterdir()))
        last = self.chat.get_thread(tid)["messages"][-1]
        self.assertEqual(last["status"], "cancelled")
        self.assertEqual(last["blocks"][-1]["error"]["code"], "APPROVAL_CANCELLED")
        self.chat.store.verify_chain(tid)
        new, _, _, fresh = self.pending("other.md", thread=tid)
        self.assertFalse(self.chat.stop_turn(tid, aid))
        self.assertIsNone(self.chat.decide_tool(tid, key, True))
        self.assertIsNotNone(self.chat.decide_tool(tid, fresh, False))
        self.assertEqual(list(new)[-1]["type"], "done")

    def test_disconnect_at_approval_cleans_registration(self):
        events, tid, aid, key = self.pending("closed.md")
        self.assertIn(key, self.chat._approvals)
        events.close()
        self.assertNotIn(key, self.chat._approvals)
        self.assertFalse(self.chat.stop_turn(tid, aid))
        last = self.chat.get_thread(tid)["messages"][-1]
        self.assertEqual(last["status"], "cancelled")
        self.assertEqual(last["blocks"][-1]["error"]["code"], "APPROVAL_CANCELLED")

    def test_remember_is_scoped_to_target_and_turn(self):
        events, tid, _, key = self.pending("a.md", "a.md", "b.md")
        self.assertIsNotNone(self.chat.decide_tool(tid, key, True, True))
        gate = next(e for e in events if e["type"] == "tool_approval")
        self.assertEqual(gate["preview"]["path"], "b.md")
        self.chat.decide_tool(tid, gate["approval_id"], False)
        self.assertEqual(list(events)[-1]["type"], "done")
        fresh, _, _, key2 = self.pending("a.md", thread=tid)
        self.assertNotEqual(key, key2)
        fresh.close()

    def test_boundary_rejects_non_boolean_decisions(self):
        from types import SimpleNamespace
        for fields in ({"allow": "false"}, {"allow": False, "remember": True},
                       {"allow": True, "remember": "no"}, {}):
            handler = SimpleNamespace(manager=SimpleNamespace(chat=self.chat),
                                      _read_body=lambda: dict(approvalId="test", **fields),
                                      _json=lambda data, status: status)
            self.assertEqual(post_chat_tool_decision(handler, "thread"), 400)

    def test_stop_after_success_preserves_write_and_prevents_next_action(self):
        events, tid, aid, key = self.pending("saved.md", "later.md")
        self.assertIsNotNone(self.chat.decide_tool(tid, key, True))
        first = next(events)
        self.assertEqual(first["status"], "ok")
        self.assertTrue(self.chat.stop_turn(tid, aid))
        self.assertEqual([e["type"] for e in events], ["stopped"])
        self.assertEqual((self.ws / "saved.md").read_text(), "ok")
        self.assertFalse((self.ws / "later.md").exists())
        last = self.chat.get_thread(tid)["messages"][-1]
        self.assertEqual(last["status"], "cancelled")
        self.assertEqual(last["blocks"][-1]["result"]["path"], "saved.md")
        self.assertEqual(last["blocks"][-1]["status"], "ok")

    def test_stop_after_vote_before_dispatch_prevents_write(self):
        events, tid, aid, key = self.pending("never.md")
        self.assertIsNotNone(self.chat.decide_tool(tid, key, True))
        self.assertTrue(self.chat.stop_turn(tid, aid))
        self.assertEqual([e["type"] for e in events], ["stopped"])
        self.assertFalse((self.ws / "never.md").exists())
        self.assertFalse(self.chat._approvals)

    def test_expiry_is_not_extended_by_heartbeat(self):
        events, tid, _, key = self.pending("late.md")
        record = self.chat._approvals[key]
        self.assertIsNone(self.chat.request_tool_approval(tid, key, record["payload"], timeout=0))
        with patch("flowagent.chat.time.monotonic", return_value=record["deadline"] + 1):
            self.assertFalse(self.chat.approval_pending(tid, key))
            self.assertIsNone(self.chat.decide_tool(tid, key, True))
            self.assertEqual(self.chat.request_tool_approval(tid, key, record["payload"])["reason"], "timeout")
        self.assertEqual(next(events)["error"]["code"], "APPROVAL_TIMEOUT")
        self.assertFalse((self.ws / "late.md").exists())

    def test_stop_at_start_avoids_model_dispatch(self):
        events = self.chat.send(thread_id=None, model="mock", text="stop")
        self.addCleanup(events.close)
        start = next(events)
        self.assertTrue(self.chat.stop_turn(start["thread_id"], start["assistant_id"]))
        with patch("flowagent.chat_provider._MockProvider.stream", side_effect=AssertionError):
            self.assertEqual([e["type"] for e in events], ["stopped"])
        self.assertFalse(self.chat._turns)
