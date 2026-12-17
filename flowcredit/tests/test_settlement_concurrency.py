"""R1-A: settlement idempotency across independent SQLite connections.

The first R1-A fix compared the existing operation outside the write
transaction. Two writers could both see "absent", then one appended and the
other hit the dynamic family metadata mismatch. The lookup and comparison now
live inside the same BEGIN IMMEDIATE transaction as the append and counters.

The barrier is deliberately before ``settle_usage``: placing it inside the
transaction would deadlock a correct serialized implementation.
"""

from __future__ import annotations

import pathlib
import sys
import tempfile
import threading
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from flowagent.core.contracts import AgentError  # noqa: E402
from flowagent.core.store import TaskStore  # noqa: E402
from flowagent.runtime.budget import (  # noqa: E402
    USAGE_PRESENT,
    Budget,
    BudgetLimits,
    UsageFacts,
)

LIMITS = BudgetLimits(5, 5, 1000, 1000)


def _facts(tokens: int, cost: int) -> UsageFacts:
    return UsageFacts(USAGE_PRESENT, tokens=tokens, cost_microusd=cost,
                      source="provider")


class SettlementConcurrencyTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.db = pathlib.Path(self._tmp.name) / "task.sqlite"

    def _two(self) -> tuple[TaskStore, TaskStore, Budget, Budget]:
        first = TaskStore(self.db)
        second = TaskStore(self.db)
        self.addCleanup(first.close)
        self.addCleanup(second.close)
        a = Budget(first, "task:task-p", LIMITS, family_scope="family:p")
        b = Budget(second, "task:task-p", LIMITS, family_scope="family:p")
        a.charge_call(tokens=100, cost_microusd=100)
        return first, second, a, b

    def _race(self, a: Budget, b: Budget, facts_a, facts_b) -> list[str]:
        barrier = threading.Barrier(2)
        outcomes: list[str] = []

        def run(budget, facts) -> None:
            barrier.wait(timeout=5)
            try:
                budget.settle_usage(
                    facts, reserved_tokens=100, reserved_cost_microusd=100,
                    model_call_id="mc-1", operation_id="race-settle",
                )
                outcomes.append("OK")
            except AgentError as error:
                outcomes.append(error.code)

        threads = [
            threading.Thread(target=run, args=(a, facts_a)),
            threading.Thread(target=run, args=(b, facts_b)),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)
        self.assertFalse(any(thread.is_alive() for thread in threads))
        return outcomes

    def test_concurrent_same_facts_both_succeed_once(self) -> None:
        first, second, a, b = self._two()
        facts = _facts(500, 500)
        outcomes = self._race(a, b, facts, facts)
        self.assertEqual(outcomes, ["OK", "OK"])
        events = [event for event in first.budget_events("task:task-p")
                  if event["kind"] == "settle_call"]
        self.assertEqual(len(events), 1, "并发相同事实只能落一次账")
        self.assertEqual(first.budget_row("task:task-p")["tokens_used"], 500)
        self.assertEqual(first.budget_row("task:task-p")["cost_used"], 500)
        self.assertEqual(second.budget_row("task:task-p")["tokens_used"], 500)

    def test_concurrent_different_facts_one_conflict(self) -> None:
        first, _second, a, b = self._two()
        outcomes = self._race(a, b, _facts(500, 500), _facts(600, 600))
        self.assertEqual(sorted(outcomes), ["BUDGET_EVENT_CONFLICT", "OK"])
        events = [event for event in first.budget_events("task:task-p")
                  if event["kind"] == "settle_call"]
        self.assertEqual(len(events), 1)

    def test_zero_delta_settlement_replays(self) -> None:
        first, _second, a, _b = self._two()
        facts = _facts(100, 100)  # exactly the reservation: delta = 0
        a.settle_usage(
            facts, reserved_tokens=100, reserved_cost_microusd=100,
            model_call_id="mc-1", operation_id="zero-1",
        )
        before = first.budget_row("task:task-p")
        a.settle_usage(
            facts, reserved_tokens=100, reserved_cost_microusd=100,
            model_call_id="mc-1", operation_id="zero-1",
        )
        self.assertEqual(first.budget_row("task:task-p"), before)
        events = [event for event in first.budget_events("task:task-p")
                  if event["kind"] == "settle_call"]
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["deltas"]["tokens"], 0)

    def test_restart_settlement_replay(self) -> None:
        first, second, a, _b = self._two()
        facts = _facts(500, 500)
        a.settle_usage(
            facts, reserved_tokens=100, reserved_cost_microusd=100,
            model_call_id="mc-1", operation_id="restart-1",
        )
        first.close()
        second.close()
        reopened = TaskStore(self.db)
        self.addCleanup(reopened.close)
        budget = Budget(
            reopened, "task:task-p", LIMITS, family_scope="family:p")
        budget.settle_usage(
            facts, reserved_tokens=100, reserved_cost_microusd=100,
            model_call_id="mc-1", operation_id="restart-1",
        )
        self.assertEqual(reopened.budget_row("task:task-p")["tokens_used"], 500)
        events = [event for event in reopened.budget_events("task:task-p")
                  if event["kind"] == "settle_call"]
        self.assertEqual(len(events), 1)


if __name__ == "__main__":
    unittest.main()
