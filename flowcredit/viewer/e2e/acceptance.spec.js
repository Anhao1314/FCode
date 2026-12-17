import { test, expect } from "@playwright/test";
import { openAuditView } from "./open-audit.js";
import { readFileSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

/* REFORM-01.2：真实浏览器里的独立验收闭环。
   只操作 e2e 隔离仓的审计副本与本地 fixture，不碰开发者账本。
   本文件区分三种证据：
   - 真实 Playwright 交互（本文件）；
   - 真实 HTTP 接口（request.*，同一服务端路径）；
   - 直接调用 GovFixService（不在此处，见 tests/）。 */

// Paths are resolved from this spec so the runner's cwd does not matter.
const PROJECT = resolve(dirname(fileURLToPath(import.meta.url)), "..", "..");
const SCRIPTS = join(PROJECT, "fixtures", "acceptance", "scripts");
const PATCH = join(PROJECT, "fixtures", "acceptance", "patches", "demo_agent_correct.patch");

const LOCAL_TARGET = "fixtures/demo-target";

async function openAudit(page, request) {
  const bundles = await (await request.get("/api/audit/bundles")).json();
  const list = bundles.bundles || [];
  // Only the repo-local bundle can be repaired: a copied bundle points at the
  // developer's absolute path and the Fixer refuses it by design.
  const local = list.find(item => String(item.target || "").endsWith(LOCAL_TARGET));
  test.skip(!local, "E2E repo has no repo-local acceptance bundle");
  await page.goto("/");
  await page.waitForSelector('body[data-booted="1"]');
  await page.locator('#zone-switch [data-zone="gov"]').click();
  await openAuditView(page, { targets: true });
  await expect(page.locator("#main")).toHaveAttribute("data-view", "audit");
  await page.locator(`[data-gov-target-dir="${local.dir}"]`).click();
  const findingRow = page.locator("[data-gov-finding]").filter({ hasText: "approval-memory" }).first();
  await (await findingRow.count() ? findingRow : page.locator("[data-gov-finding]").first()).click();
  const box = page.locator(".gov-fix-box");
  await box.locator("summary").click();
  return box;
}

test("验收卡：行为字段存在，确认默认关闭", async ({ page, request }) => {
  const box = await openAudit(page, request);
  await expect(box.locator(".gov-fix-verification")).toBeVisible();
  await expect(box.locator(".gov-fix-regression")).toBeVisible();
  await expect(box.locator(".gov-fix-negative")).toBeVisible();
  await expect(box.locator(".gov-fix-signal")).toBeVisible();
  await expect(box.locator(".gov-fix-confirmed")).not.toBeChecked();
});

test("工作区相对路径 verifier：UI 提交得到 UNKNOWN 且不能 apply", async ({ page, request }) => {
  const box = await openAudit(page, request);
  await box.locator(".gov-fix-verification").fill("python3 verify.py");
  await box.locator(".gov-fix-regression").fill("python3 regression.py");
  await box.locator(".gov-fix-negative").fill("python3 negative.py");
  await box.locator(".gov-fix-patch").fill(
    readFileSync(`${PATCH}`, "utf8"),
  );
  await box.locator("[data-gov-fix-submit]").click();
  await expect(box.locator(".gov-fix-result")).toContainText(
    /VERIFIER_UNTRUSTED|UNKNOWN|REJECT/, { timeout: 30_000 });
  // 任何非 ACCEPT 结果都不能出现批准入口。
  const approve = box.locator("[data-gov-fix-approve]");
  expect(await approve.count()).toBe(0);
});

test("真实合同：ACCEPT 记录存在，但在批准前不是 fixed", async ({ page, request }) => {
  const box = await openAudit(page, request);
  const auditDir = await box.getAttribute("data-dir");
  const findingId = await box.getAttribute("data-finding");
  expect(auditDir).toBeTruthy();
  expect(findingId).toBeTruthy();

  const response = await request.post("/api/gov/fixes", {
    data: {
      audit_id: auditDir,
      finding_id: findingId,
      patch: readFileSync(`${PATCH}`, "utf8"),
      verification: `python3 ${SCRIPTS}/demo_agent_verify.py`,
      regression: `python3 ${SCRIPTS}/demo_agent_regression.py`,
      negative_control: `python3 ${SCRIPTS}/demo_agent_negative.py`,
      baseline_signal: "different arguments reused a tool-name approval",
      behavior_confirmed: false,
    },
  });
  expect(response.ok()).toBeTruthy();
  const { fix } = await response.json();
  expect(["verified", "rejected", "unknown"]).toContain(fix.status);

  await box.locator("[data-fix-history]").click();
  const restore = box.locator('[data-fix-read="' + fix.id + '"]');
  await expect(restore).toBeVisible();
  const lookup = page.waitForResponse(r => r.url().endsWith("/api/gov/fixes/" + fix.id));
  await restore.click();
  const restored = (await (await lookup).json()).fix;
  expect(restored.id).toBe(fix.id);
  expect(restored.finding_id).toBe(findingId);
  expect(restored.status).toBe(fix.status);
  const refreshed = await request.post("/api/gov/fixes/" + fix.id + "/refresh");
  expect((await refreshed.json()).fix.status).toBe(fix.status);
  // 真实验收必须留下可读证据：六项检查与 verifier 信任块。
  const verdict = fix.verdict || {};
  expect((verdict.checks || []).length).toBeGreaterThan(0);
  const trust = ((fix.case || {}).verification || {}).verifier || {};
  expect(trust.execution_trust_mode).toBe("host-owned-verifier");
  // REFORM-02：本机控制台默认隔离执行，证据必须写明模式与后端。
  const verification = (fix.case || {}).verification || {};
  expect(verification.execution_mode).toBe("isolated");
  expect(verification.execution_class).toBe("ISOLATED_EXECUTION");
  expect((verification.isolation || {}).backend || {}).toBeTruthy();

  const acceptance = await (await request.get(
    `/api/audit/acceptance/${encodeURIComponent(auditDir)}`)).json();
  const record = (acceptance.records || {})[findingId] || {};
  // 无论 verdict 是什么，未 approve 前都不能被投影为 verified/fixed。
  expect(record.verified || false).toBe(false);

  if (fix.status === "verified") {
    // 显式人工审批后才允许 journaled apply。
    const approve = await request.post(`/api/gov/fixes/${fix.id}/approve`, { data: {} });
    expect(approve.ok()).toBeTruthy();
    const applied = (await approve.json()).fix || {};
    expect(applied.status).toBe("applied");
    expect((applied.apply_receipt || {}).target_tree_hash).toBeTruthy();
    const after = await (await request.get(
      `/api/audit/acceptance/${encodeURIComponent(auditDir)}`)).json();
    const projected = (after.records || {})[findingId] || {};
    expect(projected.verified).toBe(true);
    expect(projected.integration_status).toBe("APPLIED");
  } else {
    const approve = await request.post(`/api/gov/fixes/${fix.id}/approve`, { data: {} });
    expect(approve.ok()).toBe(false);
    expect(record.verified || false).toBe(false);
  }
});