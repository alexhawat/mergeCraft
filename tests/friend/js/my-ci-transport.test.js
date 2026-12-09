import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

const TRANSPORT = "../../../src/mergecraft/friend/static/transport.js";
const HOST = "../../../src/mergecraft/friend/static/my-ci-laptop.js";
const PAGE = "../../../src/mergecraft/friend/static/pages/my-ci.js";
const FIXTURE = new URL("../fixtures/my_ci_agent/route-errors.json", import.meta.url);
const ERRORS = JSON.parse(readFileSync(FIXTURE, "utf8"));
const WRITE_CONFIG = "this token cannot change my-ci settings (it lacks `write-config`)";

function answerWith(entry) {
  globalThis.fetch = async () => ({
    ok: false,
    status: entry.status,
    statusText: entry.body.error.message,
    json: async () => entry.body,
  });
}

async function hostFor(entry) {
  const { createFetchApi } = await import(TRANSPORT);
  const { createLaptopHost } = await import(HOST);
  answerWith(entry);
  const api = createFetchApi("session-token");
  return createLaptopHost({
    api,
    repo: "o/r",
    mode: "run",
    tab: "https://my-ci.example/?view=mergecraft",
  });
}

async function refusal(host) {
  let caught = null;
  await assert.rejects(
    host.request("save-my-ci", { revision: "old", settings: {}, pipeline: [] }),
    (error) => {
      caught = error;
      return true;
    },
  );
  return caught;
}

test("a 409 stale reaches the page as stale with my-ci's own sentence", async () => {
  const error = await refusal(await hostFor(ERRORS.stale));
  assert.equal(error.code, "stale");
  assert.equal(error.status, 409);
  assert.equal(error.message, ERRORS.stale.body.error.message);
});

test("a 409 read-only reaches the page as read-only with my-ci's own sentence", async () => {
  const error = await refusal(await hostFor(ERRORS["read-only"]));
  assert.equal(error.code, "read-only");
  assert.equal(error.status, 409);
  assert.equal(error.message, ERRORS["read-only"].body.error.message);
});

test("a 422 invalid reaches the page with my-ci's own sentence", async () => {
  const error = await refusal(await hostFor(ERRORS.invalid));
  assert.equal(error.code, "invalid");
  assert.equal(error.status, 422);
  assert.equal(error.message, ERRORS.invalid.body.error.message);
});

test("a 403 becomes the read-only reason for a token without write-config", async () => {
  const { createFetchApi } = await import(TRANSPORT);
  const { createLaptopHost } = await import(HOST);
  globalThis.fetch = async () => ({
    ok: false,
    status: 403,
    statusText: "Forbidden",
    json: async () => ({ error: { code: "forbidden", message: "bad token" } }),
  });
  const host = createLaptopHost({
    api: createFetchApi("session-token"),
    repo: "o/r",
    mode: "run",
    tab: "https://my-ci.example/?view=mergecraft",
  });
  const error = await refusal(host);
  assert.equal(error.code, "read-only");
  assert.equal(error.message, WRITE_CONFIG);
});

test("a stale refusal keeps the draft and its undo log and asks for a reload", async () => {
  const { staleState, applyLoadState } = await import(PAGE);
  const draft = {
    baseText: "old",
    settings: { review: true },
    pipeline: [[{ label: "Primary" }]],
    log: [{ kind: "settings.set", path: "review", value: false }],
  };
  const store = { current: () => draft };
  const state = {
    draft,
    store,
    revision: "old",
    base: { commit: "c".repeat(40) },
    message: null,
    needsReload: false,
  };
  const fresh = {
    base: { commit: "d".repeat(40) },
    revision: "new",
    secretNames: [],
    baseText: "new",
    settings: {},
    pipeline: [],
  };

  staleState(state, fresh);

  assert.equal(state.draft, draft);
  assert.equal(state.store, store);
  assert.equal(state.revision, "old");
  assert.equal(state.needsReload, true);
  assert.match(state.message, /stored settings changed/);
  assert.match(state.message, /default branch moved/);

  applyLoadState(state, fresh);

  assert.equal(state.revision, "new");
  assert.notEqual(state.draft, draft);
  assert.deepEqual(state.draft.log, []);
});

test("the laptop my-ci save link targets the ?save view", async () => {
  const { myCiSaveHref } = await import(PAGE);
  const { saveTarget } = await import(
    "../../../src/mergecraft/friend/static/pages/hosted-pipeline.js"
  );
  assert.equal(myCiSaveHref("o", "r"), "#/my-ci/o/r?save");
  assert.equal(saveTarget({ saveHref: myCiSaveHref("o", "r") }), "#/my-ci/o/r?save");
});

test("the hosted save link is still #/save", async () => {
  const { saveTarget } = await import(
    "../../../src/mergecraft/friend/static/pages/hosted-pipeline.js"
  );
  assert.equal(saveTarget({}), "#/save");
  assert.equal(saveTarget({ mode: "hosted" }), "#/save");
});
