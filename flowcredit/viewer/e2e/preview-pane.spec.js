import { test, expect } from "@playwright/test";
import { createHash } from "node:crypto";

/* The right preview sidebar: a full-height frame of the shell, symmetric with
 * the left sidebar — topbar toggle, collapses to zero width, keeps its loaded
 * preview so it can be re-expanded, and never stacks with the task rail. A
 * delivered web page opens in it live, in a sandboxed frame (scripts run, no
 * same-origin). */

function canonical(value) {
  if (value === null || typeof value !== "object") return JSON.stringify(value);
  if (Array.isArray(value)) return "[" + value.map(canonical).join(",") + "]";
  return "{" + Object.keys(value).sort().map(key =>
    JSON.stringify(key) + ":" + canonical(value[key])).join(",") + "}";
}

function sha256(text) {
  return createHash("sha256").update(text).digest("hex");
}

function buildTrace(id, observationResult) {
  const at = "2026-12-20T09:27:22.428Z";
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
    round: 1, tool: "write_file", arguments: { path: "index.html" },
    result: observationResult, trust: "external_untrusted",
  } });
  add("task_failed", { detail: { code: "BUDGET_EXCEEDED", diagnostics: { dimension: "calls", limit: 6, used: 6 } } });
  return {
    task: {
      id: `task-${id}`,
      objective: "创建一个自包含的 HTML 文件，用 Canvas/SVG 绘制骑自行车的鹈鹕循环动画",
      binding: { scenario: "general-research", spec: { mode: "script" } },
      status: "failed", sequence: 3,
      failure: { code: "BUDGET_EXCEEDED", message: "call budget exhausted (6/6; next call needs 1)" },
    },
    rounds: [{
      index: 1,
      proposal: { steps: [{ id: "write", tool: "write_file", arguments: { path: "index.html" } }] },
      decision: { allowed: true, code: "PASS", tool: "write_file" },
      observation: {
        tool: "write_file", arguments: { path: "index.html" },
        result: observationResult, tool_version: "1.0",
      },
      plan: { revision: 1, todos: [{ id: "write", text: "写出动画页面", tool: "write_file", status: "done" }] },
    }],
    events,
    chain: { head_hash: previous, event_count: events.length },
    terminal: {
      status: "failed",
      failure: { code: "BUDGET_EXCEEDED", message: "call budget exhausted (6/6; next call needs 1)",
                 retryable: false, diagnostics: { dimension: "calls", limit: 6, used: 6, remaining: 0 } },
      result: null,
    },
  };
}

