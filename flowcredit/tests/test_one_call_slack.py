"""One call of slack replaces the worst-case fit (slice E2).

A run used to be stopped when the next call's worst-case reservation no longer
fit under the ceiling. With a large context that happened at about three
quarters of the envelope, while the run was still making progress. The operator
chose the other trade: a call goes while usage is still under the line, the run
stops once usage has crossed, and the overshoot is bounded by that one call's
reported usage.

Six properties, replayed offline with no provider at all:

1. a call is admitted while usage is under the ceiling even when its worst case
   does not fit, and the ledger says which rule admitted it;
2. the next call after the line is refused and nothing moves on a refusal;
3. the round that crossed still runs its tools;
4. counts stay exact, an unknown outcome keeps its reservation, and a retry of
   an admitted call is not fitted again;
5. a child grant — and the default ``Budget`` — keep the never-exceed rule;
6. a reply that reported tokens but no price settles its cost from the host
   price snapshot, labelled as an estimate.
"""

from __future__ import annotations

import pathlib
import sys
import tempfile
import unittest
from types import SimpleNamespace

ROOT = pathlib.Path(__file__).resolve().parent.parent
for folder in ("src", "viewer", "tests"):
    sys.path.insert(0, str(ROOT / folder))

from console_run_driver import RunDriver, one_call_slack_for  # noqa: E402
from flowagent.core.contracts import PLAN_VERSION, AgentError  # noqa: E402
from flowagent.core.receipts import ReceiptStore  # noqa: E402
from flowagent.core.store import TaskStore  # noqa: E402
from flowagent.domains.general import GENERAL_DOMAIN  # noqa: E402
from flowagent.providers.base import Proposal  # noqa: E402
from flowagent.runtime.budget import (  # noqa: E402
    BUDGET_EXCEEDED,
    FAMILY_BUDGET_EXCEEDED,
    ONE_CALL_SLACK,
    SOURCE_ESTIMATE,
    SOURCE_PROVIDER,
    USAGE_MISSING,
    USAGE_PARTIAL,
    USAGE_PRESENT,
    Budget,
    BudgetLimits,
    UsageFacts,
    reconcile_budget,
)
from flowagent.runtime.harness import Harness, _proposal_usage_facts  # noqa: E402
from flowagent.runtime.loop import Loop  # noqa: E402
from flowagent.tools.registry import ToolRegistry  # noqa: E402
from test_outcome_efficiency import (  # noqa: E402
    DEEPSEEK_RESERVE_COST_MICROUSD,
    DEEPSEEK_RESERVE_TOKENS,
    LIMITS,
    REPORT,
    read,
)
from test_plan_extension import Stack, step  # noqa: E402

SMALL = BudgetLimits(max_calls=10, max_reads=10, max_cost_microusd=100_000,
                     max_tokens=10_000)
RESERVE_TOKENS = 8_000
RESERVE_COST = 800


def _budget(store: TaskStore, scope: str, *, slack: bool = False,
            limits: BudgetLimits = SMALL, family_scope: str = "") -> Budget:
    return Budget(store, scope, limits, family_scope=family_scope,
                  one_call_slack=slack)


# Operation ids are unique across the whole store, so each scope prefixes its own.
def _charge(budget: Budget, call: str, operation: str) -> None:
    budget.charge_call(tokens=RESERVE_TOKENS, cost_microusd=RESERVE_COST,
                       model_call_id=call,
                       operation_id=f"{budget.scope}-{operation}-charge")


def _settle(budget: Budget, call: str, operation: str, tokens: int, cost: int) -> None:
    budget.settle_usage(
        UsageFacts(USAGE_PRESENT, tokens=tokens, cost_microusd=cost),
        reserved_tokens=RESERVE_TOKENS, reserved_cost_microusd=RESERVE_COST,
        model_call_id=call,
        operation_id=f"{budget.scope}-{operation}-settle",
    )


def _call(budget: Budget, index: int, tokens: int, cost: int) -> None:
    _charge(budget, f"mc-{index}", f"c{index}")
    _settle(budget, f"mc-{index}", f"c{index}", tokens, cost)


def _charges(store: TaskStore, scope: str) -> list[dict]:
    return [event for event in store.budget_events(scope)
            if event["kind"] == "charge_call"]


class SlackAdmissionTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = TaskStore(pathlib.Path(tmp.name) / "task.sqlite")
        self.addCleanup(self.store.close)

    def test_a_call_goes_while_usage_is_under_the_ceiling(self) -> None:
        strict = _budget(self.store, "task:strict")
        slack = _budget(self.store, "task:slack", slack=True)
        for budget in (strict, slack):
            # 6,000 used; the next call's worst case would be 14,000.
            _call(budget, 1, tokens=6_000, cost=600)
        with self.assertRaises(AgentError) as refused:
            _charge(strict, "mc-2", "c2")
        self.assertEqual(refused.exception.details["dimension"], "tokens")
        _call(slack, 2, tokens=5_500, cost=550)
        snapshot = slack.snapshot()
        self.assertEqual(snapshot["tokens_used"], 11_500)
        self.assertEqual(snapshot["over_limit"], ["tokens"])
        # The overshoot is the crossing call's own usage, never more.
        self.assertEqual(snapshot["tokens_over_limit"], 1_500)
        self.assertLessEqual(snapshot["tokens_over_limit"], 5_500)

    def test_the_next_call_after_the_line_is_refused_and_nothing_moves(self) -> None:
        slack = _budget(self.store, "task:t", slack=True)
        _call(slack, 1, tokens=6_000, cost=600)
        _call(slack, 2, tokens=5_500, cost=550)
        with self.assertRaises(AgentError) as stop:
            _charge(slack, "mc-3", "c3")
        error = stop.exception
        self.assertEqual(error.code, BUDGET_EXCEEDED)
        self.assertEqual(error.details["provider_request_sent"], False)
        self.assertEqual(error.details["stage"], "overcommit")
        self.assertEqual(error.details["admission"], ONE_CALL_SLACK)
        self.assertEqual(error.details["overcommit"], {"tokens": 1_500})
        self.assertIn("ceiling reached by the last admitted call", error.message)
        snapshot = slack.snapshot()
        self.assertEqual(snapshot["calls_used"], 2, "a refusal is rolled back")
        self.assertEqual(snapshot["tokens_used"], 11_500)
        self.assertEqual(len(_charges(self.store, "task:t")), 2)

    def test_exactly_on_the_line_is_the_last_stop_too(self) -> None:
        slack = _budget(self.store, "task:t", slack=True)
        _call(slack, 1, tokens=6_000, cost=300)
        _call(slack, 2, tokens=4_000, cost=300)
        self.assertEqual(slack.snapshot()["tokens_used"], 10_000)
        self.assertEqual(slack.snapshot().get("over_limit"), None)
        with self.assertRaises(AgentError) as stop:
            _charge(slack, "mc-3", "c3")
        self.assertEqual(stop.exception.code, BUDGET_EXCEEDED)
        self.assertEqual(stop.exception.details["dimension"], "tokens")
        self.assertEqual(stop.exception.details["remaining"], 0)

    def test_the_round_that_crossed_still_runs_its_tools(self) -> None:
        slack = _budget(self.store, "task:t", slack=True)
        _call(slack, 1, tokens=6_000, cost=600)
        _call(slack, 2, tokens=5_500, cost=550)
        slack.charge_read(tool_call_id="t-1")
        slack.charge_read(tool_call_id="t-2")
        self.assertEqual(slack.snapshot()["reads_used"], 2)

    def test_the_default_rule_still_stops_everything_once_over(self) -> None:
        strict = _budget(self.store, "task:strict")
        _charge(strict, "mc-1", "c1")
        strict.settle_usage(
            UsageFacts(USAGE_PRESENT, tokens=12_000, cost_microusd=1_200),
            reserved_tokens=RESERVE_TOKENS, reserved_cost_microusd=RESERVE_COST,
            model_call_id="mc-1", operation_id="c1-settle",
        )
        self.assertEqual(strict.snapshot()["tokens_used"], 12_000)
        with self.assertRaises(AgentError) as stopped:
            strict.charge_read(tool_call_id="t-1")
        self.assertEqual(stopped.exception.code, BUDGET_EXCEEDED)
        self.assertIn("already overcommitted", stopped.exception.message)
        self.assertNotIn("admission", stopped.exception.details)

    def test_counts_stay_exact(self) -> None:
        tight = BudgetLimits(max_calls=2, max_reads=1, max_cost_microusd=1_000,
                             max_tokens=10_000)
        slack = _budget(self.store, "task:t", slack=True, limits=tight)
        _call(slack, 1, tokens=1_000, cost=100)
        _call(slack, 2, tokens=1_000, cost=100)
        with self.assertRaises(AgentError) as stop:
            _charge(slack, "mc-3", "c3")
        self.assertEqual(stop.exception.details["dimension"], "calls")
        self.assertNotIn("admission", stop.exception.details,
                         "a count is never admitted past its ceiling")
        slack.charge_read(tool_call_id="t-1")
        with self.assertRaises(AgentError) as stop:
            slack.charge_read(tool_call_id="t-2")
        self.assertEqual(stop.exception.details["dimension"], "reads")

    def test_an_unknown_outcome_keeps_its_reservation_and_stops_the_run(self) -> None:
        slack = _budget(self.store, "task:t", slack=True)
        _call(slack, 1, tokens=6_000, cost=600)
        _charge(slack, "mc-2", "c2")
        slack.settle_usage(
            UsageFacts(USAGE_MISSING, note="no usage block"),
            reserved_tokens=RESERVE_TOKENS, reserved_cost_microusd=RESERVE_COST,
            model_call_id="mc-2", operation_id="c2-settle",
        )
        snapshot = slack.snapshot()
        # Unknown is not free: the whole worst case stays occupied.
        self.assertEqual(snapshot["tokens_used"], 6_000 + RESERVE_TOKENS)
        self.assertEqual(snapshot["cost_used_microusd"], 600 + RESERVE_COST)
        with self.assertRaises(AgentError) as stop:
            _charge(slack, "mc-3", "c3")
        self.assertEqual(stop.exception.code, BUDGET_EXCEEDED)
        self.assertEqual(snapshot["tokens_over_limit"], 4_000)
        self.assertLessEqual(snapshot["tokens_over_limit"], RESERVE_TOKENS)

    def test_a_retry_of_an_admitted_call_is_not_fitted_again(self) -> None:
        slack = _budget(self.store, "task:slack", slack=True)
        strict = _budget(self.store, "task:strict")
        # Strict: 1,000 settled, the call's own 8,000 fits, the retry's does not.
        _call(strict, 1, tokens=1_000, cost=100)
        _charge(strict, "mc-2", "c2")
        # Slack: 6,000 settled, the call itself is admitted beyond the fit.
        _call(slack, 1, tokens=6_000, cost=600)
        _charge(slack, "mc-2", "c2")
        for budget in (strict, slack):
            reserve = dict(request_id=f"req-{budget.scope}", model_call_id="mc-2",
                           tokens=RESERVE_TOKENS, cost_microusd=RESERVE_COST)
            if budget is slack:
                self.assertTrue(budget.reserve_provider_request(**reserve)["reserved"])
            else:
                with self.assertRaises(AgentError) as refused:
                    budget.reserve_provider_request(**reserve)
                self.assertIn("request budget exhausted", refused.exception.message)

    def test_the_ledger_says_which_rule_admitted_a_call(self) -> None:
        for slack in (False, True):
            scope = f"task:{'slack' if slack else 'strict'}"
            budget = _budget(self.store, scope, slack=slack)
            _call(budget, 1, tokens=6_000, cost=600)
            meta = _charges(self.store, scope)[0]["meta"]
            if slack:
                self.assertEqual(meta, {"admission": ONE_CALL_SLACK})
            else:
                self.assertEqual(meta, {}, "the default ledger row is unchanged")
            self.assertEqual(self.store.verify_budget_ledger(scope), 2)
            self.assertTrue(reconcile_budget(self.store, scope)["match"])


class FamilySlackTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = TaskStore(pathlib.Path(tmp.name) / "task.sqlite")
        self.addCleanup(self.store.close)

    def test_a_family_is_stopped_by_its_own_spent_total_and_reads_still_run(self) -> None:
        parent = _budget(self.store, "task:parent", slack=True,
                         family_scope="family:r")
        family = _budget(self.store, "family:r")
        family.reserve_grants(
            [{"grant_id": "g1", "child_run_id": "run-child", "calls": 4,
              "reads": 4, "cost_microusd": 20_000, "tokens": 5_000}],
            base_scope="task:parent",
        )
        # Own 4,000 + grant 5,000 = 9,000: under the line, worst case 17,000.
        _call(parent, 1, tokens=4_000, cost=400)
        _call(parent, 2, tokens=4_500, cost=450)
        snapshot = parent.snapshot()
        self.assertEqual(snapshot["family"]["committed"]["tokens"], 5_000)
        self.assertEqual(snapshot["tokens_used"], 8_500)
        with self.assertRaises(AgentError) as stop:
            _charge(parent, "mc-3", "c3")
        self.assertEqual(stop.exception.code, FAMILY_BUDGET_EXCEEDED)
        self.assertEqual(stop.exception.details["stage"], "family_overcommit")
        self.assertEqual(stop.exception.details["admission"], ONE_CALL_SLACK)
        self.assertEqual(stop.exception.details["overcommit"]["tokens"], 3_500)
        parent.charge_read(tool_call_id="t-1")
        self.assertEqual(parent.snapshot()["reads_used"], 1)

    def test_a_child_grant_keeps_the_never_exceed_rule(self) -> None:
        # A child's ceiling is the grant itself; it is not given the slack.
        grant = BudgetLimits(max_calls=4, max_reads=4, max_cost_microusd=50_000,
                             max_tokens=5_000)
        child = _budget(self.store, "task:child", limits=grant)
        child.charge_call(tokens=4_000, cost_microusd=300, model_call_id="mc-1",
                          operation_id="task:child-c1-charge")
        child.settle_usage(
            UsageFacts(USAGE_PRESENT, tokens=3_000, cost_microusd=250),
            reserved_tokens=4_000, reserved_cost_microusd=300,
            model_call_id="mc-1", operation_id="task:child-c1-settle")
        # 3,000 used, 2,000 left: the fit rule refuses a 4,000 worst case.
        with self.assertRaises(AgentError) as refused:
            child.charge_call(tokens=4_000, cost_microusd=300,
                              model_call_id="mc-2", operation_id="task:child-c2-charge")
        self.assertEqual(refused.exception.details["dimension"], "tokens")
        self.assertEqual(child.snapshot()["tokens_used"], 3_000)


