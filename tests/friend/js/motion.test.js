import test from "node:test";
import assert from "node:assert/strict";

const MOTION = "../../../src/mergecraft/friend/static/motion.js";

test("motionAllowed respects prefers-reduced-motion", async () => {
  const { motionAllowed } = await import(MOTION);
  const original = globalThis.matchMedia;
  globalThis.matchMedia = (query) => ({
    matches: query.includes("reduce"),
    media: query,
    addEventListener() {},
    removeEventListener() {},
  });
  try {
    assert.equal(motionAllowed(), false);
  } finally {
    globalThis.matchMedia = original;
  }
});