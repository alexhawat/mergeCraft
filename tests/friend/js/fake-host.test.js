import test from "node:test";
import assert from "node:assert/strict";
import { existsSync, readFileSync } from "node:fs";
import { join } from "node:path";

import {
  createFakeHost,
  flush,
  prepareHostedPage,
} from "./fake-host.js";
import { installDom } from "./dom-stub.js";

const ORIGIN = "http://localhost:8787";

function listener(page) {
  const events = [];
  page.addEventListener("message", (event) => events.push(event));
  return events;
}

test("a request is posted to the parent at the generated origin, never to star", async () => {
  const page = createFakeHost({ origin: ORIGIN, answers: { load: { revision: "r1" } } });
  const events = listener(page);

  page.parent.postMessage({ friend: 1, id: 3, type: "load", payload: {} }, ORIGIN);
  await flush();

  assert.equal(page.posted.length, 1);
  assert.equal(page.posted[0].targetOrigin, ORIGIN);
  assert.notEqual(page.posted[0].targetOrigin, "*");
  assert.equal(page.violations.length, 0);
  assert.equal(events.length, 1);
  assert.equal(events[0].source, page.parent);
  assert.equal(events[0].origin, ORIGIN);
  assert.deepEqual(events[0].data, {
    friend: 1,
    id: 3,
    ok: true,
    payload: { revision: "r1" },
  });
});

test("a withheld answer never reaches the listener", async () => {
  const page = createFakeHost({ origin: ORIGIN, answers: { load: {} } });
  const events = listener(page);
  page.withhold();

  page.parent.postMessage({ friend: 1, id: 1, type: "load", payload: {} }, ORIGIN);
  await flush();

  assert.equal(page.posted.length, 1);
  assert.equal(events.length, 0);
});

test("a forged reply can come from another window, another origin, with an extra key", () => {
  const page = createFakeHost({ origin: ORIGIN });
  const events = listener(page);
  const otherWindow = { name: "another frame" };

  page.forge({ source: otherWindow });
  page.forge({ origin: "https://evil.example" });
  page.forge({ data: { friend: 1, id: 9, ok: true, payload: {}, extra: true } });
  page.forge({ data: { friend: 1, id: 9, ok: true, payload: {} } });
  page.forge({ data: { friend: 1, id: 9, ok: true, payload: {} } });

  assert.equal(events.length, 5);
  assert.equal(events[0].source, otherWindow);
  assert.equal(events[1].origin, "https://evil.example");
  assert.equal(events[2].data.extra, true);
  assert.deepEqual(events[3].data, events[4].data);
});

test("a refusal names its code and message", async () => {
  const page = createFakeHost({
    origin: ORIGIN,
    answers: { refuse: { ready: { code: "read-only", message: "no" } } },
  });
  const events = listener(page);

  page.parent.postMessage({ friend: 1, id: 2, type: "ready", payload: { contract: 1 } }, ORIGIN);
  await flush();

  assert.equal(events.length, 1);
  assert.equal(events[0].data.ok, false);
  assert.deepEqual(events[0].data.error, { code: "read-only", message: "no" });
});

test("a transcript answers only an exactly equal request body", async () => {
  const page = createFakeHost({
    origin: ORIGIN,
    answers: {
      transcript: [
        {
          name: "check",
          body: { configText: "agents: {}" },
          status: 200,
          answer: { issues: [], document: {} },
        },
      ],
    },
  });
  const events = listener(page);

  page.parent.postMessage(
    { friend: 1, id: 1, type: "compute", payload: { name: "check", body: { configText: "agents: {}" } } },
    ORIGIN,
  );
  await flush();
  assert.deepEqual(events[0].data, {
    friend: 1,
    id: 1,
    ok: true,
    payload: { issues: [], document: {} },
  });

  page.parent.postMessage(
    { friend: 1, id: 2, type: "compute", payload: { name: "check", body: { configText: "agents: {a: 1}" } } },
    ORIGIN,
  );
  await flush();
  assert.equal(events[1].data.ok, false);
  assert.equal(events[1].data.error.code, "no-recorded-answer");
  assert.equal(page.violations.length, 1);
  assert.equal(page.violations[0].kind, "unrecorded-request");
});

