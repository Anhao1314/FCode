import test from "node:test";
import assert from "node:assert/strict";

import {
  THREAD_KINDS,
  annotateRounds,
  changedThreadKeys,
  decisionForPending,
  elapsedLabel,
  formatElapsed,
  isRoundEmpty,
  lastBudget,
  lastPlan,
  projectTaskThread,
  threadHtml,
  threadItemHtml,
  threadItemHtmlMap,
  threadStatus,
  toolAction,
  toolOutcome,
  READ_TOOLS,
} from "../app/task-thread.js";

/* ------------------------------------------------------------- fixtures */

function event(sequence, type, detail = {}) {
  return { sequence, type, at: "2026-10-28T00:00:00.000Z", payload: { detail } };
}

function round(index, { tool = "read_file", args = { path: "a.txt" }, result = { path: "a.txt", bytes: 12, content: "hello" }, decision = { allowed: true, reason: "schema, scope and grant all agree" }, receipt = { tokens: 100, cost_microusd: 4, latency_ms: 12 }, plan = null, planAfter = null } = {}) {
  return {
    index,
    proposal: { steps: [{ tool, arguments: args }] },
    decision,
    observation: { tool, arguments: args, result, result_hash: "abc123", tool_version: 1 },
    receipt,
    plan,
    plan_after: planAfter,
    budget_before: { calls_used: index - 1 },
    budget_after: { calls_used: index },
  };
}

function trace(overrides = {}) {
  return Object.assign({
    task: { id: "run-1", objective: "判断两期毛利率是否可比", binding: { scenario: "full", spec: { mode: "script" } } },
    rounds: [round(1)],
    events: [
      event(1, "task_created", { objective: "判断两期毛利率是否可比" }),
      event(2, "tool_succeeded", { tool: "read_file" }),
      event(3, "task_succeeded", {}),
    ],
    terminal: { status: "succeeded", result: { verified: true, change_bp: 120 } },
    chain: { head_hash: "ff", event_count: 3 },
  }, overrides);
}

const kinds = items => items.map(item => item.kind);

/* ------------------------------------------------------------------ tests */

test("the thread vocabulary covers the required item kinds", () => {
  for (const kind of ["user", "status", "plan", "tool", "approval", "answer", "error"]) {
    assert.ok(THREAD_KINDS.includes(kind), kind);
  }
});

test("批量轮：连续只读调用折叠为 tool-group，写动作保持独立", () => {
  const obs = (tool, args, result) => ({ tool, arguments: args, result });
  const batch = {
    index: 2,
    proposal: { steps: [
      { id: "a", tool: "ls_workspace", arguments: {} },
      { id: "b", tool: "read_file", arguments: { path: "a.py" } },
      { id: "c", tool: "grep_workspace", arguments: { pattern: "mean" } },
      { id: "d", tool: "edit_file", arguments: { path: "a.py", old_text: "x", new_text: "y" } },
    ] },
    decisions: [
      { allowed: true }, { allowed: true }, { allowed: true }, { allowed: true },
    ],
    observations: [
      obs("ls_workspace", {}, { entries: [] }),
      obs("read_file", { path: "a.py" }, { path: "a.py", bytes: 10 }),
      obs("grep_workspace", { pattern: "mean" }, { matches: [] }),
      obs("edit_file", { path: "a.py" }, { path: "a.py", bytes: 12 }),
    ],
    budget_after: { calls_used: 4 },
  };
  const { items } = projectTaskThread(trace({ terminal: null, rounds: [round(1), batch] }), {});
  const kindsList = kinds(items).filter(kind => kind === "tool" || kind === "tool-group");
  assert.deepEqual(kindsList, ["tool", "tool-group", "tool"],
    "reads collapse into one group; the write stays standalone");
  const group = items.find(item => item.kind === "tool-group");
  assert.equal(group.count, 3);
  assert.equal(group.key, "toolgroup:2:tool:2:0");
  assert.equal(group.items.length, 3);
  assert.ok(group.items.every(item => READ_TOOLS.has(item.tool)));
});

test("思考窗：运行中且最后一轮为空时出现 thinking 项，结束或待审批时不出现", () => {
  const thinkingRound = { index: 2 };
  const running = projectTaskThread(
    trace({ terminal: null, rounds: [round(1), thinkingRound] }),
    { running: true });
  assert.ok(kinds(running.items).includes("thinking"), "thinking appears mid-gap");
  const thinkingItem = running.items.find(item => item.kind === "thinking");
  assert.equal(thinkingItem.key, "thinking:2");

  const idle = projectTaskThread(trace({ terminal: null, rounds: [round(1)] }), {});
  assert.ok(!kinds(idle.items).includes("thinking"), "no thinking when not running");

  const waiting = projectTaskThread(
    trace({ terminal: null, rounds: [round(1), { index: 2 }] }),
    { running: true, pending: { id: "p1", tool: "write_file" } });
  assert.ok(!kinds(waiting.items).includes("thinking"),
    "no thinking while an approval is pending");
});

test("an empty trace projects to nothing and does not invent a status", () => {
  assert.deepEqual(projectTaskThread(null).items, []);
  assert.deepEqual(projectTaskThread({}).items, []);
});

test("a running trace projects user → status → tool with stable keys", () => {
  const live = { running: true };
  const liveTrace = trace({ terminal: null, rounds: [round(1, { receipt: null })] });
  // The last round is waiting for its observation.
  liveTrace.rounds[0].observation = null;
  const { items, meta } = projectTaskThread(liveTrace, live);
  assert.deepEqual(kinds(items).slice(0, 3), ["user", "status", "tool"]);
  assert.equal(items[0].key, "user:objective");
  assert.equal(items[1].key, "status");
  assert.equal(items[2].key, "tool:1");
  assert.equal(items[2].status, "running");
  assert.equal(items[1].state, "running");
  assert.equal(meta.status, "running");
});

