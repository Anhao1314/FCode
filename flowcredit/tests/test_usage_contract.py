"""REFORM-01B-2: the usage contract itself, plus the edge cases.

Covers the classification table, illegal blocks, the idempotency/conflict rules
on settlement, a real SIGKILL after settlement, and the guarantee that a
provider-stated cost is never overwritten by a local derivation.
"""

from __future__ import annotations

import pathlib
import subprocess
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from flowagent.core.contracts import AgentError  # noqa: E402
from flowagent.core.store import TaskStore  # noqa: E402
from flowagent.runtime.budget import (  # noqa: E402
    Budget,
    BudgetLimits,
    UsageFacts,
    classify_usage,
    reconcile_budget,
)

LIMITS = BudgetLimits(10, 10, 100_000, 100_000)


def _budget(root: pathlib.Path) -> tuple[TaskStore, Budget]:
    store = TaskStore(root / "t.sqlite")
    return store, Budget(store, "task:x", LIMITS)


class ClassificationTests(unittest.TestCase):
    def test_complete_block_is_present(self) -> None:
        facts = classify_usage({"prompt_tokens": 10, "completion_tokens": 5,
                                "total_tokens": 15, "cost_microusd": 7})
        self.assertEqual(facts.status, "present")
        self.assertEqual((facts.tokens, facts.cost_microusd), (15, 7))

    def test_reported_zero_is_present_not_missing(self) -> None:
        facts = classify_usage({"total_tokens": 0, "cost_microusd": 0})
        self.assertEqual(facts.status, "present")
        self.assertEqual((facts.tokens, facts.cost_microusd), (0, 0))

    def test_no_block_is_missing(self) -> None:
        self.assertEqual(classify_usage(None).status, "missing")
        self.assertEqual(classify_usage({}).status, "missing")

    def test_half_a_split_is_partial(self) -> None:
        facts = classify_usage({"prompt_tokens": 40})
        self.assertEqual(facts.status, "partial")
        self.assertIsNone(facts.tokens, "只有一半拆分时不得推断总量")

    def test_full_split_without_cost_is_partial(self) -> None:
        facts = classify_usage({"prompt_tokens": 4, "completion_tokens": 6})
        self.assertEqual(facts.status, "partial")
        self.assertEqual(facts.tokens, 10, "可推导的总量仍然是已知事实")
        self.assertIsNone(facts.cost_microusd)

    def test_tokens_without_a_price_basis_stay_partial(self) -> None:
        facts = classify_usage({"total_tokens": 100})
        self.assertEqual(facts.status, "partial")
        self.assertEqual(facts.tokens, 100)
        self.assertIsNone(facts.cost_microusd)

    def test_a_cost_without_tokens_is_partial(self) -> None:
        facts = classify_usage({"cost_microusd": 5})
        self.assertEqual(facts.status, "partial")
        self.assertIsNone(facts.tokens)
        self.assertEqual(facts.cost_microusd, 5)

    def test_negative_and_malformed_values_are_invalid(self) -> None:
        for bad in ({"total_tokens": -1}, {"prompt_tokens": "abc"},
                    {"completion_tokens": True}, {"total_tokens": 4.5},
                    {"prompt_tokens": 5, "completion_tokens": 5, "total_tokens": 3}):
            with self.subTest(bad=bad):
                self.assertEqual(classify_usage(bad).status, "invalid", bad)

    def test_non_finite_is_invalid(self) -> None:
        for value in (float("inf"), float("nan")):
            with self.subTest(value=value):
                self.assertEqual(classify_usage({"total_tokens": value}).status,
                                 "invalid")

    def test_a_non_mapping_block_is_invalid(self) -> None:
        self.assertEqual(classify_usage(["tokens"]).status, "invalid")