test("a transcript entry without a body answers any body, and only under its own name", async () => {
  const page = createFakeHost({
    origin: ORIGIN,
    answers: {
      transcript: [
        { name: "dirty", status: 200, answer: {} },
        {
          name: "check",
          body: { configText: "agents: {}" },
          status: 200,
          answer: { issues: [] },
        },
      ],
    },
  });
  const events = listener(page);

  page.parent.postMessage(
    { friend: 1, id: 1, type: "dirty", payload: { unsaved: true } },
    ORIGIN,
  );
  await flush();
  page.parent.postMessage({ friend: 1, id: 2, type: "dirty", payload: {} }, ORIGIN);
  await flush();
  page.parent.postMessage(
    { friend: 1, id: 3, type: "dirty", payload: { nested: { value: [1, 2] } } },
    ORIGIN,
  );
  await flush();

  assert.deepEqual(
    events.map((event) => event.data),
    [
      { friend: 1, id: 1, ok: true, payload: {} },
      { friend: 1, id: 2, ok: true, payload: {} },
      { friend: 1, id: 3, ok: true, payload: {} },
    ],
  );
  assert.equal(page.violations.length, 0);

  page.parent.postMessage(
    { friend: 1, id: 4, type: "check", payload: { configText: "agents: {a: 1}" } },
    ORIGIN,
  );
  await flush();
  assert.equal(events[3].data.ok, false);
  assert.equal(events[3].data.error.code, "no-recorded-answer");
  assert.equal(page.violations.length, 1);
  assert.deepEqual(page.violations[0], {
    kind: "unrecorded-request",
    name: "check",
    body: { configText: "agents: {a: 1}" },
  });
});

test("a function answer sees the call count for its type, starting at 1", async () => {
  const seen = [];
  const page = createFakeHost({
    origin: ORIGIN,
    answers: {
      load: (_payload, call) => {
        seen.push(call);
        return { revision: `r${call}` };
      },
    },
  });
  const events = listener(page);

  page.parent.postMessage({ friend: 1, id: 1, type: "load", payload: {} }, ORIGIN);
  await flush();
  page.parent.postMessage({ friend: 1, id: 2, type: "load", payload: {} }, ORIGIN);
  await flush();

  assert.deepEqual(seen, [1, 2]);
  assert.deepEqual(
    events.map((event) => event.data.payload.revision),
    ["r1", "r2"],
  );
});

test("a compute answer is handed the same count as a third argument", async () => {
  const seen = [];
  const page = createFakeHost({
    origin: ORIGIN,
    answers: {
      compute: (name, body, call) => {
        seen.push([name, body, call]);
        return { name, call };
      },
    },
  });

  page.parent.postMessage(
    { friend: 1, id: 1, type: "compute", payload: { name: "check", body: { n: 1 } } },
    ORIGIN,
  );
  await flush();
  page.parent.postMessage(
    { friend: 1, id: 2, type: "compute", payload: { name: "view", body: { n: 2 } } },
    ORIGIN,
  );
  await flush();

  assert.deepEqual(seen, [
    ["check", { n: 1 }, 1],
    ["view", { n: 2 }, 2],
  ]);
});

test("the DOM stub matches a comma-separated selector list", () => {
  installDom();
  const container = document.createElement("div");
  const input = document.createElement("input");
  container.appendChild(input);

  assert.equal(container.querySelector("input, select, textarea"), input);
  assert.equal(container.querySelector("select, textarea, input"), input);
  assert.equal(container.querySelector("select, textarea"), null);
  assert.equal(container.querySelector("input"), input);
  assert.equal(input.matches("input, select"), true);
  assert.equal(input.matches("select, textarea"), false);
});

test("the hosted copy holds the page modules and a generated origin module", () => {
  const copy = prepareHostedPage({ origin: ORIGIN });
  try {
    assert.ok(existsSync(join(copy.directory, "app.js")));
    assert.ok(existsSync(join(copy.directory, "pages")));
    const generated = readFileSync(join(copy.directory, "host-origin.js"), "utf8");
    assert.ok(generated.includes('export const HOST_ORIGIN = "http://localhost:8787";'));
  } finally {
    copy.cleanup();
  }
});
