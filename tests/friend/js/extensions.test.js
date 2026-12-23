import test from "node:test";
import assert from "node:assert/strict";

import { findByText, installDom } from "./dom-stub.js";

const EXTENSIONS = "../../../src/mergecraft/friend/static/extensions.js";

test("the Apply template toolbar entry opens the laptop template dialog", async () => {
  const { body } = installDom();
  const { toolbar } = await import(EXTENSIONS);
  const entry = toolbar.find((item) => item.id === "apply-template");
  assert.ok(entry, "the laptop toolbar holds the apply-template entry");
  assert.equal(entry.label, "Apply template");

  const calls = [];
  const context = {
    api: async (path) => {
      calls.push(path);
      if (path === "/api/templates") {
        return [{ id: "t1", title: "Template one", summary: "Roster keys only" }];
      }
      if (path === "/api/library") {
        return [];
      }
      throw new Error(`unexpected request: ${path}`);
    },
    workspaceId: "local",
    store: { current: () => ({ version: "disk" }) },
    state: { view: null, issues: [] },
    redraw() {},
    scheduleDiff() {},
  };

  entry.onClick(context);
  for (let index = 0; index < 10; index += 1) {
    await new Promise((resolve) => setImmediate(resolve));
  }

  assert.deepEqual([...calls].sort(), ["/api/library", "/api/templates"]);
  const dialog = body.children.find(
    (element) => element.tagName === "DIALOG" && element.className === "template-dialog",
  );
  assert.ok(dialog, "clicking Apply template opens its dialog");
  assert.ok(findByText(dialog, "Apply template"), "the dialog names Apply template");
  assert.ok(findByText(dialog, "Template one"), "the dialog lists the templates");
});
