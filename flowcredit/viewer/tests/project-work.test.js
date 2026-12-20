import test from "node:test";
import assert from "node:assert/strict";
import { createProjectWork, directWorkRunSpec, isProjectTrace, parseVerificationCommand, projectDraftRows, projectRunSpec } from "../app/project-work.js";
import { esc } from "../core/format.js";

test("project verification parses arguments without a shell", () => {
  assert.deepEqual(parseVerificationCommand("pytest -q tests"), {
    name: "项目测试：pytest -q tests", command: "pytest", args: ["-q", "tests"], expectExitCode: 0, timeoutSeconds: 120,
  });
  assert.deepEqual(parseVerificationCommand('python3 "tests/a test.py"').args, ["tests/a test.py"]);
  assert.equal(parseVerificationCommand(""), null);
});

test("project UI escapes paths and separates file changes from patch", () => {
  const ui = createProjectWork({ esc });
  const body = ui.projectAttachBody({ path: "/tmp/<project>", verification: "pytest -q" });
  assert.match(body, /&lt;project&gt;/);
  assert.match(body, /隔离副本/);
  const result = ui.projectResultHtml({ task: { id: "task-1" }, project: {
    name: "demo", source: "/tmp/demo", filesChanged: [{ status: "M", path: "app.py" }],
    patch: "@@ -1 +1 @@\n-old\n+new", patchAvailable: true,
  } });
  assert.match(result, /data-project-file="app.py"/);
  assert.match(result, /下载 changes.patch/);
  assert.match(result, /data-project-deliver="apply"/, "未应用时给应用到原项目");
  assert.match(result, /data-project-deliver="apply-branch"/, "也可以直接落到新分支");
  assert.match(result, /project-diff-line del/);
  assert.match(projectDraftRows({ path: "/tmp/demo", verification: "pytest -q" }), /Runtime 独立复跑/);
  assert.equal(ui.projectContextHtml({ task: { binding: { spec: {} } } }), "");
});

test("未验收运行不提供应用或发布动作", () => {
  const ui = createProjectWork({ esc });
  const html = ui.projectResultHtml({
    task: { id: "task-1" },
    terminal: { status: "failed" },
    project: {
      filesChanged: [{ status: "M", path: "app.py" }],
      patch: "@@ -1 +1 @@\n-old\n+new", patchAvailable: true,
    },
  });
  assert.match(html, /未验收 · 不提供应用或发布/);
  assert.doesNotMatch(html, /data-project-deliver=/);
});

test("交付状态条按回执给出当下合法的下一步（不出现什么都能点的按钮）", () => {
  const ui = createProjectWork({ esc });
  const base = {
    name: "demo", source: "/tmp/demo", filesChanged: [{ status: "M", path: "app.py" }],
    patch: "@@ -1 +1 @@\n-old\n+new", patchAvailable: true,
  };
  const withDelivery = delivery => ui.projectResultHtml({
    task: { id: "task-1" }, project: { ...base, delivery },
  });

  const applied = withDelivery({ stage: "applied" });
  assert.match(applied, /已应用到原目录/);
  assert.match(applied, /data-project-deliver="revert"/);
  assert.doesNotMatch(applied, /data-project-deliver="apply"/, "已应用时不能再应用");

  const branch = withDelivery({ stage: "branch", branch: "fixaccept/abc", commit: "0123456789abcdef" });
  assert.match(branch, /已提交到分支/);
  assert.match(branch, /fixaccept\/abc/);
  assert.match(branch, /data-project-deliver="push"/);
  assert.doesNotMatch(branch, /data-project-deliver="pr"/, "未推送前不能开 PR");

  const pushed = withDelivery({ stage: "pushed", branch: "fixaccept/abc" });
  assert.match(pushed, /data-project-deliver="pr"/);
  assert.doesNotMatch(pushed, /data-project-deliver="push"/, "已推送时不再提供推送");

  const reverted = withDelivery({ stage: "reverted" });
  assert.match(reverted, /已撤销/);
  assert.match(reverted, /data-project-deliver="apply"/, "撤销后可以重新应用");

  const pr = withDelivery({ stage: "pull-request", pullRequest: "https://example.test/pr/1" });
  assert.match(pr, /已开 Pull Request/);
  assert.match(pr, /https:\/\/example\.test\/pr\/1/);
  assert.doesNotMatch(pr, /data-project-deliver=/, "完成态没有写动作");

  const none = withDelivery(undefined);
  assert.match(none, /未应用 · 原目录未修改/);
});

