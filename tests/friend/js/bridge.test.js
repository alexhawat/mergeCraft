import test from "node:test";
import assert from "node:assert/strict";

const BRIDGE = "../../../src/mergecraft/friend/static/bridge.js";
const ORIGIN = "http://localhost:8787";

const tick = () => new Promise((resolve) => setImmediate(resolve));

function fakeTimers() {
  let next = 0;
  const scheduled = new Map();
  return {
    setTimeout(fn, ms) {
      next += 1;
      scheduled.set(next, { fn, ms });
      return next;
    },
    clearTimeout(id) {
      scheduled.delete(id);
    },
    delays() {
      return [...scheduled.values()].map((entry) => entry.ms);
    },
    fire(ms) {
      for (const [id, entry] of [...scheduled.entries()]) {
        if (entry.ms === ms) {
          scheduled.delete(id);
          entry.fn();
        }
      }
    },
  };
}

function harness() {
  const posted = [];
  const listeners = [];
  const parent = {
    postMessage(message, origin) {
      posted.push({ message, origin });
    },
  };
  const page = {
    parent,
    addEventListener(name, handler) {
      if (name === "message") {
        listeners.push(handler);
      }
    },
    removeEventListener() {},
  };
  function emit(data, overrides = {}) {
    const event = { source: parent, origin: ORIGIN, data, ...overrides };
    for (const handler of listeners) {
      handler(event);
    }
  }
  return { page, posted, emit };
}

async function bridge(timers = fakeTimers()) {
  const { createBridge } = await import(BRIDGE);
  const state = harness();
  return { ...state, timers, bridge: createBridge(state.page, ORIGIN, timers) };
}

test("a request posts to the parent at the generated origin, never to star", async () => {
  const { bridge: link, posted, emit } = await bridge();
  const promise = link.request("load", {});
  assert.equal(posted.length, 1);
  assert.equal(posted[0].origin, ORIGIN);
  assert.notEqual(posted[0].origin, "*");
  assert.deepEqual(posted[0].message, {
    friend: 1,
    id: 1,
    type: "load",
    payload: {},
  });
  emit({ friend: 1, id: 1, ok: true, payload: {} });
  await promise;
});

test("ids count up and a reply resolves only its own request", async () => {
  const { bridge: link, posted, emit } = await bridge();
  const settled = [];
  const first = link.request("load", {}).then((value) => settled.push(["first", value]));
  const second = link.request("effective", {}).then((value) => settled.push(["second", value]));
  assert.deepEqual(
    posted.map((entry) => entry.message.id),
    [1, 2],
  );

  emit({ friend: 1, id: 2, ok: true, payload: { second: true } });
  await tick();
  assert.deepEqual(settled, [["second", { second: true }]]);

  emit({ friend: 1, id: 1, ok: true, payload: { first: true } });
  await Promise.all([first, second]);
  assert.deepEqual(settled, [
    ["second", { second: true }],
    ["first", { first: true }],
  ]);
});

test("a reply from another window is dropped", async () => {
  const { bridge: link, emit } = await bridge();
  const settled = [];
  const promise = link.request("load", {}).then((value) => settled.push(value));
  emit({ friend: 1, id: 1, ok: true, payload: {} }, { source: { other: true } });
  await tick();
  assert.deepEqual(settled, []);
  emit({ friend: 1, id: 1, ok: true, payload: { ok: true } });
  await promise;
  assert.deepEqual(settled, [{ ok: true }]);
});

test("a reply from another origin is dropped", async () => {
  const { bridge: link, emit } = await bridge();
  const settled = [];
  const promise = link.request("load", {}).then((value) => settled.push(value));
  emit({ friend: 1, id: 1, ok: true, payload: {} }, { origin: "https://evil.example" });
  await tick();
  assert.deepEqual(settled, []);
  emit({ friend: 1, id: 1, ok: true, payload: { ok: true } });
  await promise;
});

test("a reply with an extra key is dropped", async () => {
  const { bridge: link, emit } = await bridge();
  const settled = [];
  const promise = link.request("load", {}).then((value) => settled.push(value));
  emit({ friend: 1, id: 1, ok: true, payload: {}, extra: true });
  await tick();
  assert.deepEqual(settled, []);
  emit({ friend: 1, id: 1, ok: true, payload: { ok: true } });
  await promise;
});

test("a reply with ok true and an error key is dropped", async () => {
  const { bridge: link, emit } = await bridge();
  const settled = [];
  const promise = link.request("load", {}).then((value) => settled.push(value));
  emit({ friend: 1, id: 1, ok: true, payload: {}, error: { code: "stale", message: "x" } });
  await tick();
  assert.deepEqual(settled, []);
  emit({ friend: 1, id: 1, ok: true, payload: { ok: true } });
  await promise;
});

test("a second reply to one id is dropped", async () => {
  const { bridge: link, emit } = await bridge();
  let calls = 0;
  const promise = link.request("load", {}).then(() => {
    calls += 1;
  });
  emit({ friend: 1, id: 1, ok: true, payload: { first: true } });
  emit({ friend: 1, id: 1, ok: true, payload: { second: true } });
  await promise;
  await tick();
  assert.equal(calls, 1);
});

