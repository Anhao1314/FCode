import { test, expect } from "@playwright/test";
import { createHash } from "node:crypto";

/* AR02-A2: browser-visible delivery truth. The normal run consumes the
   fcode.delivery/v1 view; the failed run falls back to the trace and still
   keeps every write/command/edit file explicitly unverified. */

function canonical(value) {
  if (value === null || typeof value !== "object") return JSON.stringify(value);
  if (Array.isArray(value)) return "[" + value.map(canonical).join(",") + "]";
  return "{" + Object.keys(value).sort().map(key =>
    JSON.stringify(key) + ":" + canonical(value[key])).join(",") + "}";
}

function sha256(text) {
  return createHash("sha256").update(text).digest("hex");
}

function buildTrace(id, { status, title, result = null, failure = null, rounds = [] }) {
  const at = "2026-12-21T08:00:00.000Z";
  const events = [];
  let previous = null;
  const add = (type, payload = {}) => {
    const event = { sequence: events.length + 1, type, payload, prev_hash: previous, at };
    event.hash = sha256(canonical({
      sequence: event.sequence, type: event.type, payload: event.payload,
      prev_hash: event.prev_hash, at: event.at,
    }));
    previous = event.hash;
    events.push(event);
  };
  add("task_created", { detail: {} });
  add("tool_succeeded", { detail: {
    round: 1, tool: "write_file", arguments: { path: "report.md" },
    result: { path: "report.md", bytes: 108, sha256_after: "a".repeat(64), changed: true },
  } });
  add(status === "succeeded" ? "task_succeeded" : "task_failed", { detail: { status } });
  return {
    task: {
      id: `task-${id}`,
      objective: title,
      binding: { scenario: "general-research", spec: { mode: "open" } },
      status,
      sequence: events.length,
      failure,
    },
    rounds,
    events,
    chain: { head_hash: previous, event_count: events.length },
    terminal: { status, result, failure, sequence: events.length },
  };
}

test("normal run consumes fcode.delivery/v1 and shows real file-state verification", async ({ page }) => {
  const id = "run-20261221-080001-ar02";
  const trace = buildTrace(id, {
    status: "succeeded",
    title: "交付报告",
    result: { path: "report.md", bytes: 108, commit: "01633b7", sha256: "a".repeat(64) },
    rounds: [{
      index: 1,
      observation: {
        tool: "write_file",
        arguments: { path: "report.md" },
        result: { path: "report.md", bytes: 108, sha256_after: "a".repeat(64), changed: true, commit: "01633b7" },
      },
    }],
  });
  await page.route("**/api/runs", route => {
    if (route.request().method() !== "GET") return route.continue();
    return route.fulfill({ contentType: "application/json", body: JSON.stringify([{
      id, objective: trace.task.objective, template: "general-research", status: "succeeded",
      tracePath: `runs/${id}/trace.json`, verified: true, rounds: 1, events: trace.events.length,
    }]) });
  });
  await page.route(`**/api/runs/${id}/trace`, route => route.fulfill({
    contentType: "application/json", body: JSON.stringify(trace),
  }));
  await page.route(`**/api/runs/${id}/delivery`, route => route.fulfill({
    contentType: "application/json",
    body: JSON.stringify({
      version: "fcode.delivery/v1",
      authority: "general",
      status: "succeeded",
      items: [{
        path: "report.md",
        role: "deliverable",
        state: "verified",
        expected: { sha256: "a".repeat(64), bytes: 108, commit: "01633b7", source: "result" },
        verification: { kind: "file-state-recomputed", verifier: "world.verify_observation", source: "result" },
        file_state: { verified: true },
        observed: null,
      }],
    }),
  }));

  await page.goto(`/?run=${id}`);
  const answer = page.locator('[data-thread-item="answer"]');
  await expect(answer).toBeVisible();
  const artifact = answer.locator(".th-artifact").first();
  await expect(artifact).toContainText("report.md");
  await expect(artifact).toContainText("108 B · 01633b7");
  await expect(artifact).toContainText("文件状态已复核");
  await expect(artifact).not.toContainText("已写入 · 未声明质量验证");
  console.log("AR02_A2_NORMAL_VISIBLE=" + JSON.stringify({
    status: await page.locator('[data-thread-item="status"]').innerText(),
    answer: await answer.innerText(),
  }));
});

test("failed run merges write, edit and command hashes as explicitly unverified", async ({ page }) => {
  const id = "run-20261221-080002-ar02";
  const trace = buildTrace(id, {
    status: "failed",
    title: "失败后的产物",
    failure: { code: "BUDGET_EXCEEDED", message: "call budget exhausted (6/6)" },
    rounds: [
      { index: 1, observation: { tool: "write_file", result: {
        path: "a.txt", bytes: 1, sha256_after: "1".repeat(64), changed: true,
      } } },
      { index: 2, observation: { tool: "run_command", result: {
        exit_code: 0, stdout: "wrote b.txt", new_hashes: {
          "b.txt": { path: "b.txt", bytes: 2, sha256: "2".repeat(64) },
        },
      } } },
      { index: 3, observations: [
        { tool: "edit_file", result: { path: "c.txt", bytes: 3, sha256_after: "3".repeat(64), changed: true } },
      ] },
    ],
  });
  await page.route("**/api/runs", route => {
    if (route.request().method() !== "GET") return route.continue();
    return route.fulfill({ contentType: "application/json", body: JSON.stringify([{
      id, objective: trace.task.objective, template: "general-research", status: "failed",
      tracePath: `runs/${id}/trace.json`, verified: true, rounds: 3, events: trace.events.length,
    }]) });
  });
  await page.route(`**/api/runs/${id}/trace`, route => route.fulfill({
    contentType: "application/json", body: JSON.stringify(trace),
  }));
  await page.route(`**/api/runs/${id}/delivery`, route => route.fulfill({
    status: 404, contentType: "application/json", body: JSON.stringify({ error: "no delivery view" }),
  }));

  await page.goto(`/?run=${id}`);
  const status = page.locator('[data-thread-item="status"]');
  await expect(status).toContainText("运行失败");
  const card = page.locator('[data-artifact-state="unverified"]');
  await expect(card).toBeVisible();
  await expect(card).toContainText("文件已写入，未验收");
  for (const path of ["a.txt", "b.txt", "c.txt"]) {
    await expect(card).toContainText(path);
  }
  await expect(card).not.toContainText("文件状态已复核");
  await expect(card).not.toContainText("质量通过");
  await expect(page.locator('[data-thread-item="answer"]')).toHaveCount(0);
  console.log("AR02_A2_FAILED_VISIBLE=" + JSON.stringify({
    status: await status.innerText(),
    artifactState: await card.innerText(),
  }));
});
