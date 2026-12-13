/**
 * The pure logic behind screen S4 (D11). No DOM: every function takes and
 * returns plain data, so it runs under `node --test` (K-UI 3).
 */

import test from "node:test";
import assert from "node:assert/strict";

const library = await import("../../../src/mergecraft/friend/static/library.js");

test("validName accepts the name pattern and refuses everything else", () => {
  assert.equal(library.validName("two-eyes"), true);
  assert.equal(library.validName("a1"), true);
  assert.equal(library.validName(""), false);
  assert.equal(library.validName("Upper"), false);
  assert.equal(library.validName("../escape"), false);
  assert.equal(library.validName("a/b"), false);
  assert.equal(library.validName("a".repeat(64)), false);
});

test("nextCopyName picks the first free copy name", () => {
  assert.equal(library.nextCopyName("a", []), "a-copy");
  assert.equal(library.nextCopyName("a", ["a"]), "a-copy");
  assert.equal(library.nextCopyName("a", ["a", "a-copy"]), "a-copy-2");
  assert.equal(library.nextCopyName("a", ["a", "a-copy", "a-copy-2"]), "a-copy-3");
});

test("shapeLabel summarises reviewers, lenses and the verifier", () => {
  const view = {
    agents: [
      { role: "reviewer", lens: null },
      { role: "reviewer", lens: null },
      { role: "reviewer", lens: "security" },
      { role: "verifier", lens: null },
    ],
  };
  assert.equal(library.shapeLabel(view), "2 reviewers · 1 lens · verifier");
});

test("shapeLabel handles a single reviewer without a lens", () => {
  const view = {
    agents: [
      { role: "reviewer", lens: null },
      { role: "verifier", lens: null },
    ],
  };
  assert.equal(library.shapeLabel(view), "1 reviewer · verifier");
});
