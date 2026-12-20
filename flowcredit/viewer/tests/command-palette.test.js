import test from "node:test";
import assert from "node:assert/strict";

import { createCommandPalette } from "../app/command-palette.js";

/* ⌘K 命令面板的治理分支：治理区只列自然语言治理建议与治理面跳转，Work 的运行动作
   （派任务 / 停止 / 签发报告）在零模型治理面没有语境；建议只填自然语言草稿不执行。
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

test("治理区 ⌘K 只列自然语言治理建议与治理面跳转，不列 Work 运行", () => {
  const { palette } = makePalette("gov");
  const items = palette.paletteMatches();
  assert.equal(items.length, 3 + 4);
  assert.ok(items.every(item => item.group === "动作"));
  assert.deepEqual(items.slice(0, 3).map(i => i.label),
    ["审计一个目标", "复核最近审计", "分析最新发现"]);
  assert.ok(!items.some(item => item.label.includes("/挖洞") || item.label.includes("/判断")));
  assert.ok(!items.some(item => item.label === "审计 demo-target"), "治理区不应出现 Work 运行");
  assert.ok(!items.some(item => /停止当前运行|签发审计报告/.test(item.label)));
});

test("治理区 ⌘K 选中建议只填自然语言草稿，不发起执行", () => {
  const { palette, calls } = makePalette("gov");
  const items = palette.paletteMatches();
  const dig = items.find(item => item.label === "审计一个目标");
  assert.ok(dig, "应有自然语言审计建议");
  dig.run();
  assert.deepEqual(calls.fill, ["帮我审计这个目标： "]);
  assert.equal(calls.surface.length, 0, "填草稿不应切面");
});

test("治理区 ⌘K 支持按自然语言标题过滤，面跳转走 showGovSurface", () => {
  const { palette, input, calls } = makePalette("gov");
  input.value = "复核";
  assert.deepEqual(palette.paletteMatches().map(i => i.label), ["复核最近审计"]);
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
