"""Governance dynamic sub-agent specs: capability catalog, host validation,
durable plan shape, legacy compatibility and old DB upgrade.

All offline: planner and bots are stubs, SQLite is temporary.
"""

from __future__ import annotations

import json
import pathlib
import sqlite3
import sys
import tempfile
import time
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "viewer"))

from gov_capabilities import (  # noqa: E402
    CAPABILITY_CATALOG,
    validate_agents,
    validate_envelope,
)
from gov_plans import (  # noqa: E402
    GovPlanService,
    PLANNER_SYSTEM,
    _validate_steps,
    verify_plan_events,
)


class FakeAudit:
    def bundle(self, audit_id):
        return {"audit_id": audit_id, "findings": []}

    def chain(self, audit_id):
        return {"chain_intact": True, "count": 3}


class FakeBots:
    def __init__(self, *, hang_for=()):
        self.audit = FakeAudit()
        self.started = []
        self.specs = []
        self.runs = {}
        self.polls = {}
        self.counter = 0
        self.hang_for = set(hang_for)

    def start_run(self, bot_id, target, *, trigger="manual",
                  require_approval=False, source="team", spec=None, plan_id=None):
        if spec is not None:
            capabilities = list(spec.get("capabilities") or [])
            if not capabilities:
                raise ValueError("dynamic run requires capabilities")
        self.counter += 1
        run_id = f"bot-{self.counter}"
        self.specs.append({"bot_id": bot_id, "spec": spec, "plan_id": plan_id})
        self.runs[run_id] = {
            "run_id": run_id, "bot_id": bot_id, "target": target,
            "status": "queued", "findings": 2, "evidence": 1,
            "audit_id": f"audit-{self.counter}", "chain_intact": True,
            "error": "",
            "label": str((spec or {}).get("label") or ""),
            "capabilities": list((spec or {}).get("capabilities") or []),
            "spec_sha256": str((spec or {}).get("spec_sha256") or ""),
            "plan_id": plan_id or "",
            "ephemeral": bool(spec),
        }
        self.started.append((bot_id, target))
        return dict(self.runs[run_id])

    def get_run(self, run_id):
        run = self.runs[run_id]
        self.polls[run_id] = self.polls.get(run_id, 0) + 1
        if run["status"] != "queued":
            return dict(run)
        if run["bot_id"] in self.hang_for:
            run["status"] = "running"
            return dict(run)
        if self.polls[run_id] >= 2:
            run["status"] = "done"
            if run["bot_id"] == "analyst":
                run["triage"] = {"priorities": []}
        return dict(run)


