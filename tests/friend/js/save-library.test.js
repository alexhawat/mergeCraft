/**
 * The save page's library target: it must collect a name and an overwrite
 * choice and send both with the save body (K-UI 3, screen S3).
 */

import test from "node:test";
import assert from "node:assert/strict";

import { installDom } from "./dom-stub.js";

const page = await import("../../../src/mergecraft/friend/static/pages/save.js");

function find(created, predicate) {
  return created.find(predicate);
}

test("the save page sends the library name and overwrite flag", async () => {
  const { created } = installDom();
  const calls = [];
  async function api(path, options = {}) {
    calls.push({ path, options });
    if (path.endsWith("/library/two-eyes")) return { hashes: { library: "known" } };
    if (path.endsWith("/pipeline")) {
      return { document: { agents: {} }, hashes: { config: "", workflow: "" } };
    }
    if (path.endsWith("/pipeline/preview")) {
      return {
        files: [
          {
            path: ".mergecraft/config.yaml",
            before: "agents: {}\n",
            after: "agents:\n  reviewer: {}\n",
            diff: "",
          },
        ],
        issues: [],
      };
    }
    if (path.endsWith("/targets")) {
      return [{ target: "library", available: true, reason: null }];
    }
    if (path.endsWith("/save")) {
      return { target: "library", path: "/tmp/library/two-eyes.yaml", hashes: {} };
    }
    throw new Error(`unexpected request ${path}`);
  }

  await page.render({
    api,
    session: {
      workspaces: [{ id: "local", kind: "local", label: "repo" }],
    },
    workspaceId: "local",
    reload() {},
  });

  const name = find(
    created,
    (element) =>
      element.tagName === "INPUT" &&
      element.attributes["aria-label"] === "Saved pipeline name",
  );
  const overwrite = find(
    created,
    (element) =>
      element.tagName === "INPUT" &&
      element.attributes["aria-label"] === "Replace an existing saved pipeline",
  );
  assert.ok(name, "the save page draws a pipeline name field");
  assert.ok(overwrite, "the save page draws an overwrite control");

  name.value = "two-eyes";
  name.listeners.input();
  overwrite.checked = true;
  await overwrite.listeners.change();

  const save = find(
    created,
    (element) => element.tagName === "BUTTON" && element.textContent === "Save to library",
  );
  assert.ok(save, "the library target draws the save button");
  await save.listeners.click();

  const saved = calls.find((call) => call.path.endsWith("/save"));
  assert.ok(saved, "the page posts the save");
  assert.equal(saved.options.body.target, "library");
  assert.equal(saved.options.body.name, "two-eyes");
  assert.equal(saved.options.body.overwrite, true);
  assert.equal(saved.options.body.hashes.library, "known");
});

test("a recovered library draft checks the current version and can save twice", async () => {
  const { created } = installDom();
  const pipeline = await import("../../../src/mergecraft/friend/static/pages/pipeline.js");
  const workspaceId = "lib-team";
  const draft = { agents: { reviewer: {} } };
  pipeline.seedStore(workspaceId, draft);
  pipeline.rememberHashes(workspaceId, { config: "old", workflow: "" });
  const writes = [];
  let version = "edited-elsewhere";
  async function api(path, options) {
    if (path.endsWith("/pipeline")) return { document: {}, hashes: { config: version } };
    if (path.endsWith("/targets")) return [{ target: "library", available: true }];
    if (path.endsWith("/preview")) {
      assert.deepEqual(options.body.document, draft);
      return { files: [{ path: "team.yaml", before: "a", after: "b", diff: "" }] };
    }
    if (path.endsWith("/library/team")) return { hashes: { library: version } };
    assert.ok(path.endsWith("/save"));
    writes.push(options.body.hashes.library);
    version = "written-" + writes.length;
    return { target: "library", hashes: { library: version } };
  }
  await page.render({
    api, workspaceId,
    session: { workspaces: [{ id: workspaceId, kind: "library", label: "team" }] },
  });
  const overwrite = created.find((node) =>
    node.attributes["aria-label"] === "Replace an existing saved pipeline");
  const save = created.find((node) => node.tagName === "BUTTON" && node.textContent === "Save to library");
  for (const number of [1, 2]) {
    overwrite.checked = true;
    await overwrite.listeners.change();
    assert.equal(save.disabled, false);
    await save.listeners.click();
    assert.equal(pipeline.hashesFor(workspaceId).config, "written-" + number);
  }
  assert.deepEqual(writes, ["edited-elsewhere", "written-1"]);
  pipeline.forgetStore(workspaceId);
});

test("a late preview cannot replace the latest workflow choice", async (t) => {
  const { created } = installDom();
  const { saveSections } = await import("../../../src/mergecraft/friend/static/extensions.js");
  let refresh;
  saveSections.push({ id: "wire", render(_, context) { refresh = context.onWireWorkflowChange; } });
  t.after(() => saveSections.pop());
  const previews = [];
  const files = [{ path: "team.yaml", before: "a", after: "b", diff: "" }];
  async function api(path) {
    if (path.endsWith("/pipeline")) return { document: {}, hashes: {} };
    if (path.endsWith("/targets")) return [{ target: "clone", available: true }];
    assert.ok(path.endsWith("/preview"));
    if (!refresh || !previews.length) {
      previews.push(null);
      return { files };
    }
    return new Promise((resolve) => previews.push(resolve));
  }
  await page.render({ api, workspaceId: "preview" });
  const save = created.find((node) => node.tagName === "BUTTON" && node.textContent === "Write to local clone");
  const slower = refresh();
  const newer = refresh();
  assert.equal(save.disabled, true);
  previews[2]({ files, issues: [{ severity: "error", message: "Invalid workflow" }] });
  await newer;
  previews[1]({ files });
  await slower;
  assert.equal(save.disabled, true);
});
