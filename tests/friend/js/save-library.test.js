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