test("Work starts directly with or without a project and keeps project settings persistent", () => {
  const ui = createProjectWork({ esc });
  const composer = ui.projectComposerHtml({ path: "/tmp/demo", verification: "pytest -q" });
  assert.match(composer, /data-project-context-edit/);
  assert.match(composer, /隔离副本/);
  const emptyComposer = ui.projectComposerHtml({ path: "", verification: "pytest -q" });
  assert.match(emptyComposer, /添加项目（可选）/);
  const editor = ui.projectComposerHtml({ path: "/tmp/demo", verification: "pytest -q" }, true);
  assert.match(editor, /data-project-context-done/);
  assert.match(editor, /data-project-path/);
  assert.match(editor, /data-project-verification/);
  assert.match(editor, /role="dialog"/);
  const spec = projectRunSpec({ path: "/tmp/demo", verification: "python3 -m unittest -v" });
  assert.equal(spec.mode, "open");
  assert.deepEqual(spec.project, { path: "/tmp/demo" });
  assert.equal(spec.verification.command, "python3");
  assert.deepEqual(spec.verification.args, ["-m", "unittest", "-v"]);
  assert.deepEqual(directWorkRunSpec({ path: "", verification: "" }), { mode: "open", reportPath: "FCODE_RESULT.md" });
  const directProject = directWorkRunSpec({ path: "/tmp/demo", verification: "pytest -q" });
  assert.deepEqual(directProject.project, { path: "/tmp/demo" });
  assert.equal(directProject.verification.command, "pytest");
  assert.throws(() => projectRunSpec({ path: "/tmp/demo", verification: "" }), /验证命令/);
});

test("project context and outcome are escaped and link to task views", () => {
  const ui = createProjectWork({ esc });
  const trace = {
    task: { id: "task-run-1", binding: { spec: { project: { path: "/tmp/<demo>" }, verification: { command: "pytest", args: ["-q"] } } } },
    terminal: { status: "succeeded" },
    project: { filesChanged: [{ path: "app.py", status: "M" }] },
  };
  const context = ui.projectContextHtml(trace);
  assert.match(context, /&lt;demo&gt;/);
  assert.match(context, /pytest -q/);
  const outcome = ui.projectOutcomeHtml(trace);
  assert.match(outcome, /任务已完成/);
  assert.match(outcome, /共变更 1 个文件/);
  assert.match(outcome, /data-work-tab="changes"/);
  assert.match(outcome, /data-work-tab="files"/);
  assert.doesNotMatch(outcome, /判断面/);
  const failed = ui.projectOutcomeHtml({ terminal: { status: "failed", failure: { message: "<失败>" } }, project: {} });
  assert.match(failed, /&lt;失败&gt;/);
  assert.match(failed, /data-act="retry"/);
});

test("project work views expose execution, changes and a complete workspace", () => {
  const ui = createProjectWork({ esc });
  const trace = {
    task: { id: "task-run-1", binding: { spec: { project: { path: "/tmp/demo" } } } },
    project: { filesChanged: [{ path: "app.py", status: "M" }] },
    projectWorkspace: { entries: [{ path: "app.py", bytes: 42 }, { path: "README.md", bytes: 18 }] },
  };
  assert.equal(isProjectTrace(trace), true);
  assert.equal(isProjectTrace({ task: { binding: { spec: {} } } }), false);
  const tabs = ui.projectTabsHtml(trace, "changes");
  assert.match(tabs, /变更 1/);
  assert.match(tabs, /data-work-tab="changes" aria-selected="true"/);
  const files = ui.projectFilesHtml(trace);
  assert.match(files, /data-project-file="README.md"/);
  assert.match(files, /18 B/);
  assert.match(files, /data-project-file-content/);
  assert.match(ui.projectResultHtml({ task: { id: "task-1" } }), /代码变更会出现在这里/);
});

