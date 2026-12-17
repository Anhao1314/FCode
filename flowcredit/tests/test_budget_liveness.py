"""SURGERY-05 C: budget-extension liveness without exempting real calls.

A model call that requests an extension is charged to the same envelope. The
historical 50% cap granted +1 call on a base-3 envelope, leaving remaining
calls unchanged forever: three approvals bought three request rounds and zero
net progress. The model-request path now guarantees net progress (up to 2
calls when requested and headroom allows) while preserving the 2× cumulative ceiling, the
immutable base, the operator/Chat 50% policy, and full call accounting.
"""

from __future__ import annotations

import pathlib
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "viewer"))

from flowagent.core.contracts import AgentError  # noqa: E402
from flowagent.core.store import TaskStore  # noqa: E402
from flowagent.runtime.budget import (  # noqa: E402
    Budget,
    BudgetLimits,
    plan_adjustment,
    plan_model_adjustment,
    reconcile_budget,
)
from flowagent.tools.general.budget import build_budget_extension_tool  # noqa: E402
from flowagent.tools.general.summaries import summarize_budget_extension  # noqa: E402
from console_budget_extension import BudgetChannel  # noqa: E402


def limits(calls=3, reads=30, cost=500_000, tokens=120_000):
    return BudgetLimits(calls, reads, cost, tokens)


class PlanModelAdjustmentTests(unittest.TestCase):
    def test_base_three_request_gets_two_calls_instead_of_one(self) -> None:
        base = limits(calls=3)
        old = plan_adjustment(base, base, delta={"calls": 6})
        self.assertEqual(old.granted["calls"], 1, "operator policy stays 50%")
        planned = plan_model_adjustment(base, base, delta={"calls": 6})
        self.assertEqual(planned.granted["calls"], 2)
        self.assertEqual(planned.after.max_calls, 5)
        self.assertLessEqual(planned.after.max_calls, 6, "cumulative 2x ceiling unchanged")
        self.assertTrue(planned.capped["calls"])
        self.assertFalse(planned.exhausted)
        small = plan_model_adjustment(base, base, delta={"calls": 1})
        self.assertEqual(small.granted["calls"], 0,
                         "a +1 request would be zero-net progress and is not granted")
        self.assertFalse(small.exhausted)

    def test_grant_never_exceeds_request_or_cumulative_cap(self):
        for n in range(1, 10):
            for used in range(n + 1):
                for requested in range(1, 12):
                    a = plan_model_adjustment(limits(n), limits(n + used), delta={"calls": requested})
                    self.assertLessEqual(a.granted["calls"], requested)
                    self.assertIn(a.granted["calls"], (0,) + tuple(range(2, requested + 1)))
                    self.assertEqual(a.after.max_calls, n + used + a.granted["calls"])
                    self.assertLessEqual(a.after.max_calls, 2 * n)

    def test_last_call_advice_respects_scope(self):
        from flowagent.runtime.loop import Loop
        from flowagent.runtime.graph_loop import GraphLoop
        h = SimpleNamespace(world=SimpleNamespace(budget_channel=object()),
                            budget=lambda task: SimpleNamespace(snapshot=lambda: {"calls_remaining": 1}),
                            registry={"report_blocked"})
        for engine in (Loop, GraphLoop):
            loop = engine.__new__(engine)
            loop.harness = h
            task = SimpleNamespace(allowed_tools=["write_file"],
                                   model_grant={"allowed_tools": ["report_blocked"]})
            tip = loop._round_budget(task)["advisory"]
            self.assertNotIn("report_blocked", tip)
            self.assertIn("当前", tip)
            task.allowed_tools.append("report_blocked")
            self.assertIn("report_blocked", loop._round_budget(task)["advisory"])
            task.model_grant["allowed_tools"] = []
            self.assertNotIn("report_blocked", loop._round_budget(task)["advisory"])

    def test_small_headroom_is_never_exceeded_or_wasted_on_plus_one(self) -> None:
        base = limits(calls=3)
        current = limits(calls=5)
        planned = plan_model_adjustment(base, current, delta={"calls": 10})
        self.assertEqual(planned.granted["calls"], 0)
        self.assertEqual(planned.after.max_calls, 5)
        self.assertTrue(planned.exhausted)

    def test_base_two_and_base_one_never_grant_zero_net_progress(self) -> None:
        two = plan_model_adjustment(limits(calls=2), limits(calls=2), delta={"calls": 10})
        self.assertEqual((two.granted["calls"], two.after.max_calls), (2, 4))
        one = plan_model_adjustment(limits(calls=1), limits(calls=1), delta={"calls": 1})
        self.assertEqual((one.granted["calls"], one.after.max_calls), (0, 1))
        self.assertTrue(one.exhausted)
        none = plan_model_adjustment(limits(calls=1), limits(calls=2), delta={"calls": 1})
        self.assertTrue(none.exhausted)

    def test_channel_refuses_plus_one_and_allows_plus_two(self) -> None:
        with self.assertRaises(AgentError) as raised:
            BudgetChannel(fake_driver(limits(calls=3))).request(
                reason="one more", extra_calls=1,
            )
        self.assertEqual(raised.exception.code, "BUDGET_EXTENSION_INVALID")
        result = BudgetChannel(fake_driver(limits(calls=3))).request(
            reason="two more", extra_calls=2,
        )
        self.assertEqual(result["extra_calls"], 2)
        self.assertEqual(result["after"]["max_calls"], 5)

    def test_non_call_dimensions_keep_the_50_percent_formula(self) -> None:
        base = limits(calls=12)
        planned = plan_model_adjustment(base, base, delta={
            "calls": 1000, "reads": 1000, "cost_microusd": 1_000_000, "tokens": 1_000_000,
        })
        self.assertEqual(planned.granted["calls"], 6)
        self.assertEqual(planned.granted["reads"], 15)
        self.assertEqual(planned.granted["cost_microusd"], 250_000)
        self.assertEqual(planned.granted["tokens"], 60_000)


