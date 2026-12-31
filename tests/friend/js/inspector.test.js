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

test("the hosted flat catalog edits a specific base slot without rewriting its neighbors", async () => {
  installDom();
  const { readFileSync } = await import("node:fs");
  const { renderInspector } = await import(INSPECTOR);
  const fixture = new URL("../hosted/contract/compute/catalog-null.answer.json", import.meta.url);
  const catalog = JSON.parse(readFileSync(fixture, "utf8")).body;
  assert.equal(catalog.providers.length, 0);
  const container = document.createElement("aside");
  const edits = [];
  const agent = {
    name: "checks", role: "reviewer", origin: "base",
    modelChain: ["p0", "p1"].map((slot) => ({ slot, slug: "openai/Custom" })),
  };
  renderInspector(container, { kind: "agent", id: agent.name }, { agents: [agent] },
    catalog, { edit: (op) => edits.push(op) });
  const row = container.querySelectorAll(".chain-row")[1];
  const provider = row.querySelector('[aria-label="Provider"]');
  const model = row.querySelector('[aria-label="Model"]');
  assert.equal(model.value, "openai/Custom");
  for (const name of ["google", "anthropic"]) {
    provider.value = name;
    provider.fire("change");
    assert.equal(model.value, "");
  }
  assert.deepEqual(edits, []);
  const slug = catalog.models.find((m) => m.provider === "anthropic").slug;
  assert.ok(textOf(model).includes(slug));
  assert.ok(!textOf(model).includes("openai/Custom"));
  model.value = slug;
  model.fire("change");
  assert.deepEqual(edits, [{ kind: "chain.assign", name: "checks", slot: "p1", slug }]);
});

test("manual IDs retain case and unsupported harnesses give a reason without committing", async () => {
  installDom();
  const { modelPicker } = await import("../../../src/mergecraft/friend/static/model-picker.js");
  const values = [];
  const picker = modelPicker({
    providers: [{ label: "custom", harness: "unknown", models: ["custom/M1"] }],
    models: [{ provider: "openai", slug: "openai/gpt-5", freeTier: false }],
  }, "openai/gpt-5", (slug) => values.push(slug));
  const manual = picker.querySelector('[aria-label="Other model"]');
  manual.value = "custom/M1";
  manual.fire("change");
  assert.match(textOf(picker), /Unsupported harness/);
  assert.deepEqual(values, []);
  manual.value = "openai/Unlisted-Model";
  manual.fire("change");
  assert.deepEqual(values, ["openai/Unlisted-Model"]);
});
