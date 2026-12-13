import test from "node:test";
import assert from "node:assert/strict";

const TRANSPORT = "../../../src/mergecraft/friend/static/transport.js";

function recorder(response) {
  const calls = [];
  globalThis.fetch = async (path, options) => {
    calls.push({ path, options });
    return response;
  };
  return calls;
}

test("the token travels in the Authorization header and nothing else on a GET", async () => {
  const calls = recorder({ ok: true, status: 200, statusText: "OK", json: async () => ({}) });
  const { createFetchApi } = await import(TRANSPORT);
  const api = createFetchApi("session-token");

  await api("/api/session");

  assert.equal(calls.length, 1);
  assert.equal(calls[0].path, "/api/session");
  assert.deepEqual(calls[0].options.headers, { Authorization: "Bearer session-token" });
  assert.equal(calls[0].options.body, undefined);
});

test("a JSON content type is set only when there is a body", async () => {
  const calls = recorder({ ok: true, status: 200, statusText: "OK", json: async () => ({}) });
  const { createFetchApi } = await import(TRANSPORT);
  const api = createFetchApi("session-token");

  await api("/api/workspaces/local/edit", { method: "POST", body: { op: "x" } });

  assert.equal(calls[0].options.headers["Content-Type"], "application/json");
  assert.equal(calls[0].options.body, JSON.stringify({ op: "x" }));
});

test("there is no token header when there is no token", async () => {
  const calls = recorder({ ok: true, status: 200, statusText: "OK", json: async () => ({}) });
  const { createFetchApi } = await import(TRANSPORT);
  const api = createFetchApi(null);

  await api("/api/session");

  assert.equal(calls[0].options.headers.Authorization, undefined);
});

test("a stream request returns the response without parsing JSON", async () => {
  let parsed = 0;
  const response = {
    ok: true,
    status: 200,
    statusText: "OK",
    json: async () => {
      parsed += 1;
      return {};
    },
  };
  recorder(response);
  const { createFetchApi } = await import(TRANSPORT);
  const api = createFetchApi("session-token");

  const returned = await api("/api/runs/local/events", { stream: true });

  assert.equal(returned, response);
  assert.equal(parsed, 0);
});

test("a failed response rejects with its status and the error code", async () => {
  recorder({
    ok: false,
    status: 409,
    statusText: "Conflict",
    json: async () => ({ error: { code: "stale", message: "the files changed on disk" } }),
  });
  const { createFetchApi } = await import(TRANSPORT);
  const api = createFetchApi("session-token");

  await assert.rejects(
    () => api("/api/workspaces/local/edit", { method: "POST", body: {} }),
    (error) => {
      assert.equal(error.message, "the files changed on disk");
      assert.equal(error.status, 409);
      assert.equal(error.code, "stale");
      return true;
    },
  );
});

test("a failure without a JSON body keeps the status and a null code", async () => {
  recorder({
    ok: false,
    status: 500,
    statusText: "Server Error",
    json: async () => {
      throw new Error("not json");
    },
  });
  const { createFetchApi } = await import(TRANSPORT);
  const api = createFetchApi("session-token");

  await assert.rejects(
    () => api("/api/session"),
    (error) => {
      assert.equal(error.status, 500);
      assert.equal(error.code, null);
      return true;
    },
  );
});
