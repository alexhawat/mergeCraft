import test from "node:test";
import assert from "node:assert/strict";

import { installDom } from "./dom-stub.js";

/**
 * The laptop entry page's requests are byte-for-byte the ones it made before the
 * transport seam existed. The literal below is the record taken on the base.
 */
const EXPECTED = [
  { path: "/api/session", authorization: "Bearer secret-token" },
  { path: "/api/workspaces/local/pipeline", authorization: "Bearer secret-token" },
];

async function waitFor(calls, count) {
  for (let attempt = 0; attempt < 200 && calls.length < count; attempt += 1) {
    await new Promise((resolve) => setImmediate(resolve));
  }
  assert.ok(calls.length >= count, `expected ${count} requests, saw ${calls.length}`);
}

test("the laptop page sends its two start-up requests and leaves the token out of the bar", async () => {
  installDom();
  const replaced = [];
  globalThis.window = {
    location: { hash: "#token=secret-token", pathname: "/", search: "" },
    history: {
      replaceState(_state, _title, url) {
        replaced.push(url);
        const index = url.indexOf("#");
        globalThis.window.location.hash = index >= 0 ? url.slice(index) : "";
      },
    },
    addEventListener() {},
  };

  const calls = [];
  globalThis.fetch = async (path, options) => {
    calls.push({
      path,
      headers: { ...(options.headers || {}) },
      body: options.body,
    });
    const payload =
      path === "/api/session"
        ? {
            version: "test",
            workspaces: [{ id: "local" }],
            github: { available: false, login: null },
            features: ["pipeline"],
          }
        : {
            document: {},
            hashes: { config: "", workflow: "" },
            commented: false,
            view: { stages: [], agents: [], edges: [] },
            issues: [],
          };
    return {
      ok: true,
      status: 200,
      statusText: "OK",
      json: async () => payload,
    };
  };

  const { render } = await import("../../../src/mergecraft/friend/static/app.js");
  await waitFor(calls, 2);

  assert.deepEqual(replaced, ["/#/pipeline/local"]);
  assert.ok(!globalThis.window.location.hash.includes("secret-token"));
  assert.deepEqual(globalThis.window.location.hash, "#/pipeline/local");

  const recorded = calls.map((call) => ({
    path: call.path,
    authorization: call.headers.Authorization,
  }));
  assert.deepEqual(recorded, EXPECTED);
  assert.equal(calls.length, 2);
  assert.ok(calls.every((call) => call.headers["Content-Type"] === undefined));
  assert.ok(calls.every((call) => call.body === undefined));

  calls.length = 0;
  await render();
  await waitFor(calls, 2);
  assert.deepEqual(
    calls.map((call) => ({
      path: call.path,
      authorization: call.headers.Authorization,
    })),
    EXPECTED,
  );
});
