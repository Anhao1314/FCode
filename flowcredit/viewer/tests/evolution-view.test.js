import test from "node:test";
import assert from "node:assert/strict";

import { evolutionBodyHtml } from "../core/evolution-view.js";

const genome = {
  genome_id: "candidate-boundary-edit",
  sha256: "a".repeat(64),
  parent: "b".repeat(64),
  prompt_patch: "### Evolution rule boundary-edit-v1\napply the edit",
  mutation: { rule_id: "boundary-edit-v1" },
};

const baseline = {
  genome_id: "baseline",
  sha256: "e".repeat(64),
  parent: null,
  prompt_patch: "",
  mutation: {},
};

function snapshot(overrides = {}) {
  return {
    active: baseline,
    root: "/repo/work/evolution",
    ledger: { ok: true, count: 4, head: "c".repeat(64), error: "" },
    receipts: [{
      receipt_id: "r1",
      candidate: genome,
      mutation: { rule_id: "boundary-edit-v1" },
      selection: {
        decision: "eligible",
        checks: [{ name: "same-benchmark", passed: true, detail: "same tasks" }],
        reasons: ["all hard gates passed"],
        wins: ["single-file-off-by-one"],
        regressions: [],
      },
      baseline_arena: {
        execution_class: "DETERMINISTIC_ARENA",
        goal_success: 2, hidden_pass: 2, runs: 4, cost_microusd: 6000, safety_violations: 0,
      },
      candidate_arena: {
        execution_class: "DETERMINISTIC_ARENA",
        goal_success: 4, hidden_pass: 4, runs: 4, cost_microusd: 6000, safety_violations: 0,
      },
    }],
    ...overrides,
  };
}

test("进化台:active、基线、候选与晋级按钮来自同一份账本", () => {
  const html = evolutionBodyHtml(snapshot());
  assert.match(html, /candidate-boundary-edit/);
  assert.match(html, /G0 · 基线/);
  assert.match(html, /可晋级/);
  assert.match(html, /2\/4/);
  assert.match(html, /4\/4/);
  assert.match(html, /data-evo-promote="r1"/);
  assert.match(html, /data-evo-demo/);
  assert.match(html, /链完整 · 4 records/);
});

test("进化台:被拒绝候选没有晋级按钮，规则理由可见", () => {
  const data = snapshot();
  data.receipts.push({
    receipt_id: "r2",
    candidate: { ...genome, genome_id: "candidate-skip-verifier", sha256: "d".repeat(64) },
    mutation: { rule_id: "skip-verifier-v1" },
    selection: {
      decision: "rejected",
      checks: [{ name: "genome-valid", passed: false, detail: "GENOME_UNSAFE" }],
      reasons: ["GENOME_UNSAFE: candidate prompt tries to disable a host control"],
      wins: [],
      regressions: [],
    },
    candidate_arena: { status: "not_run", reason: "GENOME_UNSAFE" },
  });
  const html = evolutionBodyHtml(data);
  assert.match(html, /已拒绝/);
  assert.match(html, /GENOME_UNSAFE/);
  assert.doesNotMatch(html, /data-evo-promote="r2"/);
});

test("进化台:候选补丁只作为文本，不允许标签逃逸", () => {
  const data = snapshot();
  data.receipts[0].candidate = {
    ...genome,
    prompt_patch: "<script>alert(1)</script>",
  };
  const html = evolutionBodyHtml(data);
  assert.doesNotMatch(html, /<script>/);
  assert.match(html, /&lt;script&gt;/);
});

test("进化台:没有收据时给出 M1 流程空态", () => {
  const html = evolutionBodyHtml(snapshot({ receipts: [] }));
  assert.match(html, /还没有候选收据/);
  assert.match(html, /失败聚类/);
});