test("project delivery puts images and video in the conversation answer", () => {
  const ui = createProjectWork({ esc });
  const html = ui.projectDeliveryHtml({
    task: { id: "task-run-1" },
    project: { filesChanged: [
      { status: "M", path: "render.py" },
      { status: "A", path: "preview.gif" },
      { status: "A", path: "demo.mp4" },
      { status: "A", path: "icon.svg" },
    ] },
  });
  assert.match(html, /data-project-delivery/);
  assert.match(html, /4 个文件/);
  assert.match(html, /workspace-media\?path=preview.gif/);
  assert.match(html, /<img[^>]+src=/);
  assert.match(html, /<video[^>]+controls/);
  assert.match(html, /render.py/);
  // Non-media file rows keep the workspace open action (and a preview action
  // when the kind is previewable, e.g. SVG), so a delivered file is reachable.
  assert.match(html, /data-artifact-path="render\.py" data-artifact-run="run-1"/);
  assert.match(html, /data-preview-path="icon\.svg" data-preview-run="run-1"/);
  // A non-project trace (or a run with no changes) has nothing to deliver.
  assert.equal(ui.projectDeliveryHtml({ task: { id: "task-1" } }), "");
  const hostile = ui.projectDeliveryHtml({
    task: { id: "task-x" },
    project: { filesChanged: [{ status: "A", path: 'x"><img src=x>.gif' }] },
  });
  assert.ok(!hostile.includes("<img src=x>"));
});

test("a single-file HTML deliverable gets a sandboxed preview action", () => {
  const ui = createProjectWork({ esc });
  const html = ui.projectDeliveryHtml({
    task: { id: "task-run-1" },
    project: { filesChanged: [{ status: "M", path: "index.html" }] },
  });
  assert.match(html, /data-project-html="index.html"/);
  assert.match(html, /data-run-id="run-1"/);
  assert.match(html, /预览动画/);
  assert.ok(!html.includes("th-delivery-file"));
});

test("a Work capability answer shows the artifact, preview and quality verdict", () => {
  const ui = createProjectWork({ esc });
  const html = ui.capabilityDeliveryHtml({
    task: { id: "task-run-7" },
    terminal: {
      status: "succeeded",
      result: {
        kind: "motion.render",
        artifact: { path: "index.html", bytes: 7594, sha256: "a".repeat(64) },
        results: [
          { path: "index.html", bytes: 7594, status: "已交付" },
          { path: "FCODE_RESULT.md", bytes: 1183, status: "交付说明" },
        ],
        quality: {
          status: "pass", score: 100, frame_count: 4, contact: "contact.png",
          max_foot_pedal_px: 0, min_leg_length_px: 157,
          coverage: { required: ["a", "b"], covered: ["a", "b"], complete: true },
        },
      },
    },
  });
  assert.match(html, /data-capability-delivery/);
  assert.match(html, /data-project-html="index.html"/);
  assert.match(html, /data-run-id="run-7"/);
  assert.match(html, /预览产物/);
  assert.match(html, /quality-frame\?name=contact\.png/);
  assert.match(html, /质量通过/);
  assert.match(html, /100\/100/);
  assert.match(html, /脚-支撑 0px/);
  assert.match(html, /FCODE_RESULT\.md/);
});

test("an older capability trace without results still renders its artifact", () => {
  const ui = createProjectWork({ esc });
  const html = ui.capabilityDeliveryHtml({
    task: { id: "task-run-8" },
    terminal: {
      status: "succeeded",
      result: {
        kind: "motion.render",
        artifact: { path: "index.html", bytes: 6859 },
        quality: { status: "pass", score: 100 },
      },
    },
  });
  assert.match(html, /data-capability-delivery/);
  assert.match(html, /data-project-html="index.html"/);
  assert.match(html, /100\/100/);
});