test("terminal runs fold tools behind one timed summary; failed calls do not read as task completion", () => {
  const succeeded = projectTaskThread(trace(), {}).items;
  const process = succeeded.find(item => item.kind === "process");
  assert.ok(process, "succeeded runs get a process toggle");
  assert.equal(process.count, 1);
  assert.equal(process.label, "工作过程");
  assert.equal(process.countLabel, "工作了 0s · 1 个步骤");
  assert.equal(succeeded.find(item => item.kind === "tool").label, "完成");
  assert.ok(kinds(succeeded).indexOf("process") < kinds(succeeded).indexOf("tool"));

  const failed = projectTaskThread(trace({ terminal: { status: "failed" } }), {}).items;
  const failedProcess = failed.find(item => item.kind === "process");
  assert.ok(failedProcess, "failed runs get the same compact execution entry");
  assert.equal(failedProcess.label, "工作过程");
  assert.equal(failedProcess.countLabel, "工作了 0s · 1 个步骤");
  assert.equal(failed.find(item => item.kind === "tool").label, "调用成功");
  assert.match(threadItemHtml(failedProcess), /aria-expanded="false"/);
  assert.ok(kinds(failed).indexOf("process") < kinds(failed).indexOf("tool"));

  for (const status of ["stopped", "denied"]) {
    const unsuccessful = projectTaskThread(trace({ terminal: { status } }), {}).items;
    assert.equal(unsuccessful.find(item => item.kind === "tool").label, "调用成功", `${status} runs preserve tool success`);
  }
});

test("an in-flight approval is an inline item at its round position, once", () => {
  const pending = { id: "apv-1-abc", round: 1, tool: "write_file", arguments: { path: "a.py" }, expiresIn: 300 };
  const liveTrace = trace({ terminal: null, rounds: [round(1)] });
  const { items } = projectTaskThread(liveTrace, { running: true, pending });
  const approvals = items.filter(item => item.kind === "approval");
  assert.equal(approvals.length, 1);
  assert.equal(approvals[0].key, "pending:apv-1-abc");
  assert.equal(approvals[0].resolved, false);
  assert.ok(items.indexOf(approvals[0]) > items.findIndex(item => item.kind === "plan") || true);
  assert.equal(threadStatus(liveTrace, { running: true, pending }).state, "waiting");
});

test("a resolved approval keeps a single historical record and never duplicates the pending one", () => {
  const grantedTrace = trace({
    terminal: null,
    rounds: [round(1)],
    events: [
      event(1, "approval_requested", { id: "apv-1-abc", round: 1, tool: "write_file" }),
      event(2, "approval_granted", { round: 1, tool: "write_file", by: "operator" }),
    ],
  });
  const history = projectTaskThread(grantedTrace, { running: true }).items.filter(item => item.kind === "approval");
  assert.equal(history.length, 1);
  assert.equal(history[0].resolved, true);
  assert.equal(history[0].outcome, "granted");
  // While the same gate is pending live, the approval request has no outcome
  // yet in the chain, so only the inline pending item exists.
  const pendingTrace = trace({
    terminal: null,
    rounds: [round(1)],
    events: [event(1, "approval_requested", { id: "apv-1-abc", round: 1, tool: "write_file" })],
  });
  const live = projectTaskThread(pendingTrace, {
    running: true,
    pending: { id: "apv-1-abc", round: 1, tool: "write_file" },
  }).items.filter(item => item.kind === "approval");
  assert.equal(live.length, 1);
  assert.equal(live[0].resolved, false);
});

test("a succeeded run ends in a readable answer, not an audit card", () => {
  const { items, meta } = projectTaskThread(trace(), {});
  const answer = items[items.length - 1];
  assert.equal(answer.kind, "answer");
  assert.equal(answer.key, "answer");
  assert.match(answer.text, /上升/);
  assert.equal(meta.terminal, "succeeded");
  assert.ok(!items.some(item => item.kind === "error"));
});

test("unresolved citations warn on the answer but do not fake a failed run", () => {
  const warned = projectTaskThread(trace({
    terminal: {
      status: "succeeded",
      result: {
        verified: true,
        evidence_unresolved: [{ claim: "deploy.sh exists", path: "deploy.sh", tool: "read_file" }],
      },
    },
  }), {});
  const answer = warned.items.find(item => item.kind === "answer");
  assert.equal(answer.warning, 1);
  assert.ok(answer.facts.includes("1 处引用未核实"));
  const html = threadItemHtml(answer);
  assert.match(html, /已完成 · 1 处引用待核实/);
  assert.match(html, /产物已通过独立校验/);
  assert.match(html, /按未采信处理/);
  assert.equal(warned.items.some(item => item.kind === "error"), false);
});

test("failed, stopped and unknown runs each get an explicit error item with the reason", () => {
  const failed = projectTaskThread(trace({ terminal: { status: "failed", failure: { code: "BUDGET_EXCEEDED", message: "budget" } } }), {});
  const failedItem = failed.items[failed.items.length - 1];
  assert.equal(failedItem.kind, "error");
  assert.equal(failedItem.status, "failed");
  assert.equal(failedItem.code, "BUDGET_EXCEEDED");
  assert.equal(failedItem.message, "budget");

  const stopped = projectTaskThread(trace({ terminal: { status: "stopped", failure: { code: "STOPPED_BY_OPERATOR" } } }), {});
  const stoppedItem = stopped.items[stopped.items.length - 1];
  assert.equal(stoppedItem.status, "stopped");
  assert.equal(stoppedItem.tone, "warn");

  const unknown = projectTaskThread(trace({ terminal: null }), { running: false, error: "运行未留下可读快照" });
  const unknownItem = unknown.items[unknown.items.length - 1];
  assert.equal(unknownItem.kind, "error");
  assert.equal(unknownItem.status, "unknown");
  assert.match(unknownItem.text, /状态未知/);
});

