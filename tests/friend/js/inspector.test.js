import test from "node:test";
import assert from "node:assert/strict";

import { installDom, textOf } from "./dom-stub.js";

const INSPECTOR = "../../../src/mergecraft/friend/static/inspector.js";

function stage(id, title, editable, keys) {
  return { id, title, summary: "a summary", editable, keys };
}

test("an editable stage's inspector does not claim its settings arrive later", async () => {
  installDom();
  const { renderInspector } = await import(INSPECTOR);
  const container = document.createElement("aside");
  const view = { stages: [stage("gates", "Review gates", true, ["review.fastPath"])], agents: [] };
  renderInspector(container, { kind: "stage", id: "gates" }, view, null, {});
  const text = textOf(container);
  assert.match(text, /Review gates/);
  assert.doesNotMatch(text, /later release/);
  assert.doesNotMatch(text, /arrive/);
});

test("a non-editable stage's inspector says it has no editable settings", async () => {
  installDom();
  const { renderInspector } = await import(INSPECTOR);
  const container = document.createElement("aside");
  const view = { stages: [stage("event", "Pull request event", false, [])], agents: [] };
  renderInspector(container, { kind: "stage", id: "event" }, view, null, {});
  const text = textOf(container);
  assert.match(text, /no editable settings/);
});
