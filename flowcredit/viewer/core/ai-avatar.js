/* FCode 的实时球体伙伴。

   造型对齐 Kimi 桌宠球：正圆球体 + 柔和立体渐变 + 两只竖直圆角长条眼，
   没有四肢、天线、尾巴与嘴。配色完全沿用 FCode 原来的赤陶橙（AVATAR_PALETTE
   仍是唯一真相，模板只引用常量）。

   - 眼睛跟随指针轻微偏移（app.js 的 pointermove 写入 --look-x/y）；
   - 待机眨眼与浮动，思考时扫视并冒出三个小圆点，等待时睁眼上移；
   - 成功时跳起庆祝，停止与失败各有独立表情，不只靠颜色区分；
   - 系统或应用开启 reduced-motion 时全部静止。

   状态仍来自真实事实（avatarStateFor），开屏角色始终保持 idle。 */

import { esc } from "./format.js";

export const AVATAR_INK = "#141413";
export const AVATAR_CANVAS = "#FAF9F5";

/* 球体伙伴的调色——暖橙机体，与全局 --accent-bright 同族。集中在一处，
   模板只引用常量；测试钉这里，不再各处散落字面量。 */
export const AVATAR_PALETTE = Object.freeze({
  body: "#D97757",   // 球体主色、思考圆点、彩纸
  shade: "#C96B4F",  // 球体边缘暗部
  limb: "#B85F45",   // 球体最深处的落影
  light: "#E99A80",  // 球体高光与外圈描边
  ink: "#241611",    // 眼与地面投影
});

/* filled/mark 是旧投影字段，保留给调用方与测试的稳定接口。 */
export const AVATAR_STYLE = {
  idle: { mark: "hollow", label: "FCode" },
  thinking: { mark: "solid", label: "FCode · 正在生成" },
  pending: { mark: "hollow", label: "FCode · 等待批准" },
  ok: { mark: "solid", label: "FCode · 已完成" },
  warn: { mark: "tick", label: "FCode · 已停止" },
  bad: { mark: "slash", label: "FCode · 调用失败" },
};

/* 消息投影 → 状态。先看这条回答自己的状态，再看它锚定的运行：
   没有事实就当待命，绝不猜「成功」。 */
export function avatarStateFor(message) {
  const msg = message || {};
  if (msg.status === "error") return "bad";
  if (msg.status === "cancelled") return "warn";
  if (msg.status === "streaming") return "thinking";
  const run = msg.run || {};
  if (run.status === "succeeded") return "ok";
  if (run.status === "failed" || run.status === "denied") return "bad";
  if (run.status === "recovery_required" || run.status === "stopped") return "warn";
  if (run.status === "running") return "thinking";
  return "idle";
}

/* 操作员头像保持安静的黑白墨盘，不与球体伙伴争抢身份。 */
export function userAvatarHtml(size = 28) {
  return '<span class="chat-user-avatar" style="--ai-avatar-size:' + size + 'px" role="img" aria-label="操作员">'
    + '<svg viewBox="0 0 64 64" width="' + size + '" height="' + size + '" aria-hidden="true">'
    + '<circle cx="32" cy="32" r="32" fill="' + AVATAR_INK + '"/>'
    + '<circle cx="32" cy="25" r="9.5" fill="' + AVATAR_CANVAS + '"/>'
    + '<ellipse cx="32" cy="54" rx="13.5" ry="11" fill="' + AVATAR_CANVAS + '"/>'
    + "</svg></span>";
}

/* 每只眼一个元素，class 固定为 ai-eye，眨眼与指针跟随都作用在容器上。
   竖直长条眼是这套球体的识别件，尺寸只随 viewBox 缩放，不做小尺寸降级。 */
