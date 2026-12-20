import test from "node:test";
import assert from "node:assert/strict";
import { deliveryShaVerdict } from "../app/artifact-workspace.js";

const SHA = "a".repeat(64);

test("delivery freshness claims only compare real 64-hex digests", () => {
  assert.equal(deliveryShaVerdict(SHA, SHA), "match");
  assert.equal(deliveryShaVerdict(SHA.toUpperCase(), SHA), "match");
  assert.equal(deliveryShaVerdict("b".repeat(64), SHA), "changed");
  assert.equal(deliveryShaVerdict(SHA, ""), "unknown");
  assert.equal(deliveryShaVerdict(SHA, "not-a-digest"), "unknown");
  assert.equal(deliveryShaVerdict("", SHA), "changed");
});

test("a conflicting delivery cannot claim a match or a later change", () => {
  assert.equal(deliveryShaVerdict(SHA, "", "conflict"), "conflict");
  assert.equal(deliveryShaVerdict(SHA, SHA, "conflict"), "conflict");
});
