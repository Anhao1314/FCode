import { test, expect } from "@playwright/test";
import { createHash } from "node:crypto";

/* The right preview sidebar: a full-height frame of the shell, symmetric with
 * the left sidebar — topbar toggle, collapses to zero width, keeps its live
 * document across collapse/expand (same-file re-clicks too), reloads only on
 * explicit 刷新 or a different file, and releases a preview when leaving its run.
 * Multi-file pages resolve relative CSS/JS under the path-preserving preview
 * route, inside a sandboxed frame (scripts run, no same-origin). */

function canonical(value) {
  if (value === null || typeof value !== "object") return JSON.stringify(value);
  if (Array.isArray(value)) return "[" + value.map(canonical).join(",") + "]";
  return "{" + Object.keys(value).sort().map(key =>
    JSON.stringify(key) + ":" + canonical(value[key])).join(",") + "}";
}

function sha256(text) {
  return createHash("sha256").update(text).digest("hex");
}

function buildTrace(id, objective, observationResult) {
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
      objective,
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

const HTML = "<!doctype html><html><head><link rel=\"stylesheet\" href=\"style.css\"></head>"
  + "<body><input id=\"note\" value=\"initial\"><canvas id=\"scene\" width=\"40\" height=\"30\"></canvas></body>"
  + "<script src=\"app.js\"></script></html>";
const CSS = "body{color:rgb(10, 20, 30)}";
const JS = "window.__docToken = String(Math.random()); document.getElementById('scene').dataset.ran='1';";

test("the right preview sidebar is live, keeps state across collapse and is run-scoped", async ({ page }) => {
  const id = "run-20261220-092722-e2e10";
  const id2 = "run-20261220-092722-e2e11";
  const bytes = Buffer.byteLength(HTML, "utf-8");
  const digest = sha256(HTML);
  const result = { path: "index.html", bytes, sha256_after: digest, changed: true };
  const trace = buildTrace(id, "创建一个自包含的 HTML 文件，用 Canvas/SVG 绘制骑自行车的鹈鹕循环动画", result);
  const trace2 = buildTrace(id2, "第二个运行：另一个 HTML 产物", result);
  const runs = [id, id2].map((runId, index) => ({
    id: runId, objective: index === 0 ? trace.task.objective : trace2.task.objective,
    template: "general-research", status: "failed",
    tracePath: `runs/${runId}/trace.json`, verified: true, rounds: 1, events: 3,
  }));
  await page.route("**/api/runs", route => {
    if (route.request().method() !== "GET") return route.continue();
    return route.fulfill({ contentType: "application/json", body: JSON.stringify(runs) });
  });
  await page.route(`**/api/runs/${id}/trace`, route => route.fulfill({
    contentType: "application/json", body: JSON.stringify(trace),
  }));
  await page.route(`**/api/runs/${id2}/trace`, route => route.fulfill({
    contentType: "application/json", body: JSON.stringify(trace2),
  }));
  for (const runId of [id, id2]) {
    await page.route(`**/api/runs/${runId}/workspace/index.html`, route => route.fulfill({
      contentType: "application/json",
      body: JSON.stringify({ path: "index.html", content: HTML, sha256: digest, bytes }),
    }));
  }
  const requests = { index: 0, style: 0, app: 0 };
  const files = {
    "index.html": { type: "text/html; charset=utf-8", body: HTML },
    "style.css": { type: "text/css; charset=utf-8", body: CSS },
    "app.js": { type: "text/javascript; charset=utf-8", body: JS },
  };
  const previewHandler = route => {
    const url = new URL(route.request().url());
    const marker = `/preview/`;
    const rest = decodeURIComponent(url.pathname.split(marker)[1] || "");
    const hit = files[rest];
    if (!hit) return route.fulfill({ status: 404, body: "{}" });
    if (rest === "index.html") requests.index += 1;
    else if (rest === "style.css") requests.style += 1;
    else requests.app += 1;
    return route.fulfill({
      status: 200,
      headers: {
        "Content-Type": hit.type,
        "Content-Security-Policy": "sandbox allow-scripts allow-forms allow-modals allow-popups allow-downloads",
        "Access-Control-Allow-Origin": "*",
        "X-Content-Type-Options": "nosniff",
        "Cache-Control": "no-store",
      },
      body: hit.body,
    });
  };
  await page.route(`**/api/runs/${id}/preview/**`, previewHandler);
  await page.route(`**/api/runs/${id2}/preview/**`, previewHandler);

  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto(`/?run=${id}`);
  const app = page.locator("#app");
  const pane = page.locator("#preview-frame");
  const toggle = page.locator("#preview-toggle");
  const frame = pane.locator("iframe.pp-frame");
  const live = pane.frameLocator("iframe.pp-frame");
  const preview = page.locator('[data-preview-path="index.html"]');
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

  // Open a delivered multi-file page: relative CSS/JS resolve under /preview/.
  await expect(preview).toBeVisible();
  await expect(preview).toContainText("预览");
  await preview.click();
  await expect(pane).toBeVisible();
  await expect(app).toHaveClass(/preview-open/);
  await expect(toggle).toHaveAttribute("aria-expanded", "true");
  await expect(pane.locator("#preview-title")).toHaveText("index.html");
  const sandbox = await frame.getAttribute("sandbox");
  expect(sandbox).toBe("allow-scripts allow-forms allow-modals allow-popups allow-downloads");
  expect(sandbox).not.toContain("allow-same-origin");
  await expect(frame).toHaveAttribute("src", `/api/runs/${id}/preview/index.html`);
  await expect(pane.locator('[data-pp="external"]')).toHaveAttribute("href", `/api/runs/${id}/preview/index.html`);
  // Live: scripts ran, the relative stylesheet applied, the image-less page loaded.
  await expect(live.locator("#scene")).toHaveAttribute("data-ran", "1");
  await expect.poll(() => live.locator("body").evaluate(el => getComputedStyle(el).color)).toBe("rgb(10, 20, 30)");
  await expect.poll(() => requests).toEqual({ index: 1, style: 1, app: 1 });
  const token1 = await live.locator("body").evaluate(() => window.__docToken);

  // Type into the page: collapse + expand (topbar toggle) keeps the live document.
  await live.locator("#note").fill("edited");
  await toggle.click();
  await expect(pane).toBeHidden();
  await expect(app).not.toHaveClass(/preview-open/);
  await toggle.click();
  await expect(pane).toBeVisible();
  await expect(live.locator("#note")).toHaveValue("edited");
  await expect.poll(() => live.locator("body").evaluate(() => window.__docToken)).toBe(token1);
  expect(requests.index).toBe(1);

  // 收起 + toggle expand, and re-clicking 预览 on the same file: still no reload.
  await pane.locator('[data-pp="close"]').click();
  await expect(pane).toBeHidden();
  await toggle.click();
  await expect(pane).toBeVisible();
  await expect(live.locator("#note")).toHaveValue("edited");
  expect(requests.index).toBe(1);
  await preview.click();
  await expect(pane).toBeVisible();
  await expect(live.locator("#note")).toHaveValue("edited");
  expect(requests.index).toBe(1);

  // Explicit 刷新 is the one action that reloads the document.
  await pane.locator('[data-pp="reload"]').click();
  await expect.poll(() => requests.index).toBe(2);
  await expect(live.locator("#note")).toHaveValue("initial");
  await expect.poll(() => live.locator("body").evaluate(() => window.__docToken)).not.toBe(token1);

  // Rail mutual exclusion: opening the task rail collapses the preview but
  // keeps its state; re-opening the preview closes the rail without reloading.
  await live.locator("#note").fill("edited2");
  await page.locator("#rail-toggle").click();
  await expect(app).toHaveClass(/rail-open/);
  await expect(pane).toBeHidden();
  await expect(app).not.toHaveClass(/preview-open/);
  await preview.click();
  await expect(pane).toBeVisible();
  await expect(app).toHaveClass(/preview-open/);
  await expect(app).not.toHaveClass(/rail-open/);
  await expect(live.locator("#note")).toHaveValue("edited2");
  expect(requests.index).toBe(2);

  // The source workspace and the preview remain mutually exclusive.
  await page.locator('[data-artifact-path="index.html"]').click();
  await expect(page.locator(".artifact-workspace")).toBeVisible();
  await expect(pane).toBeHidden();
  await preview.click();
  await expect(pane).toBeVisible();
  await expect(page.locator(".artifact-workspace")).toHaveCount(0);

  // Switching to another run releases the old preview (document destroyed,
  // pane collapsed) and a preview there loads a fresh document.
  await page.setViewportSize({ width: 1720, height: 900 });
  await page.locator(`[data-run="${id2}"]`).first().click();
  await expect(app).not.toHaveClass(/preview-open/);
  await expect(pane).toBeHidden();
  await expect(pane.locator("iframe.pp-frame")).toHaveCount(0);
  await expect(pane.locator("#preview-title")).toHaveText("预览");
  await page.locator('[data-preview-path="index.html"]').first().click();
  await expect(pane).toBeVisible();
  await expect(frame).toHaveAttribute("src", `/api/runs/${id2}/preview/index.html`);
  await expect.poll(() => requests.index).toBe(3);

  // New conversation / new task leaves run context: preview released.
  await page.locator("#new-run").click();
  await expect(app).not.toHaveClass(/preview-open/);
  await expect(pane.locator("iframe.pp-frame")).toHaveCount(0);

  // Mid width (641–1180px): overlay drawer with a clickable scrim.
  await page.setViewportSize({ width: 900, height: 800 });
  await page.goto(`/?run=${id}`);
  await page.locator('[data-preview-path="index.html"]').first().click();
  await expect(pane).toBeVisible();
  await expect(page.locator(".preview-scrim")).toBeVisible();
  const paneBox900 = await pane.boundingBox();
  expect(paneBox900.width).toBeLessThan(900);
  await page.locator(".preview-scrim").click({ position: { x: 10, y: 300 } });
  await expect(pane).toBeHidden();
  await expect(app).not.toHaveClass(/preview-open/);
  await page.locator('[data-preview-path="index.html"]').first().click();
  await expect(pane).toBeVisible();
  await pane.locator('[data-pp="close"]').click();
  await expect(pane).toBeHidden();

  // Phone width: a full-width drawer; 收起 is the way out; no horizontal overflow.
  await page.setViewportSize({ width: 375, height: 812 });
  await page.locator('[data-preview-path="index.html"]').first().click();
  await expect(pane).toBeVisible();
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true);
  await pane.locator('[data-pp="close"]').click();
  await expect(pane).toBeHidden();
  await expect(app).not.toHaveClass(/preview-open/);
});
