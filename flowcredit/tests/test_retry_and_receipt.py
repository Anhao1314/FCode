"""REFORM-01B-2R: retry cost exposure, and the Receipt↔settlement crash window.

Part 1 asks what the ledger says when the first transport attempt is UNKNOWN and
the second answers with full usage: does the unknown attempt get zeroed, and does
the settlement release *all* unknown budget?

Part 2 reproduces the real window: the receipt is issued, then the process dies
before the settlement. It measures whether a reader can tell that a call was
charged-but-never-settled, and what a restart does about it.

Nothing calls a real provider. Transport tests use loopback only; the crash test
uses a child process that SIGKILLs itself.
"""

from __future__ import annotations

import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from flowagent.core.receipts import ReceiptStore  # noqa: E402
from flowagent.core.store import TaskStore  # noqa: E402
from flowagent.runtime.budget import (  # noqa: E402
    Budget,
    BudgetLimits,
    classify_usage,
    open_provider_requests,
    reconcile_budget,
)

LIMITS = BudgetLimits(10, 10, 100_000, 100_000)
RESERVE_TOKENS = 1000
RESERVE_COST = 500


class RetryExposureTests(unittest.TestCase):
    def test_an_unknown_attempt_is_not_zeroed_by_a_later_success(self) -> None:
        """Attempt 1 unknown, attempt 2 answers. The ledger must show both.

        The successful usage explains attempt 2 only. Attempt 1's consumption is
        unknowable, so it stays open (`open_provider_requests`) even after the
        call settles — and the call's reservation is replaced by the *known*
        usage, meaning the unknown attempt's cost is not covered by any reserve.
        """
        with tempfile.TemporaryDirectory() as tmp:
            store = TaskStore(pathlib.Path(tmp) / "t.sqlite")
            budget = Budget(store, "task:t", LIMITS)
            budget.charge_call(tokens=RESERVE_TOKENS, cost_microusd=RESERVE_COST,
                               model_call_id="mc-1")

            # attempt 1: dispatched, never answered
            budget.record_provider_request(request_id="pr-1", phase="started",
                                           model_call_id="mc-1", attempt=1,
                                           provider="fake", model="m")
            # attempt 2: answered
            budget.record_provider_request(request_id="pr-2", phase="started",
                                           model_call_id="mc-1", attempt=2,
                                           provider="fake", model="m")
            budget.record_provider_request(request_id="pr-2", phase="finished",
                                           model_call_id="mc-1", attempt=2,
                                           outcome="ok", http_status=200,
                                           provider="fake", model="m")

            settlement = budget.settle_usage(
                classify_usage({"total_tokens": 700, "cost_microusd": 300}),
                reserved_tokens=RESERVE_TOKENS,
                reserved_cost_microusd=RESERVE_COST, model_call_id="mc-1",
            )

            # The known attempt settles to its reported numbers...
            self.assertEqual(settlement.known_tokens, 700)
            self.assertEqual(settlement.retained_cost_microusd, 0)
            row = store.budget_row("task:t")
            self.assertEqual((row["tokens_used"], row["cost_used"]), (700, 300))

            # ...but the unanswered attempt is still an open, unknown request.
            unfinished = open_provider_requests(store, "task:t")
            self.assertEqual([item["request_id"] for item in unfinished], ["pr-1"])
            self.assertEqual(unfinished[0]["status"], "unknown")

            # And nothing in the ledger claims attempt 1 was free.
            finished = [e for e in store.budget_events("task:t")
                        if e["kind"] == "provider_request"
                        and e["meta"]["phase"] == "finished"]
            self.assertEqual([e["meta"]["outcome"] for e in finished], ["ok"])
            self.assertTrue(reconcile_budget(store, "task:t")["match"])

    def test_a_known_overrun_leaves_no_release_for_the_unknown_attempt(self) -> None:
        """Partial usage above the reserve: the reserve cannot cover it either.

        This is the documented exposure: the reservation is a single-call
        estimate, and an overrun consumes budget the unknown attempt never had.
        """
        with tempfile.TemporaryDirectory() as tmp:
            store = TaskStore(pathlib.Path(tmp) / "t.sqlite")
            budget = Budget(store, "task:t", LIMITS)
            budget.charge_call(tokens=RESERVE_TOKENS, cost_microusd=RESERVE_COST)
            settlement = budget.settle_usage(
                classify_usage({"prompt_tokens": 3000}),  # partial, well above reserve
                reserved_tokens=RESERVE_TOKENS,
                reserved_cost_microusd=RESERVE_COST,
            )
            self.assertEqual(settlement.status, "partial")
            self.assertIsNone(settlement.known_tokens,
                              "只有 prompt 一半时不得推断总量")
            # REFORM-01B-2C changed this: a proven lower bound (3000 input
            # tokens) must be occupied, not hidden behind the 1000 reserve.
            # The unknown *total* still is not claimed.
            self.assertEqual(settlement.token_delta, 3000 - RESERVE_TOKENS)
            row = store.budget_row("task:t")
            self.assertEqual(row["tokens_used"], 3000,
                             "账面占用不得低于已知下界")
            self.assertEqual(row["cost_used"], RESERVE_COST,
                             "未知成本仍保留预留")

    def test_usage_above_reserve_is_booked_in_full(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = TaskStore(pathlib.Path(tmp) / "t.sqlite")
            budget = Budget(store, "task:t", LIMITS)
            budget.charge_call(tokens=RESERVE_TOKENS, cost_microusd=RESERVE_COST)
            budget.settle_usage(
                classify_usage({"total_tokens": 9000, "cost_microusd": 4000}),
                reserved_tokens=RESERVE_TOKENS,
                reserved_cost_microusd=RESERVE_COST,
            )
            row = store.budget_row("task:t")
            self.assertEqual((row["tokens_used"], row["cost_used"]), (9000, 4000),
                             "超过预留的真实用量必须如实入账")


class ReceiptWindowTests(unittest.TestCase):
    """What a reader can tell when a receipt exists but no settlement does."""

    FIXTURE = ROOT / "tests" / "fixtures" / "receipt_window_child.py"

    def test_a_crashed_settlement_is_visible_from_the_ledger(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            completed = subprocess.run(
                [sys.executable, str(self.FIXTURE), str(root / "t.sqlite")],
                capture_output=True, text=True, timeout=60,
            )
            self.assertEqual(completed.returncode, -9, completed.stderr)

            store = TaskStore(root / "t.sqlite")
            receipts = ReceiptStore(store)

            # The receipt exists: a signed record of the call's intent + usage.
            self.assertEqual(receipts.count(), 1)
            payload = receipts.load(
                json.loads((root / "ref.json").read_text(encoding="utf-8"))["ref"]
            )
            self.assertIn("usage", payload)

            # The settlement never happened: the charge is the only budget row.
            kinds = [e["kind"] for e in store.budget_events("task:t")]
            self.assertEqual(kinds, ["charge_call"])
            row = store.budget_row("task:t")
            self.assertEqual((row["tokens_used"], row["cost_used"]),
                             (RESERVE_TOKENS, RESERVE_COST),
                             "崩溃后预留保留，不退款")

            # And the gap is detectable without any new mechanism: a charge with
            # no settlement, plus a receipt for the same call.
            settle_events = [e for e in store.budget_events("task:t")
                             if e["kind"] == "settle_call"]
            self.assertEqual(settle_events, [])
            self.assertTrue(reconcile_budget(store, "task:t")["match"],
                            "重放仍与计数器一致——缺的是结算，不是账本")


if __name__ == "__main__":
    unittest.main()