def wait_terminal(service, plan_id, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        plan = service.get(plan_id)
        if plan and plan["status"] in ("completed", "failed", "rejected"):
            return plan
        time.sleep(0.02)
    return service.get(plan_id)


def planner_payload(agents, envelope=None):
    def plan(_objective, _target):
        return {"agents": agents, **({"envelope": envelope} if envelope is not None else {})}
    return plan


DYNAMIC_AGENTS = [
    {
        "id": "a1",
        "label": "目标审计员",
        "brief": "对授权目标执行离线确定性审计并产出证据。",
        "capabilities": ["audit.target"],
        "target": "",
        "deps": [],
        "output_schema": "fcode.audit-bundle/v1",
        "model_lane": "deterministic",
        "budget": {"calls": 2, "seconds": 120},
        "failure_policy": "stop_plan",
        "done_when": "audit bundle 与覆盖清单产出",
    },
    {
        "id": "a2",
        "label": "证据复核员",
        "brief": "独立复核签名链、覆盖与证据。",
        "capabilities": ["verify.chain"],
        "deps": [1],
        "checks": ["bundle.exists", "chain.intact", "coverage.complete", "evidence.oracle"],
        "output_schema": "fcode.verification/v1",
        "model_lane": "deterministic",
        "budget": {"calls": 1, "seconds": 60},
        "failure_policy": "stop_plan",
        "done_when": "链与证据复核通过",
    },
    {
        "id": "a3",
        "label": "优先级分析员",
        "brief": "基于审计包给出跟进优先级。",
        "capabilities": ["analyze.findings"],
        "deps": [1],
        "output_schema": "fcode.triage/v1",
        "model_lane": "deterministic",
        "budget": {"calls": 1},
        "failure_policy": "stop_plan",
        "done_when": "triage 优先级落库",
    },
]


class CapabilityValidationTests(unittest.TestCase):
    def test_catalog_exposes_only_host_owned_capabilities(self):
        self.assertEqual(set(CAPABILITY_CATALOG), {
            "audit.target", "verify.chain", "analyze.findings",
        })
        for cap in CAPABILITY_CATALOG.values():
            self.assertIn(cap["agent_type"], ("auditor", "verifier", "analyst"))
            self.assertTrue(cap["default_checks"])

    def test_dynamic_specs_are_normalized_with_stable_identity(self):
        specs = validate_agents(DYNAMIC_AGENTS, plan_target="/tmp/target")
        self.assertEqual([s["label"] for s in specs],
                         ["目标审计员", "证据复核员", "优先级分析员"])
        self.assertEqual([s["agent_type"] for s in specs],
                         ["auditor", "verifier", "analyst"])
        self.assertEqual(specs[1]["capabilities"], ["verify.chain"])
        self.assertEqual(specs[1]["deps"], [1])
        self.assertEqual(len({s["spec_sha256"] for s in specs}), 3)
        for spec in specs:
            self.assertEqual(len(spec["spec_sha256"]), 64)
            self.assertEqual(json.loads(spec["definition_json"])["id"], spec["id"])
            self.assertEqual(spec["model_lane"], "deterministic")

    def test_unknown_capability_and_mixed_executors_are_refused(self):
        with self.assertRaises(ValueError) as caught:
            validate_agents([{
                "label": "x", "brief": "x", "capabilities": ["hack.everything"],
            }], plan_target="/tmp/target")
        self.assertIn("不在能力目录", str(caught.exception))
        with self.assertRaises(ValueError) as caught:
            validate_agents([{
                "label": "x", "brief": "x",
                "capabilities": ["audit.target", "verify.chain"],
            }], plan_target="/tmp/target")
        self.assertIn("单一执行器", str(caught.exception))

    def test_planner_targets_must_come_from_operator_scope(self):
        # Dynamic agents may leave target empty and inherit the operator target.
        inherited = validate_agents(DYNAMIC_AGENTS, plan_target="/tmp/authorized",
                                    from_planner=True)
        self.assertEqual(inherited[0]["target"], "")
        bad = [dict(DYNAMIC_AGENTS[0], target="/tmp/other")]
        with self.assertRaises(ValueError) as caught:
            validate_agents(bad, plan_target="/tmp/authorized", from_planner=True)
        self.assertIn("授权范围", str(caught.exception))
        with self.assertRaises(ValueError) as caught:
            validate_agents([dict(DYNAMIC_AGENTS[0], target="/tmp/fabricated")],
                            plan_target="", from_planner=True)
        self.assertIn("只能来自操作员", str(caught.exception))
        with self.assertRaises(ValueError) as caught:
            validate_agents([dict(DYNAMIC_AGENTS[0], target="")], plan_target="")
        self.assertIn("需要 target", str(caught.exception))

    def test_deps_checks_model_lane_budget_and_policy_are_host_checked(self):
        with self.assertRaises(ValueError) as caught:
            validate_agents([dict(DYNAMIC_AGENTS[0], deps=[2])], plan_target="/tmp/t")
        self.assertIn("更早的步骤", str(caught.exception))
        with self.assertRaises(ValueError) as caught:
            validate_agents([dict(DYNAMIC_AGENTS[0], checks=[])], plan_target="/tmp/t")
        self.assertIn("至少一个宿主检查", str(caught.exception))
        with self.assertRaises(ValueError) as caught:
            validate_agents([dict(DYNAMIC_AGENTS[0], checks=["model.says.ok"])], plan_target="/tmp/t")
        self.assertIn("不在宿主注册表里", str(caught.exception))
        with self.assertRaises(ValueError) as caught:
            validate_agents([dict(DYNAMIC_AGENTS[0], model_lane="vendor")], plan_target="/tmp/t")
        self.assertIn("模型通道", str(caught.exception))
        with self.assertRaises(ValueError) as caught:
            validate_agents([dict(DYNAMIC_AGENTS[0], budget={"calls": 999})], plan_target="/tmp/t")
        self.assertIn("budget", str(caught.exception))
        with self.assertRaises(ValueError) as caught:
            validate_agents([dict(DYNAMIC_AGENTS[0], failure_policy="retry_forever")], plan_target="/tmp/t")
        self.assertIn("failure_policy", str(caught.exception))

    def test_envelope_limits_count_and_total_declared_calls(self):
        specs = validate_agents(DYNAMIC_AGENTS, plan_target="/tmp/target")
        self.assertEqual(validate_envelope(None, agent_specs=specs),
                         {"max_agents": 6, "max_total_calls": 64})
        with self.assertRaises(ValueError) as caught:
            validate_envelope({"max_agents": 2}, agent_specs=specs)
        self.assertIn("max_agents", str(caught.exception))
        with self.assertRaises(ValueError) as caught:
            validate_envelope({"max_total_calls": 2}, agent_specs=specs)
        self.assertIn("max_total_calls", str(caught.exception))
        with self.assertRaises(ValueError) as caught:
            validate_envelope({"unknown": 1}, agent_specs=specs)
        self.assertIn("envelope", str(caught.exception))

    def test_planner_prompt_uses_dynamic_agents_and_keeps_legacy_guard_words(self):
        self.assertIn("auditor", PLANNER_SYSTEM)
        self.assertIn("不得发明角色", PLANNER_SYSTEM)
        self.assertIn("最多 6 步", PLANNER_SYSTEM)
        self.assertIn("能力目录", PLANNER_SYSTEM)
        self.assertIn('"agents"', PLANNER_SYSTEM)
        self.assertIn('"capabilities"', PLANNER_SYSTEM)
        self.assertIn('"envelope"', PLANNER_SYSTEM)


class DynamicPlanLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = pathlib.Path(self.tmp.name) / "governance.sqlite"
        self.bots = FakeBots()
        self.service = GovPlanService(
            self.bots, self.db,
            planner=planner_payload(DYNAMIC_AGENTS,
                                    {"max_agents": 3, "max_total_calls": 8}),
            poll_interval=0.01,
        )

    def tearDown(self):
        self.service.shutdown()
        self.tmp.cleanup()

    def test_propose_persists_dynamic_agents_but_does_not_dispatch(self):
        result = self.service.propose("评估授权目标", target="/tmp/authorized")
        self.assertTrue(result["ok"], result.get("error"))
        plan = self.service.get(result["id"])
        self.assertEqual(plan["status"], "proposed")
        self.assertEqual(plan["envelope"],
                         {"max_agents": 3, "max_total_calls": 8})
        self.assertEqual(len(plan["steps"]), 3)
        first, second, third = plan["steps"]
        self.assertEqual(first["label"], "目标审计员")
        self.assertEqual(first["capabilities"], ["audit.target"])
        self.assertEqual(first["agent_type"], "auditor")
        self.assertTrue(first["ephemeral"])
        self.assertEqual(first["model_lane"], "deterministic")
        self.assertEqual(first["definition"]["budget"], {"calls": 2, "seconds": 120})
        self.assertEqual(second["label"], "证据复核员")
        self.assertEqual(second["capabilities"], ["verify.chain"])
        self.assertEqual(second["deps"], [1])
        self.assertEqual(second["checks"], [
            "bundle.exists", "chain.intact", "coverage.complete", "evidence.oracle",
        ])
        self.assertEqual(third["agent_type"], "analyst")
        self.assertEqual(third["capabilities"], ["analyze.findings"])
        self.assertEqual(len({step["spec_sha256"] for step in plan["steps"]}), 3)
        self.assertEqual(self.bots.started, [])
        proposal = plan["events"][0]["payload"]
        self.assertEqual(proposal["envelope"],
                         {"max_agents": 3, "max_total_calls": 8})
        self.assertEqual([step["spec_sha256"] for step in proposal["steps"]],
                         [step["spec_sha256"] for step in plan["steps"]])
        ok, reason = verify_plan_events(plan["events"])
        self.assertTrue(ok, reason)

    def test_approve_dispatches_dynamic_agents_through_existing_pipeline(self):
        plan = self.service.propose("评估授权目标", target="/tmp/authorized")
        final = wait_terminal(self.service, self.service.approve(plan["id"])["id"])
        self.assertEqual(final["status"], "completed", final.get("error"))
        self.assertEqual([item[0] for item in self.bots.started],
                         ["auditor", "verifier", "analyst"])
        self.assertEqual(self.bots.started[0], ("auditor", "/tmp/authorized"))
        self.assertEqual(self.bots.started[1], ("verifier", "audit-1"))
        self.assertEqual(self.bots.started[2], ("analyst", "audit-1"))
        dispatched = [e["payload"] for e in final["events"]
                      if e["type"] == "step.dispatched"]
        self.assertEqual([d["label"] for d in dispatched],
                         ["目标审计员", "证据复核员", "优先级分析员"])
        self.assertEqual([d["capabilities"] for d in dispatched],
                         [["audit.target"], ["verify.chain"], ["analyze.findings"]])
        self.assertTrue(all(d["spec_sha256"] for d in dispatched))
        for step in final["steps"]:
            self.assertTrue(step["result"]["verified"])

    def test_legacy_steps_still_work_and_are_marked_non_ephemeral(self):
        service = GovPlanService(
            self.bots, pathlib.Path(self.tmp.name) / "legacy.sqlite",
            planner=lambda _o, _t: [
                {"agent_type": "auditor", "objective": "审计", "deps": [],
                 "done_when": "bundle"},
            ],
            poll_interval=0.01,
        )
        try:
            result = service.propose("审计", target="/tmp/legacy")
            self.assertTrue(result["ok"], result.get("error"))
            step = service.get(result["id"])["steps"][0]
            self.assertEqual(step["agent_type"], "auditor")
            self.assertEqual(step["capabilities"], ["audit.target"])
            self.assertFalse(step["ephemeral"])
            self.assertIn("spec_sha256", step)
            self.assertEqual(step["deps"], [])
        finally:
            service.shutdown()

    def test_model_planner_accepts_agents_json_and_records_meta(self):
        class Provider:
            model = "planner-test"

            def complete(self, system, user, *, max_tokens, json_mode):
                assert "capabilities" in system
                return json.dumps({"envelope": {"max_agents": 1},
                                   "agents": [dict(DYNAMIC_AGENTS[0])]}), {
                    "total_tokens": 111, "cost_microusd": 22,
                }

        service = GovPlanService(
            self.bots, pathlib.Path(self.tmp.name) / "planner.sqlite",
            provider_factory=lambda: Provider(), poll_interval=0.01,
        )
        try:
            result = service.propose("审计", target="/tmp/target")
            self.assertTrue(result["ok"], result.get("error"))
            plan = service.get(result["id"])
            self.assertEqual(plan["planner_model"], "planner-test")
            self.assertEqual(plan["planner_tokens"], 111)
            self.assertEqual(plan["planner_cost_microusd"], 22)
            self.assertEqual(plan["steps"][0]["label"], "目标审计员")
            self.assertEqual(plan["envelope"]["max_agents"], 1)
        finally:
            service.shutdown()

    def test_tampered_definition_blocks_approval(self):
        plan = self.service.propose("评估授权目标", target="/tmp/authorized")
        with self.service._db as db:
            db.execute(
                "UPDATE gov_plan_steps SET definition_json='{}' WHERE plan_id=? AND seq=1",
                (plan["id"],),
            )
        with self.assertRaises(ValueError):
            self.service.approve(plan["id"])
        self.assertEqual(self.service.get(plan["id"])["status"], "proposed")


class DynamicRejectionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.bots = FakeBots()

    def tearDown(self):
        self.tmp.cleanup()

    def _service(self, agents):
        return GovPlanService(
            self.bots, pathlib.Path(self.tmp.name) / "reject.sqlite",
            planner=planner_payload(agents), poll_interval=0.01,
        )

    def test_unknown_capability_creates_no_plan(self):
        service = self._service([{
            "label": "x", "brief": "x", "capabilities": ["invented.capability"],
        }])
        result = service.propose("审计", target="/tmp/target")
        self.assertFalse(result["ok"])
        self.assertIn("不在能力目录", result["error"])
        self.assertEqual(service.plans(), [])

    def test_out_of_scope_target_and_budget_are_rejected_before_save(self):
        service = self._service([dict(DYNAMIC_AGENTS[0], target="/tmp/other")])
        result = service.propose("审计", target="/tmp/authorized")
        self.assertFalse(result["ok"])
        self.assertIn("授权范围", result["error"])
        self.assertEqual(service.plans(), [])

        service2 = GovPlanService(
            self.bots, pathlib.Path(self.tmp.name) / "budget.sqlite",
            planner=planner_payload([dict(DYNAMIC_AGENTS[0], budget={"calls": 4})],
                                    {"max_total_calls": 1}),
            poll_interval=0.01,
        )
        result = service2.propose("审计", target="/tmp/authorized")
        self.assertFalse(result["ok"])
        self.assertIn("max_total_calls", result["error"])
        self.assertEqual(service2.plans(), [])

    def test_manual_dynamic_agents_can_be_proposed_without_planner(self):
        service = GovPlanService(
            self.bots, pathlib.Path(self.tmp.name) / "manual.sqlite",
            poll_interval=0.01,
        )
        result = service.propose(
            "手动动态计划", target="/tmp/manual",
            agents=[dict(DYNAMIC_AGENTS[0])],
            envelope={"max_agents": 1, "max_total_calls": 2},
        )
        self.assertTrue(result["ok"], result.get("error"))
        plan = service.get(result["id"])
        self.assertTrue(plan["steps"][0]["ephemeral"])
        self.assertEqual(plan["steps"][0]["label"], "目标审计员")


class DynamicDispatchTests(unittest.TestCase):
    """P1: the host passes the validated spec to the executor and enforces the
    plan envelope at dispatch time; cancellation stops the queue."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)  # LIFO: join pumps before deleting SQLite.
        self.db = pathlib.Path(self.tmp.name) / "governance.sqlite"
        self.bots = FakeBots()

    def _service(self, agents=DYNAMIC_AGENTS, envelope=None, bots=None):
        service = GovPlanService(
            bots or self.bots, self.db,
            planner=planner_payload(agents, envelope), poll_interval=0.01,
        )
        self.addCleanup(service.shutdown)
        return service

    def test_dispatch_passes_spec_and_plan_identity(self):
        service = self._service()
        plan = service.propose("评估授权目标", target="/tmp/authorized")
        final = wait_terminal(service, service.approve(plan["id"])["id"])
        self.assertEqual(final["status"], "completed", final.get("error"))
        self.assertEqual(len(self.bots.specs), 3)
        for spec_record, step in zip(self.bots.specs, final["steps"]):
            self.assertIsNotNone(spec_record["spec"])
            self.assertEqual(spec_record["plan_id"], plan["id"])
            self.assertEqual(spec_record["spec"]["label"], step["label"])
            self.assertEqual(spec_record["spec"]["capabilities"], step["capabilities"])
            self.assertEqual(spec_record["spec"]["spec_sha256"], step["spec_sha256"])
        # Runs project the spec so the channel can show what was dispatched.
        run = self.bots.runs["bot-1"]
        self.assertEqual(run["label"], "目标审计员")
        self.assertEqual(run["capabilities"], ["audit.target"])

    def test_envelope_call_budget_is_enforced_at_proposal_and_dispatch(self):
        # Declared sum is 4 calls; an envelope of 3 is refused at proposal.
        service = self._service(envelope={"max_agents": 3, "max_total_calls": 3})
        plan = service.propose("评估授权目标", target="/tmp/authorized")
        self.assertFalse(plan["ok"], plan)
        self.assertIn("max_total_calls", plan["error"])
        self.assertEqual(self.bots.started, [])

        # Tampering the stored envelope also blocks approval: the approved
        # proposal pins the envelope hash.
        service2 = self._service(envelope={"max_agents": 3, "max_total_calls": 4})
        plan = service2.propose("评估授权目标", target="/tmp/authorized")
        self.assertTrue(plan["ok"], plan.get("error"))
        with service2._db as db:
            db.execute(
                "UPDATE gov_plans SET envelope_json=? WHERE id=?",
                (json.dumps({"max_agents": 3, "max_total_calls": 2}), plan["id"]),
            )
        with self.assertRaises(ValueError):
            service2.approve(plan["id"])
        self.assertEqual(self.bots.started, [])

        # Dispatch-time guard: approve a consistent plan with the pump
        # suppressed, shrink the stored envelope, then run the pump. The
        # second step must stop before any run is created.
        from unittest.mock import patch
        service3 = self._service(envelope={"max_agents": 3, "max_total_calls": 4})
        plan = service3.propose("评估授权目标", target="/tmp/authorized")
        self.assertTrue(plan["ok"], plan.get("error"))
        with patch.object(service3, "_start_pump"):
            service3.approve(plan["id"])
        with service3._db as db:
            db.execute(
                "UPDATE gov_plans SET envelope_json=? WHERE id=?",
                (json.dumps({"max_agents": 3, "max_total_calls": 2}), plan["id"]),
            )
        service3._pump(plan["id"])
        final = service3.get(plan["id"])
        self.assertEqual(final["status"], "failed")
        self.assertIn("max_total_calls", final["error"])
        self.assertEqual(len(self.bots.started), 1)
        statuses = [step["status"] for step in final["steps"]]
        self.assertEqual(statuses, ["succeeded", "failed", "skipped"])

    def test_cancel_before_approval_never_dispatches(self):
        service = self._service()
        plan = service.propose("评估授权目标", target="/tmp/authorized")
        cancelled = service.cancel(plan["id"])
        self.assertEqual(cancelled["status"], "cancelled")
        self.assertEqual(self.bots.started, [])
        types = [event["type"] for event in cancelled["events"]]
        self.assertEqual(types, ["plan.proposed", "plan.cancelled"])
        ok, reason = verify_plan_events(cancelled["events"])
        self.assertTrue(ok, reason)
        with self.assertRaises(ValueError):
            service.approve(plan["id"])

    def test_cancel_before_worker_entry_stays_terminal(self):
        service = self._service()
        plan_id = service.propose("评估授权目标", target="/tmp/authorized")["id"]
        delayed = []
        service._start_pump = delayed.append
        service.approve(plan_id)
        cancelled = service.cancel(plan_id)
        service._pump(delayed.pop())
        final = service.get(plan_id)
        self.assertEqual(final["status"], "cancelled")
        self.assertEqual(final["events"], cancelled["events"])
        self.assertFalse(self.bots.started)

    def test_cancel_during_execution_skips_the_queue_without_killing_the_run(self):
        hanging = FakeBots(hang_for={"auditor"})
        service = GovPlanService(
            hanging, self.db,
            planner=planner_payload(DYNAMIC_AGENTS), poll_interval=0.01,
        )
        self.addCleanup(service.shutdown)
        plan = service.propose("评估授权目标", target="/tmp/authorized")
        service.approve(plan["id"])
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline and not hanging.started:
            time.sleep(0.02)
        self.assertEqual(len(hanging.started), 1)
        cancelled = service.cancel(plan["id"])
        self.assertEqual(cancelled["status"], "cancelled")
        time.sleep(0.1)
        # Only the step that was already running stays running; no new dispatch.
        self.assertEqual(len(hanging.started), 1)
        pending = [step for step in cancelled["steps"] if step["seq"] > 1]
        self.assertTrue(all(step["status"] == "skipped" for step in pending))
        # The already-dispatched run is not killed by plan cancellation.
        self.assertEqual(hanging.runs["bot-1"]["status"], "running")
        service.shutdown()
        final = service.get(plan["id"])
        self.assertEqual(final["status"], "cancelled")
        self.assertEqual(final["steps"][0]["status"], "running")
        self.assertTrue(final["chain_intact"])

    def test_cancel_is_idempotent_and_refused_after_terminal(self):
        service = self._service()
        plan = service.propose("评估授权目标", target="/tmp/authorized")
        service.cancel(plan["id"])
        again = service.cancel(plan["id"])
        self.assertEqual(again["status"], "cancelled")
        self.assertEqual(service.get(plan["id"])["status"], "cancelled")
        self.assertEqual(self.bots.started, [])

        other = self._service(agents=[dict(DYNAMIC_AGENTS[0])])
        finished = wait_terminal(other, other.approve(other.propose(
            "再一个目标", target="/tmp/authorized")["id"])["id"])
        self.assertEqual(finished["status"], "completed")
        with self.assertRaises(ValueError):
            other.cancel(finished["id"])


class BotSpecPersistenceTests(unittest.TestCase):
    """The bot service re-validates and persists the dynamic spec."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = pathlib.Path(self.tmp.name) / "bots.sqlite"
        sys.path.insert(0, str(ROOT / "viewer"))

    def tearDown(self):
        for service in getattr(self, "_services", []):
            deadline = time.monotonic() + 5
            while service._threads and time.monotonic() < deadline:
                time.sleep(0.01)
            service.shutdown()
            service._db.close()
        self.tmp.cleanup()

    def _service(self, audit=None):
        from gov_bots import GovBotService

        service = GovBotService(audit or FakeBotAudit(), self.db,
                                start_scheduler=False)
        self._services = getattr(self, "_services", []) + [service]
        return service

    def _spec(self, **overrides):
        base = {
            "id": "a1",
            "label": "目标审计员",
            "brief": "对授权目标执行离线审计。",
            "capabilities": ["audit.target"],
            "agent_type": "auditor",
            "objective": "审计",
            "target": "/tmp/authorized",
            "deps": [],
            "checks": ["bundle.exists"],
            "done_when": "bundle 产出",
            "output_schema": "fcode.audit-bundle/v1",
            "model_lane": "deterministic",
            "budget": {"calls": 1},
            "failure_policy": "stop_plan",
            "spec_sha256": "a" * 64,
        }
        base.update(overrides)
        return base

    def test_dynamic_run_persists_label_capabilities_and_plan(self):
        service = self._service()
        run = service.start_run(
            "auditor", "/tmp/authorized", source="team",
            spec=self._spec(), plan_id="plan-x",
        )
        self.assertEqual(run["label"], "目标审计员")
        self.assertEqual(run["capabilities"], ["audit.target"])
        self.assertEqual(run["plan_id"], "plan-x")
        self.assertTrue(run["ephemeral"])
        self.assertEqual(run["spec_sha256"], "a" * 64)
        stored = service.get_run(run["run_id"])
        self.assertEqual(stored["capabilities"], ["audit.target"])

    def test_capability_bot_and_target_mismatches_are_refused(self):
        service = self._service()
        with self.assertRaises(ValueError):
            service.start_run("auditor", "/tmp/authorized",
                              spec=self._spec(capabilities=["verify.chain"]))
        with self.assertRaises(ValueError):
            service.start_run("auditor", "/tmp/authorized",
                              spec=self._spec(capabilities=["invented.cap"],
                                              agent_type="auditor"))
        with self.assertRaises(ValueError):
            service.start_run("auditor", "/tmp/authorized",
                              spec=self._spec(target="/tmp/other"))
        with self.assertRaises(ValueError):
            service.start_run("analyst", "audit-1",
                              spec=self._spec(agent_type="auditor",
                                              capabilities=["audit.target"]))

    def test_undispatched_verifier_spec_keeps_empty_target(self):
        service = self._service()
        spec = self._spec(
            id="a2", label="证据复核员", capabilities=["verify.chain"],
            agent_type="verifier", target="", checks=["chain.intact"],
        )
        run = service.start_run("verifier", "audit-1", spec=spec)
        self.assertEqual(run["target"], "audit-1")
        self.assertEqual(run["capabilities"], ["verify.chain"])
        self.assertTrue(run["ephemeral"])

    def test_old_bot_runs_table_is_upgraded_additively(self):
        import sqlite3
        path = pathlib.Path(self.tmp.name) / "old-bots.sqlite"
        with sqlite3.connect(path) as conn:
            conn.executescript("""
                CREATE TABLE bot_runs (
                    run_id TEXT PRIMARY KEY, bot_id TEXT NOT NULL,
                    trigger TEXT NOT NULL DEFAULT 'manual',
                    source TEXT NOT NULL DEFAULT 'team',
                    target TEXT NOT NULL, status TEXT NOT NULL,
                    job_id TEXT, audit_id TEXT, findings INTEGER NOT NULL DEFAULT 0,
                    evidence INTEGER NOT NULL DEFAULT 0, chain_intact INTEGER,
                    events INTEGER NOT NULL DEFAULT 0, regression_json TEXT,
                    error TEXT, parent_run_id TEXT, swarm_id TEXT,
                    triage_mode TEXT, triage_status TEXT, triage_json TEXT,
                    triage_error TEXT, triage_run_id TEXT,
                    started_at TEXT NOT NULL, finished_at TEXT
                );
            """)
            conn.execute(
                "INSERT INTO bot_runs (run_id,bot_id,target,status,started_at)"
                " VALUES ('bot-old','auditor','/tmp/old','done','2026-01-01T00:00:00')")
            conn.commit()
        from gov_bots import GovBotService

        service = GovBotService(FakeBotAudit(), path, start_scheduler=False)
        try:
            cols = {row["name"] for row in service._db.execute(
                "PRAGMA table_info(bot_runs)").fetchall()}
            self.assertTrue({"label", "brief", "capabilities", "spec_sha256",
                             "plan_id", "ephemeral"} <= cols)
            old = service.get_run("bot-old")
            self.assertEqual(old["target"], "/tmp/old")
            self.assertEqual(old["capabilities"], [])
            self.assertFalse(old["ephemeral"])
        finally:
            service.shutdown()


class FakeBotAudit:
    """Minimal audit double: dispatch returns a job that immediately succeeds."""

    def __init__(self):
        self.jobs = {}

    def bundles(self):
        return {"bundles": []}

    def chain(self, audit_id):
        return {"chain_intact": True, "count": 1}

    def start_run(self, target, adapter=None, *, target_md=None, osv_snapshot=None):
        job_id = f"job-{len(self.jobs) + 1}"
        self.jobs[job_id] = {"job_id": job_id, "status": "done",
                             "audit_id": f"audit-{len(self.jobs) + 1}",
                             "findings": 0, "evidence": 0}
        return job_id

    def job_status(self, job_id):
        return dict(self.jobs.get(job_id) or {})

    def bundle(self, audit_id):
        return {"audit_id": audit_id, "findings": []}


class LegacyDatabaseUpgradeTests(unittest.TestCase):
    def test_old_plan_tables_are_additively_upgraded_without_losing_rows(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        db = pathlib.Path(tmp.name) / "old.sqlite"
        with sqlite3.connect(db) as conn:
            conn.executescript("""
                CREATE TABLE gov_plans (
                    id TEXT PRIMARY KEY, objective TEXT NOT NULL,
                    target TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'proposed',
                    planner_model TEXT NOT NULL DEFAULT '', planner_tokens INTEGER NOT NULL DEFAULT 0,
                    planner_cost_microusd INTEGER NOT NULL DEFAULT 0, error TEXT,
                    created TEXT NOT NULL, approved_at TEXT, executed_at TEXT
                );
                CREATE TABLE gov_plan_steps (
                    id TEXT PRIMARY KEY, plan_id TEXT NOT NULL, seq INTEGER NOT NULL,
                    agent_type TEXT NOT NULL, objective TEXT NOT NULL DEFAULT '',
                    target TEXT NOT NULL DEFAULT '', deps TEXT NOT NULL DEFAULT '',
                    checks TEXT NOT NULL DEFAULT '', done_when TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'pending', run_id TEXT,
                    result_json TEXT, started_at TEXT, finished_at TEXT
                );
                CREATE TABLE gov_plan_events (
                    id TEXT PRIMARY KEY, plan_id TEXT NOT NULL, seq INTEGER NOT NULL,
                    type TEXT NOT NULL, payload_json TEXT NOT NULL,
                    prev_sha256 TEXT NOT NULL, sha256 TEXT NOT NULL, created TEXT NOT NULL
                );
            """)
            conn.execute(
                "INSERT INTO gov_plans (id,objective,target,status,created)"
                " VALUES ('plan-old','旧计划','/tmp/old','proposed','2026-01-01T00:00:00')")
            conn.execute(
                "INSERT INTO gov_plan_steps (id,plan_id,seq,agent_type,objective,target,deps,checks,done_when,status)"
                " VALUES ('plan-old-s1','plan-old',1,'auditor','旧步骤','/tmp/old','',"
                "'bundle.exists','旧完成条件','pending')")
        bots = FakeBots()
        service = GovPlanService(bots, db, poll_interval=0.01)
        try:
            cols = {row["name"] for row in service._db.execute(
                "PRAGMA table_info(gov_plan_steps)").fetchall()}
            self.assertTrue({"label", "brief", "capabilities", "definition_json",
                             "spec_sha256", "ephemeral"} <= cols)
            plan_cols = {row["name"] for row in service._db.execute(
                "PRAGMA table_info(gov_plans)").fetchall()}
            self.assertIn("envelope_json", plan_cols)
            old = service.get("plan-old")
            self.assertIsNotNone(old)
            self.assertEqual(old["steps"][0]["objective"], "旧步骤")
            self.assertEqual(old["steps"][0]["label"], "审计员")
            self.assertEqual(old["steps"][0]["capabilities"], ["audit.target"])
            self.assertFalse(old["steps"][0]["ephemeral"])
            # New dynamic plans still work on the upgraded DB.
            result = service.propose(
                "新动态计划", target="/tmp/new",
                agents=[dict(DYNAMIC_AGENTS[0])],
            )
            self.assertTrue(result["ok"], result.get("error"))
            self.assertEqual(service.get(result["id"])["steps"][0]["label"], "目标审计员")
            self.assertEqual(service.get("plan-old")["steps"][0]["objective"], "旧步骤")
        finally:
            service.shutdown()


if __name__ == "__main__":
    unittest.main()
