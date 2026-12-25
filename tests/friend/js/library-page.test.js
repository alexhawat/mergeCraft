/** The library page marks a saved pipeline the server could not read. */

import test from "node:test";
import assert from "node:assert/strict";

import { installDom } from "./dom-stub.js";

const page = await import("../../../src/mergecraft/friend/static/pages/library.js");

test("an unreadable entry shows its reason and can only be deleted", async () => {
  const { created } = installDom();
  const reason = "the pipeline could not be parsed";
  async function api(path) {
    if (path === "/api/templates") {
      return [];
    }
    assert.equal(path, "/api/library");
    return [
      { name: "bad", summary: "", usedBy: [], error: reason },
      { name: "good", summary: "1 reviewer", usedBy: [], error: null },
    ];
  }

  await page.render({
    api,
    session: { workspaces: [{ id: "local", kind: "local", label: "repo" }] },
    reload() {},
  });

  const cells = created.filter((node) => node.tagName === "TD");
  assert.ok(cells.some((node) => node.textContent === reason));
  assert.ok(cells.some((node) => node.textContent === "1 reviewer"));
  const labels = created
    .filter((node) => node.tagName === "BUTTON")
    .map((node) => node.textContent);
  assert.equal(labels.filter((label) => label === "Delete").length, 2);
  for (const label of ["Edit", "Apply to a repository", "Duplicate"]) {
    assert.equal(labels.filter((item) => item === label).length, 1, label);
  }
});