function face(state) {
  const ink = AVATAR_PALETTE.ink;
  const pill = (x, y, w, h) =>
    '<rect class="ai-eye" x="' + x + '" y="' + y + '" width="' + w + '" height="' + h
    + '" rx="' + (w / 2) + '" fill="' + ink + '"/>';
  const arc = (cx, cy, r) =>
    '<path class="ai-eye" d="M' + (cx - r) + ' ' + cy + 'a' + r + ' ' + r + ' 0 0 1 ' + (r * 2) + ' 0"'
    + ' fill="none" stroke="' + ink + '" stroke-width="2.2" stroke-linecap="round"/>';
  const cross = (x, y, s) =>
    '<path class="ai-eye" d="M' + x + ' ' + y + 'l' + s + ' ' + s + 'M' + (x + s) + ' ' + y + 'l' + (-s) + ' ' + s + '"'
    + ' fill="none" stroke="' + ink + '" stroke-width="2.2" stroke-linecap="round"/>';
  const faces = {
    idle: pill(21, 22, 5, 12) + pill(38, 22, 5, 12),
    thinking: pill(21, 23, 5, 11) + pill(38, 23, 5, 11),
    pending: pill(21, 20, 5, 12) + pill(38, 20, 5, 12),
    ok: arc(23.5, 29, 2.6) + arc(40.5, 29, 2.6),
    warn: pill(21, 25, 5, 8) + pill(38, 25, 5, 8),
    bad: cross(21, 24, 5) + cross(38, 24, 5),
  };
  return '<g class="ai-avatar-look"><g class="ai-avatar-scan"><g class="ai-avatar-eyes">'
    + (faces[state] || faces.idle) + "</g></g></g>";
}

/* 思考与庆祝的附属层：圆点而不是像素块，和球体的圆润语言一致。 */
function statePixels(state) {
  const { body } = AVATAR_PALETTE;
  if (state === "thinking") {
    return '<g class="ai-avatar-thoughts" fill="' + body + '" aria-hidden="true">'
      + '<circle cx="52" cy="16" r="2.2"/><circle cx="57" cy="10" r="1.6"/><circle cx="52" cy="5" r="1.1"/></g>';
  }
  if (state === "ok") {
    return '<g class="ai-avatar-confetti" fill="' + body + '" aria-hidden="true">'
      + '<circle cx="9" cy="14" r="2"/><circle cx="54" cy="17" r="2"/><circle cx="5" cy="27" r="1.5"/>'
      + '<circle cx="59" cy="29" r="1.5"/><circle cx="15" cy="6" r="1.5"/><circle cx="47" cy="5" r="1.5"/></g>';
  }
  return "";
}

/* 渐变 id 固定，且每个实例都自带同一份 <defs>：页面上同时存在多个头像
   （对话流、治理名册）时，url(#ai-avatar-ball) 永远能在文档里找到定义，
   删掉任意一个头像都不会让其余头像掉色。id 不能用自增序号——线程渲染要求
   相同状态产出完全相同的 HTML，否则增量 diff 会把未变化的头像当成变更。 */
const BALL_GRADIENT_ID = "ai-avatar-ball";

export function aiAvatarHtml(state = "idle", size = 28, labelOverride = "") {
  const key = AVATAR_STYLE[state] ? state : "idle";
  const style = AVATAR_STYLE[key];
  const { body, shade, limb, light, ink } = AVATAR_PALETTE;
  // 治理区等调用方带身份标签（bot 名）；对话侧沿用默认标签。
  const label = String(labelOverride || "").trim() || style.label;
  const ring = key === "thinking" || key === "pending";
  const gid = BALL_GRADIENT_ID;
  return '<span class="ai-avatar ai-avatar--' + key + ' ai-avatar-mascot' + (key === "thinking" ? " is-thinking" : "")
    + '" style="--ai-avatar-size:' + size + 'px;--mascot-body:' + body + '" role="img" aria-label="' + esc(label) + '"'
    + ' data-ai-state="' + key + '" data-live="1">'
    + '<svg class="ai-avatar-sprite" viewBox="0 0 64 64" width="' + size + '" height="' + size + '"'
    + ' aria-hidden="true">'
    + '<defs><radialGradient id="' + gid + '" cx="0.34" cy="0.28" r="0.82">'
    + '<stop offset="0" stop-color="' + light + '"/>'
    + '<stop offset="0.45" stop-color="' + body + '"/>'
    + '<stop offset="0.8" stop-color="' + shade + '"/>'
    + '<stop offset="1" stop-color="' + limb + '"/>'
    + "</radialGradient></defs>"
    + '<g class="ai-avatar-ground"><rect x="18" y="58" width="28" height="3" rx="1.5" fill="' + ink + '" opacity=".12"/></g>'
    + '<g class="ai-avatar-bounce">'
    + statePixels(key)
    + '<circle class="ai-avatar-rim" cx="32" cy="32" r="30" fill="none" stroke="' + light + '" stroke-width="1" opacity=".4"/>'
    + '<circle class="ai-avatar-body" cx="32" cy="32" r="29" fill="url(#' + gid + ')"/>'
    + face(key)
    + "</g></svg>"
    + (ring ? '<span class="ai-avatar-ring' + (key === "pending" ? " is-pending" : "") + '" aria-hidden="true"></span>' : "")
    + "</span>";
}