test("a general goal delivery shows its image preview and verified video link", () => {
  const ui = createProjectWork({ esc });
  const goal = {
    satisfied: true,
    statement: "生成一个鹈鹕骑单车的视频",
    verified: [{ status: "verified", kind: "video", evidence: { path: "pelican_bike.avi", bytes: 99536488 } }],
    required: [],
    artifacts: [
      { path: "pelican_bike.avi", kind: "video", bytes: 99536488 },
      { path: "preview.png", kind: "image", bytes: 7467 },
      { path: "report.md", kind: "document", bytes: 2511 },
    ],
  };
  const html = ui.capabilityDeliveryHtml({
    task: { id: "task-run-42" },
    terminal: { status: "succeeded", result: { path: "report.md", bytes: 2511, goal } },
  });
  assert.match(html, /data-capability-delivery/);
  assert.match(html, /workspace-media\?path=preview\.png/);
  assert.match(html, /<video[^>]+controls[^>]+src="\/api\/runs\/run-42\/workspace-preview\?path=pelican_bike\.avi"/);
  assert.match(html, /data-artifact-path="report\.md"/);
});

test("a motion quality verdict is visible without opening the rail", () => {
  const ui = createProjectWork({ esc });
  const html = ui.projectDeliveryHtml({
    task: { id: "task-run-1" },
    project: {
      filesChanged: [{ status: "M", path: "index.html" }],
      quality: { status: "fail", score: 69, issues: ["41.9% slip", "crank/leg mismatch"] },
    },
  });
  assert.match(html, /data-project-quality/);
  assert.match(html, /质量未通过/);
  assert.match(html, /69\/100/);
  assert.match(html, /41\.9% slip/);
});

test("the quality card shows sampled frames and contact metrics", () => {
  const ui = createProjectWork({ esc });
  const html = ui.projectDeliveryHtml({
    task: { id: "task-run-9" },
    project: {
      filesChanged: [{ status: "M", path: "index.html" }],
      quality: {
        status: "fail", score: 65, frame_count: 4, contact: "contact.png",
        max_foot_pedal_px: 62, leg_wheel_overlap_px2: 0,
        issues: ["foot leaves pedal: max centre distance 62px"],
      },
    },
  });
  assert.match(html, /quality-frame\?name=contact\.png/);
  assert.match(html, /<img[^>]+contact\.png/);
  assert.match(html, /脚-支撑 62px/);
  assert.match(html, /腿\/轮 0px²/);
  assert.match(html, /4 帧/);
  assert.match(html, /foot leaves pedal/);
});

test("unverified coverage is never rendered as a quality pass", () => {
  const ui = createProjectWork({ esc });
  const html = ui.projectDeliveryHtml({
    task: { id: "task-run-10" },
    project: {
      filesChanged: [{ status: "M", path: "index.html" }],
      quality: {
        status: "unverified", score: 14, frame_count: 4, hip_count: 0,
        min_leg_length_px: 31, max_leg_start_to_hip_px: 0,
        coverage: {
          required: ["text_invariants", "frame_capture", "foot_pedal", "hip_anchor"],
          covered: ["text_invariants", "frame_capture", "foot_pedal"],
          uncovered: ["hip_anchor"], complete: false,
        },
        issues: ["coverage: hip_anchor is not measured"],
      },
    },
  });
  assert.match(html, /质量未验证/);
  assert.match(html, /未验证 · 3\/4/);
  assert.match(html, /覆盖 3\/4/);
  assert.match(html, /腿长 31px/);
  assert.match(html, /髋 0/);
  assert.doesNotMatch(html, /质量通过/);
});

test("a failed project run still shows the artifact and quality state", () => {
  const ui = createProjectWork({ esc });
  const html = ui.projectArtifactStateHtml({
    task: {
      id: "task-run-11",
      binding: { spec: { project: { path: "/tmp/pelican" } } },
    },
    project: {
      filesChanged: [
        { status: "A", path: "ik.py" },
        { status: "M", path: "index.html" },
      ],
      quality: {
        status: "fail", score: 0, frame_count: 4, contact: "contact.png",
        coverage: {
          required: ["frame_capture", "animation_contract", "foot_pedal", "leg_presence",
            "hip_anchor", "leg_length", "leg_endpoint", "text_invariants"],
          covered: ["frame_capture"], complete: false,
        },
        issues: ["no .foot element: foot-to-pedal contact cannot be measured"],
      },
    },
  });
  assert.match(html, /data-artifact-state/);
  assert.match(html, /产物状态/);
  assert.match(html, /文件已写入，未验收/);
  assert.match(html, /当前产物尚未验收/);
  assert.match(html, /质量 0\/100/);
  assert.match(html, /覆盖 1\/8/);
  assert.match(html, /<details class="th-artifact-quality fail" data-artifact-quality>/);
  assert.doesNotMatch(html, /质量未通过/);
  assert.equal((html.match(/质量 0\/100/g) || []).length, 1);
  assert.match(html, /quality-frame\?name=contact\.png/);
  assert.match(html, /no \.foot element/);
  assert.match(html, /主产物<\/b>index\.html/);
  assert.match(html, /辅助文件<\/b>ik\.py/);
  assert.ok(html.indexOf("index.html") < html.indexOf("ik.py"), "the primary HTML artifact is listed first");
  assert.equal(ui.projectArtifactStateHtml({ task: { id: "task-run-12" } }), "");
});

