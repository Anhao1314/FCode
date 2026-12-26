import test from "node:test";
import assert from "node:assert/strict";

import {
  govPlanCardHtml, govPlanListHtml, govPlanProposalHtml,
  planStatusLabel, planStatusTone,
} from "../core/gov-plans.js";

const plan = {
  id: "plan-abc123",
  objective: "评估 example.com 的 Web 攻击面",
  target: "https://example.com",
  status: "proposed",
  envelope: { max_agents: 3, max_total_calls: 8 },
  planner_model: "glm-test",
  chain_count: 1,
  chain_intact: true,
  step_counts: { pending: 3 },
  steps: [
    {
      seq: 1, label: "目标审计员", brief: "对授权目标执行离线审计。",
      capabilities: ["audit.target"], agent_type: "auditor",
      deps: [], checks: ["bundle.exists", "chain.intact"],
      status: "pending", run_id: null,
      definition: { budget: { calls: 2, seconds: 600 } },
    },
    {
      seq: 2, label: "证据复核员", brief: "独立复核链与证据。",
      capabilities: ["verify.chain"], agent_type: "verifier",
      deps: [1], checks: ["chain.intact"], status: "pending", run_id: null,
    },
    {
      seq: 3, label: "优先级分析员", brief: "给出跟进优先级。",
      capabilities: ["analyze.findings"], agent_type: "analyst",
      deps: [1], checks: ["triage.recorded"], status: "pending", run_id: null,
    },
  ],
};

test("plan status labels and tones are a closed vocabulary", () => {
  assert.equal(planStatusLabel("proposed"), "待批准");
  assert.equal(planStatusLabel("executing"), "执行中");
  assert.equal(planStatusLabel("cancelled"), "已取消");
  assert.equal(planStatusLabel("weird"), "weird");
  assert.equal(planStatusTone("failed"), "bad");
  assert.equal(planStatusTone("completed"), "ok");
  assert.equal(planStatusTone("unknown"), "");
});

test("a proposed plan shows dynamic agents, capabilities, deps and the envelope", () => {
  const html = govPlanCardHtml(plan);
  assert.match(html, /data-gov-plan="plan-abc123"/);
  assert.match(html, /data-plan-status="proposed"/);
  assert.match(html, /评估 example\.com 的 Web 攻击面/);
  assert.match(html, /待批准/);
  assert.match(html, /≤ 3 个子代理 · ≤ 8 次调用/);
  assert.match(html, /目标审计员/);
  assert.match(html, /证据复核员/);
  assert.match(html, /优先级分析员/);
  assert.match(html, /<code>audit\.target<\/code>/);
  assert.match(html, /<code>verify\.chain<\/code>/);
  assert.match(html, /依赖 #1/);
  assert.match(html, /调用 2 · 秒数 600/);
  assert.match(html, /宿主检查 2 项/);
  assert.match(html, /3 个子代理/);
  assert.match(html, /data-gov-plan-approve="plan-abc123"/);
  assert.match(html, /data-gov-plan-reject="plan-abc123"/);
  assert.match(html, /data-gov-plan-cancel="plan-abc123"/);
  assert.match(html, /批准后按依赖派发/);
  // No execution path or editable controls beyond the explicit buttons.
  assert.doesNotMatch(html, /<input|<textarea|<select/);
});

test("approved and executing plans expose only cancel, terminal plans expose nothing", () => {
  for (const status of ["approved", "executing"]) {
    const html = govPlanCardHtml({ ...plan, status });
    assert.match(html, new RegExp(`data-gov-plan-cancel`), status);
    assert.doesNotMatch(html, /data-gov-plan-approve/);
    assert.doesNotMatch(html, /data-gov-plan-reject/);
  }
  for (const status of ["completed", "failed", "rejected", "cancelled"]) {
    const html = govPlanCardHtml({ ...plan, status });
    assert.doesNotMatch(html, /data-gov-plan-(approve|reject|cancel)/, status);
  }
});

test("busy state disables every action while a request is in flight", () => {
  const html = govPlanCardHtml(plan, { busy: true });
  for (const action of ["approve", "reject", "cancel"]) {
    assert.match(html, new RegExp(`data-gov-plan-${action}="plan-abc123"[^>]*disabled`));
  }
});

test("step failures and plan errors are shown, never hidden", () => {
  const failed = {
    ...plan,
    status: "failed",
    error: "声明检查未通过：chain.intact: chain_intact=False events=3",
    chain_intact: false,
    step_counts: { succeeded: 1, failed: 1, skipped: 1 },
    steps: [
      { ...plan.steps[0], status: "succeeded", run_id: "bot-1" },
      { ...plan.steps[1], status: "failed", run_id: "bot-2",
        result: { error: "声明检查未通过：chain.intact" } },
      { ...plan.steps[2], status: "skipped" },
    ],
  };
  const html = govPlanCardHtml(failed);
  assert.match(html, /失败/);
  assert.match(html, /计划链校验失败/);
  assert.match(html, /声明检查未通过/);
  assert.match(html, /bot-1/);
  assert.match(html, /bot-2/);
  assert.match(html, /已跳过/);
  assert.match(html, /完成 1 · 失败 1 · 已跳过 1/);
});

test("legacy plans without labels or capabilities still render truthfully", () => {
  const legacy = {
    id: "plan-old", objective: "旧计划", status: "proposed",
    steps: [{ seq: 1, agent_type: "auditor", objective: "审计",
              capabilities: ["audit.target"], deps: [], checks: ["bundle.exists"],
              status: "pending" }],
  };
  const html = govPlanCardHtml(legacy);
  assert.match(html, /子代理 1/);
  assert.match(html, /审计/);
  assert.match(html, /audit\.target/);
  assert.doesNotMatch(html, /undefined/);
});

test("list and proposal wrappers stay empty without facts and escape hostile text", () => {
  assert.match(govPlanListHtml([]), /还没有计划/);
  assert.equal(govPlanCardHtml(null), "");
  assert.equal(govPlanProposalHtml({}), "");
  const hostile = govPlanCardHtml({
    ...plan,
    objective: '<img src=x onerror=alert(1)>',
    error: '<script>bad()</script>',
    steps: [{ ...plan.steps[0], label: '<b>evil</b>', brief: '<i>x</i>' }],
  });
  assert.ok(!hostile.includes("<img src=x"));
  assert.ok(!hostile.includes("<script>bad()"));
  assert.ok(!hostile.includes("<b>evil</b>"));
  assert.match(hostile, /&lt;img src=x/);
  assert.match(govPlanProposalHtml({ plan }), /data-gov-plan="plan-abc123"/);
});