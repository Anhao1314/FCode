"""REFORM-01B-4 R1: one family authority for parent and children.

The 01B-4 tests proved grants were atomic and children were bounded, but the
parent's own ``Budget`` did not see the family grants. This suite pins the
missing invariant:

    parent own commitment + child grants <= effective family ceiling

at every entry: model call, tool read, provider retry, concurrent grant,
extension, restart, and the real Harness proposal path.
"""

from __future__ import annotations

import pathlib
import sys
import tempfile
import threading
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "viewer"))

from flowagent.core.contracts import AgentError  # noqa: E402
from flowagent.core.receipts import ReceiptStore  # noqa: E402
from flowagent.core.store import TaskStore  # noqa: E402
from flowagent.runtime.budget import (  # noqa: E402
    FAMILY_BUDGET_EXCEEDED,
    USAGE_PRESENT,
    Budget,
    BudgetLimits,
    UsageFacts,
    reconcile_budget,
)
from flowagent.runtime.harness import Harness  # noqa: E402
from flowagent.tools.registry import ToolRegistry  # noqa: E402

LIMITS = BudgetLimits(5, 5, 1000, 1000)


class _CountingProvider:
    def __init__(self) -> None:
        self.calls = 0

    def propose(self, _context):  # noqa: ANN001, ANN201
        self.calls += 1
        return None


class FamilyAuthorityTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.db = pathlib.Path(self._tmp.name) / "task.sqlite"
        self.store = TaskStore(self.db)
        self.addCleanup(self.store.close)
        self.parent = Budget(
            self.store, "task:task-p", LIMITS, family_scope="family:run-p")
        self.family = Budget(self.store, "family:run-p", LIMITS)

    def _grant_all(self) -> None:
        self.family.reserve_grants([{
            "grant_id": "c1", "child_run_id": "run-c1",
            "calls": 5, "reads": 5, "cost_microusd": 1000, "tokens": 1000,
        }], base_scope="task:task-p")

    def _assert_refused(self, fn, *, stage: str = "family_commitment") -> AgentError:
        with self.assertRaises(AgentError) as raised:
            fn()
        self.assertEqual(raised.exception.code, FAMILY_BUDGET_EXCEEDED)
        self.assertEqual(raised.exception.details.get("stage"), stage)
        return raised.exception

    # ---------------------------------------------------------------- order A
    def test_parent_use_then_grant_then_parent_use(self) -> None:
        self.parent.charge_call(tokens=100, cost_microusd=100, model_call_id="mc-1")
        self.parent.charge_call(tokens=100, cost_microusd=100, model_call_id="mc-2")
        self.parent.charge_read(tool_call_id="tc-1")
        self.parent.charge_read(tool_call_id="tc-2")
        self.family.reserve_grants([{
            "grant_id": "c1", "child_run_id": "run-c1",
            "calls": 3, "reads": 3, "cost_microusd": 800, "tokens": 800,
        }], base_scope="task:task-p")
        self._assert_refused(
            lambda: self.parent.charge_call(tokens=1, cost_microusd=1))
        self._assert_refused(lambda: self.parent.charge_read())
        self._assert_refused(
            lambda: self.parent.reserve_provider_request(
                request_id="pr-2", tokens=1, cost_microusd=1))
        parent = self.parent.snapshot()
        self.assertEqual(parent["calls_used"], 2)
        self.assertEqual(parent["tokens_used"], 200)
        self.assertEqual(parent["family"]["remaining"], {
            "calls": 0, "reads": 0, "cost_microusd": 0, "tokens": 0,
        })

    # ---------------------------------------------------------------- order B
    def test_grant_then_parent_use_is_refused(self) -> None:
        self._grant_all()
        self._assert_refused(
            lambda: self.parent.charge_call(tokens=200, cost_microusd=200))
        self._assert_refused(lambda: self.parent.charge_read())
        self._assert_refused(
            lambda: self.parent.reserve_provider_request(
                request_id="pr-1", tokens=200, cost_microusd=200))
        self.assertEqual(self.store.budget_row("task:task-p"), {
            "calls_used": 0, "reads_used": 0,
            "cost_used": 0, "tokens_used": 0,
        })
        self.assertEqual(self.store.budget_row("family:run-p"), {
            "calls_used": 5, "reads_used": 5,
            "cost_used": 1000, "tokens_used": 1000,
        })

    # ---------------------------------------------------------------- race
    def test_concurrent_parent_charge_and_grant_never_exceed(self) -> None:
        other = TaskStore(self.db)
        self.addCleanup(other.close)
        parent = Budget(
            self.store, "task:task-p", LIMITS, family_scope="family:run-p")
        family = Budget(other, "family:run-p", LIMITS)
        barrier = threading.Barrier(2)
        outcomes: list[str] = []

        def charge() -> None:
            barrier.wait(timeout=5)
            try:
                parent.charge_call(tokens=1000, cost_microusd=1000)
                outcomes.append("charge")
            except AgentError as error:
                outcomes.append(error.code)

        def grant() -> None:
            barrier.wait(timeout=5)
            try:
                family.reserve_grants([{
                    "grant_id": "c1", "child_run_id": "run-c1",
                    "calls": 1, "reads": 1,
                    "cost_microusd": 1, "tokens": 1,
                }], base_scope="task:task-p")
                outcomes.append("grant")
            except AgentError as error:
                outcomes.append(error.code)

        threads = [threading.Thread(target=charge), threading.Thread(target=grant)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)
        self.assertEqual(len(outcomes), 2, outcomes)
        self.assertEqual(
            sum(item in ("charge", "grant") for item in outcomes), 1,
            f"只能有一方消耗同一份额度：{outcomes}",
        )
        parent_row = self.store.budget_row("task:task-p")
        family_row = self.store.budget_row("family:run-p")
        self.assertLessEqual(parent_row["calls_used"] + family_row["calls_used"], 5)
        self.assertLessEqual(parent_row["reads_used"] + family_row["reads_used"], 5)
        self.assertLessEqual(
            parent_row["cost_used"] + family_row["cost_used"], 1000)
        self.assertLessEqual(
            parent_row["tokens_used"] + family_row["tokens_used"], 1000)

    # ------------------------------------------------------------ extension
    def test_extension_moves_the_ceiling_but_guard_still_holds(self) -> None:
        self.family.reserve_grants([{
            "grant_id": "c1", "child_run_id": "run-c1",
            "calls": 5, "reads": 5, "cost_microusd": 500, "tokens": 500,
        }], base_scope="task:task-p")
        extended = Budget(
            self.store, "task:task-p", BudgetLimits(10, 10, 2000, 2000),
            family_scope="family:run-p",
        )
        extended.charge_call(tokens=400, cost_microusd=400)
        extended.charge_read()
        self._assert_refused(
            lambda: extended.charge_call(tokens=1200, cost_microusd=1200))
        self.assertEqual(
            extended.snapshot()["family"]["remaining"]["tokens"], 1100)

    # -------------------------------------------------------------- restart
    def test_restart_does_not_create_new_capacity(self) -> None:
        self._grant_all()
        self.store.close()
        reopened = TaskStore(self.db)
        self.addCleanup(reopened.close)
        parent = Budget(
            reopened, "task:task-p", LIMITS, family_scope="family:run-p")
        self._assert_refused(
            lambda: parent.charge_call(tokens=1, cost_microusd=1))
        self.assertEqual(parent.snapshot()["family"]["remaining"], {
            "calls": 0, "reads": 0, "cost_microusd": 0, "tokens": 0,
        })
        # Replaying the same grant is a duplicate, not fresh capacity.
        family = Budget(reopened, "family:run-p", LIMITS)
        duplicate = family.reserve_grants([{
            "grant_id": "c1", "child_run_id": "run-c1",
            "calls": 5, "reads": 5, "cost_microusd": 1000, "tokens": 1000,
        }], base_scope="task:task-p")
        self.assertTrue(duplicate["grants"][0]["duplicate"])
        self.assertEqual(reopened.budget_row("family:run-p")["tokens_used"], 1000)

    def test_settlement_replay_is_idempotent_but_different_facts_conflict(self) -> None:
        self.parent.charge_call(
            tokens=100, cost_microusd=100, model_call_id="mc-1")
        facts = UsageFacts(
            USAGE_PRESENT, tokens=500, cost_microusd=500, source="provider")
        self.parent.settle_usage(
            facts, reserved_tokens=100, reserved_cost_microusd=100,
            model_call_id="mc-1", operation_id="settle-1",
        )
        settles = [event for event in self.store.budget_events("task:task-p")
                   if event["kind"] == "settle_call"]
        self.assertEqual(len(settles), 1)
        self.parent.charge_call(
            tokens=1, cost_microusd=1, model_call_id="mc-2")
        row = self.store.budget_row("task:task-p")
        # Same operation, same facts, after the counters moved: a legal replay.
        self.parent.settle_usage(
            facts, reserved_tokens=100, reserved_cost_microusd=100,
            model_call_id="mc-1", operation_id="settle-1",
        )
        self.assertEqual(self.store.budget_row("task:task-p"), row)
        self.assertEqual(
            len([event for event in self.store.budget_events("task:task-p")
                 if event["kind"] == "settle_call"]), 1)
        # Same operation, different facts: a real conflict.
        with self.assertRaises(AgentError) as conflict:
            self.parent.settle_usage(
                UsageFacts(USAGE_PRESENT, tokens=600, cost_microusd=600,
                           source="provider"),
                reserved_tokens=100, reserved_cost_microusd=100,
                model_call_id="mc-1", operation_id="settle-1",
            )
        self.assertEqual(conflict.exception.code, "BUDGET_EVENT_CONFLICT")

    def test_settlement_overrun_is_honest_and_blocks_future_charges(self) -> None:
        self.parent.charge_call(tokens=100, cost_microusd=100, model_call_id="mc-1")
        self.family.reserve_grants([{
            "grant_id": "c1", "child_run_id": "run-c1",
            "calls": 0, "reads": 0, "cost_microusd": 900, "tokens": 900,
        }], base_scope="task:task-p")
        self.parent.settle_usage(
            UsageFacts(USAGE_PRESENT, tokens=500, cost_microusd=500,
                       source="provider"),
            reserved_tokens=100, reserved_cost_microusd=100,
            model_call_id="mc-1",
        )
        settle = [event for event in self.store.budget_events("task:task-p")
                  if event["kind"] == "settle_call"][-1]
        self.assertEqual(
            settle["meta"]["family_overcommit"],
            {"tokens": 400, "cost_microusd": 400},
        )
        self._assert_refused(
            lambda: self.parent.charge_call(tokens=1, cost_microusd=1),
            stage="family_overcommit",
        )
        with self.assertRaises(AgentError) as read_blocked:
            self.parent.charge_read()
        self.assertEqual(read_blocked.exception.code, FAMILY_BUDGET_EXCEEDED)
        self.assertEqual(
            read_blocked.exception.details.get("stage"), "family_overcommit")
        self.assertIn(
            "tokens", read_blocked.exception.details.get("overcommit", {}))

    def test_ledger_replay_matches_both_scopes(self) -> None:
        self.parent.charge_call(tokens=100, cost_microusd=100)
        self.family.reserve_grants([{
            "grant_id": "c1", "child_run_id": "run-c1",
            "calls": 4, "reads": 5, "cost_microusd": 900, "tokens": 900,
        }], base_scope="task:task-p")
        self.assertTrue(reconcile_budget(self.store, "task:task-p")["match"])
        self.assertTrue(reconcile_budget(self.store, "family:run-p")["match"])
        self.assertEqual(
            self.store.verify_budget_ledger("task:task-p"), 1)
        self.assertEqual(
            self.store.verify_budget_ledger("family:run-p"), 1)

    # --------------------------------------------------- production harness
    def test_harness_proposal_is_refused_before_provider_dispatch(self) -> None:
        provider = _CountingProvider()
        harness = Harness(
            store=self.store,
            registry=ToolRegistry([]),
            provider=provider,
            world=None,
            limits=LIMITS,
            receipts=ReceiptStore(self.store),
            family_scope="family:run-p",
        )
        task = harness.create(
            task_id="task-p", objective="parent",
            principal="console-operator", binding={},
            allowed_tools=[], grant={},
        )
        self._grant_all()
        with self.assertRaises(AgentError) as raised:
            harness.propose(task, {"round": 1, "state": {}})
        self.assertEqual(raised.exception.code, FAMILY_BUDGET_EXCEEDED)
        self.assertEqual(provider.calls, 0, "拒绝必须发生在 Provider 之前")

    def test_child_runs_have_no_family_guard(self) -> None:
        from console_run_driver import family_scope_for, budget_channel_enabled
        self.assertEqual(
            family_scope_for("run-parent", {}), "family:run-parent")
        self.assertEqual(
            family_scope_for("run-child", {"parent_run_id": "run-parent"}), "")
        self.assertFalse(budget_channel_enabled(
            True, {"parent_run_id": "run-parent"}))


if __name__ == "__main__":
    unittest.main()
