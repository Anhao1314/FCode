import test from "node:test";
import assert from "node:assert/strict";
import { goalSatisfied, goalStatusHtml } from "../core/goal-status.js";
import { mirrorFrom, runMirrorHtml } from "../core/run-card.js";

const missingGoal = {
  version: "fcode.goal-contract/v1",
  statement: "生成一个鹈鹕骑单车的视频",
  satisfied: false,
  required: [{
    id: "video", kind: "video", label: "视频", path: "", required: true,
    status: "missing", evidence: null, reason: "工作区内没有匹配该交付物的文件",
  }],
  missing: [{
    id: "video", kind: "video", label: "视频", path: "",
    status: "missing", message: "缺少必需交付物：视频",
  }],
  artifacts: [
    { path: "index.html", kind: "web", bytes: 2048 },
    { path: "report.md", kind: "document", bytes: 512 },
  ],
  summary: "用户目标尚未完成：缺少 视频；工作区已有 index.html、report.md（未验收为最终交付物）",
};

test("a missing required deliverable is never rendered as verified", () => {
  const html = goalStatusHtml(missingGoal);
  assert.match(html, /data-goal-status="incomplete"/);
  assert.match(html, /尚未满足/);
  assert.match(html, /data-goal-item="video"/);
  assert.match(html, /缺少/);
  assert.match(html, /已有产物（未作为最终交付物）/);
  assert.match(html, /index\.html/);
  assert.match(html, /report\.md/);
  assert.ok(!html.includes("已通过宿主校验"));
});

test("verified deliverable carries host evidence and escapes text", () => {
  const goal = {
    ...missingGoal,
    statement: "<script>alert(1)</script>",
    satisfied: true,
    required: [{
      id: "video", kind: "video", label: "视频", path: "", required: true,
      status: "verified", reason: "",
      evidence: {
        path: "out.mp4", kind: "video", bytes: 12345, sha256: "a".repeat(64),
        format: "mp4", probe: "host-video-frames", video: { sampledFrames: 12 },
      },
    }],
    missing: [],
    artifacts: [{ path: "out.mp4", kind: "video", bytes: 12345 }],
  };
  const html = goalStatusHtml(goal);
  assert.match(html, /data-goal-status="verified"/);
  assert.match(html, /已通过宿主校验/);
  assert.match(html, /out\.mp4/);
  assert.match(html, /12,345 B/);
  assert.match(html, /抽帧通过/);
  assert.match(html, /抽检 12 帧/);
  assert.ok(!html.includes("<script>alert(1)</script>"));
  assert.ok(!html.includes("已有产物（未作为最终交付物）"));
});

test("chat mirror reads goal verdict from terminal success and failure", () => {
  const success = mirrorFrom({
    rounds: [],
    terminal: { status: "succeeded", result: { verified: true, goal: {
      ...missingGoal, satisfied: true, required: [{ ...missingGoal.required[0],
        status: "verified", evidence: { path: "out.mp4", bytes: 12345 } }], missing: [],
    } } },
  });
  assert.equal(success.goal.satisfied, true);
  const successHtml = runMirrorHtml({ id: "m1", action: { mode: "open" } }, success, {
    run: { id: "run-1", goal: "生成视频" },
  });
  assert.match(successHtml, /自主运行/);
  assert.match(successHtml, /data-goal-status="incomplete"/);
  assert.match(successHtml, /画面未验证/);
  assert.doesNotMatch(successHtml, /已通过宿主校验|已验证/);
  assert.match(successHtml, /out\.mp4/);

  const failure = mirrorFrom({
    rounds: [],
    terminal: { status: "failed", failure: {
      code: "GOAL_DELIVERABLE_MISSING", message: "goal deliverable: 缺少必需交付物：视频",
      goal: missingGoal,
    } },
  });
  assert.equal(failure.goal.satisfied, false);
  const failureHtml = runMirrorHtml({ id: "m2", action: { mode: "open" } }, failure, {
    run: { id: "run-2", goal: "生成视频" },
  });
  assert.match(failureHtml, /GOAL_DELIVERABLE_MISSING/);
  assert.match(failureHtml, /data-goal-status="incomplete"/);
  assert.match(failureHtml, /index\.html/);
  assert.ok(!failureHtml.includes("已完成"));
});

