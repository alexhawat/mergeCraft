import test from "node:test";
import assert from "node:assert/strict";

const STORE = "../../../src/mergecraft/friend/static/store.js";

async function makeStore(original) {
  const { createStore } = await import(STORE);
  return createStore(original);
}

test("push appends and truncates redo", async () => {
  const store = await makeStore({ n: 0 });
  store.push({ n: 1 });
  store.push({ n: 2 });
  assert.equal(store.undo(), true);
  store.push({ n: 3 });
  assert.deepEqual(
    store.history.map((document) => document.n),
    [0, 1, 3],
  );
  assert.equal(store.index, 2);
  assert.deepEqual(store.current(), { n: 3 });
});

test("undo and redo stop at the ends", async () => {
  const store = await makeStore({ n: 0 });
  assert.equal(store.undo(), false);
  assert.equal(store.redo(), false);
  store.push({ n: 1 });
  assert.equal(store.undo(), true);
  assert.equal(store.undo(), false);
  assert.equal(store.redo(), true);
  assert.equal(store.redo(), false);
});

test("the cap of 100 drops the oldest document", async () => {
  const store = await makeStore({ n: -1 });
  for (let index = 0; index <= 100; index += 1) {
    store.push({ n: index });
  }
  assert.equal(store.history.length, 100);
  assert.deepEqual(store.history[0], { n: 1 });
  assert.deepEqual(store.history.at(-1), { n: 100 });
  assert.deepEqual(store.current(), { n: 100 });
});

test("isDirty compares the current document with the original", async () => {
  const store = await makeStore({ n: 0 });
  assert.equal(store.isDirty(), false);
  store.push({ n: 1 });
  assert.equal(store.isDirty(), true);
  store.undo();
  assert.equal(store.isDirty(), false);
});

test("begin returns increasing sequence numbers and stale answers are dropped", async () => {
  const store = await makeStore({ n: 0 });
  const first = store.begin();
  const second = store.begin();
  const third = store.begin();
  assert.ok(first < second && second < third);
  assert.equal(store.accept(first), true);
  assert.equal(store.accept(second), true);
  assert.equal(store.accept(first), false);
  assert.equal(store.accept(third), true);
  assert.equal(store.accept(second), false);
});

test("saved resets the original and keeps the history", async () => {
  const store = await makeStore({ n: 0 });
  store.push({ n: 1 });
  const historyLength = store.history.length;
  store.saved({ n: 1 });
  assert.deepEqual(store.original, { n: 1 });
  assert.equal(store.isDirty(), false);
  assert.equal(store.history.length, historyLength);
  assert.deepEqual(store.current(), { n: 1 });
});
