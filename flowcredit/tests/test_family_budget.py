"""REFORM-01B-4: hierarchical resource governance for subagent families.

The child run keeps its own SQLite ledger; the *authorization* lives in the
parent's ledger as a ``family_grant`` event charged against the parent's own
envelope. This suite proves, through the product path where possible:

A. an approved token cap really is the child's cap (not the scenario default);
B. concurrent spawns cannot allocate the same headroom twice;
C. duplicate create/resume cannot re-grant;
D. a child cannot extend its own budget or spawn grandchildren;
E. a crash after the grant but before the child keeps the grant (no refund);
F. a started child without a recorded parent result is not re-granted;
G. child consumption survives a crash; resume does not double-charge;
H. UNKNOWN child occupation survives parent cancel and restart;
I. a completed child's unused grant is reported, not refunded;
J. a cancelled parent cannot authorize new resources;
K. the existing budget/ledger lifecycle still reconciles.
"""

from __future__ import annotations

import json
import pathlib
import sys
import tempfile
import threading
import unittest
from types import SimpleNamespace

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "viewer"))

from console_subagents import SubagentChannel  # noqa: E402
from console_run_driver import RunDriver, budget_channel_enabled  # noqa: E402
from flowagent.core.contracts import AgentError, Task  # noqa: E402
from flowagent.core.receipts import ReceiptStore  # noqa: E402
from flowagent.core.store import TaskStore  # noqa: E402
from flowagent.runtime.harness import Harness  # noqa: E402
from flowagent.tools.registry import ToolRegistry  # noqa: E402
from flowagent.runtime.budget import (  # noqa: E402
    FAMILY_BUDGET_EXCEEDED,
    Budget,
    BudgetLimits,
    open_provider_requests,
    reconcile_budget,
)

PARENT_LIMITS = BudgetLimits(20, 40, 200_000, 50_000)


def _seed_parent(runs: pathlib.Path, *, run_id: str = "run-parent",
                 limits: BudgetLimits = PARENT_LIMITS) -> pathlib.Path:
    db = runs / run_id / "task.sqlite"
    db.parent.mkdir(parents=True, exist_ok=True)
    store = TaskStore(db)
    try:
        store.create(Task(
            id=f"task-{run_id}", principal="console-operator", objective="parent",
            binding={"budget_base": limits.to_dict()}, allowed_tools=[], model_grant={},
        ))
    finally:
        store.close()
    return db


class _Manager:
    """A manager surface that creates a child dir/meta and counts first dispatch."""

    def __init__(self, runs_dir: pathlib.Path, *, fail_create: bool = False) -> None:
        self.runs_dir = runs_dir
        self.runs: dict[str, object] = {}
        self.created: list[dict] = []
        self.provider_hits = 0
        self.fail_create = fail_create

    def get(self, run_id: str):
        return self.runs.get(run_id)

    def create(self, *, objective, template, approval, spec, model_key, effort,
               source, run_id=""):
        if self.fail_create:
            raise RuntimeError("simulated crash before the child was created")
        if run_id in self.runs:
            raise ValueError(f"run id {run_id!r} already exists")
        self.created.append({"run_id": run_id, "spec": spec, "template": template})
        child = type("Child", (), {})()
        child.id = run_id
        child.spec = spec
        child.status = "running"
        child.finished = False
        child.rounds = 0
        child.lock = threading.RLock()
        child.trace_path = ""
        child.objective = objective
        child.stop_requested = False
        self.runs[run_id] = child
        directory = self.runs_dir / run_id
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "meta.json").write_text(
            json.dumps({"id": run_id, "spec": spec}), encoding="utf-8")
        # Represents the child's first model dispatch: only a created child
        # can ever reach this point.
        self.provider_hits += 1
        return child


class _CountingProvider:
    def __init__(self) -> None:
        self.calls = 0

    def propose(self, _context):  # noqa: ANN001, ANN201
        self.calls += 1
        return None


class FamilyBudgetTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.runs = pathlib.Path(self._tmp.name) / "runs"
        self.runs.mkdir(parents=True)
        _seed_parent(self.runs)
        self.manager = _Manager(self.runs)
        self.parent = type("Parent", (), {})()
        self.parent.id = "run-parent"
        self.parent.spec = {}
        self.parent.model = "mock"
        self.parent.effort = ""
        self.parent.template = "general-research"
        self.parent.task_id = "task-run-parent"
        self.parent.stop_requested = False
        self.channel = SubagentChannel(self.manager, self.parent)

    def _parent_store(self) -> TaskStore:
        return TaskStore(self.runs / "run-parent" / "task.sqlite")

    def _spawn(self, **arguments) -> dict:
        arguments.setdefault("wait", False)
        return self.channel.spawn(arguments)

    def _child_store(self, child_id: str, *, create: bool = True,
                     charge_tokens: int = 0, charge_calls: int = 0) -> TaskStore:
        store = TaskStore(self.runs / child_id / "task.sqlite")
        if create:
            spec = self.channel.manager.runs[child_id].spec
            limits = BudgetLimits(
                max_calls=spec["budget"]["maxCalls"],
                max_reads=spec["budget"]["maxReads"],
                max_cost_microusd=spec["budget"]["maxCostMicrousd"],
                max_tokens=spec["budget"]["maxTokens"],
            )
            store.create(Task(
                id=f"task-{child_id}", principal="console-operator",
                objective="child", binding={"budget_base": limits.to_dict()},
                allowed_tools=[], model_grant={},
            ))
            if charge_tokens or charge_calls:
                budget = Budget(store, f"task:task-{child_id}", limits)
                budget.charge_call(
                    tokens=charge_tokens, cost_microusd=0, model_call_id="mc-child")
        return store

    def _parent_row(self) -> dict:
        """The family authorization counters (grants), not the parent's own use."""
        store = self._parent_store()
        try:
            return store.budget_row(f"family:{self.parent.id}")
        finally:
            store.close()

    def _own_row(self) -> dict:
        store = self._parent_store()
        try:
            return store.budget_row("task:task-run-parent")
        finally:
            store.close()

    def _grant_events(self) -> list[dict]:
        store = self._parent_store()
        try:
            return [event for event in store.budget_events(f"family:{self.parent.id}")
                    if event["kind"] == "family_grant"]
        finally:
            store.close()

    # ---------------------------------------------------------------- A
    def test_A_approved_token_cap_is_the_child_cap(self) -> None:
        result = self._spawn(
            objectives=["look"],
            budget={"maxCalls": 3, "maxReads": 4,
                    "maxCostMicrousd": 1000, "maxTokens": 1000},
        )
        child_id = result["children"][0]["run_id"]
        spec = self.manager.runs[child_id].spec
        self.assertEqual(spec["budget"]["maxTokens"], 1000)
        self.assertEqual(spec["family_grant"]["limits"]["max_tokens"], 1000)

        # The driver's real limit resolver honours the approved tokens
        # instead of falling back to the scenario's 100_000.
        driver = RunDriver.__new__(RunDriver)
        driver.scenario = type("S", (), {})()
        driver.scenario.limits = BudgetLimits(16, 48, 150_000, 100_000)
        driver.run = type("R", (), {})()
        driver.run.spec = spec
        driver.fast = False
        driver.rt = type("RT", (), {})()
        driver.rt.BudgetLimits = BudgetLimits
        limits = driver._limits()
        self.assertEqual(limits.max_tokens, 1000)
        self.assertEqual(limits.max_calls, 3)

        # And the real Budget refuses anything above the approved tokens.
        store = self._child_store(child_id)
        self.addCleanup(store.close)
        budget = Budget(store, f"task:task-{child_id}", limits)
        with self.assertRaises(AgentError) as raised:
            budget.charge_call(tokens=1001, cost_microusd=0)
        self.assertEqual(raised.exception.code, "BUDGET_EXCEEDED")

        parent = self._parent_row()
        self.assertEqual(parent["tokens_used"], 1000)
        self.assertEqual(parent["calls_used"], 3)
        self.assertEqual(self._own_row()["tokens_used"], 0,
                         "父任务自己的预算字段语义不变")

    def test_partial_budget_never_crashes_and_keeps_the_token_cap(self) -> None:
        driver = RunDriver.__new__(RunDriver)
        driver.scenario = type("S", (), {})()
        driver.scenario.limits = BudgetLimits(12, 30, 500_000, 120_000)
        driver.run = type("R", (), {})()
        driver.run.spec = {"budget": {"maxTokens": 1000}}
        driver.fast = False
        driver.rt = type("RT", (), {})()
        driver.rt.BudgetLimits = BudgetLimits
        limits = driver._limits()
        self.assertEqual(limits.max_tokens, 1000)
        self.assertEqual(limits.max_calls, 12)
        self.assertEqual(limits.max_cost_microusd, 500_000)

    def test_grant_is_not_shrunk_by_price_scaling(self) -> None:
        from console_run_driver import budget_price_scaling_applies
        grant = {"family_grant": {"grant_id": "g"}}
        self.assertFalse(budget_price_scaling_applies("deepseek", False, grant))
        self.assertTrue(budget_price_scaling_applies("deepseek", False, {}))
        self.assertFalse(budget_price_scaling_applies("mock", False, {}))

    def test_authorization_is_checked_before_assembly(self) -> None:
        driver = RunDriver.__new__(RunDriver)
        driver.run = SimpleNamespace(
            id="run-child", spec={"parent_run_id": "run-parent"})
        driver.manager = SimpleNamespace(runs_dir=self.runs)

        class _RT:
            TaskStore = TaskStore

            def get_scenario(self, *_args, **_kwargs):
                raise AssertionError("assembly must not start without a grant")

        driver.rt = _RT()
        with self.assertRaises(AgentError) as raised:
            driver._assemble()
        self.assertEqual(raised.exception.code, "SUBAGENT_AUTHORIZATION_MISSING")

    def test_operator_extension_grows_the_family_ceiling(self) -> None:
        from flowagent.runtime.budget import plan_adjustment

        store = self._parent_store()
        try:
            task = store.load("task-run-parent")
            base = BudgetLimits(**task.binding["budget_base"])
            adjustment = plan_adjustment(base, base, total={"calls": 30})
            store.save(task, task.sequence, "budget_adjusted", {
                "policy_version": 2, "request_id": "ext-1",
                "before": adjustment.before.to_dict(),
                "after": adjustment.after.to_dict(),
                "requested": adjustment.requested,
                "granted": adjustment.granted,
                "capped": adjustment.capped,
            })
        finally:
            store.close()
        result = self._spawn(
            objectives=["big"],
            budget={"maxCalls": 25, "maxReads": 1,
                    "maxCostMicrousd": 1, "maxTokens": 1},
        )
        self.assertEqual(result["children"][0]["budget"]["maxCalls"], 25)
        self.assertEqual(
            self.channel.family_report()["family_limits"]["max_calls"], 30)

    # ---------------------------------------------------------------- B
    def test_B_concurrent_spawns_allocate_one_share_once(self) -> None:
        runs = pathlib.Path(self._tmp.name) / "b-runs"
        runs.mkdir()
        _seed_parent(runs, limits=BudgetLimits(5, 40, 200_000, 50_000))
        managers = [_Manager(runs), _Manager(runs)]
        channels = [SubagentChannel(manager, self.parent) for manager in managers]
        barrier = threading.Barrier(2)
        outcomes: list[tuple[str, object]] = []

        def worker(channel: SubagentChannel) -> None:
            barrier.wait(timeout=5)
            try:
                outcomes.append(("ok", channel.spawn({
                    "objectives": ["one"],
                    "budget": {"maxCalls": 5, "maxReads": 1,
                               "maxCostMicrousd": 100, "maxTokens": 100},
                    "wait": False,
                })))
            except Exception as error:  # noqa: BLE001 — asserted below
                outcomes.append(("error", error))

        threads = [threading.Thread(target=worker, args=(channel,))
                   for channel in channels]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)
        wins = [item for item in outcomes if item[0] == "ok"]
        losses = [item for item in outcomes if item[0] == "error"]
        self.assertEqual(len(wins), 1, outcomes)
        self.assertEqual(len(losses), 1, outcomes)
        self.assertEqual(
            getattr(losses[0][1], "code", ""), FAMILY_BUDGET_EXCEEDED)
        created = sum(len(manager.created) for manager in managers)
        hits = sum(manager.provider_hits for manager in managers)
        self.assertEqual(created, 1, "未获授权的子任务不得被创建")
        self.assertEqual(hits, 1, "未获授权的子任务不得发起任何模拟 Provider 请求")

    # ---------------------------------------------------------------- C
    def test_C_same_grant_and_create_are_idempotent(self) -> None:
        result = self._spawn(
            objectives=["one"],
            budget={"maxCalls": 2, "maxReads": 2,
                    "maxCostMicrousd": 100, "maxTokens": 200},
        )
        child_id = result["children"][0]["run_id"]
        before = self._parent_row()
        events = len(self._grant_events())
        store = self._parent_store()
        try:
            budget = Budget(store, f"family:{self.parent.id}", PARENT_LIMITS)
            replay = budget.reserve_grants([{
                "grant_id": child_id, "child_run_id": child_id,
                "calls": 2, "reads": 2, "cost_microusd": 100, "tokens": 200,
            }])
            with self.assertRaises(AgentError) as conflict:
                budget.reserve_grants([{
                    "grant_id": child_id, "child_run_id": child_id,
                    "calls": 3, "reads": 2, "cost_microusd": 100, "tokens": 200,
                }])
            self.assertEqual(conflict.exception.code, "BUDGET_EVENT_CONFLICT")
        finally:
            store.close()
        self.assertTrue(replay["grants"][0]["duplicate"])
        self.assertEqual(self._parent_row(), before)
        self.assertEqual(len(self._grant_events()), events)

        # A retried create with the same id is refused and cannot re-charge.
        original = self.channel._new_run_id
        self.channel._new_run_id = lambda: child_id
        try:
            with self.assertRaises(ValueError):
                self._spawn(objectives=["again"], budget={
                    "maxCalls": 2, "maxReads": 2,
                    "maxCostMicrousd": 100, "maxTokens": 200,
                })
        finally:
            self.channel._new_run_id = original
        self.assertEqual(self._parent_row(), before)
        self.assertEqual(len(self._grant_events()), events)

    # ---------------------------------------------------------------- D
    def test_D_nested_spawn_and_operator_topups_are_refused(self) -> None:
        from console_subagents import normalize_spawn_request
        with self.assertRaises(ValueError):
            normalize_spawn_request(["grandchild"], parent_run_id="run-parent")

        child_id = self._spawn(
            objectives=["one"], budget={"maxCalls": 1})["children"][0]["run_id"]
        from console_post_runs import (
            post_run_budget,
            post_run_recover,
            post_run_resume,
        )

        class _Handler:
            def __init__(self):
                self.manager = self_channel_manager()
                self.response = None

            def _read_body(self):
                return {}

            def _json(self, payload, status=200):
                self.response = (payload, status)
                return payload

        def self_channel_manager():
            return self.manager

        for route in (post_run_budget, post_run_resume, post_run_recover):
            handler = _Handler()
            route(handler, child_id)
            payload, status = handler.response
            self.assertEqual(status, 409, route.__name__)
            self.assertEqual(payload["code"], "SUBAGENT_BUDGET_LOCKED")

    # ---------------------------------------------------------------- E
    def test_E_grant_committed_before_a_crashed_child_is_kept(self) -> None:
        manager = _Manager(self.runs, fail_create=True)
        channel = SubagentChannel(manager, self.parent)
        before = self._parent_row()
        with self.assertRaises(RuntimeError):
            channel.spawn({
                "objectives": ["one"],
                "budget": {"maxCalls": 2, "maxReads": 2,
                           "maxCostMicrousd": 50, "maxTokens": 100},
                "wait": False,
            })
        after = self._parent_row()
        self.assertGreater(after["calls_used"], before["calls_used"])
        self.assertEqual(after["tokens_used"], 100)
        grants = self._grant_events()
        self.assertEqual(len(grants), 1)
        report = channel.family_report()
        child_id = report["grants"][0]["child_run_id"]
        self.assertIn(child_id, report["orphan_grants"])
        self.assertFalse(report["all_children_complete"])

    # ---------------------------------------------------------------- F
    def test_F_started_child_without_parent_result_is_not_regranted(self) -> None:
        result = self._spawn(
            objectives=["one"],
            budget={"maxCalls": 2, "maxReads": 2,
                    "maxCostMicrousd": 50, "maxTokens": 100},
        )
        child_id = result["children"][0]["run_id"]
        # The parent chain never recorded a spawn result (simulated crash
        # after start, before the tool result was appended).
        events = len(self._grant_events())
        row = self._parent_row()
        report = self.channel.family_report()
        self.assertEqual(len(report["grants"]), 1)
        self.assertNotIn(child_id, report["orphan_grants"])
        self.assertEqual(report["ungranted_children"], [])
        # Replaying the same authorization is a no-op.
        store = self._parent_store()
        try:
            Budget(store, f"family:{self.parent.id}", PARENT_LIMITS).reserve_grants([{
                "grant_id": child_id, "child_run_id": child_id,
                "calls": 2, "reads": 2, "cost_microusd": 50, "tokens": 100,
            }], base_scope="task:task-run-parent")
        finally:
            store.close()
        self.assertEqual(self._parent_row(), row)
        self.assertEqual(len(self._grant_events()), events)
        # The child can still prove its own authorization.
        driver = RunDriver.__new__(RunDriver)
        driver.run = type("R", (), {})()
        driver.run.id = child_id
        driver.run.spec = self.manager.runs[child_id].spec
        driver.manager = type("M", (), {})()
        driver.manager.runs_dir = self.runs
        driver.rt = type("RT", (), {})()
        driver.rt.TaskStore = TaskStore
        driver._verify_family_grant()

    # ---------------------------------------------------------------- G
    def test_G_child_consumption_survives_restart_without_double_charge(self) -> None:
        result = self._spawn(
            objectives=["one"],
            budget={"maxCalls": 5, "maxReads": 5,
                    "maxCostMicrousd": 100, "maxTokens": 1000},
        )
        child_id = result["children"][0]["run_id"]
        store = self._child_store(child_id, charge_tokens=100, charge_calls=1)
        store.close()
        parent_before = self._parent_row()

        reopened = TaskStore(self.runs / child_id / "task.sqlite")
        try:
            child_row = reopened.budget_row(f"task:task-{child_id}")
        finally:
            reopened.close()
        self.assertEqual(child_row["tokens_used"], 100)
        self.assertEqual(self._parent_row(), parent_before,
                         "重启不得重复扣父级授权，也不得退款")

        report = self.channel.family_report()
        grant = report["grants"][0]
        self.assertEqual(grant["child_used"]["tokens"], 100)
        self.assertEqual(grant["unused_authorization"]["tokens"], 900)
        parent_store = self._parent_store()
        try:
            self.assertTrue(reconcile_budget(
                parent_store, f"family:{self.parent.id}")["match"])
        finally:
            parent_store.close()

    # ---------------------------------------------------------------- H
    def test_H_unknown_child_request_survives_cancel_and_restart(self) -> None:
        result = self._spawn(
            objectives=["one"],
            budget={"maxCalls": 3, "maxReads": 3,
                    "maxCostMicrousd": 100, "maxTokens": 500},
        )
        child_id = result["children"][0]["run_id"]
        store = self._child_store(child_id, charge_tokens=100, charge_calls=1)
        budget = Budget(store, f"task:task-{child_id}",
                        BudgetLimits(3, 3, 100, 500))
        budget.record_provider_request(
            request_id="pr-u", model_call_id="mc-child",
            phase="started", attempt=1, provider="fake", model="m",
        )
        store.close()
        parent_before = self._parent_row()

        from console_post_runs import post_run_stop

        class _Handler:
            def __init__(self, manager):
                self.manager = manager
                self.response = None

            def _json(self, payload, status=200):
                self.response = (payload, status)
                return payload

        handler = _Handler(self.manager)
        self.manager.runs["run-parent"] = self.parent
        post_run_stop(handler, "run-parent")
        payload, status = handler.response
        self.assertEqual(status, 200)
        self.assertEqual(payload["children_requested_stop"], 1)
        self.assertTrue(self.manager.runs[child_id].stop_requested)
        self.assertEqual(self._parent_row(), parent_before, "取消不是退款")

        reopened = TaskStore(self.runs / child_id / "task.sqlite")
        try:
            open_requests = open_provider_requests(
                reopened, f"task:task-{child_id}")
        finally:
            reopened.close()
        self.assertEqual([item["request_id"] for item in open_requests], ["pr-u"])
        report = self.channel.family_report()
        self.assertEqual(
            [item["request_id"] for item in report["unknown_child_requests"]],
            ["pr-u"],
        )
        self.assertEqual(self._parent_row(), parent_before)

    # ---------------------------------------------------------------- I
    def test_I_completed_child_unused_grant_is_reported_not_refunded(self) -> None:
        result = self._spawn(
            objectives=["one"],
            budget={"maxCalls": 5, "maxReads": 5,
                    "maxCostMicrousd": 100, "maxTokens": 1000},
        )
        child_id = result["children"][0]["run_id"]
        store = self._child_store(child_id, charge_tokens=100, charge_calls=1)
        store.close()
        self.manager.runs[child_id].finished = True
        self.manager.runs[child_id].status = "succeeded"
        parent_before = self._parent_row()
        report = self.channel.family_report()
        self.assertEqual(report["granted_total"]["tokens"], 1000)
        self.assertEqual(report["confirmed_child_used"]["tokens"], 100)
        self.assertEqual(report["grants"][0]["unused_authorization"]["tokens"], 900)
        self.assertEqual(report["granted_total"]["calls"], 5)
        self.assertEqual(report["confirmed_child_used"]["calls"], 1)
        self.assertEqual(self._parent_row(), parent_before,
                         "未使用的授权不回退；父级账本保持已授权金额")
        self.assertTrue(report["all_children_complete"])

    # ---------------------------------------------------------------- J
    def test_J_cancelled_parent_cannot_authorize_new_resources(self) -> None:
        self._spawn(
            objectives=["one"],
            budget={"maxCalls": 1, "maxReads": 1,
                    "maxCostMicrousd": 10, "maxTokens": 10},
        )
        events = len(self._grant_events())
        row = self._parent_row()
        self.parent.stop_requested = True
        with self.assertRaises(ValueError) as raised:
            self._spawn(objectives=["two"], budget={"maxCalls": 1})
        self.assertIn("stopping", str(raised.exception))
        self.assertEqual(len(self._grant_events()), events)
        self.assertEqual(self._parent_row(), row)

    # ---------------------------------------------------------------- K
    def test_grant_verification_rejects_missing_foreign_or_mismatched(self) -> None:
        result = self._spawn(
            objectives=["one"],
            budget={"maxCalls": 2, "maxReads": 2,
                    "maxCostMicrousd": 50, "maxTokens": 100},
        )
        child_id = result["children"][0]["run_id"]
        spec = self.manager.runs[child_id].spec

        def driver_for(candidate: dict, run_id: str = child_id):
            driver = RunDriver.__new__(RunDriver)
            driver.run = SimpleNamespace(id=run_id, spec=candidate)
            driver.manager = SimpleNamespace(runs_dir=self.runs)
            driver.rt = SimpleNamespace(TaskStore=TaskStore)
            return driver

        driver_for(spec)._verify_family_grant()  # valid

        without_grant = {key: value for key, value in spec.items()
                         if key != "family_grant"}
        with self.assertRaises(AgentError) as missing:
            driver_for(without_grant)._verify_family_grant()
        self.assertEqual(missing.exception.code, "SUBAGENT_AUTHORIZATION_MISSING")

        mismatched = json.loads(json.dumps(spec))
        mismatched["budget"]["maxTokens"] += 1
        with self.assertRaises(AgentError) as invalid:
            driver_for(mismatched)._verify_family_grant()
        self.assertEqual(invalid.exception.code, "SUBAGENT_AUTHORIZATION_INVALID")

        with self.assertRaises(AgentError) as foreign:
            driver_for(spec, "run-intruder")._verify_family_grant()
        self.assertEqual(foreign.exception.code, "SUBAGENT_AUTHORIZATION_INVALID")

        unknown_grant = json.loads(json.dumps(spec))
        unknown_grant["family_grant"]["grant_id"] = "grant-missing"
        with self.assertRaises(AgentError) as absent:
            driver_for(unknown_grant)._verify_family_grant()
        self.assertEqual(absent.exception.code, "SUBAGENT_AUTHORIZATION_MISSING")

    def test_preview_allocation_writes_nothing(self) -> None:
        preview = self.channel.preview_allocation({
            "objectives": ["a", "b"], "budget_max_calls": 4,
        })
        self.assertEqual(preview["count"], 2)
        self.assertEqual(
            [item["maxCalls"] for item in preview["per_child"]], [4, 4])
        self.assertEqual(self._parent_row(), {
            "calls_used": 0, "reads_used": 0,
            "cost_used": 0, "tokens_used": 0,
        })
        self.assertEqual(self._grant_events(), [])

    def test_report_separates_parent_use_from_child_grants(self) -> None:
        store = self._parent_store()
        try:
            Budget(store, "task:task-run-parent", PARENT_LIMITS).charge_call(
                tokens=50, cost_microusd=10, model_call_id="mc-parent")
        finally:
            store.close()
        self._spawn(
            objectives=["one"],
            budget={"maxCalls": 2, "maxReads": 2,
                    "maxCostMicrousd": 100, "maxTokens": 200},
        )
        report = self.channel.family_report()
        self.assertEqual(report["own_used"]["calls"], 1)
        self.assertEqual(report["own_used"]["tokens"], 50)
        self.assertEqual(report["granted_total"]["calls"], 2)
        self.assertEqual(report["family_used"]["calls"], 3)
        self.assertEqual(report["confirmed_child_used"]["calls"], 0,
                         "未消费的授权不得被说成已确认消耗")

    def test_K_parent_ledger_reconciles_after_grants(self) -> None:
        self._spawn(
            objectives=["one", "two"],
            budget={"maxCalls": 2, "maxReads": 2,
                    "maxCostMicrousd": 50, "maxTokens": 100},
        )
        store = self._parent_store()
        self.addCleanup(store.close)
        scope = f"family:{self.parent.id}"
        self.assertEqual(store.verify_budget_ledger(scope), 2)
        self.assertTrue(reconcile_budget(store, scope)["match"])
        # The family grant never masquerades as a model call, and the parent's
        # own task ledger is untouched.
        kinds = [event["kind"] for event in store.budget_events(scope)]
        self.assertEqual(kinds, ["family_grant", "family_grant"])
        self.assertEqual(store.budget_events("task:task-run-parent"), [])

    def test_parent_harness_cannot_spend_after_real_child_grant(self) -> None:
        self._spawn(objectives=["one"], budget={
            "maxCalls": PARENT_LIMITS.max_calls,
            "maxReads": PARENT_LIMITS.max_reads,
            "maxCostMicrousd": PARENT_LIMITS.max_cost_microusd,
            "maxTokens": PARENT_LIMITS.max_tokens,
        })
        provider = _CountingProvider()
        store = self._parent_store()
        self.addCleanup(store.close)
        harness = Harness(
            store=store, registry=ToolRegistry([]), provider=provider,
            world=None, limits=PARENT_LIMITS, receipts=ReceiptStore(store),
            family_scope="family:run-parent",
        )
        task = store.load("task-run-parent")
        with self.assertRaises(AgentError) as raised:
            harness.propose(task, {"round": 1, "state": {}})
        self.assertEqual(raised.exception.code, FAMILY_BUDGET_EXCEEDED)
        self.assertEqual(provider.calls, 0, "父任务不得在授权后继续分发")

    def test_parent_without_a_baseline_is_refused(self) -> None:
        runs = pathlib.Path(self._tmp.name) / "nobase"
        db = runs / "run-parent" / "task.sqlite"
        db.parent.mkdir(parents=True)
        store = TaskStore(db)
        try:
            store.create(Task(
                id="task-run-parent", principal="console-operator",
                objective="parent", binding={}, allowed_tools=[], model_grant={},
            ))
        finally:
            store.close()
        manager = _Manager(runs)
        channel = SubagentChannel(manager, self.parent)
        with self.assertRaises(ValueError) as raised:
            channel.spawn({"objectives": ["x"], "wait": False})
        self.assertIn("no persisted budget baseline", str(raised.exception))
        self.assertEqual(manager.created, [])


if __name__ == "__main__":
    unittest.main()
