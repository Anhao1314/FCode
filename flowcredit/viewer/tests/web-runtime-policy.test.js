// REFORM-00 B2：浏览器辅助进程（web_runtime.mjs）的网络边界。
// 页面发起的每个请求在发出前先裁决：非 http(s)、未授权的非公网地址一律拦截。
import test from "node:test";
import assert from "node:assert/strict";

import { isNonPublicAddress, hostAllowed, requestDecision } from "../web_runtime.mjs";

test("地址分类：环回/私网/链路本地/保留 → 非公网", () => {
  const nonPublic = [
    "127.0.0.1", "10.1.2.3", "192.168.1.1", "172.16.0.1", "169.254.169.254",
    "0.0.0.0", "100.64.0.1", "198.18.0.1", "224.0.0.1", "255.255.255.255",
    "::1", "::", "fe80::1", "fc00::1", "::ffff:127.0.0.1", "::ffff:10.0.0.1",
    "2002:7f00:1::", "2001:db8::1",
  ];
  for (const ip of nonPublic) assert.equal(isNonPublicAddress(ip), true, ip);
  const publicAddrs = [
    "93.184.216.34", "1.1.1.1", "8.8.8.8",
    "2606:2800:220:1:248:1893:25c8:1946", "2001:4860:4860::8888",
  ];
  for (const ip of publicAddrs) assert.equal(isNonPublicAddress(ip), false, ip);
  assert.equal(isNonPublicAddress("not-an-ip"), true, "认不出的一律按非公网处理");
});

test("授权匹配：host 开全部端口，host:port 只开该端口，子域按点后缀匹配", () => {
  const allowHosts = ["127.0.0.1:3000", "intranet.corp"];
  assert.equal(hostAllowed("127.0.0.1", "3000", allowHosts), true);
  assert.equal(hostAllowed("127.0.0.1", "8642", allowHosts), false, "不得顺带放开其它本地端口");
  assert.equal(hostAllowed("intranet.corp", "443", allowHosts), true);
  assert.equal(hostAllowed("wiki.intranet.corp", "80", allowHosts), true);
  assert.equal(hostAllowed("notintranet.corp", "80", allowHosts), false, "不是点后缀");
  assert.equal(hostAllowed("127.0.0.1", "3000", []), false);
});

test("请求裁决：非 http(s) 一律拦截", async () => {
  const never = async () => { throw new Error("不应解析"); };
  for (const url of ["file:///etc/passwd", "ftp://example.com/x", "data:text/html,hi", "ws://127.0.0.1:8642/x"]) {
    assert.deepEqual(await requestDecision(url, { allowHosts: [], resolve: never }),
      { action: "block", reason: "scheme" }, url);
  }
});

test("请求裁决：公网放行；非公网默认拦截；显式授权才放行", async () => {
  const never = async () => { throw new Error("不应解析"); };
  const resolvePublic = async () => ["93.184.216.34"];
  const resolveLoopback = async () => ["127.0.0.1", "::1"];
  assert.deepEqual(await requestDecision("https://example.com/a.js", { allowHosts: [], resolve: resolvePublic }),
    { action: "allow", reason: "public" });
  assert.deepEqual(await requestDecision("http://localhost:8642/api/runs", { allowHosts: [], resolve: resolveLoopback }),
    { action: "block", reason: "non-public" });
  assert.deepEqual(await requestDecision("http://169.254.169.254/latest/meta-data", { allowHosts: [], resolve: resolvePublic }),
    { action: "block", reason: "non-public" }, "IP 字面量不经过解析器");
  assert.deepEqual(await requestDecision("http://localhost:3000/", { allowHosts: ["localhost:3000"], resolve: resolveLoopback }),
    { action: "allow", reason: "authorized" });
  assert.deepEqual(await requestDecision("http://mixed.example/", {
    allowHosts: [], resolve: async () => ["93.184.216.34", "10.0.0.5"],
  }), { action: "block", reason: "non-public" }, "任一地址非公网即拒绝");
  assert.deepEqual(await requestDecision("http://nx.example/", { allowHosts: [], resolve: never }),
    { action: "block", reason: "unresolved" });
});