def fake_driver(limit: BudgetLimits, *, approval: str = "off"):
    harness = SimpleNamespace(limits=limit)
    return SimpleNamespace(
        limits=limit, base_limits=limit, harness=harness,
        run=SimpleNamespace(approval=approval),
    )


class ModelExtensionLivenessTests(unittest.TestCase):
    def test_grant_breaks_the_request_call_treadmill_and_keeps_accounting(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = TaskStore(pathlib.Path(tmp) / "task.sqlite")
            base = limits(calls=3)
            budget = Budget(store, "task:t", base)
            # Two real model calls already happened (write + check).
            budget.charge_call(tokens=10, cost_microusd=5, model_call_id="mc-1")
            budget.charge_call(tokens=10, cost_microusd=5, model_call_id="mc-2")
            # The third model call proposes the extension and is charged too.
            budget.charge_call(tokens=10, cost_microusd=5, model_call_id="mc-3")

            driver = fake_driver(base)
            channel = BudgetChannel(driver)
            result = channel.request(reason="need edit then check", extra_calls=6)
            self.assertEqual(result["extra_calls"], 2)
            self.assertTrue(result["liveness_applied"])
            self.assertTrue(result["capped"])
            detail = channel.audit_detail(result)
            self.assertEqual(detail["policy_version"], 3)
            channel.apply(result)
            self.assertEqual(driver.harness.limits.max_calls, 5)
            # Harness.budget(task) builds a Budget from the current limits.
            budget._limits = driver.harness.limits
            self.assertEqual(budget.snapshot()["calls_remaining"], 2)

            # Two real post-grant calls fit; the sixth call is still refused.
            budget.charge_call(tokens=10, cost_microusd=5, model_call_id="mc-4")
            budget.charge_call(tokens=10, cost_microusd=5, model_call_id="mc-5")
            with self.assertRaises(AgentError) as raised:
                budget.charge_call(tokens=10, cost_microusd=5, model_call_id="mc-6")
            self.assertEqual(raised.exception.code, "BUDGET_EXCEEDED")
            self.assertEqual(budget.snapshot()["calls_used"], 5, "every real call is charged")
            self.assertTrue(reconcile_budget(store, "task:t")["match"])

    def test_mixed_grant_preserves_all_dimensions_on_apply_and_replay(self) -> None:
        from flowagent.runtime.budget import replay_limits

        base = limits(calls=3)
        driver = fake_driver(base)
        channel = BudgetChannel(driver)
        result = channel.request(reason="finish", extra_calls=6, extra_tokens=123,
                                 extra_cost_microusd=2500)
        self.assertEqual(result["granted_dimensions"], {
            "calls": 2, "reads": 0, "tokens": 123, "cost_microusd": 2500,
        })
        expected = limits(calls=5, tokens=120123, cost=502500)
        self.assertEqual(result["after"], expected.to_dict())
        channel.apply(result)
        self.assertEqual(driver.harness.limits, expected)
        event = {"type": "budget_adjusted", "payload": {"detail": channel.audit_detail(result)}}
        self.assertEqual(replay_limits(base, [event, event]), (expected, []))

    def test_tool_and_summary_surface_real_grant_and_cap(self) -> None:
        driver = fake_driver(limits(calls=3))
        channel = BudgetChannel(driver)
        tool = build_budget_extension_tool(channel.request, channel=channel)
        result = tool.handler({"reason": "finish", "extra_calls": 6})
        summary = summarize_budget_extension(result)
        self.assertEqual(summary["extra_calls"], 2)
        self.assertEqual(summary["requested_calls"], 6)
        self.assertTrue(summary["capped"])
        self.assertIn("minimum of 2 calls", summary["liveness"])
        self.assertEqual(summary["max_calls"], 5)
        audit = tool.audit(result)
        self.assertEqual(audit.detail["policy_version"], 3)

    def test_large_base_keeps_historical_policy_version(self) -> None:
        driver = fake_driver(limits(calls=20, reads=40, cost=100_000, tokens=50_000))
        channel = BudgetChannel(driver)
        result = channel.request(reason="more rounds", extra_calls=4)
        self.assertEqual(result["extra_calls"], 4)
        self.assertFalse(result["liveness_applied"])
        self.assertEqual(channel.audit_detail(result)["policy_version"], 2)


class ResumePlumbingTests(unittest.TestCase):
    def test_resume_request_id_reaches_the_driver(self) -> None:
        from console_manager import RunManager

        with tempfile.TemporaryDirectory() as tmp:
            manager = RunManager(None, "", 0.0, runs_dir=pathlib.Path(tmp) / "runs")
            run = SimpleNamespace(id="run-resume-test", finished=True, status="failed")
            captured = {}

            class FakeDriver:
                def __init__(self, mgr, run_arg, **kwargs):
                    captured.update(kwargs)
                    captured["run"] = run_arg

                def execute(self):
                    captured["executed"] = True

            with mock.patch("console_run_driver.RunDriver", FakeDriver):
                manager._run_thread(
                    run, resume_limits={"maxCalls": 5}, extra_rounds=3,
                    resume_request_id="req-42",
                )
            self.assertEqual(captured["resume_request_id"], "req-42")
            self.assertEqual(captured["resume_limits"], {"maxCalls": 5})
            self.assertEqual(captured["extra_rounds"], 3)
            self.assertTrue(captured["executed"])


if __name__ == "__main__":
    unittest.main()