test("a reply after the timeout is dropped", async () => {
  const timers = fakeTimers();
  const { bridge: link, emit } = await bridge(timers);
  const outcome = [];
  const promise = link.request("load", {}).then(
    (value) => outcome.push(["resolved", value]),
    (error) => outcome.push(["rejected", error.code]),
  );
  assert.deepEqual(timers.delays(), [20000]);
  timers.fire(20000);
  await promise;
  assert.deepEqual(outcome, [["rejected", "host-timeout"]]);

  emit({ friend: 1, id: 1, ok: true, payload: { late: true } });
  await tick();
  assert.deepEqual(outcome, [["rejected", "host-timeout"]]);
});

test("a refusal rejects with its code and its message", async () => {
  const { bridge: link, emit } = await bridge();
  const promise = link.request("save-my-ci", {});
  emit({ friend: 1, id: 1, ok: false, error: { code: "stale", message: "it moved" } });
  await assert.rejects(
    () => promise,
    (error) => {
      assert.equal(error.code, "stale");
      assert.equal(error.message, "it moved");
      return true;
    },
  );
});

test("save-my-ci, save-base and set-key never time out", async () => {
  for (const type of ["save-my-ci", "save-base", "set-key"]) {
    const timers = fakeTimers();
    const { bridge: link, emit } = await bridge(timers);
    const promise = link.request(type, {});
    assert.deepEqual(timers.delays(), [], type);
    emit({ friend: 1, id: 1, ok: true, payload: {} });
    await promise;
  }
});

test("host events reach the listener only from the parent and only for the three types", async () => {
  const { bridge: link, emit } = await bridge();
  const seen = [];
  link.onHostEvent((event) => seen.push(event));
  emit({ friend: 1, type: "theme", payload: { theme: "dark" } });
  emit({ friend: 1, type: "reload", payload: {} });
  emit({ friend: 1, type: "closing", payload: {} });
  emit({ friend: 1, type: "close", payload: {} });
  emit({ friend: 1, type: "theme", payload: {} }, { source: { other: true } });
  emit({ friend: 1, type: "theme", payload: {} }, { origin: "https://evil.example" });
  assert.deepEqual(
    seen.map((event) => event.type),
    ["theme", "reload", "closing"],
  );
  assert.deepEqual(seen[0].payload, { theme: "dark" });
});

test("call maps the three stage paths to compute names", async () => {
  const { bridge: link, posted, emit } = await bridge();
  const pending = link.call("/api/stages/my-ci/schema");
  assert.deepEqual(posted[0].message.payload, {
    name: "stage-schema",
    body: { id: "my-ci" },
  });
  emit({ friend: 1, id: 1, ok: true, payload: { schema: {} } });
  await pending;

  const render = link.call("/api/stages/render", {
    method: "POST",
    body: { value: { a: 1 } },
  });
  assert.deepEqual(posted[1].message.payload, {
    name: "stage-render",
    body: { value: { a: 1 } },
  });
  emit({ friend: 1, id: 2, ok: true, payload: { text: "a: 1" } });
  await render;

  const parse = link.call("/api/stages/parse", {
    method: "POST",
    body: { text: "a: 1" },
  });
  assert.deepEqual(posted[2].message.payload, {
    name: "stage-parse",
    body: { text: "a: 1" },
  });
  emit({ friend: 1, id: 3, ok: true, payload: { value: { a: 1 } } });
  await parse;
});

test("call rejects any other path without posting", async () => {
  const { bridge: link, posted } = await bridge();
  await assert.rejects(
    () => link.call("/api/session"),
    (error) => {
      assert.equal(error.code, "not-in-hosted-mode");
      return true;
    },
  );
  assert.equal(posted.length, 0);
});

test("workspace forwards only the recorded actions in a ready session", async () => {
  const { readFileSync } = await import("node:fs");
  const fixture = JSON.parse(readFileSync(new URL("../hosted/contract/workspace.json", import.meta.url)));
  const { bridge: link, posted, emit } = await bridge();
  const early = link.request("workspace", { action: "search" });
  assert.equal(posted.length, 0);
  await assert.rejects(early);
  const ready = link.request("ready", { contract: 2 });
  emit({ friend: 1, id: 1, ok: true, payload: { contract: 2, repo: "o/r", readOnly: false, theme: "light" } });
  await ready;
  await assert.rejects(link.request("workspace", { action: "expand", text: "private" }));
  await assert.rejects(link.request("workspace", { action: "open" }));
  for (const request of fixture.requests) {
    const result = link.request("workspace", request.payload);
    assert.deepEqual(posted.at(-1), { message: request, origin: ORIGIN });
    const answer = { ...fixture.success, id: request.id };
    emit({ ...answer, payload: { handled: true, extra: true } });
    emit({ ...answer, ok: "true" });
    emit({ ...answer, payload: { handled: false } });
    emit(answer);
    assert.deepEqual(await result, { handled: true });
  }
  const legacy = link.request("workspace", { action: "search" });
  emit({ ...fixture.refusal, id: 5 });
  await assert.rejects(legacy, { code: "unknown-type" });
  emit({ friend: 1, type: "closing", payload: {} });
  await assert.rejects(link.request("workspace", { action: "search" }));
  assert.equal(posted.length, 5);
});