class HostPricedCostTests(unittest.TestCase):
    """The provider reported tokens but no price: the host prices the call."""

    def _proposal(self, usage, cost) -> Proposal:
        return Proposal(
            plan={"version": PLAN_VERSION, "steps": []}, provider="p", model="m",
            tokens=900, cost_microusd=cost, usage=usage,
            usage_missing=usage is None and not cost,
        )

    def test_a_reported_cost_is_provider_truth(self) -> None:
        proposal = self._proposal(
            {"prompt_tokens": 800, "completion_tokens": 100, "total_tokens": 900,
             "cost_microusd": 250}, 250)
        facts = _proposal_usage_facts(proposal)
        self.assertEqual((facts.cost_microusd, facts.source), (250, SOURCE_PROVIDER))
        self.assertNotIn("cost(computed)", facts.reported)

    def test_tokens_without_a_price_are_priced_and_labelled_as_an_estimate(self) -> None:
        proposal = self._proposal(
            {"prompt_tokens": 800, "completion_tokens": 100, "total_tokens": 900}, 250)
        facts = _proposal_usage_facts(proposal)
        self.assertEqual(facts.status, USAGE_PARTIAL)
        self.assertEqual((facts.tokens, facts.cost_microusd), (900, 250))
        self.assertEqual(facts.source, SOURCE_ESTIMATE)
        self.assertIn("cost(computed)", facts.reported)

    def test_no_positive_price_figure_keeps_the_cost_reservation(self) -> None:
        for cost in (0, None):
            proposal = self._proposal(
                {"prompt_tokens": 800, "completion_tokens": 100, "total_tokens": 900},
                cost)
            facts = _proposal_usage_facts(proposal)
            self.assertIsNone(facts.cost_microusd, "a missing price is never booked as 0")
            self.assertEqual(facts.source, SOURCE_PROVIDER)
            self.assertEqual(facts.note, "tokens known, cost has no price basis")

    def test_an_incomplete_split_or_a_missing_block_is_not_priced(self) -> None:
        split = self._proposal({"prompt_tokens": 800}, 250)
        facts = _proposal_usage_facts(split)
        self.assertIsNone(facts.tokens)
        self.assertEqual(facts.token_floor, 800)
        self.assertIsNone(facts.cost_microusd)
        missing = _proposal_usage_facts(self._proposal(None, 0))
        self.assertEqual(missing.status, USAGE_MISSING)
        self.assertIsNone(missing.cost_microusd)

    def test_the_settled_ledger_books_the_priced_cost(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = TaskStore(pathlib.Path(tmp) / "task.sqlite")
            harness = Harness(store=store, registry=ToolRegistry([]),
                              provider=SimpleNamespace(), world=SimpleNamespace(),
                              limits=SMALL, receipts=ReceiptStore(store))
            task = harness.create(task_id="task-p", objective="o", principal="p",
                                  binding={}, allowed_tools=[], grant={})
            budget = harness.budget(task)
            _charge(budget, "mc-1", "c1")
            facts = _proposal_usage_facts(self._proposal(
                {"prompt_tokens": 8_000, "completion_tokens": 1_000,
                 "total_tokens": 9_000}, 1_500))
            settlement = budget.settle_usage(
                facts, reserved_tokens=RESERVE_TOKENS,
                reserved_cost_microusd=RESERVE_COST,
                model_call_id="mc-1", operation_id="c1-settle")
            self.assertEqual(settlement.known_cost_microusd, 1_500)
            self.assertEqual(settlement.retained_cost_microusd, 0)
            row = store.budget_row("task:task-p")
            self.assertEqual((row["tokens_used"], row["cost_used"]), (9_000, 1_500))
            meta = [event["meta"] for event in store.budget_events("task:task-p")
                    if event["kind"] == "settle_call"][0]
            self.assertEqual(meta["usage_source"], SOURCE_ESTIMATE)
            self.assertIn("cost(computed)", meta["reported"])
            self.assertTrue(reconcile_budget(store, "task:task-p")["match"])
            store.close()


class HarnessFlagTests(unittest.TestCase):
    def test_the_host_decides_who_gets_the_slack(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            for slack in (False, True):
                store = TaskStore(pathlib.Path(tmp) / f"{slack}.sqlite")
                harness = Harness(store=store, registry=ToolRegistry([]),
                                  provider=SimpleNamespace(), world=SimpleNamespace(),
                                  limits=SMALL, receipts=ReceiptStore(store),
                                  one_call_slack=slack)
                task = harness.create(task_id=f"task-{slack}", objective="o",
                                      principal="p", binding={}, allowed_tools=[],
                                      grant={})
                budget = harness.budget(task)
                _call(budget, 1, tokens=6_000, cost=600)
                if slack:
                    _call(budget, 2, tokens=5_500, cost=550)
                    self.assertEqual(budget.snapshot()["tokens_used"], 11_500)
                else:
                    with self.assertRaises(AgentError):
                        _charge(budget, "mc-2", "c2")
                store.close()


class DriverWiringTests(unittest.TestCase):
    def test_only_a_top_level_general_run_is_admitted_by_what_it_spent(self) -> None:
        self.assertTrue(one_call_slack_for(True, "family:run-1"))
        # The frozen finance workload keeps the never-exceed rule.
        self.assertFalse(one_call_slack_for(False, "family:run-1"))
        # A child's ceiling is the grant its parent paid for.
        self.assertFalse(one_call_slack_for(True, ""))

    def test_the_retry_sink_reserves_under_the_same_rule(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            for slack in (False, True):
                store = TaskStore(pathlib.Path(tmp) / f"{slack}.sqlite")
                driver = RunDriver.__new__(RunDriver)
                driver.store = store
                driver.run = SimpleNamespace(id=f"run-{slack}", spec={})
                driver.limits = SMALL
                driver.family_scope = f"family:run-{slack}"
                driver.one_call_slack = slack
                provider = SimpleNamespace(model_call_id="mc-2",
                                           reserve_tokens=RESERVE_TOKENS,
                                           reserve_cost_microusd=RESERVE_COST)
                budget = Budget(store, f"task:task-run-{slack}", SMALL,
                                family_scope=driver.family_scope,
                                one_call_slack=slack)
                _call(budget, 1, tokens=6_000 if slack else 1_000, cost=600 if slack else 100)
                _charge(budget, "mc-2", "c2")
                sink = driver._make_provider_sink(provider)
                event = {"phase": "started", "request_id": "req-2", "attempt": 2,
                         "provider": "p", "model": "m"}
                if slack:
                    sink(event)
                    kinds = [item["kind"] for item in
                             store.budget_events(f"task:task-run-{slack}")]
                    self.assertIn("reserve_request", kinds)
                    self.assertIn("provider_request", kinds)
                else:
                    with self.assertRaises(AgentError) as refused:
                        sink(event)
                    self.assertEqual(refused.exception.code, BUDGET_EXCEEDED)
                store.close()


class PricedProvider:
    """Reserves like a paid provider and reports tokens but no price."""

    name = "scripted"
    model = "scripted-v1"
    reserve_tokens = DEEPSEEK_RESERVE_TOKENS
    reserve_cost_microusd = DEEPSEEK_RESERVE_COST_MICROUSD
    tokens_per_call = 9_000
    #: What the engine computes from its price snapshot for one such call.
    cost_microusd = 1_500

    def __init__(self, rounds: list[dict]) -> None:
        self.rounds = list(rounds)
        self.contexts: list[dict] = []

    def propose(self, context: dict) -> Proposal:
        self.contexts.append(context)
        action = self.rounds.pop(0) if self.rounds else step(
            "report_blocked", {"reason": "script ran out"}, "stop")
        return Proposal(
            plan={"version": PLAN_VERSION, "steps": [action]},
            provider=self.name, model=self.model,
            tokens=self.tokens_per_call, cost_microusd=self.cost_microusd,
            latency_ms=1,
            usage={"prompt_tokens": self.tokens_per_call - 1_000,
                   "completion_tokens": 1_000,
                   "total_tokens": self.tokens_per_call},
        )


class LoopSlackTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.stack = Stack(tmp.name)
        self.addCleanup(self.stack.close)
        for index in range(24):
            (self.stack.ws / f"note{index}.txt").write_text(f"note {index}\n", encoding="utf-8")

    def _drive(self, rounds: list[dict], *, slack: bool, task_id: str):
        provider = PricedProvider(rounds)
        harness = self.stack.harness(provider, limits=LIMITS)
        harness.one_call_slack = slack
        task = self.stack.task(harness, task_id=task_id)
        loop = Loop(harness, planner=GENERAL_DOMAIN.make_planner(self.stack.world),
                    max_rounds=30, result_tools=GENERAL_DOMAIN.result_tools)
        return harness, provider, loop.run(task.id)

    def test_the_run_goes_to_the_line_instead_of_stopping_at_three_quarters(self) -> None:
        rounds = [read(f"note{index}.txt") for index in range(24)]
        _, strict_provider, strict = self._drive(rounds, slack=False, task_id="task-strict")
        self.assertEqual(strict.failure["code"], BUDGET_EXCEEDED)
        self.assertEqual(len(strict_provider.contexts), 10)
        harness, provider, final = self._drive(rounds, slack=True, task_id="task-slack")
        # Thirteen calls settle at 117,000; the fourteenth is still under the
        # line and is admitted although its worst case never fit.
        self.assertEqual(len(provider.contexts), 14, "the refused call was never sent")
        self.assertEqual(final.status, "failed")
        self.assertEqual(final.failure["code"], BUDGET_EXCEEDED)
        self.assertEqual(final.failure["diagnostics"]["admission"], ONE_CALL_SLACK)
        snapshot = harness.budget(final).snapshot()
        self.assertEqual(snapshot["calls_used"], 14)
        self.assertEqual(snapshot["tokens_used"], 126_000)
        self.assertEqual(snapshot["tokens_over_limit"], 6_000)
        self.assertLessEqual(snapshot["tokens_over_limit"], PricedProvider.tokens_per_call)
        # The crossing round's tool ran: its read is on the ledger.
        self.assertEqual(snapshot["reads_used"], 14)
        # Cost is what the calls were priced at, not fourteen worst cases.
        self.assertEqual(snapshot["cost_used_microusd"], 14 * PricedProvider.cost_microusd)
        self.assertNotEqual(snapshot["cost_used_microusd"],
                            14 * DEEPSEEK_RESERVE_COST_MICROUSD)
        self.assertTrue(reconcile_budget(harness.store, f"task:{final.id}")["match"])
        harness.store.verify_chain(final.id)
        self.assertTrue(all(event["meta"].get("admission") == ONE_CALL_SLACK
                            for event in _charges(harness.store, f"task:{final.id}")))

    def test_a_run_that_finishes_on_the_crossing_call_succeeds(self) -> None:
        rounds = [read(f"note{index}.txt") for index in range(13)] + [REPORT]
        harness, provider, final = self._drive(rounds, slack=True, task_id="task-done")
        self.assertEqual(final.status, "succeeded", final.failure)
        self.assertEqual(len(provider.contexts), 14)
        snapshot = harness.budget(final).snapshot()
        self.assertEqual(snapshot["tokens_used"], 126_000)
        self.assertEqual(snapshot["over_limit"], ["tokens"])
        harness.store.verify_chain(final.id)


if __name__ == "__main__":
    unittest.main()