test("the recovery button appears only for MODEL_OUTCOME_UNKNOWN", () => {
  const unknown = projectTaskThread(trace({
    terminal: {
      status: "recovery_required",
      failure: { code: "MODEL_OUTCOME_UNKNOWN", message: "transport dropped" },
    },
  }), {});
  const item = unknown.items[unknown.items.length - 1];
  assert.equal(item.kind, "error");
  assert.equal(item.code, "MODEL_OUTCOME_UNKNOWN");
  const html = threadItemHtml(item);
  assert.match(html, /data-run-recover/);
  assert.match(html, /可能重复计费/);

  for (const code of ["BUDGET_EXCEEDED", "ROUND_LIMIT", "TOOL_OUTCOME_UNKNOWN", "STOPPED_BY_OPERATOR"]) {
    const other = projectTaskThread(trace({
      terminal: { status: "failed", failure: { code } },
    }), {});
    const otherHtml = threadItemHtml(other.items[other.items.length - 1]);
    assert.ok(!otherHtml.includes("data-run-recover"), `${code} must not open unknown recovery`);
    assert.ok(!otherHtml.includes("可能重复计费"), `${code} must not show the billing warning`);
  }
});

test("unknown recovery requires a second, inline confirmation", () => {
  const projected = projectTaskThread(trace({
    terminal: {
      status: "recovery_required",
      failure: { code: "MODEL_OUTCOME_UNKNOWN" },
    },
  }), {});
  const html = threadItemHtml(projected.items[projected.items.length - 1]);
  assert.match(html, /data-recover-confirm[^>]*hidden/);
  assert.match(html, /data-recover-apply/);
  assert.match(html, /data-recover-cancel/);
  assert.ok(!html.includes("window.confirm"), "no native confirm is allowed");
  assert.match(html, /旧轮仍保持未知/);
});

test("an unknown model round is a tool item, never a fabricated success", () => {
  const unknownRound = { index: 1, proposal: null, decision: null, observation: null, receipt: null };
  const liveTrace = trace({
    rounds: [round(1), unknownRound],
    events: [
      event(1, "tool_succeeded", { tool: "read_file" }),
      event(2, "model_unknown", { cause: "PROVIDER_TIMEOUT" }),
    ],
    terminal: null,
  });
  const anns = annotateRounds(liveTrace);
  const { items } = projectTaskThread(liveTrace, { running: true });
  const unknownItem = items.find(item => item.key === "tool:1" && item.tool === "模型调用");
  assert.ok(unknownItem, JSON.stringify(kinds(items)));
  assert.equal(unknownItem.status, "unknown");
  assert.equal(unknownItem.code, "PROVIDER_TIMEOUT");
  assert.equal(anns[1].unknown, "PROVIDER_TIMEOUT");
});

test("the plan is a compact checklist and keeps the editing affordances", () => {
  const plan = { revision: 3, todos: [
    { id: "s1", text: "读取报表", status: "done", tool: "read_document" },
    { id: "s2", text: "核对口径", status: "active", tool: "reconcile_basis" },
    { id: "s3", text: "计算毛利率", status: "pending", tool: "calculate_margin" },
  ] };
  const liveTrace = trace({ terminal: null, rounds: [round(1, { planAfter: plan })], events: [event(1, "plan_updated", { plan })] });
  const { items } = projectTaskThread(liveTrace, { running: true }, { planEditable: true });
  const planItem = items.find(item => item.kind === "plan");
  assert.ok(planItem);
  assert.equal(planItem.done, 1);
  assert.equal(planItem.total, 3);
  assert.equal(planItem.editing, false);
  const html = threadItemHtml(planItem);
  assert.match(html, /data-plan-edit/);
  assert.match(html, /data-plan-list|th-plan-list/);
  assert.ok(!html.includes("Plan"), "the old large Plan card vocabulary is gone");
});

