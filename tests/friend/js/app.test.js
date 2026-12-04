import test from "node:test";
import assert from "node:assert/strict";

import { installDom } from "./dom-stub.js";

test("a re-render after the token left the address bar still authenticates", async () => {
  const { app } = installDom();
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
    addEventListener(name, handler) {
      globalThis.window.handlers = { ...(globalThis.window.handlers || {}), [name]: handler };
    },
  };

  const calls = [];
  globalThis.fetch = async (path, options) => {
    calls.push({ path, headers: options.headers });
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
  for (let attempt = 0; attempt < 100 && calls.length < 2; attempt += 1) {
    await new Promise((resolve) => setImmediate(resolve));
  }

  assert.deepEqual(replaced, ["/#/pipeline/local"]);
  assert.ok(!globalThis.window.location.hash.includes("secret-token"));
  assert.ok(app.children.length > 0);

  calls.length = 0;
  await render();
  assert.ok(calls.length >= 2);
  for (const call of calls) {
    assert.equal(call.headers.Authorization, "Bearer secret-token");
  }
});
