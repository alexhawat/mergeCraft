import test from "node:test";
import assert from "node:assert/strict";
import { existsSync } from "node:fs";

const ROUTER = "../../../src/mergecraft/friend/static/router.js";
const ROUTES_MODULE = "../../../src/mergecraft/friend/static/routes.js";
const STATIC_ROOT = new URL("../../../src/mergecraft/friend/static/", import.meta.url);

async function router() {
  const module = await import(ROUTER);
  const { ROUTES } = await import(ROUTES_MODULE);
  return { matchRoute: module.matchRoute, ROUTES };
}

test("every laptop route matches its own hash and no other", async () => {
  const { matchRoute, ROUTES } = await router();
  const cases = [
    ["#/pipeline/local", "/pipeline/:workspace", { workspace: "local" }, "pages/pipeline.js"],
    ["#/dryrun/local", "/dryrun/:workspace", { workspace: "local" }, "pages/dryrun.js"],
    ["#/repos", "/repos", {}, "pages/repos.js"],
    ["#/library", "/library", {}, "pages/library.js"],
    ["#/save/local", "/save/:workspace", { workspace: "local" }, "pages/save.js"],
  ];
  for (const [hash, path, params, modulePath] of cases) {
    const matched = matchRoute(ROUTES, hash);
    assert.ok(matched, hash);
    assert.equal(matched.route.path, path);
    assert.deepEqual(matched.params, params);
    assert.equal(matched.route.module, modulePath, `${hash} opens ${modulePath}`);
    assert.ok(existsSync(new URL(modulePath, STATIC_ROOT)), `${modulePath} must exist`);
  }
});

test("parameters are URI-decoded, including an encoded slash", async () => {
  const { matchRoute, ROUTES } = await router();
  assert.deepEqual(matchRoute(ROUTES, "#/pipeline/hello%20world").params, {
    workspace: "hello world",
  });
  assert.deepEqual(matchRoute(ROUTES, "#/pipeline/a%2Fb").params, {
    workspace: "a/b",
  });
});

test("a query string is dropped before matching", async () => {
  const { matchRoute, ROUTES } = await router();
  const matched = matchRoute(ROUTES, "#/pipeline/local?tab=agents");
  assert.deepEqual(matched.params, { workspace: "local" });
});

test("an unknown hash is null", async () => {
  const { matchRoute, ROUTES } = await router();
  assert.equal(matchRoute(ROUTES, "#/nope"), null);
  assert.equal(matchRoute(ROUTES, ""), null);
  assert.equal(matchRoute(ROUTES, "#/pipeline"), null);
});

test("the route table is the one passed in, not one imported", async () => {
  const { matchRoute } = await router();
  const table = [{ path: "/only/:id", module: "only.js" }];
  const matched = matchRoute(table, "#/only/7");
  assert.equal(matched.route, table[0]);
  assert.deepEqual(matched.params, { id: "7" });
  assert.equal(matchRoute(table, "#/pipeline/local"), null);
});
