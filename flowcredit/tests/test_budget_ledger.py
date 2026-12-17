"""REFORM-01B-1: the resource ledger — atomicity, idempotency, replay.

Every budget counter change must have exactly one durable row in the same
transaction, every row has an operation identity, and replaying the rows from
the recorded baseline must reproduce the counters. A fake provider is used for
the Work linkage test; nothing calls a real model.
"""

from __future__ import annotations

import pathlib
import sys
import tempfile
import subprocess
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from flowagent.core.contracts import (  # noqa: E402
    PLAN_VERSION,
    AgentError,
    Task,
)
from flowagent.core.receipts import ReceiptStore  # noqa: E402
from flowagent.core.store import TaskStore  # noqa: E402
from flowagent.providers.base import Proposal  # noqa: E402
from flowagent.runtime.budget import (  # noqa: E402
    Budget,
    BudgetLimits,
    open_provider_requests,
    reconcile_budget,
    replay_budget,
)
from flowagent.runtime.harness import Harness  # noqa: E402
from flowagent.tools.registry import ToolRegistry  # noqa: E402

LIMITS = BudgetLimits(10, 10, 100_000, 100_000)


def _budget(root: pathlib.Path, **limits) -> tuple[TaskStore, Budget]:
    store = TaskStore(root / "task.sqlite")
    return store, Budget(store, "task:x", replace(LIMITS, **limits))


