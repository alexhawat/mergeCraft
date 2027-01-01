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
  assert.match(textOf(row), /Backup 1/);
  assert.match(textOf(row.querySelector(".slot-details")), /p1.*openai\/Custom/);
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

test("provider discovery, manual registration and selection are independent", async () => {
  installDom();
  const { modelPicker } = await import("../../../src/mergecraft/friend/static/model-picker.js");
  const catalog = {
    providers: [{ label: "team", harness: "opencode", models: ["team/Mixed-V2"] }],
    models: [{ provider: "openai", slug: "openai/gpt-5", freeTier: false }],
  };
  const edits = [];
  const picker = modelPicker(catalog, "openai/Legacy", (id) => edits.push(id), { base: true, serverValidation: true });
  assert.match(textOf(picker), /not listed/i);
  const control = (label) => picker.querySelector('[aria-label="' + label + '"]');
  const search = control("Search providers");
  search.value = "tea";
  search.fire("input");
  assert.doesNotMatch(textOf(control("Provider")), /openai/);
  search.value = "";
  search.fire("input");
  const provider = control("Provider");
  provider.value = "team";
  provider.fire("change");
  assert.doesNotMatch(textOf(control("Model")), /Legacy/);
  provider.value = "";
  provider.fire("change");
  assert.equal(control("Model").value, "openai/Legacy");
  const manual = control("Other model");
  manual.value = "team/New";
  manual.fire("change");
  assert.match(textOf(picker), /model .*not registered/i);
  assert.deepEqual(edits, []);
  control("Model").value = "team/Mixed-V2";
  control("Model").fire("change");
  assert.deepEqual(edits, ["team/Mixed-V2"]);
  const reopened = modelPicker(catalog, edits[0], () => assert.fail("unexpected edit"));
  assert.equal(reopened.querySelector('[aria-label="Model"]').value, edits[0]);
  assert.match(textOf(reopened), /pricing.*unknown/i);
});

test("missing catalog and unavailable harness do not imply a usable base model", async () => {
  installDom();
  const { modelPicker } = await import("../../../src/mergecraft/friend/static/model-picker.js");
  const edits = [];
  const unavailable = modelPicker(null, "old/M", (id) => edits.push(id), { base: true });
  assert.match(textOf(unavailable), /Catalog unavailable/);
  const manual = unavailable.querySelector('[aria-label="Other model"]');
  manual.value = "old/Other";
  manual.fire("change");
  assert.deepEqual(edits, []);
  const picker = modelPicker({ providers: [{ label: "old", harness: "missing", models: ["old/M"] }] },
    "old/M", (id) => edits.push(id));
  assert.match(textOf(picker), /registered but unavailable/i);
});

test("hosted base slots without a catalog submit manual IDs to edit for validation", async () => {
  installDom();
  const { renderInspector } = await import(INSPECTOR);
  const container = document.createElement("aside");
  const agent = { name: "audit", role: "reviewer", origin: "base",
    modelChain: [{slot: "p0", slug: "anthropic/claude-sonnet"}] };
  const edits = [];
  renderInspector(container, { kind: "agent", id: agent.name }, {agents: [agent]},
    null, { hosted: true, edit: (op) => edits.push(op) });
  const field = container.querySelector('[aria-label="Other model"]');
  field.value = "anthropic/claude-opus";
  field.fire("change");
  assert.deepEqual(edits, [{kind: "chain.assign", name: "audit", slot: "p0", slug: field.value}]);
});