test("general goal artifacts appear as a preview canvas and file rows in chat", () => {
  const goal = {
    version: "fcode.goal-contract/v1",
    statement: "生成一个鹈鹕骑单车的视频",
    satisfied: true,
    required: [{ id: "video", kind: "video", label: "视频", path: "", required: true, status: "verified",
      reason: "", evidence: { path: "pelican_bike.avi", kind: "video", bytes: 99536488, format: "avi" } }],
    verified: [{ id: "video", kind: "video", label: "视频", path: "", required: true, status: "verified",
      reason: "", evidence: { path: "pelican_bike.avi", kind: "video", bytes: 99536488, format: "avi" } }],
    missing: [],
    artifacts: [
      { path: "pelican_bike.avi", kind: "video", bytes: 99536488 },
      { path: "preview.png", kind: "image", bytes: 7467 },
      { path: "report.md", kind: "document", bytes: 2511 },
      { path: "tools/make_video.py", kind: "file", bytes: 15350 },
    ],
  };
  const mirror = mirrorFrom({
    rounds: [],
    previewNotes: { "pelican_bike.avi": { repaired: true, note: "脚本修复后重渲染的派生预览；<原始>产物未改动" } },
    terminal: { status: "succeeded", result: { path: "report.md", bytes: 2511, verified: true, goal } },
  }, { status: "succeeded", finished: true });
  assert.deepEqual(mirror.artifacts.map(item => item.path), [
    "pelican_bike.avi", "preview.png", "report.md", "tools/make_video.py",
  ]);
  const html = runMirrorHtml({ id: "m3", action: { mode: "open" } }, mirror, {
    run: { id: "run-171323", goal: "生成视频" },
  });
  assert.match(html, /data-run-media-grid/);
  assert.match(html, /data-run-media="image"/);
  assert.match(html, /data-run-media="video"/);
  assert.match(html, /workspace-media\?path=preview\.png/);
  assert.match(html, /<img[^>]+src="\/api\/runs\/run-171323\/workspace-media\?path=preview\.png"/);
  assert.match(html, /<video[^>]+controls[^>]+src="\/api\/runs\/run-171323\/workspace-preview\?path=pelican_bike\.avi"/);
  assert.match(html, /workspace-media\?path=pelican_bike\.avi/);
  assert.match(html, /原始文件/);
  assert.match(html, /原片未验收/);
  assert.doesNotMatch(html, /已通过宿主校验|已验证/);
  assert.match(html, /pelican_bike\.avi/);
  assert.match(html, /data-artifact-path="report\.md"/);
  assert.match(html, /data-artifact-path="tools\/make_video\.py"/);
  assert.match(html, /已有产物/);
  assert.match(html, /data-media-note/);
  assert.match(html, /脚本修复后重渲染的派生预览/);
  assert.ok(!html.includes("<原始>"));
});

test("rejected video shows the decoder reason alongside the requested path", () => {
  const html = goalStatusHtml({ ...missingGoal, required: [{
    kind: "video", path: "bad.mp4", status: "unverified", reason: "视频画面全黑 <test>",
  }] });
  assert.match(html, /bad.mp4 · 视频画面全黑 &lt;test&gt;/);
  assert.match(html, /未通过/);
});

test("goalSatisfied is true only for a host-verified, non-legacy goal", () => {
  assert.equal(goalSatisfied(missingGoal), false);
  assert.equal(goalSatisfied(null), false);
  assert.equal(goalSatisfied({}), false);
  assert.equal(goalSatisfied({ ...missingGoal, satisfied: true }), true);
  // A legacy video item is never promoted to verified, even if satisfied.
  assert.equal(goalSatisfied({ ...missingGoal, satisfied: true, required: [{
    kind: "video", status: "verified", evidence: { kind: "video" },
  }] }), false);
  assert.equal(goalSatisfied({ ...missingGoal, satisfied: true, required: [{
    kind: "video", status: "verified",
    evidence: { kind: "video", probe: "host-video-frames", video: { sampledFrames: 4 } },
  }] }), true);
});
