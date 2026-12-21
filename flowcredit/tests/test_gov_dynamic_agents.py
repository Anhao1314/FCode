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
    def __init__(self):
        self.audit = FakeAudit()
        self.started = []
        self.runs = {}
        self.polls = {}
        self.counter = 0

    def start_run(self, bot_id, target, *, trigger="manual",
                  require_approval=False, source="team"):
        self.counter += 1
        run_id = f"bot-{self.counter}"
        self.runs[run_id] = {
            "run_id": run_id, "bot_id": bot_id, "target": target,
            "status": "queued", "findings": 2, "evidence": 1,
            "audit_id": f"audit-{self.counter}", "chain_intact": True,
            "error": "",
        }
        self.started.append((bot_id, target))
        return dict(self.runs[run_id])

    def get_run(self, run_id):
        run = self.runs[run_id]
        self.polls[run_id] = self.polls.get(run_id, 0) + 1
        if run["status"] == "queued" and self.polls[run_id] >= 2:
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
