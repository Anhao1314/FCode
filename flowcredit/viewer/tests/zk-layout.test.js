import test from "node:test";
import assert from "node:assert/strict";

import {
  ZK_VIEW_MODES, normalizeZkViewMode, zkFilterProjects,
  zkRelativeTime, zkSectionsToRestore, zkWorkDuration,
} from "../core/zk-layout.js";

const NOW = Date.UTC(2026, 11, 25, 12, 0, 0);

test("zkRelativeTime follows ZCode taskList buckets (刚刚 / 分 / 小时 / 天)", () => {
  assert.equal(zkRelativeTime(new Date(NOW - 12_000).toISOString(), NOW), "刚刚");
  assert.equal(zkRelativeTime(new Date(NOW - 5 * 60_000).toISOString(), NOW), "5分");
  assert.equal(zkRelativeTime(new Date(NOW - 3 * 3_600_000).toISOString(), NOW), "3小时");
  assert.equal(zkRelativeTime(new Date(NOW - 2 * 86_400_000).toISOString(), NOW), "2天");
  assert.equal(zkRelativeTime("", NOW), "");
  assert.equal(zkRelativeTime("not-a-date", NOW), "");
  assert.match(zkRelativeTime(new Date("2026-08-03T08:00:00Z"), NOW), /^\d{2}-\d{2}$/);
});

test("zkWorkDuration formats short and long elapsed times without zero-second artifacts", () => {
  assert.equal(zkWorkDuration(3820), "3.8 秒");
  assert.equal(zkWorkDuration(5000), "5.0 秒");
  assert.equal(zkWorkDuration(45_000), "45 秒");
  assert.equal(zkWorkDuration(136_000), "2 分 16 秒");
  assert.equal(zkWorkDuration(120_000), "2 分");
  assert.equal(zkWorkDuration(3_900_000), "1 小时 5 分");
  assert.equal(zkWorkDuration(0), "");
  assert.equal(zkWorkDuration(-10), "");
});

test("zkFilterProjects matches name, path and verification command case-insensitively", () => {
  const projects = [
    { id: "p1", name: "Alpha", path: "/Users/me/Alpha", verification: "npm test" },
    { id: "p2", name: "支付服务", path: "/srv/pay", verification: "pytest -q" },
  ];
  assert.equal(zkFilterProjects(projects, "").length, 2);
  assert.deepEqual(zkFilterProjects(projects, "alpha").map(p => p.id), ["p1"]);
  assert.deepEqual(zkFilterProjects(projects, "PAY").map(p => p.id), ["p2"]);
  assert.deepEqual(zkFilterProjects(projects, "pytest").map(p => p.id), ["p2"]);
  assert.deepEqual(zkFilterProjects(projects, "不存在的项目"), []);
});

test("view mode whitelist and section restore never re-collapse user-expanded sections", () => {
  assert.equal(normalizeZkViewMode("compact"), "compact");
  assert.equal(normalizeZkViewMode("bogus"), "grouped");
  assert.ok(ZK_VIEW_MODES.length >= 3);
  assert.deepEqual(zkSectionsToRestore(["tasks", "chats"], ["tasks"], ["projects", "chats", "tasks"]),
    ["chats"]);
});