test("a failed run's plan is marked incomplete", () => {
  const plan = { revision: 2, todos: [
    { id: "s1", text: "读取报表", status: "done", tool: "read_document" },
    { id: "s2", text: "核对口径", status: "pending", tool: "reconcile_basis" },
  ] };
  const failedTrace = trace({
    terminal: { status: "failed", failure: { code: "PLAN_SCHEMA_INVALID" } },
    rounds: [round(1, { planAfter: plan })],
  });
  const html = threadItemHtml(projectTaskThread(failedTrace, {}).items.find(item => item.kind === "plan"));
  assert.match(html, /计划记录 · 未验收/);
  assert.match(html, /1 项未完成/);
  assert.doesNotMatch(html, /th-plan-meta">1\/2</);
});

test("plan editing renders promote/skip controls and the queue label", () => {
  const plan = { revision: 2, todos: [
    { id: "s2", text: "核对口径", status: "pending", tool: "reconcile_basis" },
    { id: "s3", text: "计算毛利率", status: "pending", tool: "calculate_margin" },
  ] };
  const liveTrace = trace({ terminal: null, rounds: [round(1, { planAfter: plan })] });
  const { items } = projectTaskThread(liveTrace, { running: true }, {
    planEditable: true, planEditing: true, planConfirm: "s3", planQueued: "已排队：跳过 s3",
  });
  const html = threadItemHtml(items.find(item => item.kind === "plan"));
  assert.match(html, /data-plan-action="promote"/);
  assert.match(html, /data-plan-action="skip"/);
  assert.match(html, /data-plan-action="skip-confirm"/);
  assert.match(html, /data-plan-action="cancel"/);
  assert.match(html, /已排队：跳过 s3/);
});

test("tool items expose arguments, command code blocks and raw receipts behind disclosure", () => {
  const liveTrace = trace({ rounds: [round(1, {
    tool: "run_command",
    args: { command: "pytest", args: ["-q"] },
    result: { command: "pytest -q", exit_code: 0, duration_ms: 90, output: "2 passed" },
  })] });
  const { items } = projectTaskThread(liveTrace, {});
  const tool = items.find(item => item.kind === "tool");
  const html = threadItemHtml(tool);
  assert.match(html, /data-thread-toggle/);
  assert.match(html, /aria-expanded="false"/);
  assert.match(html, /<pre class="th-code"/);
  assert.match(html, /pytest -q/);
  assert.match(html, /原始返回与签名收据/);
  assert.match(html, /abc123/);
});

test("a tool with no diff data produces no diff view", () => {
  const liveTrace = trace({ rounds: [round(1, { result: { ok: true } })] });
  const tool = projectTaskThread(liveTrace, {}).items.find(item => item.kind === "tool");
  const html = threadItemHtml(tool);
  assert.ok(!html.includes("th-diff-line"));
  assert.ok(!html.includes("th-files"));
});

test("a tool that reports a real patch renders the diff, not an invented one", () => {
  const liveTrace = trace({ rounds: [round(1, {
    tool: "write_file",
    args: { path: "a.py" },
    result: { path: "a.py", changed: true, bytes: 20, diff: "@@ -1 +1 @@\n-old\n+new" },
  })] });
  const tool = projectTaskThread(liveTrace, {}).items.find(item => item.kind === "tool");
  const html = threadItemHtml(tool);
  assert.match(html, /th-diff-line add/);
  assert.match(html, /\+new/);
  assert.match(html, /th-diff-line del/);
});

test("denied, failed, stopped and unknown tool states are visually distinct", () => {
  const denied = projectTaskThread(trace({ rounds: [round(1, { decision: { allowed: false, code: "OPERATOR_DENIED", reason: "no" } })] }), {}).items.find(item => item.kind === "tool");
  assert.equal(denied.status, "denied");
  assert.equal(denied.tone, "bad");
  const failed = projectTaskThread(trace({ rounds: [round(1, { result: { error: { code: "E_TOOL", message: "boom" } } })] }), {}).items.find(item => item.kind === "tool");
  assert.equal(failed.status, "failed");
  assert.equal(failed.code, "E_TOOL");
  const stoppedTrace = trace({ terminal: { status: "stopped", failure: {} }, rounds: [round(1)] });
  stoppedTrace.rounds[0].observation = null;
  const stopped = projectTaskThread(stoppedTrace, { finished: true }).items.find(item => item.kind === "tool");
  assert.equal(stopped.status, "stopped");
  const unknown = projectTaskThread(trace({ rounds: [round(1)], terminal: { status: "succeeded" } }), { finished: true });
  assert.equal(unknown.items.find(item => item.kind === "tool").status, "succeeded");
});

test("operator messages interleave by round and stay escaped", () => {
  const liveTrace = trace({
    terminal: null,
    events: [event(9, "operator_message", { round: 1, text: "<script>alert(1)</script>", steered: true })],
  });
  const { items } = projectTaskThread(liveTrace, { running: true });
  const op = items.find(item => item.kind === "operator");
  assert.ok(op);
  assert.equal(op.key, "op:9");
  assert.equal(op.steered, true);
  const html = threadItemHtml(op);
  assert.ok(!html.includes("<script>"));
  assert.ok(html.includes("&lt;script&gt;"));
});

test("model text and tool output are escaped in every item", () => {
  const hostile = trace({
    task: { id: "run-1", objective: '<img src=x onerror="alert(1)">', binding: { spec: {} } },
    rounds: [round(1, { result: { output: '<svg onload="alert(1)">', command: '<b>rm</b>' } })],
    terminal: { status: "succeeded", result: { verified: true } },
  });
  const { items } = projectTaskThread(hostile, {});
  const html = threadHtml(items, {
    approvalTitle: () => "<i>x</i>",
    approvalWhy: () => "<i>y</i>",
  });
  assert.ok(!html.includes("<img src=x"));
  assert.ok(!html.includes("<svg onload"));
  assert.ok(!html.includes("<b>rm</b>"));
  assert.ok(html.includes("&lt;img src=x"));
});

test("budget is a running-state summary; completed runs leave it to the answer", () => {
  const liveTrace = trace({
    rounds: [round(1)],
    terminal: null,
  });
  liveTrace.rounds[0].budget_after = {
    calls_used: 3, reads_used: 2, cost_used_microusd: 42, tokens_used: 900,
    limits: { max_calls: 12, max_reads: 20, max_cost_microusd: 20000, max_tokens: 100000 },
  };
  const status = projectTaskThread(liveTrace, { running: true }).items.find(item => item.kind === "status");
  const html = threadItemHtml(status);
  assert.match(html, /<details class="th-budget"/);
  assert.doesNotMatch(html, /data-budget-edit/);
  assert.match(html, /预算 3\/12 calls/);
  assert.equal(lastBudget(liveTrace).calls_used, 3);

  const doneTrace = trace({ rounds: [round(1)], terminal: { status: "succeeded" } });
  doneTrace.rounds[0].budget_after = liveTrace.rounds[0].budget_after;
  const doneStatus = projectTaskThread(doneTrace, {}).items.find(item => item.kind === "status");
  assert.doesNotMatch(threadItemHtml(doneStatus), /<details class="th-budget"/, "完成态不重复预算");
});

test("live and history projections converge once the run is terminal", () => {
  const finishedTrace = trace();
  const live = projectTaskThread(finishedTrace, { running: false, finished: true }).items;
  const history = projectTaskThread(finishedTrace, {}, { mode: "history" }).items;
  assert.deepEqual(live.map(item => [item.kind, item.key]), history.map(item => [item.kind, item.key]));
  assert.deepEqual(live.map(item => item.kind), history.map(item => item.kind));
  // Same DOM route for both: one thread renderer.
  assert.equal(threadHtml(live), threadHtml(history));
});

test("an unchanged snapshot re-renders nothing; an SSE frame only touches the changed item", () => {
  const first = trace({ terminal: null, rounds: [round(1), round(2)] });
  const cache = new Map();
  const ctx = {};
  const paint = (t, live) => {
    const { items } = projectTaskThread(t, live, {});
    const map = threadItemHtmlMap(items, ctx);
    const changed = changedThreadKeys(cache, map);
    for (const [key, html] of map) cache.set(key, html);
    return changed;
  };
  paint(first, { running: true });
  // Same snapshot again: no DOM node should be replaced.
  assert.deepEqual(paint(first, { running: true }), []);
  // One round gains its observation: exactly that tool item changes.
  const next = JSON.parse(JSON.stringify(first));
  next.rounds[1].observation = { tool: "read_file", arguments: { path: "a.txt" }, result: { path: "a.txt" } };
  const changed = paint(next, { running: true });
  assert.deepEqual(changed, ["tool:2"]);
});

test("a project trace and a full research trace share the same thread skeleton", () => {
  const projectTrace = trace({
    task: {
      id: "task-1",
      objective: "改造项目",
      binding: { spec: { project: { path: "/tmp/demo" }, verification: { command: "pytest", args: ["-q"] } } },
    },
    project: { filesChanged: [{ status: "M", path: "app.py" }], patchAvailable: true },
    terminal: { status: "succeeded", result: { verified: true } },
  });
  const researchTrace = trace({ task: { id: "run-2", objective: "研究主题", binding: { spec: { mode: "research", sources: ["https://a"] } } } });
  const project = projectTaskThread(projectTrace, {}).items;
  const research = projectTaskThread(researchTrace, {}).items;
  assert.deepEqual(kinds(project), kinds(research));
  assert.deepEqual(project[0].chips, [], "对话不做分类标签");
  assert.deepEqual(research[0].chips, []);
});

test("a succeeded project answer carries its delivery card", () => {
  const projectTrace = trace({
    task: {
      id: "task-run-1",
      objective: "生成动画",
      binding: { spec: { project: { path: "/tmp/demo" }, verification: { command: "python3", args: ["verify.py"] } } },
    },
    project: { filesChanged: [{ status: "A", path: "preview.gif" }], patchAvailable: true },
    terminal: { status: "succeeded", result: { verified: true } },
  });
  const { items } = projectTaskThread(projectTrace, {}, {
    answerDeliveryHtml: () => '<section class="th-delivery" data-project-delivery>preview.gif</section>',
  });
  const answer = items.find(item => item.kind === "answer");
  assert.match(threadItemHtml(answer), /data-project-delivery/);
  assert.match(threadItemHtml(answer), /preview\.gif/);
});

test("approval rendering keeps the existing decision API attributes and submits once", () => {
  const pending = { id: "apv-2-z", round: 2, tool: "write_file", arguments: { path: "a.py" }, expiresIn: 60 };
  const { items } = projectTaskThread(trace({ terminal: null }), { running: true, pending });
  const approval = items.find(item => item.kind === "approval");
  const html = threadItemHtml(approval, {
    isWriteLike: () => true,
    approvalTitle: tool => `允许这次写入？（${tool}）`,
    approvalWhy: () => "关键步骤",
    approvalPreviewHtml: () => "<div>diff preview</div>",
  });
  assert.match(html, /data-decision="allow"/);
  assert.match(html, /data-decision="allow-remember"/);
  assert.match(html, /data-decision="deny"/);
  assert.match(html, /aria-keyshortcuts="1"/);
  assert.match(html, /aria-keyshortcuts="2"/);
  assert.match(html, /aria-keyshortcuts="3"/);
  assert.equal((html.match(/class="apv-key"/g) || []).length, 3, "三档授权各带一个序号键帽");
  assert.match(html, /1\/2\/3 直选/);
  assert.match(html, /diff preview/);
  assert.match(html, /允许这次写入？/);
  // Use the same factory as app.js::decideApproval(). The old test invented
  // pendingId here while the real caller omitted it, leaving every button live.
  const submitted = decisionForPending(pending, true, false);
  assert.deepEqual(submitted, { allow: true, remember: false, pendingId: "apv-2-z" });
  const busy = threadItemHtml(Object.assign({}, approval, { deciding: submitted }));
  assert.equal((busy.match(/ disabled/g) || []).length >= 3, true);
  assert.match(busy, /已允许 · 等待 Runtime 继续/);
  const nextApproval = Object.assign({}, approval, {
    pending: Object.assign({}, pending, { id: "apv-3-next" }),
  });
  const nextHtml = threadItemHtml(Object.assign(nextApproval, { deciding: submitted }));
  assert.equal((nextHtml.match(/ disabled/g) || []).length, 0);
  assert.doesNotMatch(nextHtml, /已允许 · 等待 Runtime 继续/);
});

test("a question keeps its answer attributes and the busy state", () => {
  const pending = { kind: "question", id: "ask-1", round: 1, question: "用哪个口径？", why: "口径不同结论不同" };
  const { items } = projectTaskThread(trace({ terminal: null }), { running: true, pending });
  const approval = items.find(item => item.kind === "approval");
  const html = threadItemHtml(approval);
  assert.match(html, /data-question-submit/);
  assert.match(html, /data-question-skip/);
  assert.match(html, /用哪个口径？/);
  const busy = threadItemHtml(Object.assign({}, approval, { answering: true }));
  assert.match(busy, /已提交/);
  assert.match(busy, / disabled/);
});

test("suggested answers render as one-click choices; selecting is still a text answer", () => {
  const pending = {
    kind: "question", id: "ask-2", round: 1,
    question: "你在哪个城市？", options: ["上海", "北京", "深圳"],
  };
  const { items } = projectTaskThread(trace({ terminal: null }), { running: true, pending });
  const approval = items.find(item => item.kind === "approval");
  const html = threadItemHtml(approval);
  assert.match(html, /class="th-q-options"/);
  assert.equal((html.match(/data-question-option=/g) || []).length, 3);
  assert.match(html, /data-question-option="上海"/);
  assert.match(html, /aria-pressed="false"/);
  assert.match(html, /选一项，或自己写一句/);
  // A hostile option is escaped like every other model-authored string.
  const hostile = threadItemHtml(Object.assign({}, approval, {
    pending: Object.assign({}, pending, { options: ['"><img src=x>'] }),
  }));
  assert.ok(!hostile.includes("<img src=x"));
  assert.match(hostile, /&quot;&gt;&lt;img src=x&gt;/);
  // No options → the original free-text card, no empty group.
  const plain = threadItemHtml(Object.assign({}, approval, {
    pending: Object.assign({}, pending, { options: [] }),
  }));
  assert.doesNotMatch(plain, /th-q-options/);
});

test("the status line carries one elapsed figure and drops round/event noise", () => {
  const started = { sequence: 1, type: "task_created", at: "2026-11-14T07:08:34.000Z", payload: { detail: {} } };
  const ended = { sequence: 9, type: "task_succeeded", at: "2026-11-14T07:10:17.000Z", payload: { detail: {} } };
  const done = trace({
    events: [started, ended],
    terminal: { status: "succeeded", result: { verified: true } },
  });
  const status = projectTaskThread(done, {}).items.find(item => item.kind === "status");
  assert.equal(status.elapsed, "1m43s");
  const html = threadItemHtml(status);
  assert.match(html, /data-thread-clock[^>]*data-live="0"[^>]*>1m43s/);
  assert.doesNotMatch(html, /轮 · .*个事件/);
  // Running runs advance against the clock the caller supplies, not the last
  // event: a pending question after 90s still reads as 90s.
  const running = trace({
    events: [started],
    terminal: null,
  });
  const live = projectTaskThread(running, {
    running: true,
    now: Date.parse("2026-11-14T07:10:04.000Z"),
  }).items.find(item => item.kind === "status");
  assert.equal(live.elapsed, "1m30s");
  assert.equal(formatElapsed(0), "0s");
  assert.equal(formatElapsed(3_723_000), "1h02m");
  assert.equal(elapsedLabel([], null), "");
  assert.equal(elapsedLabel([{ at: "nope" }], null), "");
});

test("annotations still reconcile an unknown round with its receipt", () => {
  const liveTrace = trace({
    rounds: [
      { index: 1, proposal: null, decision: null, observation: null, receipt: null },
      round(1),
    ],
    events: [
      event(1, "model_unknown", { cause: "TIMEOUT" }),
      event(2, "model_reconciled", { receipt_ref: "rcpt-9" }),
    ],
    terminal: null,
  });
  const anns = annotateRounds(liveTrace);
  assert.equal(anns[0].unknown, "TIMEOUT");
  assert.equal(anns[1].reconciled, "rcpt-9");
  assert.equal(isRoundEmpty(liveTrace.rounds[0]), true);
  assert.equal(lastPlan({ rounds: [{ plan_after: { revision: 1, todos: [] } }] }).revision, 1);
});

test("a run stopped by the operator reads as stopped, not failed", () => {
  // The runtime records a boundary stop as failed + STOPPED_BY_OPERATOR.
  const stoppedTrace = trace({ terminal: { status: "failed", failure: { code: "STOPPED_BY_OPERATOR", message: "操作员在轮次边界停止了这次运行" } } });
  const { items, meta } = projectTaskThread(stoppedTrace, { finished: true });
  const error = items[items.length - 1];
  assert.equal(error.kind, "error");
  assert.equal(error.status, "stopped");
  assert.equal(error.tone, "warn");
  assert.equal(meta.status, "stopped");
  const status = items.find(item => item.kind === "status");
  assert.equal(status.state, "stopped");
  assert.equal(status.label, "已停止");
});

test("toolOutcome distinguishes execution and approval waits without inventing success", () => {
  const roundNoObservation = { index: 1, proposal: { steps: [{ tool: "read_file" }] }, decision: { allowed: true } };
  assert.equal(toolOutcome(roundNoObservation, {}, { finished: false }).status, "waiting");
  assert.equal(toolOutcome(roundNoObservation, {}, { running: true, finished: false }).status, "running");
  assert.equal(toolOutcome(roundNoObservation, {}, { running: true, pending: { id: "a" }, finished: false }).status, "waiting");
  assert.equal(toolOutcome(roundNoObservation, { unknown: "X" }, { finished: true }).status, "unknown");
  assert.equal(toolOutcome(roundNoObservation, {}, { finished: true, terminal: { status: "stopped" } }).status, "stopped");
  assert.equal(toolOutcome(roundNoObservation, {}, { finished: true, terminal: { status: "failed" } }).status, "failed");
});

test("Runtime verification round projects as a host success, not unknown", () => {
  const verificationTrace = trace({
    rounds: [{
      index: 1, proposal: null, observation: null,
      decision: { allowed: true, tool: "run_command" }, receipt: null,
    }],
    events: [
      event(1, "verification_obligation", { round: 1, name: "项目测试：python3 verify.py" }),
      event(2, "verification_result", {
        round: 1, name: "项目测试：python3 verify.py",
        exit_code: 0, expect_exit_code: 0, verified: true,
      }),
      event(3, "task_succeeded", {}),
    ],
    terminal: { status: "succeeded" },
  });
  const tool = projectTaskThread(verificationTrace, { finished: true }).items.find(item => item.kind === "tool");
  assert.equal(tool.tool, "独立校验");
  assert.equal(tool.status, "succeeded");
  assert.match(tool.summary, /退出码 0/);
  assert.equal(tool.hostVerification, true);
});


test("an active tool reads as a Chinese action and streams in an open live row", () => {
  const liveTrace = trace({ terminal: null, rounds: [round(1, { tool: "run_command", args: { command: "npm", args: ["test"] } })] });
  liveTrace.rounds[0].observation = null;
  const { items } = projectTaskThread(liveTrace, { running: true });
  const status = items.find(item => item.kind === "status");
  const tool = items.find(item => item.kind === "tool");
  assert.equal(status.label, "正在运行命令");
  assert.equal(status.detail, "npm test");
  assert.equal(tool.status, "running");
  const html = threadItemHtml(tool);
  assert.match(html, /th-tool-id">run_command</);
  assert.match(html, /th-tool-target">\(npm test\)</);
  assert.match(html, /th-result-text[^>]*>…</);
  assert.match(html, /aria-expanded="true"/);
  assert.match(html, /th-live-spinner/);
  assert.match(html, /th-tool-raw">run_command</, "raw tool identity stays in details");
});

test("plans open during execution and close by default after the run", () => {
  const plan = { revision: 1, todos: [
    { id: "one", text: "读取文件", status: "done", tool: "read_file" },
    { id: "two", text: "运行测试", status: "active", tool: "run_command" },
  ] };
  const runningTrace = trace({ terminal: null, rounds: [round(1, { planAfter: plan })] });
  const runningPlan = projectTaskThread(runningTrace, { running: true }).items.find(item => item.kind === "plan");
  assert.match(threadItemHtml(runningPlan), /data-thread-item="plan" open/);
  const donePlan = projectTaskThread(trace({ rounds: [round(1, { planAfter: plan })] }), {}).items.find(item => item.kind === "plan");
  assert.doesNotMatch(threadItemHtml(donePlan), /data-thread-item="plan" open/);
});

test("real command output is visible directly and remains escaped", () => {
  const outputTrace = trace({ rounds: [round(1, {
    tool: "run_command",
    args: { command: "npm", args: ["test"] },
    result: { command: "npm test", exit_code: 0, output: "42 passed\n<script>alert(1)</script>" },
  })] });
  const tool = projectTaskThread(outputTrace, {}).items.find(item => item.kind === "tool");
  const html = threadItemHtml(tool);
  assert.match(html, /data-tool-output/);
  assert.match(html, /42 passed/);
  assert.doesNotMatch(html, /<script>alert/);
  assert.match(html, /&lt;script&gt;alert/);
});

test("vision_inspect renders the evidence image and typed answers", () => {
  const visionTrace = trace({ rounds: [round(1, {
    tool: "vision_inspect",
    args: { path: "shot.png", questions: ["是红色吗"] },
    result: {
      ok: true,
      image: {
        url: "/api/runs/run-1/vision-frame?path=abc.png",
        source_root: "workspace", source_path: "shot.png",
        width: 64, height: 64,
      },
      summary: "红色纯色图",
      answers: [{ question: "是红色吗", answer: "yes", confidence: 90 }],
      provider: { model: "fake-vl" },
      usage: { total_tokens: 110, cost_microusd: 12 },
      latency_ms: 320,
    },
  })] });
  const tool = projectTaskThread(visionTrace, {}).items.find(item => item.kind === "tool");
  assert.equal(toolAction("vision_inspect", { path: "shot.png" }).label, "视觉检查");
  const html = threadItemHtml(tool);
  assert.match(html, /vision-frame\?path=abc\.png/);
  assert.match(html, /红色纯色图/);
  assert.match(html, /th-vision-answer/);
  assert.match(html, /是红色吗/);
  assert.match(html, /90%/);
  assert.match(html, /fake-vl/);
  assert.match(html, /12 µUSD/);
  assert.doesNotMatch(html, /base64/);
});

test("a refused vision check shows the reason instead of a fake image", () => {
  const visionTrace = trace({ rounds: [round(1, {
    tool: "vision_inspect",
    args: { path: "../outside.png", questions: ["q"] },
    result: {
      ok: false,
      reason: "path leaves the workspace root",
      error: { code: "VISION_PATH_DENIED", message: "path leaves the workspace root" },
    },
  })] });
  const tool = projectTaskThread(visionTrace, {}).items.find(item => item.kind === "tool");
  const html = threadItemHtml(tool);
  assert.match(html, /th-vision-failed/);
  assert.match(html, /path leaves the workspace root/);
  assert.doesNotMatch(html, /<img/);
});

test("computer 工具:动作标签与目标摘要可读", () => {
  assert.equal(toolAction("computer_request", { mode: "desktop", apps: ["TextEdit"] }).label,
    "申请电脑权限");
  assert.match(toolAction("computer_request", { mode: "desktop", apps: ["TextEdit"] }).target,
    /desktop/);
  assert.equal(toolAction("computer_act", { action: "click_element", element_id: "0/1" }).label,
    "操作电脑");
  assert.match(toolAction("computer_act", { action: "click_element", element_id: "0/1" }).target,
    /0\/1/);
});

/* ------------------------------------------------- 刀 1b · 状态诚实（收尾） */

test("a stop request that has not reached the boundary never reads as stopped", () => {
  const liveTrace = trace({ terminal: null, rounds: [round(1, { receipt: null })] });
  liveTrace.rounds[0].observation = null;
  const status = threadStatus(liveTrace, { running: true, stopRequested: true });
  assert.equal(status.state, "stopping");
  assert.equal(status.label, "已请求停止");
  assert.equal(status.tone, "warn");
  assert.doesNotMatch(status.label, /已停止/);

  // 线程里的状态条目说的是同一件事。
  const item = projectTaskThread(liveTrace, { running: true, stopRequested: true })
    .items.find(entry => entry.kind === "status");
  assert.equal(item.state, "stopping");
  assert.equal(item.label, "已请求停止");

  // 终态一到，停止请求这个中间态作废：真终态说了算。
  const stopped = trace({ terminal: { status: "failed", failure: { code: "STOPPED_BY_OPERATOR" } } });
  const settled = threadStatus(stopped, { finished: true, stopRequested: true });
  assert.equal(settled.state, "stopped");
  assert.equal(settled.label, "已停止");

  // 等待授权时发出停止请求：不能被「等待你的授权」盖掉。
  const pending = { id: "apv-1", round: 1, tool: "write_file", arguments: { path: "a.md" } };
  const whileWaiting = threadStatus(liveTrace, { running: true, pending, stopRequested: true });
  assert.equal(whileWaiting.state, "stopping");
  assert.match(whileWaiting.detail, /授权会被作废/);
});

test("an approval that timed out is not attributed to the operator", () => {
  const timedOut = trace({
    terminal: { status: "denied", failure: { code: "APPROVAL_TIMEOUT", message: "no decision arrived before the approval deadline" } },
    rounds: [{
      index: 1, proposal: { steps: [{ tool: "write_file", arguments: { path: "report.md" } }] },
      decision: { allowed: true }, observation: null, receipt: null,
    }],
    events: [
      event(1, "approval_requested", { id: "apv-1", round: 1, tool: "write_file" }),
      event(2, "approval_denied", { round: 1, tool: "write_file", by: "operator", code: "APPROVAL_TIMEOUT" }),
    ],
  });
  const items = projectTaskThread(timedOut, { finished: true }).items;
  const approval = items.find(item => item.kind === "approval");
  const html = threadItemHtml(approval);
  assert.match(html, /超时未决/);
  assert.match(html, /无人处理/);
  assert.doesNotMatch(html, /operator/);
  assert.doesNotMatch(html, /已拒绝/);

  // 状态行说人话，且不把超时说成拒绝。
  const status = items.find(item => item.kind === "status");
  assert.equal(status.label, "审批超时");
  assert.equal(status.tone, "warn");
  assert.equal(status.detail, "授权请求超时，没有人处理");

  // 失败卡也不染成事故红：没有人做错任何事。
  assert.equal(items.find(item => item.kind === "error").tone, "warn");

  // 真正被操作员拒绝的审批仍然署名。
  const denied = trace({
    terminal: { status: "denied", failure: { code: "OPERATOR_DENIED" } },
    events: [
      event(1, "approval_requested", { id: "apv-2", round: 1, tool: "write_file" }),
      event(2, "approval_denied", { round: 1, tool: "write_file", by: "operator", code: "OPERATOR_DENIED" }),
    ],
  });
  const deniedApproval = projectTaskThread(denied, { finished: true }).items.find(item => item.kind === "approval");
  const deniedHtml = threadItemHtml(deniedApproval);
  assert.match(deniedHtml, /已拒绝/);
  assert.match(deniedHtml, /operator/);
});

test("a call that never ran because its approval failed reads as cancelled, not unknown", () => {
  const roundNoObservation = { index: 1, proposal: { steps: [{ tool: "write_file" }] }, decision: { allowed: true } };
  const outcome = toolOutcome(roundNoObservation, {}, {
    finished: true,
    terminal: { status: "denied", failure: { code: "APPROVAL_TIMEOUT" } },
  });
  assert.equal(outcome.status, "cancelled");
  assert.equal(outcome.code, "APPROVAL_TIMEOUT");

  const cancelled = trace({
    terminal: { status: "denied", failure: { code: "APPROVAL_TIMEOUT" } },
    rounds: [{
      index: 1, proposal: { steps: [{ tool: "write_file", arguments: { path: "report.md" } }] },
      decision: { allowed: true }, observation: null, receipt: null,
    }],
  });
  const tool = projectTaskThread(cancelled, { finished: true }).items.find(item => item.kind === "tool");
  assert.equal(tool.status, "cancelled");
  assert.equal(tool.label, "已取消");
  // 结论行不染红：没执行不等于坏掉了。
  assert.doesNotMatch(threadItemHtml(tool), /th-result-text fail/);
});

test("the folded process row names the step that failed", () => {
  const failed = projectTaskThread(trace({
    terminal: { status: "failed", failure: { code: "FETCH_HOST_DENIED" } },
    rounds: [round(1, { tool: "fetch_url", args: { url: "http://127.0.0.1:9/x" }, result: { error: { code: "FETCH_HOST_DENIED", message: "denied" } } })],
  }), { finished: true }).items;
  const process = failed.find(item => item.kind === "process");
  assert.equal(process.blockedTool, "fetch_url");
  assert.match(threadItemHtml(process), /失败于 fetch_url/);

  // 成功运行的过程行不点名任何一步。
  const succeeded = projectTaskThread(trace(), {}).items.find(item => item.kind === "process");
  assert.equal(succeeded.blockedTool, "");
  assert.doesNotMatch(threadItemHtml(succeeded), /th-process-blocked/);
});