class AtomicityTests(unittest.TestCase):
    def test_counter_and_row_commit_or_roll_back_together(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store, budget = _budget(pathlib.Path(tmp))
            budget.charge_read()
            self.assertEqual(store.budget_row("task:x")["reads_used"], 1)
            self.assertEqual([e["kind"] for e in store.budget_events("task:x")],
                             ["charge_read"])

            with mock.patch.object(store, "budget_event_append",
                                   side_effect=AgentError("BUDGET_EVENT_INVALID", "boom")):
                with self.assertRaises(AgentError):
                    budget.charge_call(tokens=1, cost_microusd=1)
            row = store.budget_row("task:x")
            self.assertEqual(row["calls_used"], 0, "计数器必须随账本失败回滚")
            self.assertEqual(len(store.budget_events("task:x")), 1)

    def test_preflight_refusal_leaves_no_row_and_no_counter(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store, budget = _budget(pathlib.Path(tmp), max_calls=0)
            with self.assertRaises(AgentError) as error:
                budget.charge_call(tokens=10, cost_microusd=5)
            self.assertEqual(error.exception.code, "BUDGET_EXCEEDED")
            self.assertEqual(store.budget_events("task:x"), [])
            self.assertEqual(store.budget_row("task:x")["calls_used"], 0)

    def test_read_refusal_leaves_no_row(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store, budget = _budget(pathlib.Path(tmp), max_reads=0)
            with self.assertRaises(AgentError):
                budget.charge_read()
            self.assertEqual(store.budget_events("task:x"), [])


class IdempotencyTests(unittest.TestCase):
    def test_same_operation_is_applied_once(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store, budget = _budget(pathlib.Path(tmp))
            budget.charge_call(tokens=10, cost_microusd=5, operation_id="op-1")
            budget.charge_call(tokens=10, cost_microusd=5, operation_id="op-1")
            self.assertEqual(store.budget_row("task:x")["calls_used"], 1)
            self.assertEqual(len(store.budget_events("task:x")), 1)

    def test_same_operation_with_different_content_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store, budget = _budget(pathlib.Path(tmp))
            budget.charge_call(tokens=10, cost_microusd=5, operation_id="op-1")
            with self.assertRaises(AgentError) as error:
                budget.charge_call(tokens=99, cost_microusd=50, operation_id="op-1")
            self.assertEqual(error.exception.code, "BUDGET_EVENT_CONFLICT")
            self.assertEqual(store.budget_row("task:x")["calls_used"], 1)

    def test_concurrent_identical_operation_counts_once(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store, budget = _budget(pathlib.Path(tmp))

            def charge() -> None:
                budget.charge_call(tokens=10, cost_microusd=5, operation_id="op-c")

            with ThreadPoolExecutor(max_workers=4) as pool:
                list(pool.map(lambda _: charge(), range(4)))
            self.assertEqual(store.budget_row("task:x")["calls_used"], 1)
            self.assertEqual(len(store.budget_events("task:x")), 1)

    def test_settlement_replay_does_not_duplicate(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            store, budget = _budget(root)
            budget.charge_call(tokens=1000, cost_microusd=500, operation_id="c-1")
            budget.settle_call(reserved_tokens=1000, reserved_cost_microusd=500,
                               actual_tokens=700, actual_cost_microusd=300,
                               operation_id="s-1")
            budget.settle_call(reserved_tokens=1000, reserved_cost_microusd=500,
                               actual_tokens=700, actual_cost_microusd=300,
                               operation_id="s-1")
            row = store.budget_row("task:x")
            self.assertEqual((row["tokens_used"], row["cost_used"]), (700, 300))


class ReplayTests(unittest.TestCase):
    def test_settle_is_a_delta_not_a_second_charge(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store, budget = _budget(pathlib.Path(tmp))
            budget.charge_call(tokens=1000, cost_microusd=500, model_call_id="mc-1")
            budget.settle_call(reserved_tokens=1000, reserved_cost_microusd=500,
                               actual_tokens=700, actual_cost_microusd=300,
                               model_call_id="mc-1")
            events = store.budget_events("task:x")
            self.assertEqual([e["kind"] for e in events], ["charge_call", "settle_call"])
            self.assertEqual(events[0]["deltas"], {"calls": 1, "reads": 0, "cost": 500, "tokens": 1000})
            self.assertEqual(events[1]["deltas"], {"calls": 0, "reads": 0, "cost": -200, "tokens": -300})
            report = reconcile_budget(store, "task:x")
            self.assertTrue(report["match"], report)
            self.assertEqual(report["replayed"],
                             {"calls": 1, "reads": 0, "cost": 300, "tokens": 700})

    def test_replay_matches_counters_and_survives_reopen(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            store, budget = _budget(root)
            budget.charge_call(tokens=1000, cost_microusd=500)
            budget.settle_call(reserved_tokens=1000, reserved_cost_microusd=500,
                               actual_tokens=1200, actual_cost_microusd=700)
            budget.charge_read()
            store.close()

            reopened = TaskStore(root / "task.sqlite")
            report = reconcile_budget(reopened, "task:x")
            self.assertTrue(report["match"], report)
            self.assertEqual(report["replayed"],
                             {"calls": 1, "reads": 1, "cost": 700, "tokens": 1200})
            reopened.verify_budget_ledger("task:x")

    def test_a_new_scope_gets_a_complete_zero_baseline(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store, budget = _budget(pathlib.Path(tmp))
            budget.charge_read()
            baseline = store.budget_baseline("task:x")
            self.assertIsNotNone(baseline)
            self.assertTrue(baseline["complete"])
            self.assertEqual(baseline["counters"],
                             {"calls": 0, "reads": 0, "cost": 0, "tokens": 0})

    def test_legacy_usage_gets_an_incomplete_baseline_but_still_reconciles(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store, budget = _budget(pathlib.Path(tmp))
            store.budget_add("task:x", calls=3, tokens=900, cost=400)  # pre-ledger usage
            budget.charge_read()
            baseline = store.budget_baseline("task:x")
            self.assertFalse(baseline["complete"], "基线之前的历史不可重建")
            self.assertEqual(baseline["counters"]["tokens"], 900)
            report = reconcile_budget(store, "task:x")
            self.assertTrue(report["match"], report)
            self.assertFalse(report["baseline_complete"])
            self.assertEqual(report["counter"]["calls"], 3)

    def test_counter_changed_outside_the_ledger_is_reported(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store, budget = _budget(pathlib.Path(tmp))
            budget.charge_read()
            store.budget_add("task:x", calls=5)  # bypasses the ledger on purpose
            report = reconcile_budget(store, "task:x")
            self.assertFalse(report["match"])
            self.assertEqual(report["mismatched"]["calls"]["replayed"], 0)
            self.assertEqual(report["mismatched"]["calls"]["counter"], 5)

    def test_tampering_with_a_row_is_detected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store, budget = _budget(pathlib.Path(tmp))
            budget.charge_read()
            store._conn.execute(
                "UPDATE budget_event SET deltas=? WHERE scope=? AND seq=1",
                ('{"calls": 0, "reads": 99, "cost": 0, "tokens": 0}', "task:x"),
            )
            with self.assertRaises(AgentError) as error:
                store.verify_budget_ledger("task:x")
            self.assertEqual(error.exception.code, "BUDGET_LEDGER_TAMPERED")


class CrashWindowTests(unittest.TestCase):
    """A reservation survives a crash; a settlement does not get applied twice."""

    def test_charge_survives_reopen_without_a_settlement(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            store, budget = _budget(root)
            budget.charge_call(tokens=1000, cost_microusd=500, operation_id="c-crash")
            store.close()  # the process dies here, before any response

            reopened = TaskStore(root / "task.sqlite")
            row = reopened.budget_row("task:x")
            self.assertEqual((row["calls_used"], row["tokens_used"]), (1, 1000),
                             "未知结果的预留保留，不退款")
            report = reconcile_budget(reopened, "task:x")
            self.assertTrue(report["match"], report)
            self.assertEqual([e["kind"] for e in reopened.budget_events("task:x")],
                             ["charge_call"])

    def test_settlement_survives_reopen_and_is_not_applied_again(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            store, budget = _budget(root)
            budget.charge_call(tokens=1000, cost_microusd=500, operation_id="c-1")
            budget.settle_call(reserved_tokens=1000, reserved_cost_microusd=500,
                               actual_tokens=800, actual_cost_microusd=400,
                               operation_id="s-1")
            store.close()

            reopened = TaskStore(root / "task.sqlite")
            row = reopened.budget_row("task:x")
            self.assertEqual((row["tokens_used"], row["cost_used"]), (800, 400))
            with self.assertRaises(AgentError) as error:
                reopened.budget_event_append(
                    "task:x", op_id="s-1", kind="settle_call",
                    deltas={"cost": -100, "tokens": -200},
                )
            self.assertEqual(error.exception.code, "BUDGET_EVENT_CONFLICT")
            row = reopened.budget_row("task:x")
            self.assertEqual((row["tokens_used"], row["cost_used"]), (800, 400),
                             "重放同一结算不得再次生效")


class ProcessCrashTests(unittest.TestCase):
    """A real SIGKILL, not a simulated exception."""

    FIXTURE = ROOT / "tests" / "fixtures" / "budget_crash_child.py"

    def _crash(self, root: pathlib.Path, mode: str) -> None:
        completed = subprocess.run(
            [sys.executable, str(self.FIXTURE), str(root / "task.sqlite"), mode],
            capture_output=True, text=True, timeout=60,
        )
        self.assertEqual(completed.returncode, -9, completed.stderr)

    def test_reservation_survives_a_kill_before_any_response(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            self._crash(root, "charged")
            store = TaskStore(root / "task.sqlite")
            row = store.budget_row("task:x")
            self.assertEqual((row["calls_used"], row["tokens_used"], row["cost_used"]),
                             (1, 1000, 500))
            self.assertEqual([e["kind"] for e in store.budget_events("task:x")],
                             ["charge_call"])
            self.assertTrue(reconcile_budget(store, "task:x")["match"])

    def test_settlement_survives_a_kill_after_it(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            self._crash(root, "settled")
            store = TaskStore(root / "task.sqlite")
            row = store.budget_row("task:x")
            self.assertEqual((row["tokens_used"], row["cost_used"]), (800, 400))
            self.assertEqual([e["kind"] for e in store.budget_events("task:x")],
                             ["charge_call", "settle_call"])
            store.verify_budget_ledger("task:x")
            self.assertTrue(reconcile_budget(store, "task:x")["match"])


class ProviderRequestTests(unittest.TestCase):
    def test_started_without_finished_is_unknown(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store, budget = _budget(pathlib.Path(tmp))
            budget.record_provider_request(
                request_id="pr-1", phase="started", model_call_id="mc-1",
                provider="fake", model="m",
            )
            open_requests = open_provider_requests(store, "task:x")
            self.assertEqual(len(open_requests), 1)
            self.assertEqual(open_requests[0]["status"], "unknown")
            self.assertEqual(open_requests[0]["model_call_id"], "mc-1")

            budget.record_provider_request(
                request_id="pr-1", phase="finished", model_call_id="mc-1",
                outcome="ok", provider="fake", model="m",
            )
            self.assertEqual(open_provider_requests(store, "task:x"), [])
            # Transport attempts never move counters.
            self.assertEqual(store.budget_row("task:x")["calls_used"], 0)

    def test_repeated_attempt_event_is_idempotent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store, budget = _budget(pathlib.Path(tmp))
            for _ in range(2):
                budget.record_provider_request(
                    request_id="pr-1", phase="started", model_call_id="mc-1",
                    provider="fake", model="m",
                )
            self.assertEqual(len(store.budget_events("task:x")), 1)


class _FakeProvider:
    """A provider with no HTTP at all: only the harness's budget path runs."""

    name = "fake"
    model = "fake-1"

    def __init__(self) -> None:
        self.calls = 0

    def propose(self, context):  # noqa: ANN001 - protocol shape
        self.calls += 1
        return Proposal(
            plan={"version": PLAN_VERSION, "steps": [
                {"id": "step-1", "tool": "ls_workspace", "arguments": {}},
            ]},
            provider=self.name, model=self.model,
            tokens=40, cost_microusd=7,
        )


class WorkLinkageTests(unittest.TestCase):
    def test_each_logical_call_has_its_own_id_and_ledger_rows(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = TaskStore(pathlib.Path(tmp) / "task.sqlite")
            harness = Harness(
                store=store, registry=ToolRegistry([]), provider=_FakeProvider(),
                world=None, limits=LIMITS, receipts=ReceiptStore(store),
            )
            task = harness.create(
                task_id="task-w", objective="work", principal="test",
                binding={}, allowed_tools=[], grant={},
            )
            task, first = harness.propose(task, {"round": 1, "state": {}})
            self.assertIsNotNone(first)
            task, second = harness.propose(task, {"round": 2, "state": {}})
            self.assertIsNotNone(second)

            started = [event["payload"]["detail"] for event in store.events("task-w")
                       if event["type"] == "model_started"]
            self.assertEqual(len(started), 2)
            ids = [detail.get("model_call_id") for detail in started]
            self.assertTrue(all(ids))
            self.assertNotEqual(ids[0], ids[1], "应用层重发必须拥有新的 model_call_id")

            charges = [e for e in store.budget_events("task:task-w") if e["kind"] == "charge_call"]
            settles = [e for e in store.budget_events("task:task-w") if e["kind"] == "settle_call"]
            self.assertEqual([e["model_call_id"] for e in charges], ids)
            self.assertEqual([e["model_call_id"] for e in settles], ids)
            report = reconcile_budget(store, "task:task-w")
            self.assertTrue(report["match"], report)
            self.assertEqual(report["replayed"]["calls"], 2)


if __name__ == "__main__":
    unittest.main()