test("a delivered page opens live in the right preview sidebar, like the left one", async ({ page }) => {
  const id = "run-20261220-092722-e2e10";
  const html = "<!doctype html><html><body><canvas id=\"scene\" width=\"900\" height=\"600\"></canvas>"
    + "<script>document.getElementById('scene').dataset.ran = '1';</script></body></html>";
  const bytes = Buffer.byteLength(html, "utf-8");
  const digest = sha256(html);
  const result = { path: "index.html", bytes, sha256_after: digest, changed: true };
  const trace = buildTrace(id, result);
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
  let frameRequests = 0;
  await page.route(`**/api/runs/${id}/preview-frame*`, route => {
    frameRequests += 1;
    if (!route.request().url().includes("path=index.html")) return route.fulfill({ status: 404, body: "{}" });
    return route.fulfill({
      status: 200,
      headers: {
        "Content-Type": "text/html; charset=utf-8",
        "Content-Security-Policy": "sandbox allow-scripts allow-forms allow-modals allow-popups allow-downloads",
        "Access-Control-Allow-Origin": "*",
        "X-Content-Type-Options": "nosniff",
        "Cache-Control": "no-store",
      },
      body: html,
    });
  });

  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto(`/?run=${id}`);
  const app = page.locator("#app");
  const pane = page.locator("#preview-frame");
  const toggle = page.locator("#preview-toggle");
  await expect(pane).toBeHidden();
  await expect(toggle).toHaveAttribute("aria-expanded", "false");

  // With nothing loaded, the toggle still opens the sidebar on its placeholder.
  await toggle.click();
  await expect(pane).toBeVisible();
  await expect(pane.locator(".pp-empty")).toBeVisible();
  await expect(pane.locator("iframe.pp-frame")).toHaveCount(0);
  await expect(pane.locator("#pp-reload")).toBeDisabled();
  await toggle.click();
  await expect(pane).toBeHidden();

  const preview = page.locator('[data-preview-path="index.html"]');
  await expect(preview).toBeVisible();
  await expect(preview).toContainText("预览");
  await preview.click();
  await expect(pane).toBeVisible();
  await expect(app).toHaveClass(/preview-open/);
  await expect(toggle).toHaveAttribute("aria-expanded", "true");
  await expect(pane.locator("#preview-title")).toHaveText("index.html");
  const frame = pane.locator("iframe.pp-frame");
  const sandbox = await frame.getAttribute("sandbox");
  expect(sandbox).toBe("allow-scripts allow-forms allow-modals allow-popups allow-downloads");
  expect(sandbox).not.toContain("allow-same-origin");
  await expect(frame).toHaveAttribute("src", `/api/runs/${id}/preview-frame?path=index.html`);
  // Live: the page really loaded and its script ran inside the frame.
  await expect(pane.frameLocator("iframe.pp-frame").locator("#scene")).toHaveAttribute("data-ran", "1");
  await expect(pane.locator('[data-pp="external"]')).toHaveAttribute("href",
    `/api/runs/${id}/preview-frame?path=index.html`);
  // It is an in-flow right sidebar, not an overlay: the pane sits at the
  // right edge and the workspace shrinks by exactly its width.
  const paneBox = await pane.boundingBox();
  const width = Math.round(paneBox.width);
  expect(paneBox.x + paneBox.width).toBeGreaterThan(1430);
  expect(width).toBeGreaterThanOrEqual(360);

  // Reload re-requests the frame.
  const before = frameRequests;
  await pane.locator('[data-pp="reload"]').click();
  await expect.poll(() => frameRequests).toBeGreaterThan(before);
  await expect(pane.frameLocator("iframe.pp-frame").locator("#scene")).toHaveAttribute("data-ran", "1");

  // Topbar toggle collapses to zero width and re-expands with the same preview.
  await toggle.click();
  await expect(pane).toBeHidden();
  await expect(app).not.toHaveClass(/preview-open/);
  await expect(toggle).toHaveAttribute("aria-expanded", "false");
  await toggle.click();
  await expect(pane).toBeVisible();
  await expect(pane.locator("#preview-title")).toHaveText("index.html");
  await expect(pane.frameLocator("iframe.pp-frame").locator("#scene")).toHaveAttribute("data-ran", "1");

  // 收起 collapses; the topbar toggle can bring it back (it keeps the preview).
  await pane.locator('[data-pp="close"]').click();
  await expect(app).not.toHaveClass(/preview-open/);

  // One right panel at a time: opening the task rail collapses the preview,
  // and opening a preview collapses the task rail.
  await toggle.click();
  await expect(pane).toBeVisible();
  await page.locator("#rail-toggle").click();
  await expect(app).toHaveClass(/rail-open/);
  await expect(app).not.toHaveClass(/preview-open/);
  await expect(pane).toBeHidden();
  await preview.click();
  await expect(app).toHaveClass(/preview-open/);
  await expect(app).not.toHaveClass(/rail-open/);
  await expect(pane).toBeVisible();

  // The source workspace and the preview never stack either.
  await page.locator('[data-artifact-path="index.html"]').click();
  await expect(page.locator(".artifact-workspace")).toBeVisible();
  await expect(pane).toBeHidden();
  await preview.click();
  await expect(pane).toBeVisible();
  await expect(page.locator(".artifact-workspace")).toHaveCount(0);

  // Mid width (641–1180px): overlay drawer with a clickable scrim.
  await page.setViewportSize({ width: 900, height: 800 });
  await expect(pane).toBeVisible();
  await expect(page.locator(".preview-scrim")).toBeVisible();
  const paneBox900 = await pane.boundingBox();
  expect(paneBox900.width).toBeLessThan(900);
  await page.locator(".preview-scrim").click({ position: { x: 10, y: 300 } });
  await expect(pane).toBeHidden();
  await expect(app).not.toHaveClass(/preview-open/);
  await preview.click();
  await expect(pane).toBeVisible();
  await pane.locator('[data-pp="close"]').click();
  await expect(pane).toBeHidden();

  // Phone width: a full-width drawer; 收起 is the way out; no horizontal overflow.
  await page.setViewportSize({ width: 375, height: 812 });
  await preview.click();
  await expect(pane).toBeVisible();
  await expect(pane.frameLocator("iframe.pp-frame").locator("#scene")).toHaveAttribute("data-ran", "1");
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true);
  await pane.locator('[data-pp="close"]').click();
  await expect(pane).toBeHidden();
  await expect(app).not.toHaveClass(/preview-open/);
});
