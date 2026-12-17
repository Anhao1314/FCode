import test from "node:test";
import assert from "node:assert/strict";

import { createCommandPalette } from "../app/command-palette.js";
import { COMMANDS } from "../core/gov-composer.js";

/* ⌘K 命令面板的治理分支：治理区只列治理命令与治理面跳转，Work 的运行动作
   （派任务 / 停止 / 签发报告）在零模型治理面没有语境；命令只填草稿不执行。
   这里用极简 DOM 桩，只实现 paletteMatches 读到的接口。 */

function makePalette(zone) {
  const calls = { fill: [], surface: [], newDialog: 0 };
  const input = { value: "", setAttribute() {}, removeAttribute() {} };
  globalThis.document = {
    body: { dataset: { zone } },
    getElementById: id => (id === "palette-input" ? input : null),
  };
  const palette = createCommandPalette({
    activeSession: () => null,
    currentRun: () => null,
    shownTrace: () => null,
    store: { key: "" },
    toast: () => {},
    runLabel: run => run.objective,
    getNotifyOn: () => false,
    getRunHistory: () => [{ id: "run-1", objective: "审计 demo-target", pinned: false }],
    startIntake: () => {},
    stopRun: () => {},
    retryCurrent: () => {},
    copyDiagnostics: () => {},
    exportTrace: () => {},
    openReport: () => {},
    reverify: () => {},
    replay: () => {},
    selectRun: () => {},
    toggleNotify: () => {},
    fillGovComposer: draft => calls.fill.push(draft),
    newGovDialog: () => { calls.newDialog += 1; },
    showGovSurface: surface => calls.surface.push(surface),
  });
  return { palette, input, calls };
}

test("治理区 ⌘K 只列治理命令与治理面跳转，不列 Work 运行", () => {
  const { palette } = makePalette("gov");
  const items = palette.paletteMatches();
  assert.equal(items.length, COMMANDS.length + 4);
  assert.ok(items.every(item => item.group === "动作"));
  assert.deepEqual(items.slice(0, COMMANDS.length).map(i => i.label),
    COMMANDS.map(c => `${c.title} ${c.cmd}`));
  assert.ok(!items.some(item => item.label === "审计 demo-target"), "治理区不应出现 Work 运行");
  assert.ok(!items.some(item => /停止当前运行|签发审计报告/.test(item.label)));
});

test("治理区 ⌘K 选中命令只填草稿，不发起执行", () => {
  const { palette, calls } = makePalette("gov");
  const items = palette.paletteMatches();
  const dig = items.find(item => item.label.includes("/挖洞"));
  assert.ok(dig, "应能按命令找到 /挖洞");
  dig.run();
  assert.deepEqual(calls.fill, ["/挖洞 "]);
  assert.equal(calls.surface.length, 0, "填草稿不应切面");
});

test("治理区 ⌘K 支持按命令与标题过滤，面跳转走 showGovSurface", () => {
  const { palette, input, calls } = makePalette("gov");
  input.value = "链";
  assert.deepEqual(palette.paletteMatches().map(i => i.label), ["验证证据 /链"]);
  input.value = "进化";
  const jump = palette.paletteMatches();
  assert.equal(jump.length, 1);
  jump[0].run();
  assert.deepEqual(calls.surface, ["evolution"]);
});

test("Work 区 ⌘K 行为不变：仍有运行动作与运行分组", () => {
  const { palette } = makePalette("work");
  const items = palette.paletteMatches();
  assert.ok(items.some(item => item.label === "新委托 · 需求选择"));
  assert.ok(items.some(item => item.group === "运行" && item.label === "审计 demo-target"));
  assert.ok(!items.some(item => item.label.includes("/挖洞")), "Work 区不应出现治理命令");
});
