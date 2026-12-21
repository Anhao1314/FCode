import test from "node:test";
import assert from "node:assert/strict";

import { mirrorFrom, runMirrorHtml } from "../core/run-card.js";
import { createThreadSurface } from "../app/thread-surface.js";
import { createProjectWork } from "../app/project-work.js";
import { esc } from "../core/format.js";

const SHA = "a".repeat(64);

function surface() {
  const store = {};
  return createThreadSurface({
    describe: () => [],
    resultConclusion: () => "",
    failureConclusion: () => "",
    resultBlockKind: () => "",
    renderMeters: () => "",
    judgmentSurfaceHtml: () => "",
    failureJudgmentHtml: () => "",
    threadFailureHtml: () => "",
    generalResultHtml: () => "",
    runActionsHtml: () => "",
    tplTitle: key => key || "",
    currentWorkTab: () => "activity",
    projectWork: createProjectWork({ esc }),
    getStore: () => store,
  });
}

function view(items, extra = {}) {
  return { version: "fcode.delivery/v1", items, authority: "general", ...extra };
}

function viewItem(overrides = {}) {
  return {
    path: "report.md",
    role: "deliverable",
    state: "verified",
    expected: { sha256: SHA, bytes: 108, commit: "01633b7", source: "result" },
    verification: { kind: "file-state-recomputed", verifier: "world.verify_observation", source: "result" },
    file_state: { verified: true },
    observed: null,
    ...overrides,
  };
}