test("a failed run without a quality probe is not rendered as verified", () => {
  const ui = createProjectWork({ esc });
  const html = ui.projectArtifactStateHtml({
    task: {
      id: "task-run-13",
      binding: { spec: { project: { path: "/tmp/pelican" } } },
    },
    project: { filesChanged: [{ status: "M", path: "index.html" }] },
  });
  assert.match(html, /尚未检查/);
  assert.doesNotMatch(html, /data-project-quality/);
  assert.doesNotMatch(html, /质量通过/);
});


test("a failed general run shows existing artifacts as unverified with a controlled opener", () => {
  const ui = createProjectWork({ esc });
  const trace = {
    task: { id: "task-run-20261214-152519-9e03", binding: { spec: { mode: "script" } } },
    terminal: { status: "failed", failure: { code: "BUDGET_EXCEEDED" } },
    rounds: [
      { observation: { tool: "write_file", result: {
        path: "index.html", bytes: 10379, sha256_after: "aaa", changed: true,
      } } },
      { observation: { tool: "edit_file", result: {
        path: "index.html", bytes: 12574, sha256_after: "bbb", changed: true,
      } } },
    ],
  };
  const html = ui.projectArtifactStateHtml(trace);
  assert.match(html, /data-artifact-state="unverified"/);
  assert.match(html, /文件已写入，未验收/);
  assert.match(html, /主产物<\/b>index\.html/);
  assert.match(html, /data-artifact-path="index\.html"/);
  assert.match(html, /data-artifact-run="run-20261214-152519-9e03"/);
  assert.match(html, /打开工作区/);
  assert.match(html, /尚未检查/);
  assert.doesNotMatch(html, /文件状态已复核|已交付|质量通过/);
  assert.equal((html.match(/data-artifact-path=/g) || []).length, 1, "two writes to one path collapse to one row");
});

test("a failed capability run shows its result artifact and unverified quality without success wording", () => {
  const ui = createProjectWork({ esc });
  const html = ui.projectArtifactStateHtml({
    task: { id: "task-run-22" },
    terminal: {
      status: "failed",
      result: {
        results: [{ path: "index.html", bytes: 1200, sha256: "abc" }],
        quality: {
          status: "unverified", score: 0, frame_count: 0,
          coverage: { required: ["frame_capture"], covered: [], complete: false },
          issues: ["frame probe unavailable"],
        },
      },
    },
  });
  assert.match(html, /data-artifact-state="unverified"/);
  assert.match(html, /data-artifact-path="index\.html"/);
  assert.match(html, /data-artifact-quality/);
  assert.match(html, /质量未检验/);
  assert.doesNotMatch(html, /文件状态已复核|已交付|质量通过/);
});

test("final project deletion overrides stale writes and artifact results on a failed run", () => {
  const ui = createProjectWork({ esc });
  const trace = {
    task: { id: "task-run-23" },
    terminal: { status: "failed", result: { results: [{ path: "index.html" }] } },
    project: { filesChanged: [{ status: "D", path: "index.html" }] },
    rounds: [{ observation: { tool: "write_file", result: { path: "./index.html" } } }],
  };
  assert.equal(ui.projectArtifactStateHtml(trace), "");
  trace.project.filesChanged.push({ status: "M", path: "notes.md" });
  const html = ui.projectArtifactStateHtml(trace);
  assert.doesNotMatch(html, /index\.html|主产物/);
  assert.match(html, /data-artifact-path="notes\.md"/);
  assert.match(html, /未验收/);
});
