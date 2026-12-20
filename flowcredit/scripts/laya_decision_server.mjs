#!/usr/bin/env node
/* Local System One HTTP sidecar for FCode decision experiments.
 *
 * Loads the open-source Laya ONNX model once and exposes a Jev-compatible
 * POST /v1/systemone endpoint on loopback. It is intentionally tiny and
 * experimental; FCode's DecisionService remains advisory/shadow and never
 * grants execution authority to a decision result.
 */
import http from "node:http";
import path from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const PORT = Number(process.env.LAYA_PORT || 11436);
const HOST = process.env.LAYA_HOST || "127.0.0.1";
const MODEL_DIR = path.resolve(process.env.LAYA_MODEL_DIR || path.join(ROOT, "work/tools/laya/onnx"));
const LAYA_PACKAGE = path.join(ROOT, "work/tools/laya/node_modules/@receptron/laya/dist/index.js");
const MAX_BODY = 8 * 1024 * 1024;

const { Laya } = await import(pathToFileURL(LAYA_PACKAGE).href);
const laya = await Laya.load({ modelDir: MODEL_DIR });

function sendJson(res, status, payload) {
  const body = JSON.stringify(payload);
  res.writeHead(status, {
    "Content-Type": "application/json; charset=utf-8",
    "Content-Length": Buffer.byteLength(body),
  });
  res.end(body);
}

function readBody(req) {
  return new Promise((resolve, reject) => {
    const chunks = [];
    let total = 0;
    req.on("data", chunk => {
      total += chunk.length;
      if (total > MAX_BODY) {
        reject(new Error("request body too large"));
        req.destroy();
        return;
      }
      chunks.push(chunk);
    });
    req.on("end", () => resolve(Buffer.concat(chunks).toString("utf8")));
    req.on("error", reject);
  });
}

const server = http.createServer(async (req, res) => {
  try {
    const url = new URL(req.url || "/", `http://${HOST}:${PORT}`);
    if (req.method === "GET" && url.pathname === "/health") {
      sendJson(res, 200, { ok: true, provider: "receptron-laya", model: "laya-en", modelDir: MODEL_DIR });
      return;
    }
    if (req.method === "POST" && (url.pathname === "/v1/systemone" || url.pathname === "/v1/decisions")) {
      const raw = await readBody(req);
      let body;
      try {
        body = JSON.parse(raw);
      } catch {
        sendJson(res, 400, { error: "invalid JSON" });
        return;
      }
      if (!body || typeof body !== "object" || !body.state || !body.questions || typeof body.questions !== "object") {
        sendJson(res, 400, { error: "state and questions are required" });
        return;
      }
      const started = Date.now();
      try {
        const result = await laya.systemOne(body.state, body.questions);
        sendJson(res, 200, {
          ...result,
          model: body.model || "laya-en",
          provider: "receptron-laya",
          latency_ms: Date.now() - started,
        });
      } catch (error) {
        // Laya rejects malformed/overlong questions explicitly; surface that
        // as a confirmed 422 instead of pretending the model answered.
        const message = String((error && error.message) || error);
        sendJson(res, 422, { error: "decision_failed", message });
      }
      return;
    }
    sendJson(res, 404, { error: "not found" });
  } catch (error) {
    if (!res.headersSent) sendJson(res, 500, { error: String((error && error.message) || error) });
    else res.end();
  }
});

async function shutdown() {
  try { await laya.close(); } catch { /* best effort */ }
  try { server.close(); } catch { /* already closing */ }
}
process.on("SIGINT", shutdown);
process.on("SIGTERM", shutdown);

server.listen(PORT, HOST, () => {
  console.log(`[laya] listening on http://${HOST}:${PORT} model=${MODEL_DIR}`);
});
