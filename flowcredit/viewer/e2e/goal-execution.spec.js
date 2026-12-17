import { test, expect } from "@playwright/test";
import { createHash } from "node:crypto";

/* SURGERY-05 D: a failed/stopped run that already wrote a real artifact stays
   inspectable. The card is explicitly unverified and opens the existing
   hash-checked read-only artifact workspace — never the success delivery UI. */

function canonical(value) {
  if (value === null || typeof value !== "object") return JSON.stringify(value);
  if (Array.isArray(value)) return "[" + value.map(canonical).join(",") + "]";
  return "{" + Object.keys(value).sort().map(key =>
    JSON.stringify(key) + ":" + canonical(value[key])).join(",") + "}";
}

function sha256(text) {
  return createHash("sha256").update(text).digest("hex");
}

function buildTrace(id, { observationResult, extra = {} } = {}) {
  const at = "2026-12-14T15:27:22.428Z";
  const events = [];
  let previous = null;
  const add = (type, payload = {}) => {
    const event = {
      sequence: events.length + 1,
      type,
      payload,
      prev_hash: previous,
      at,
    };
    event.hash = sha256(canonical({
      sequence: event.sequence, type: event.type, payload: event.payload,
      prev_hash: event.prev_hash, at: event.at,
    }));
    previous = event.hash;
    events.push(event);
  };
  add("task_created", { detail: {} });
  add("tool_succeeded", { detail: {
    round: 1, tool: "write_file", arguments: { path: "index.html" },
    result: observationResult, trust: "external_untrusted",
  } });
  add("task_failed", { detail: {
    code: "BUDGET_EXCEEDED",
    diagnostics: { dimension: "calls", limit: 6, used: 6, remaining: 0 },
  } });
  return {
    task: {
      id: `task-${id}`,
      objective: "创建一个自包含的 HTML 文件，用 Canvas/SVG 绘制骑自行车的鹈鹕循环动画",
      binding: { scenario: "general-research", spec: { mode: "script" } },
      status: "failed",
      sequence: 3,
      failure: {
        code: "BUDGET_EXCEEDED",
        message: "call budget exhausted (6/6; next call needs 1)",
      },
    },
    rounds: [{
      index: 1,
      proposal: { steps: [{ id: "write", tool: "write_file", arguments: { path: "index.html" } }] },
      decision: { allowed: true, code: "PASS", tool: "write_file" },
      observation: {
        tool: "write_file",
        arguments: { path: "index.html" },
        result: observationResult,
        tool_version: "1.0",
      },
      plan: { revision: 1, todos: [
        { id: "write", text: "写出动画页面", tool: "write_file", status: "done" },
      ] },
    }],
    events,
    chain: { head_hash: previous, event_count: events.length },
    terminal: {
      status: "failed",
      failure: {
        code: "BUDGET_EXCEEDED",
        message: "call budget exhausted (6/6; next call needs 1)",
        retryable: false,
        diagnostics: { dimension: "calls", limit: 6, used: 6, remaining: 0 },
      },
      result: null,
    },
    ...extra,
  };
}

test("failed run with an existing artifact shows an unverified card and opens it read-only", async ({ page }) => {
  const id = "run-20261214-152519-e2e05";
  const html = "<!doctype html><html><body><canvas id=\"scene\" width=\"900\" height=\"600\"></canvas></body></html>";
  const bytes = Buffer.byteLength(html, "utf-8");
  const digest = sha256(html);
  const result = { path: "index.html", bytes, sha256_after: digest, changed: true };
  const trace = buildTrace(id, { observationResult: result });

  await page.route("**/api/runs", route => {
    if (route.request().method() !== "GET") return route.continue();
    return route.fulfill({ contentType: "application/json", body: JSON.stringify([{
      id, objective: trace.task.objective, template: "general-research", status: "failed",
      tracePath: `runs/${id}/trace.json`, verified: true, rounds: 1, events: 3,
    }]) });
  });
  await page.route(`**/api/runs/${id}/trace`, route => route.fulfill({
    contentType: "application/json", body: JSON.stringify(trace),
  }));
  await page.route(`**/api/runs/${id}/workspace/index.html`, route => route.fulfill({
    contentType: "application/json",
    body: JSON.stringify({ path: "index.html", content: html, sha256: digest, bytes }),
  }));

  await page.goto(`/?run=${id}`);
  const status = page.locator('[data-thread-item="status"]');
  await expect(status).toContainText("运行失败");
  const card = page.locator('[data-artifact-state="unverified"]');
  await expect(card).toBeVisible();
  await expect(card).toContainText("文件已写入，未验收");
  await expect(card).toContainText("尚未检查");
  await expect(card).not.toContainText("质量通过");
  await expect(page.locator('[data-thread-item="answer"]')).toHaveCount(0);

  const open = card.locator('[data-artifact-path="index.html"]');
  await expect(open).toHaveAttribute("data-artifact-run", id);
  await expect(open).toContainText("打开工作区");
  await expect(card).not.toContainText("文件状态已复核");

  await open.click();
  const workspace = page.locator(".artifact-workspace");
  await expect(workspace).toBeVisible();
  await expect(workspace.locator("#artifact-title")).toHaveText("index.html");
  await expect(workspace.locator("#artifact-origin")).toContainText("当前文件内容不等于历史验收快照");
  await expect(workspace.locator("#aw-source")).toHaveValue(/<canvas id="scene"/);
  await page.locator('[data-aw="close"]').click();
  await expect(workspace).toHaveCount(0);

  await page.setViewportSize({ width: 900, height: 900 });
  await expect(card).toBeVisible();
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true);
  await page.setViewportSize({ width: 375, height: 812 });
  await expect(card).toBeVisible();
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true);
});
