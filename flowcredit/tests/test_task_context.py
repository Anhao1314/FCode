"""Continuity from an active branch to an actual rendered Work prompt."""
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "viewer")]
from flowagent.chat import ChatService
from flowagent.core.task_context import chat_history, freeze_origin, replay_tool_groups, MAX_CHARS
from flowagent.core.store import TaskStore
from flowagent.core.receipts import ReceiptStore
from flowagent.memory.cases import CaseIndex
from flowagent.providers.mock import MockProvider
from flowagent.providers.prompt import render_prompt
from flowagent.runtime.budget import BudgetLimits
from flowagent.runtime.harness import Harness
from flowagent.runtime.loop import Loop
from flowagent.tools.registry import ToolRegistry
from gov_chat import GovChatService
from test_gov_context import FakeGovBots
from test_case_memory import synthetic_trace


class ContextTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.chat = ChatService(self.root / "chat.sqlite")
        self.addCleanup(self.chat.close)

    def test_initial_and_middle_constraints_reach_chat_and_restored_work(self):
        thread = self.chat._create_thread("scope")
        for i in range(19):
            self.chat._append(thread, "chat_user", {
                "id": f"u{i}", "text": "先只读" if not i else "禁止部署" if i == 4 else f"要求{i}",
                "attachments": [{"text": f"secret{i}!", "name": "a", "bytes": 8}] if i in (0, 18) else [],
            })
            if i != 18:
                self.chat._append(thread, "chat_assistant", {"id": f"a{i}", "text": "答" * 1200})
        prompt = self.chat._prompt_messages(thread.id)
        self.assertEqual(prompt[1], {"role": "user", "content": "先只读"})
        self.assertIn({"role": "user", "content": "禁止部署"}, prompt)
        self.assertNotIn("secret0!", str(prompt))
        self.assertIn("secret18!", prompt[-1]["content"])
        origin = freeze_origin(self.chat.get_thread(thread.id), "u18", "user")
        self.assertGreater(origin["omittedAssistantMessages"], 0)
        self.assertEqual(origin["excludedAttachments"], 2)
        self.assertNotIn("secret", str(origin))
        store = TaskStore(self.root / "work.sqlite")
        self.addCleanup(store.close)
        harness = Harness(store=store, registry=ToolRegistry([]), provider=MockProvider(),
                          world=None, limits=BudgetLimits(10, 10, 100000, 100000),
                          receipts=ReceiptStore(store))
        task = harness.create(task_id="work", objective="已确认的目标", principal="test",
                              binding={"spec": {"origin_thread": origin}}, allowed_tools=[], grant={})
        loop = Loop(harness, planner=None, max_rounds=5, result_tools=())
        self.chat._append(thread, "chat_user", {"id": "late", "text": "变更目标"})
        for n in (1, 2):
            context = loop.restore(store.load(task.id)).build(n, {})
            _, wire = render_prompt({**context, "prompt_profile": "general"})
            body = json.loads(wire)["context"]
            self.assertEqual(body["objective"], "已确认的目标")
            self.assertIn("禁止部署", wire)
            self.assertNotIn("变更目标", wire)
            self.assertEqual(body["handoff"]["excluded_attachments"], 2)
            self.assertEqual(body["conversation"], origin["messages"])
            self.assertEqual(len([m for m in body["conversation"] if m["role"] == "user"]), 19)
        store.verify_chain(task.id)

    def test_retracted_branches_and_stale_proposal(self):
        t = self.chat._create_thread("branch")
        self.chat._append(t, "chat_user", {"id": "u", "text": "旧目标"})
        self.chat._append(t, "chat_assistant", {"id": "a", "text": "旧提案"})
        self.chat._append(t, "chat_user", {"id": "u2", "text": "停止"})
        with self.assertRaisesRegex(ValueError, "提案后"):
            freeze_origin(self.chat.get_thread(t.id), "a", "assistant")
        self.chat._append(t, "chat_edit", {"target_id": "u", "message": {"id": "new", "text": "新目标"}})
        public = self.chat.get_thread(t.id)
        with self.assertRaises(ValueError):
            freeze_origin(public, "u", "user")
        frozen = freeze_origin(public, "new", "user")
        self.assertEqual(frozen["messages"], [{"role": "user", "text": "新目标"}])
        self.assertNotIn("旧提案", str(self.chat._prompt_messages(t.id)))

    def test_capacity_boundary_and_skipped_roles(self):
        rows = [{"id": "x", "role": "system", "text": "invalid"},
                {"id": "a", "role": "assistant", "status": "cancelled", "text": "cancelled"},
                {"id": "b", "role": "user", "text": "文" * 7200},
                {"id": "c", "role": "user", "text": "x" * (MAX_CHARS - 7200)}]
        thread = {"id": "t", "messages": rows, "chain_head": "h"}
        self.assertEqual(len(freeze_origin(thread, "c", "user")["messages"]), 2)
        rows[-1]["text"] += "!"
        with self.assertRaisesRegex(ValueError, "交接容量"):
            freeze_origin(thread, "c", "user")

    def test_chat_notice_when_early_user_text_exceeds_allowance(self):
        prior = [{"role": "user", "text": str(i) * 6000} for i in range(3)]
        selected, notice = chat_history(prior + [{"role": "user", "text": "继续"}], 1)
        self.assertEqual([m["text"] for m in selected], ["0" * 6000, "2" * 6000, "继续"])
        self.assertIn("省略 1 条", notice)

    def test_tool_rounds_are_atomic_and_results_are_not_sliced_again(self):
        calls = [{"name": "read", "call_id": str(i), "round": i // 3, "content": "x" * 1000}
                 for i in range(9)]
        calls[-1]["content"] = "a" * 3000 + "tail"
        replay = replay_tool_groups(calls)
        self.assertEqual([m.get("tool_call_id") for m in replay if m["role"] == "tool"],
                         [str(i) for i in range(3, 9)])
        self.assertEqual(replay[-1]["content"], calls[-1]["content"])
        for offset in (0, 4):
            self.assertEqual([t["id"] for t in replay[offset]["tool_calls"]],
                             [m["tool_call_id"] for m in replay[offset + 1:offset + 4]])
        del calls[-1]["content"]
        self.assertFalse(replay_tool_groups(calls[-3:]))

    def test_work_preserves_short_steering_and_discloses_eviction(self):
        harness = Mock(prompt_profile="general", registry=ToolRegistry([]))
        loop = Loop(harness, planner=None, max_rounds=5, result_tools=())
        notes = [{"type": "operator_message", "payload": {"detail": {"text": f"note-{i}"}}}
                 for i in range(12)]
        harness.store.events.return_value = notes
        task = Mock(id="work")
        self.assertEqual(loop.operator_notes(task)[0]["text"], "note-0")
        for note in notes:
            note["payload"]["detail"]["text"] = "x" * 600
        result = loop.operator_notes(task)
        self.assertEqual(len(result), 8)
        self.assertEqual(result[0]["omitted_before"], 4)

    def test_zero_overlap_cases_are_available_for_browsing_only(self):
        index = CaseIndex(self.root / "cases.sqlite")
        index.upsert(synthetic_trace("alpha"), run_id="a")
        self.assertTrue(index.search("unrelated"))
        self.assertFalse(index.search("unrelated", relevant_only=True))
        self.assertTrue(index.search("alpha", relevant_only=True))

    def test_governance_binds_one_projection_to_the_provider(self):
        service = GovChatService(self.root / "gov.sqlite", None, FakeGovBots())
        self.addCleanup(service.close)
        config, provider = service._provider("mock")
        with patch.dict(os.environ, {"FCODE_CHAT_MOCK_DELAY": "0", "FCODE_GOV_COMPACT_TOKENS": "0"}), \
                patch.object(service, "snapshot", wraps=service.snapshot) as snapshot, \
                patch.object(service, "_provider", return_value=(config, provider)), \
                patch.object(provider, "stream", wraps=provider.stream) as stream:
            last = list(service.send(thread_id=None, text="检查", model="mock"))[-1]
        self.assertEqual(last["type"], "done")
        self.assertEqual(snapshot.call_count, 1)
        raw = json.dumps(stream.call_args.args[0], ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        records = [e["payload"]["detail"] for e in service.store.events(last["thread_id"])
                   if e["type"] == "chat_context"]
        self.assertEqual([r["prompt_sha256"] for r in records], [hashlib.sha256(raw.encode()).hexdigest()])

    def test_governance_discards_prior_compaction_when_branch_changes(self):
        service = GovChatService(self.root / "gov.sqlite", None, FakeGovBots())
        self.addCleanup(service.close)
        t = service._create_thread("scope")
        service._append(t, "chat_user", {"id": "u", "text": "question"})
        service._append(t, "chat_assistant", {"id": "a", "text": "answer"})
        service._append(t, "chat_compact", {"summary": "obsolete"})
        self.assertIn("obsolete", str(service._prompt_messages(t.id)))
        service._append(t, "chat_regenerate", {"target_id": "a"})
        self.assertNotIn("obsolete", str(service._prompt_messages(t.id)))
