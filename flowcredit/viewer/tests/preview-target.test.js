import test from "node:test";
import assert from "node:assert/strict";
import {
  previewButton, previewFrameUrl, previewKind, previewMediaUrl, previewUrl,
  validPreviewPath,
} from "../core/preview-target.js";
import { PREVIEW_SANDBOX, previewStageHtml } from "../app/preview-pane.js";

const esc = value => String(value).replace(/[&<>"']/g, ch => (
  { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[ch]
));

test("preview kinds classify only what the pane can render", () => {
  assert.equal(previewKind("index.html"), "html");
  assert.equal(previewKind("logo.SVG"), "html");
  assert.equal(previewKind("shot.png"), "image");
  assert.equal(previewKind("clip.mp4"), "video");
  assert.equal(previewKind("rendered.avi"), "video");
  assert.equal(previewKind("voice.mp3"), "audio");
  assert.equal(previewKind("tool.py"), "");
  assert.equal(previewKind("README"), "");
  assert.equal(previewKind(".html"), "");
});

test("paths are jailed and ids are validated before any URL is built", () => {
  assert.equal(validPreviewPath("index.html"), true);
  assert.equal(validPreviewPath("sub/dir/index.html"), true);
  assert.equal(validPreviewPath("../index.html"), false);
  assert.equal(validPreviewPath("/etc/index.html"), false);
  assert.equal(validPreviewPath("a\\b.html"), false);
  assert.equal(validPreviewPath("notes.txt"), false);
  assert.equal(previewFrameUrl("../x.html", "run-1"), "");
  assert.equal(previewFrameUrl("index.html", "bad/id"), "");
  assert.equal(previewUrl("run-1", "tool.py"), "");
});

test("URLs route HTML to the sandboxed frame and media to byte routes", () => {
  assert.equal(previewFrameUrl("run-1", "index.html"),
    "/api/runs/run-1/preview-frame?path=index.html");
  assert.equal(previewUrl("run-1", "shots/a b.png"),
    "/api/runs/run-1/workspace-media?path=shots%2Fa%20b.png");
  assert.equal(previewUrl("run-1", "rendered.avi"),
    "/api/runs/run-1/workspace-preview?path=rendered.avi");
  assert.equal(previewMediaUrl("run-1", "voice.mp3"),
    "/api/runs/run-1/workspace-media?path=voice.mp3");
});

test("a preview button is emitted only for valid previewable artifacts", () => {
  const button = previewButton("index.html", "run-1");
  assert.match(button, /data-preview-path="index\.html"/);
  assert.match(button, /data-preview-run="run-1"/);
  assert.match(button, />预览</);
  assert.equal(previewButton("tool.py", "run-1"), "");
  assert.equal(previewButton("index.html", ""), "");
  assert.equal(previewButton("../meta.html", "run-1"), "");
  assert.doesNotMatch(previewButton("a&b.html", "run-1"), /a&b/);
});

test("the iframe carries a sandbox without allow-same-origin", () => {
  const html = previewStageHtml("html", "/api/runs/r/preview-frame?path=index.html", "index.html", esc);
  assert.match(html, /<iframe /);
  assert.match(html, new RegExp(`sandbox="${PREVIEW_SANDBOX}"`));
  assert.doesNotMatch(PREVIEW_SANDBOX, /allow-same-origin/);
  const image = previewStageHtml("image", "/api/runs/r/workspace-media?path=a.png", "a.png", esc);
  assert.match(image, /<img /);
  const video = previewStageHtml("video", "/api/runs/r/workspace-preview?path=a.avi", "a.avi", esc);
  assert.match(video, /<video [^>]*controls/);
  const audio = previewStageHtml("audio", "/api/runs/r/workspace-media?path=a.mp3", "a.mp3", esc);
  assert.match(audio, /<audio [^>]*controls/);
});
