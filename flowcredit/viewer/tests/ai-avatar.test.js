import test from "node:test";
import assert from "node:assert/strict";

import {
  AVATAR_CANVAS, AVATAR_INK, AVATAR_PALETTE, AVATAR_STYLE, aiAvatarHtml, avatarStateFor,
  userAvatarHtml,
} from "../core/ai-avatar.js";

test("状态来自真实事实：失败/停止/生成中优先于运行状态", () => {
  assert.equal(avatarStateFor({ status: "error" }), "bad");
  assert.equal(avatarStateFor({ status: "cancelled" }), "warn");
  assert.equal(avatarStateFor({ status: "streaming" }), "thinking");
  assert.equal(avatarStateFor({}), "idle");
  assert.equal(avatarStateFor(null), "idle");
});

test("锚定的运行决定状态：只有 succeeded 才算完成", () => {
  assert.equal(avatarStateFor({ run: { status: "succeeded" } }), "ok");
  assert.equal(avatarStateFor({ run: { status: "failed" } }), "bad");
  assert.equal(avatarStateFor({ run: { status: "denied" } }), "bad");
  assert.equal(avatarStateFor({ run: { status: "recovery_required" } }), "warn");
  assert.equal(avatarStateFor({ run: { status: "stopped" } }), "warn");
  assert.equal(avatarStateFor({ run: { status: "running" } }), "thinking");
  assert.equal(avatarStateFor({ status: "done", text: "hi" }), "idle");
});

test("Kimi 同款球形：正圆机体、柔和渐变、两只竖眼，没有四肢与嘴", () => {
  const html = aiAvatarHtml("idle", 64);
  assert.match(html, /class="ai-avatar ai-avatar--idle ai-avatar-mascot"/);
  assert.match(html, /--ai-avatar-size:64px/);
  assert.match(html, /viewBox="0 0 64 64"/);
  assert.match(html, /data-ai-state="idle"/);
  assert.match(html, /data-live="1"/);
  assert.equal((html.match(/class="ai-eye"/g) || []).length, 2);
  assert.match(html, /<circle class="ai-avatar-body" cx="32" cy="32" r="29"/);
  assert.match(html, /<radialGradient/);
  assert.match(html, /class="ai-avatar-rim"/);
  assert.doesNotMatch(html, /ai-avatar-antenna|ai-avatar-tail|ai-avatar-arm|ai-avatar-leg|ai-avatar-mouth/);
  assert.doesNotMatch(html, /shape-rendering="crispEdges"/);
  assert.doesNotMatch(html, /ellipse/);
});

test("每个实例自带同一份渐变定义：删掉任一头像都不会让其余头像掉色", () => {
  const htmls = [aiAvatarHtml("idle", 28), aiAvatarHtml("thinking", 28), aiAvatarHtml("ok", 28)];
  const ids = htmls.map(html => html.match(/<radialGradient id="([^"]+)"/)[1]);
  assert.equal(new Set(ids).size, 1, "渐变 id 固定，相同状态必须渲染出相同 HTML");
  for (const html of htmls) {
    const id = html.match(/<radialGradient id="([^"]+)"/)[1];
    assert.ok(html.includes(`fill="url(#${id})"`), "球体填充指向自己的渐变");
    assert.ok(html.includes("</radialGradient></defs>"), "定义随实例一起输出");
  }
});

test("相同状态重复渲染必须逐字节一致（线程增量 diff 依赖这一点）", () => {
  assert.equal(aiAvatarHtml("ok", 32), aiAvatarHtml("ok", 32));
  assert.equal(aiAvatarHtml("thinking", 28), aiAvatarHtml("thinking", 28));
});

test("调色只有一处真相：模板里不再有散落的旧品牌绿字面量", () => {
  for (const state of Object.keys(AVATAR_STYLE)) {
    const html = aiAvatarHtml(state, 28);
    assert.doesNotMatch(html, /#2FA371|#1F7A54|#27875D|#5FC493|#1F2A24/i, `${state} 不含旧绿`);
    for (const value of Object.values(AVATAR_PALETTE)) {
      assert.ok(
        html.includes(`fill="${value}"`) || html.includes(`stop-color="${value}"`),
        `${state} 使用调色 ${value}`,
      );
    }
    // 模板里不允许出现调色板之外的十六进制颜色，渐变也必须走常量
    const allowed = new Set(Object.values(AVATAR_PALETTE).map(v => v.toUpperCase()));
    for (const hex of new Set((html.match(/#[0-9A-Fa-f]{6}\b/g) || []).map(h => h.toUpperCase()))) {
      assert.ok(allowed.has(hex), `${state} 出现调色板外颜色 ${hex}`);
    }
  }
});

test("三层动效容器分离：指针跟随、生成扫视、眨眼各自一层", () => {
  const html = aiAvatarHtml("idle", 28);
  assert.match(html, /class="ai-avatar-look"/);
  assert.match(html, /class="ai-avatar-scan"/);
  assert.match(html, /class="ai-avatar-eyes"/);
  assert.match(html, /--ai-avatar-size:28px/);
  assert.match(html, /width="28" height="28"/);
  assert.match(html, /role="img" aria-label="FCode"/);
});

test("生成中多一层扫视与呼吸环，其它状态没有", () => {
  const thinking = aiAvatarHtml("thinking", 28);
  assert.match(thinking, /is-thinking/);
  assert.match(thinking, /ai-avatar-ring/);
  assert.match(thinking, /aria-label="FCode · 正在生成"/);
  assert.equal(aiAvatarHtml("ok", 28).includes("ai-avatar-ring"), false);
  assert.equal(aiAvatarHtml("bad", 28).includes("ai-avatar-ring"), false);
});

test("大小尺寸共用同一张脸，不靠小尺寸降级", () => {
  for (const size of [24, 28, 44, 64]) {
    const html = aiAvatarHtml("idle", size);
    assert.equal((html.match(/class="ai-eye"/g) || []).length, 2, `${size}px 仍有两只眼`);
    assert.match(html, new RegExp(`width="${size}" height="${size}"`));
  }
});

test("未知状态回落待命，标签仍转义", () => {
  const html = aiAvatarHtml("nonsense", 28);
  assert.match(html, /ai-avatar--idle/);
  assert.match(html, /data-ai-state="idle"/);
  for (const state of Object.keys(AVATAR_STYLE)) {
    assert.equal((aiAvatarHtml(state, 28).match(/class="ai-eye"/g) || []).length, 2);
  }
});

test("操作员头像仍是黑白墨盘，不与暖橙像素伙伴混淆", () => {
  const html = userAvatarHtml(28);
  assert.match(html, /class="chat-user-avatar"/);
  assert.match(html, new RegExp(`fill="${AVATAR_INK}"`));
  assert.match(html, new RegExp(`fill="${AVATAR_CANVAS}"`));
  assert.doesNotMatch(html, /ai-eye/);
});