test("positive: a verified delivery view shows file-state verification, not the conservative write note", () => {
  const trace = {
    task: { id: "task-run-1" },
    terminal: { status: "succeeded", result: { path: "report.md", bytes: 108 } },
    delivery: view([viewItem()]),
  };
  const mirror = mirrorFrom(trace, { status: "succeeded", finished: true });
  assert.deepEqual(mirror.artifacts, [{ path: "report.md", bytes: 108 }]);
  assert.equal(mirror.artifactsUnverified, false);
  const mirrorHtml = runMirrorHtml({ id: "m1" }, mirror, { run: { id: "run-1" } });
  assert.match(mirrorHtml, /文件状态已复核/);
  assert.doesNotMatch(mirrorHtml, /已写入 · 未声明质量验证/);

  const s = surface();
  const html = s.answerDeliveryFor(trace);
  assert.match(html, /th-artifact-path">report\.md</);
  assert.match(html, /108 B · 01633b7/);
  assert.match(html, /文件状态已复核/);
  assert.doesNotMatch(html, /已写入 · 未声明质量验证/);
  const options = s.threadOptions(trace, null);
  assert.match(options.answerText(trace), /文件状态复核/);
  assert.doesNotMatch(options.answerText(trace), /未声明质量验证/);
});

test("positive: functional verification and capability quality pass are preserved", () => {
  const functional = {
    task: { id: "task-run-2" },
    terminal: { status: "succeeded", result: { path: "app.py", bytes: 12 } },
    delivery: view([viewItem({
      path: "app.py",
      expected: { sha256: SHA, bytes: 12, commit: "abc1234", source: "result" },
      verification: { kind: "command-result-recomputed", verifier: "world.verify_observation", source: "result" },
    })], { authority: "project" }),
  };
  const s = surface();
  assert.match(s.answerDeliveryFor(functional), /功能验证通过/);
  assert.match(runMirrorHtml({ id: "m2" }, mirrorFrom(functional, { status: "succeeded", finished: true }),
    { run: { id: "run-2" } }), /功能验证通过/);

  const capability = {
    task: { id: "task-run-3" },
    terminal: {
      status: "succeeded",
      result: {
        kind: "motion.render",
        artifact: { path: "index.html", bytes: 7594, sha256: SHA },
        results: [{ path: "index.html", bytes: 7594 }],
        quality: { status: "pass", score: 100 },
      },
    },
    delivery: view([viewItem({
      path: "index.html",
      role: "deliverable",
      verification: { kind: "motion-quality", verifier: "capability", source: "capability" },
      expected: { sha256: SHA, bytes: 7594, source: "capability" },
    }), viewItem({
      path: "FCODE_RESULT.md", role: "report", state: "written",
      verification: { kind: "none", source: "capability" },
      expected: { sha256: "", bytes: 10, source: "capability" },
      file_state: null,
    })], { authority: "capability" }),
  };
  const capHtml = s.answerDeliveryFor(capability);
  assert.match(capHtml, /data-capability-delivery/);
  assert.match(capHtml, /质量通过/);
  assert.match(capHtml, /100\/100/);
  assert.match(capHtml, /data-project-html="index\.html"/);
});

test("positive: host goal verification survives and names the goal verdict", () => {
  const goal = {
    satisfied: true,
    statement: "整理报告",
    required: [{
      id: "doc", kind: "document", label: "报告", status: "verified", required: true,
      evidence: { path: "report.md", bytes: 108, sha256: SHA, kind: "document", probe: "host-header" },
    }],
    artifacts: [],
  };
  const trace = {
    task: { id: "task-run-4" },
    terminal: { status: "succeeded", result: { path: "report.md", goal } },
  };
  const s = surface();
  const html = s.answerDeliveryFor(trace);
  assert.match(html, /已通过宿主校验/);
  assert.match(html, /目标已验证/);
  assert.doesNotMatch(html, /已写入 · 未声明质量验证/);
  const mirrorHtml = runMirrorHtml({ id: "m4" }, mirrorFrom(trace, { status: "succeeded", finished: true }),
    { run: { id: "run-4" } });
  assert.match(mirrorHtml, /目标已验证/);
});

test("negative: an empty successful result never invents validation", () => {
  const s = surface();
  const trace = { task: { id: "task-run-5" }, terminal: { status: "succeeded", result: {} } };
  const options = s.threadOptions(trace, null);
  assert.equal(options.answerText(trace), "任务已完成；未提供独立质量验收结论。");
  assert.doesNotMatch(options.answerText(trace), /复核|独立校验|已验证/);
  assert.equal(s.answerDeliveryFor(trace), "");
  const mirror = mirrorFrom(trace, { status: "succeeded", finished: true });
  assert.deepEqual(mirror.artifacts, []);
  assert.equal(mirror.artifactsUnverified, false);
});

test("negative: failed and interrupted runs merge every source and ignore command stdout alone", () => {
  const trace = {
    task: { id: "task-run-6" },
    project: { filesChanged: [{ status: "M", path: "project.txt" }] },
    terminal: {
      status: "failed",
      failure: { code: "BUDGET_EXCEEDED", message: "stopped" },
      result: { results: [{ path: "result.txt", bytes: 4, sha256: SHA }] },
    },
    rounds: [
      { index: 1, observation: { tool: "write_file", result: {
        path: "written.txt", bytes: 1, sha256_after: "1".repeat(64), changed: true,
      } } },
      { index: 2, observation: { tool: "run_command", result: {
        exit_code: 0,
        stdout: "wrote ghost.txt and stdout-only.md",
        new_hashes: {
          "command.txt": { path: "command.txt", bytes: 2, sha256: "2".repeat(64) },
          "stdout-hash.txt": "3".repeat(64),
        },
      } } },
      { index: 3, observations: [
        { tool: "edit_file", result: { path: "edited.txt", bytes: 3, sha256_after: "4".repeat(64) } },
      ] },
    ],
  };
  const paths = mirrorFrom(trace, { status: "failed", finished: true }).artifacts.map(item => item.path);
  assert.deepEqual(paths, [
    "result.txt", "project.txt", "written.txt", "command.txt", "stdout-hash.txt", "edited.txt",
  ]);
  assert.ok(!paths.includes("ghost.txt"));
  assert.ok(!paths.includes("stdout-only.md"));
  const mirror = mirrorFrom(trace, { status: "failed", finished: true });
  assert.equal(mirror.artifactsUnverified, true);
  const html = runMirrorHtml({ id: "m6" }, mirror, { run: { id: "run-6" } });
  assert.match(html, /未验收/);
  assert.doesNotMatch(html, /文件状态已复核|质量通过/);
  const work = createProjectWork({ esc });
  const stateHtml = work.projectArtifactStateHtml(trace);
  assert.match(stateHtml, /command\.txt/);
  assert.match(stateHtml, /文件已写入，未验收/);
  assert.doesNotMatch(stateHtml, /文件状态已复核|已交付|质量通过/);
});

test("negative: changed, deleted, missing and conflicting file facts cannot pass", () => {
  const trace = {
    task: { id: "task-run-7" },
    terminal: { status: "succeeded", result: { path: "report.md", bytes: 108 } },
    project: { filesChanged: [{ status: "D", path: "gone.txt" }] },
    delivery: view([
      viewItem({
        path: "report.md",
        observed: { exists: true, matches: false, status: "mismatch", sha256: "b".repeat(64) },
      }),
      viewItem({ path: "conflict.md", state: "verified", expected: { source: "conflict", sha256: "" } }),
      viewItem({ path: "missing.md", state: "missing", expected: { source: "result", sha256: "", bytes: null } }),
      viewItem({ path: "old.txt", state: "deleted", expected: { source: "result", sha256: "", bytes: null } }),
    ]),
  };
  const s = surface();
  const html = s.answerDeliveryFor(trace);
  assert.match(html, /文件已变更/);
  assert.match(html, /版本冲突/);
  assert.match(html, /缺少原件/);
  assert.match(html, /已删除/);
  assert.doesNotMatch(html, /文件状态已复核/);
  assert.doesNotMatch(html, /missing\.md[\s\S]{0,200}data-artifact-path/);
  assert.ok(!html.includes('data-artifact-path="missing.md"'));
  assert.ok(!html.includes('data-preview-path="missing.md"'));
  assert.ok(!html.includes('data-artifact-path="old.txt"'));
  assert.ok(!html.includes('data-preview-path="old.txt"'));
  assert.ok(!html.includes('data-delivery-state="verified"'));

  const mirror = mirrorFrom(trace, { status: "succeeded", finished: true });
  const mirrorHtml = runMirrorHtml({ id: "m7" }, mirror, { run: { id: "run-7" } });
  assert.match(mirrorHtml, /文件已变更/);
  assert.match(mirrorHtml, /版本冲突/);
  assert.match(mirrorHtml, /缺少原件/);
  assert.match(mirrorHtml, /已删除/);
  assert.doesNotMatch(mirrorHtml, /文件状态已复核/);
  assert.ok(!mirrorHtml.includes('data-artifact-path="missing.md"'));
  assert.ok(!mirrorHtml.includes('data-preview-path="missing.md"'));
  assert.ok(!mirrorHtml.includes('data-artifact-path="old.txt"'));
});

test("negative: legacy fallback conflicts, explicit verified=false and stdout-only files stay unverified", () => {
  const trace = {
    task: { id: "task-run-8" },
    terminal: {
      status: "succeeded",
      result: { path: "out.md", bytes: 5, verified: false, verification: "file-state-recomputed" },
    },
    rounds: [
      { index: 1, observation: { tool: "write_file", result: {
        path: "out.md", bytes: 5, sha256_after: "1".repeat(64), changed: true,
      } } },
      { index: 2, observation: { tool: "edit_file", result: {
        path: "out.md", bytes: 5, sha256_after: "2".repeat(64), changed: true,
      } } },
      { index: 3, observation: { tool: "run_command", result: {
        exit_code: 0, stdout: "wrote fake.txt", new_hashes: {},
      } } },
    ],
  };
  const mirror = mirrorFrom(trace, { status: "succeeded", finished: true });
  assert.deepEqual(mirror.artifacts.map(item => item.path), ["out.md"]);
  assert.equal(mirror.artifactsUnverified, true);
  const html = runMirrorHtml({ id: "m8" }, mirror, { run: { id: "run-8" } });
  assert.match(html, /版本冲突/);
  assert.doesNotMatch(html, /文件状态已复核|目标已验证|功能验证通过/);
  assert.doesNotMatch(html, /fake\.txt/);
  const s = surface();
  assert.match(s.answerTextFor(trace), /未声明质量验证通过/);
});

test("negative: old trace with verified=false never claims a file-state recheck", () => {
  const trace = {
    task: { id: "task-run-9" },
    terminal: {
      status: "succeeded",
      result: { path: "out.md", bytes: 5, verified: false, verification: "file-state-recomputed" },
    },
  };
  const s = surface();
  assert.equal(s.answerTextFor(trace), "已生成 `out.md`（5 B）；未声明质量验证通过。");
  const html = s.answerDeliveryFor(trace);
  assert.match(html, /已写入 · 未声明质量验证/);
  assert.doesNotMatch(html, /文件状态已复核/);
});

test("legacy fallback preserves real file-state and command verification without a delivery view", () => {
  const fileState = {
    task: { id: "task-run-10" },
    terminal: {
      status: "succeeded",
      result: { path: "note.txt", bytes: 12, sha256: SHA, verification: "file-state-recomputed" },
    },
  };
  const s = surface();
  assert.match(s.answerTextFor(fileState), /文件状态复核/);
  assert.match(s.answerDeliveryFor(fileState), /文件状态已复核/);
  assert.match(runMirrorHtml({ id: "m10" }, mirrorFrom(fileState, { status: "succeeded", finished: true }),
    { run: { id: "run-10" } }), /文件状态已复核/);

  const functional = {
    task: { id: "task-run-11" },
    terminal: {
      status: "succeeded",
      result: { path: "script.py", bytes: 20, verification: "command-result-recomputed" },
    },
  };
  assert.match(s.answerTextFor(functional), /功能验证通过/);
  assert.match(s.answerDeliveryFor(functional), /功能验证通过/);

  const emptyOld = { terminal: { result: {} } };
  assert.match(s.answerTextFor(emptyOld), /Runtime 独立校验/);
});

test("negative: hostile artifact paths stay escaped in the unified delivery rendering", () => {
  const trace = {
    task: { id: "task-run-12" },
    terminal: { status: "succeeded", result: { path: "report.md" } },
    delivery: view([viewItem({
      path: 'x"><img src=x>.md', state: "written", expected: { source: "result", sha256: "", bytes: 1 },
      verification: { kind: "none", source: "result" }, file_state: null,
    })]),
  };
  const s = surface();
  const html = s.answerDeliveryFor(trace);
  assert.ok(!html.includes("<img src=x>"));
  assert.match(html, /&lt;img src=x&gt;/);
});

test("stale capability verdict cannot overrule a changed original", () => {
  const t = { terminal: { status: "succeeded", result: {
    artifact: {path:"report.md", bytes:108}, quality:{status:"pass",score:100}
  }}, delivery: view([viewItem({observed:{exists:true, matches:false}})]) };
  assert.doesNotMatch(surface().answerTextFor(t), /质量检查通过|状态复核/);
});

test("a thread missing terminal status cannot publish a pass", () => {
  const t = {terminal:{result:{path:"file.md"}}};
  assert.match(surface().threadOptions(t, null).answerText(t), /无法确认验收结果/);
});
