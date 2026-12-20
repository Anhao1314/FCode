import test from "node:test";
import assert from "node:assert/strict";
import { chatMessageHtml } from "../core/chat-view.js";
import { fileReceiptsHtml } from "../core/conversation.js";

/* A long write's bounded record keeps its identity facts, so the chat card
 * and the write receipts stay intact (DELIVERY-02 defect B). The display
 * budget of a very long message may omit ordinary tool cards, but the file
 * receipts are delivery evidence and remain. */

const boundedLongWrite = {
  path: "big.txt", bytes: 6000, sha256_before: null, sha256_after: "a".repeat(64),
  commit: "abc1234", changed: true, truncated: true, original_chars: 6230,
  diff: "@@ -0,0 +1 @@\n+" + "x".repeat(1200),
};

function messageWith(blocks) {
  return { id: "m1", role: "assistant", status: "ok", text: "", blocks };
}

test("a bounded long write keeps its receipt and inline byte metric", () => {
  const html = chatMessageHtml(messageWith([
    { type: "tool", name: "write_file", call_id: "w1", status: "ok", round: 1, result: boundedLongWrite },
    { type: "text", text: "写好了。" },
  ]));
  assert.match(html, /fc-receipts/);
  assert.match(html, /写入记录 · 1 个文件/);
  assert.match(html, /big\.txt/);
  assert.match(html, /6,000 B · 尚未独立验收/);
  // Inline metric: bytes plus the truncation notice (not just "已截断").
  assert.match(html, /6,000 B · 已截断/);
  // The expanded result is structured JSON that still shows the identity keys.
  assert.match(html, /&quot;path&quot;: &quot;big\.txt&quot;/);
  assert.match(html, /&quot;bytes&quot;: 6000/);
});

test("the long-message display budget keeps the file-write receipts", () => {
  const blocks = [{ type: "text", text: "x".repeat(140000) }];
  for (let index = 0; index < 15; index += 1) {
    blocks.push({ type: "tool", name: "write_file", call_id: `w${index}`, status: "ok", round: 1,
      result: { ...boundedLongWrite, path: `file${index}.txt`, bytes: 10 + index, truncated: false, diff: "+ok" } });
  }
  const html = chatMessageHtml(messageWith(blocks));
  assert.match(html, /已限制富文本显示/, "the display budget still applies to the long text");
  assert.match(html, /fc-receipts/, "write receipts survive the display budget");
  assert.match(html, /写入记录 · 15 个文件/);
  assert.match(html, /file0\.txt/);
  assert.match(html, /file14\.txt/);
});

test("fileReceiptsHtml derives receipts from ok writes only", () => {
  const html = fileReceiptsHtml([
    { type: "tool", name: "write_file", status: "ok", result: { path: "a.txt", bytes: 1, changed: true } },
    { type: "tool", name: "write_file", status: "ok", result: { path: "b.txt", bytes: 2, changed: false } },
    { type: "tool", name: "write_file", status: "error", result: { path: "c.txt", bytes: 3, changed: true } },
    { type: "tool", name: "write_file", status: "ok", result: { truncated: true, chars: 4000, preview: "…" } },
  ]);
  assert.match(html, /写入记录 · 1 个文件/);
  assert.match(html, /a\.txt/);
  assert.doesNotMatch(html, /b\.txt|c\.txt/);
});