class SettlementRuleTests(unittest.TestCase):
    def test_invalid_usage_is_refused_and_moves_nothing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store, budget = _budget(pathlib.Path(tmp))
            budget.charge_call(tokens=1000, cost_microusd=500)
            with self.assertRaises(AgentError) as error:
                budget.settle_usage(classify_usage({"total_tokens": -5}),
                                    reserved_tokens=1000, reserved_cost_microusd=500)
            self.assertEqual(error.exception.code, "PROVIDER_USAGE_INVALID")
            row = store.budget_row("task:x")
            self.assertEqual((row["tokens_used"], row["cost_used"]), (1000, 500),
                             "非法用量不得改动账本")

    def test_settlement_is_idempotent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store, budget = _budget(pathlib.Path(tmp))
            budget.charge_call(tokens=1000, cost_microusd=500)
            facts = classify_usage({"total_tokens": 700, "cost_microusd": 300})
            kwargs = dict(reserved_tokens=1000, reserved_cost_microusd=500,
                          operation_id="s-1")
            budget.settle_usage(facts, **kwargs)
            budget.settle_usage(facts, **kwargs)
            row = store.budget_row("task:x")
            self.assertEqual((row["tokens_used"], row["cost_used"]), (700, 300))

    def test_a_conflicting_settlement_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store, budget = _budget(pathlib.Path(tmp))
            budget.charge_call(tokens=1000, cost_microusd=500)
            budget.settle_usage(classify_usage({"total_tokens": 700, "cost_microusd": 300}),
                                reserved_tokens=1000, reserved_cost_microusd=500,
                                operation_id="s-1")
            with self.assertRaises(AgentError) as error:
                budget.settle_usage(
                    classify_usage({"total_tokens": 800, "cost_microusd": 400}),
                    reserved_tokens=1000, reserved_cost_microusd=500,
                    operation_id="s-1",
                )
            self.assertEqual(error.exception.code, "BUDGET_EVENT_CONFLICT")
            row = store.budget_row("task:x")
            self.assertEqual((row["tokens_used"], row["cost_used"]), (700, 300))

    def test_the_ledger_records_what_was_known_and_what_was_kept(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store, budget = _budget(pathlib.Path(tmp))
            budget.charge_call(tokens=1000, cost_microusd=500)
            budget.settle_usage(classify_usage({"total_tokens": 400}),
                                reserved_tokens=1000, reserved_cost_microusd=500,
                                model_call_id="mc-1")
            settle = [e for e in store.budget_events("task:x")
                      if e["kind"] == "settle_call"][0]
            meta = settle["meta"]
            self.assertEqual(meta["usage_status"], "partial")
            self.assertEqual(meta["known_tokens"], 400)
            self.assertIsNone(meta["known_cost_microusd"])
            self.assertEqual(meta["retained_cost_microusd"], 500)
            self.assertEqual(meta["reserved_tokens"], 1000)
            self.assertEqual(settle["model_call_id"], "mc-1")
            self.assertTrue(reconcile_budget(store, "task:x")["match"])

    def test_a_missing_block_keeps_both_dimensions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store, budget = _budget(pathlib.Path(tmp))
            budget.charge_call(tokens=1000, cost_microusd=500)
            settlement = budget.settle_usage(
                classify_usage(None),
                reserved_tokens=1000, reserved_cost_microusd=500,
            )
            self.assertEqual(settlement.retained_tokens, 1000)
            self.assertEqual(settlement.retained_cost_microusd, 500)
            self.assertEqual(settlement.token_delta, 0)
            row = store.budget_row("task:x")
            self.assertEqual((row["tokens_used"], row["cost_used"]), (1000, 500),
                             "未知不得归零")


class CrashTests(unittest.TestCase):
    FIXTURE = ROOT / "tests" / "fixtures" / "usage_crash_child.py"

    def test_settlement_survives_a_kill(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            completed = subprocess.run(
                [sys.executable, str(self.FIXTURE), str(root / "t.sqlite")],
                capture_output=True, text=True, timeout=60,
            )
            self.assertEqual(completed.returncode, -9, completed.stderr)
            store = TaskStore(root / "t.sqlite")
            row = store.budget_row("task:x")
            self.assertEqual((row["tokens_used"], row["cost_used"]), (700, 300))
            kinds = [e["kind"] for e in store.budget_events("task:x")]
            self.assertEqual(kinds, ["charge_call", "settle_call"])
            store.verify_budget_ledger("task:x")
            self.assertTrue(reconcile_budget(store, "task:x")["match"])


if __name__ == "__main__":
    unittest.main()