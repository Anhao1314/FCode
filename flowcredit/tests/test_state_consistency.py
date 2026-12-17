"""Deterministic schedules on disposable SQLite databases. No model or service."""
from __future__ import annotations

from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from flowagent.chat import ChatService, CHAT_BUDGET_BASELINE
from flowagent.core.contracts import AgentError, Task
from flowagent.core.hashing import canonical_json, digest
from flowagent.core.receipts import ReceiptStore
from flowagent.runtime.budget import Budget, BudgetLimits, reconcile_budget
from flowagent.runtime.harness import Harness
from flowagent.runtime.recovery import reconcile_unknown_tool
from flowagent.tools.registry import ToolRegistry


class StateTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "fixture.sqlite"
        self.reader, self.writer = ChatService(path, None), ChatService(path, None)
        self.addCleanup(self.reader.close)
        self.addCleanup(self.writer.close)
        self.a, self.b = self.reader.store, self.writer.store
        self.task = self.a.create(Task(id="chat-old", binding={"kind": "chat"}))
        self.tid = self.task.id
        self.limits = BudgetLimits(10, 10, 100000, 100000)

    def interleave(self, prefix, write, read):
        # SQLite swallows trace callback errors. Require exactly one successful
        # commit, even if the application changes its query order.
        done = []
        def trace(sql):
            if sql.startswith(prefix) and not done:
                done.append(write())
        self.a._conn.set_trace_callback(trace)
        try:
            result = read()
        finally:
            self.a._conn.set_trace_callback(None)
            self.assertEqual(len(done), 1)
        return result

    def test_first_use(self):
        limits = self.interleave("SELECT head_hash, sequence",
                                 lambda: self.writer.effective_limits(self.tid),
                                 lambda: self.reader.effective_limits(self.tid))
        self.assertEqual(limits, self.writer.effective_limits(self.tid))
        self.assertEqual([e["type"] for e in self.a.events(self.tid)].count(CHAT_BUDGET_BASELINE), 1)

    def test_chain_read(self):
        self.interleave("SELECT head_hash, sequence",
                        lambda: self.b.save(self.b.load(self.tid), 1, "later"),
                        lambda: self.a.verify_chain(self.tid))
        self.assertEqual(self.a.load(self.tid).sequence, 2)

    def test_chat_projection(self):
        def write():
            self.b.save(self.b.load(self.tid), 1, "chat_user", {"text": "new"})
        view = self.interleave("SELECT head_hash, sequence", write,
                               lambda: self.reader.get_thread(self.tid))
        self.assertEqual((view["events"], view["messages"]), (1, []))
        self.assertEqual(self.reader.get_thread(self.tid)["messages"][0]["text"], "new")

    def test_ledger_and_counter(self):
        Budget(self.a, "x", self.limits).charge_read()
        result = self.interleave("SELECT * FROM budget WHERE",
                                 lambda: Budget(self.b, "x", self.limits).charge_read(),
                                 lambda: reconcile_budget(self.a, "x"))
        self.assertTrue(result["match"], result)
        self.assertEqual(result["counter"]["reads"], 1)
        self.assertEqual(reconcile_budget(self.a, "x")["counter"]["reads"], 2)

    def test_report_is_read_only(self):
        before = self.a._conn.total_changes
        self.reader.get_thread(self.tid)
        reconcile_budget(self.a, "empty")
        self.assertEqual(self.a._conn.total_changes, before)

    def test_shared_connection_rollback(self):
        entered, finished = threading.Event(), threading.Event()
        observed = []
        def read():
            entered.set()
            observed.append(len(self.a.events(self.tid)))
            finished.set()
        worker = threading.Thread(target=read)
        try:
            with self.assertRaisesRegex(RuntimeError, "abort"):
                with self.a.transaction():
                    self.a.save(self.task, 1, "pending")
                    worker.start()
                    self.assertTrue(entered.wait(2))
                    finished.wait(0.1)
                    raise RuntimeError("abort")
        finally:
            worker.join(3)
        self.assertEqual(observed, [1])
        self.assertEqual(self.task.sequence, 1)

    def test_conflict_does_not_promote_stale_writer(self):
        self.b.save(self.b.load(self.tid), 1, "won")
        with self.assertRaises(AgentError) as caught:
            self.a.save(self.task, 1, "lost")
        self.assertEqual(caught.exception.code, "SEQUENCE_CONFLICT")
        self.assertEqual(self.task.sequence, 1)

    def test_caught_inner_failure_keeps_outer_write(self):
        with self.a.transaction():
            self.a.save(self.task, 1, "outer")
            with self.assertRaises(TypeError):
                self.a.save_many(self.task, [("partial", {}), ("bad", {"x": 0.5})])
            self.assertEqual(self.a.load(self.tid).sequence, 2)
            self.assertEqual(self.task.sequence, 2)
        self.assertEqual([e["type"] for e in self.b.events(self.tid)], ["task_created", "outer"])

    def test_nested_snapshot_no_upgrade(self):
        with self.a.read_snapshot(), self.a.read_snapshot():
            self.a.load(self.tid)
            self.b.save(self.b.load(self.tid), 1, "later")
            self.assertEqual(self.a.load(self.tid).sequence, 1)
            with self.assertRaises(AgentError) as caught:
                self.a.budget_add("x", calls=1)
            self.assertEqual(caught.exception.code, "READ_ONLY_SNAPSHOT")
        self.assertFalse(self.a._conn.in_transaction)
        self.assertEqual(self.a.load(self.tid).sequence, 2)

    def test_binding_to_last_event(self):
        body = self.task.to_dict()
        body["objective"] = "inconsistent"
        self.a._conn.execute("UPDATE task SET body=?, body_hash=?", (canonical_json(body), digest(body)))
        with self.assertRaises(AgentError) as caught:
            self.a.load(self.tid)
        self.assertEqual(caught.exception.code, "TASK_TAMPERED")
        self.assertFalse(self.a._conn.in_transaction)

    def test_real_event_change_still_rejected(self):
        self.a._conn.execute("UPDATE event SET type='different'")
        with self.assertRaises(AgentError) as caught:
            self.a.load(self.tid)
        self.assertEqual(caught.exception.code, "CHAIN_TAMPERED")

    def test_recovery_atomic_failure_and_retry(self):
        harness = Harness(store=self.a, registry=ToolRegistry([]), provider=None, world=None,
                          limits=self.limits, receipts=ReceiptStore(self.a))
        task = self.a.create(Task(id="work"))
        self.a.save(task.advance("planning"), 1, "tool_started", {"tool": "fixture", "round": 1})
        def recover():
            return reconcile_unknown_tool(harness, "work", evidence={"side_effect": "unknown"})
        with patch.object(harness, "finalize", side_effect=RuntimeError("interrupted")):
            with self.assertRaises(RuntimeError):
                recover()
        self.assertEqual(self.b.load("work").sequence, 2)
        final, report = recover()
        self.assertFalse(report["retry_dispatched"])
        self.assertEqual(final.status, "failed")
        self.assertEqual(self.b.load("work").sequence, 4)
        with self.assertRaises(AgentError) as caught:
            recover()
        self.assertEqual(caught.exception.code, "RECOVERY_ALREADY_RESOLVED")

    def test_receipt_setup_does_not_commit_caller(self):
        with self.assertRaisesRegex(RuntimeError, "cancel"):
            with self.a.transaction():
                self.a.save(self.task, 1, "uncommitted")
                ReceiptStore(self.a)
                self.assertEqual(self.b.load(self.tid).sequence, 1)
                raise RuntimeError("cancel")
        self.assertEqual(self.task.sequence, 1)
        self.assertEqual(self.b.load(self.tid).sequence, 1)

    def test_ledger_replay_rejects_inconsistent_event(self):
        Budget(self.a, "x", self.limits).charge_read()
        self.a._conn.execute("UPDATE budget_event SET kind='different'")
        with self.assertRaises(AgentError) as caught:
            reconcile_budget(self.a, "x")
        self.assertEqual(caught.exception.code, "BUDGET_LEDGER_TAMPERED")
        self.assertFalse(self.a._conn.in_transaction)

    def test_caught_inner_budget_failure_rolls_back_counter(self):
        budget = Budget(self.a, "x", self.limits)
        with self.a.transaction():
            self.a.save(self.task, 1, "outer")
            with patch.object(self.a, "budget_event_append", side_effect=RuntimeError("no ledger")):
                with self.assertRaises(RuntimeError):
                    budget.charge_read()
        self.assertEqual(self.b.load(self.tid).sequence, 2)
        self.assertEqual(self.b.budget_row("x")["reads_used"], 0)
        self.assertTrue(reconcile_budget(self.b, "x")["match"])

    def test_both_engines_restore_one_history(self):
        from flowagent.runtime.loop import Loop
        from flowagent.runtime.graph_loop import GraphLoop
        harness = Harness(store=self.a, registry=ToolRegistry([]), provider=None, world=None,
                          limits=self.limits, receipts=ReceiptStore(self.a))
        for engine in (Loop, GraphLoop):
            with self.subTest(engine=engine.__name__):
                task = self.a.create(Task(id=engine.__name__, objective="original"))
                loop = engine(harness, result_tools=())
                def write():
                    self.b.save(self.b.load(task.id), 1, "memory_recalled", {"hits": ["later"]})
                with patch.object(self.a, "events", wraps=self.a.events) as reads:
                    restored, memory, plan, pending, approved = self.interleave(
                        "SELECT head_hash, sequence", write, lambda: loop._restore_run(task.id))
                self.assertEqual(reads.call_count, 1)
                self.assertEqual(restored.sequence, 1)
                self.assertEqual(plan.goal, "original")
                self.assertFalse(approved)
                self.assertIsNone(pending)
                self.assertFalse(memory.prior_cases)
                self.assertEqual(self.a.load(task.id).sequence, 2)

    def test_projection_reads_each_history_once(self):
        with patch.object(self.a, "events", wraps=self.a.events) as tasks, \
                patch.object(self.a, "budget_events", wraps=self.a.budget_events) as ledger:
            self.reader.get_thread(self.tid)
        self.assertEqual((tasks.call_count, ledger.call_count), (1, 1))

    def test_stale_caller_cannot_replace_persisted_limits(self):
        thread = self.reader._create_thread("fresh")
        limits = self.reader.effective_limits(thread.id)
        thread.binding["budget_base"]["max_calls"] += 123
        self.assertEqual(self.reader.effective_limits(thread), limits)
