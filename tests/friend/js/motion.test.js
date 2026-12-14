import test from "node:test";
import assert from "node:assert/strict";

import { installDom } from "./dom-stub.js";

const MOTION = "../../../src/mergecraft/friend/static/motion.js";

test("motionMs reads zero millisecond tokens literally", async () => {
  const { documentElement } = installDom();
  const original = globalThis.getComputedStyle;
  globalThis.getComputedStyle = () => ({
    getPropertyValue(name) {
      return documentElement.style[name] || "";
    },
  });
  documentElement.style["--motion-duration-fast"] = "0ms";
  try {
    const { motionMs } = await import(MOTION);
    assert.equal(motionMs("--motion-duration-fast", 150), 0);
  } finally {
    globalThis.getComputedStyle = original;
  }
});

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