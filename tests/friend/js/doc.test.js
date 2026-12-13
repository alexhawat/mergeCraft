import test from "node:test";
import assert from "node:assert/strict";

const DOC = "../../../src/mergecraft/friend/static/doc.js";

test("getPath reads a present path and returns undefined for an absent one", async () => {
  const { getPath } = await import(DOC);
  assert.equal(getPath({ a: { b: 2 } }, "a.b"), 2);
  assert.equal(getPath({ a: { b: 2 } }, "a.c"), undefined);
  assert.equal(getPath({ a: {} }, "a.b.c"), undefined);
});

test("setPath creates intermediate mappings and leaves the input unchanged", async () => {
  const { setPath } = await import(DOC);
  const original = { a: { b: 1 } };
  const changed = setPath(original, "a.c.d", 2);
  assert.deepEqual(original, { a: { b: 1 } });
  assert.deepEqual(changed, { a: { b: 1, c: { d: 2 } } });
});

test("setPath replaces a scalar on the way with a mapping", async () => {
  const { setPath } = await import(DOC);
  assert.deepEqual(setPath({ a: 1 }, "a.b", 2), { a: { b: 2 } });
});

test("unsetPath removes the key and prunes emptied parents but not siblings", async () => {
  const { unsetPath } = await import(DOC);
  assert.deepEqual(unsetPath({ a: { b: 1, c: 2 } }, "a.b"), { a: { c: 2 } });
  assert.deepEqual(unsetPath({ a: { b: 1 } }, "a.b"), {});
  assert.deepEqual(unsetPath({ a: { b: 1, c: {} } }, "a.c"), { a: { b: 1 } });
});

test("unsetPath leaves an absent path alone", async () => {
  const { unsetPath } = await import(DOC);
  assert.deepEqual(unsetPath({ a: 1 }, "b.c"), { a: 1 });
});

test("a prototype path segment is refused", async () => {
  const { getPath, setPath, unsetPath } = await import(DOC);
  for (const path of ["__proto__.polluted", "constructor.prototype", "a.prototype"]) {
    assert.throws(() => getPath({}, path));
    assert.throws(() => setPath({}, path, 1));
    assert.throws(() => unsetPath({}, path));
  }
});
