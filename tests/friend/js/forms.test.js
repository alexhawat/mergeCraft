import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

const FORMS = "../../../src/mergecraft/friend/static/forms.js";
const STAGES = "../../../src/mergecraft/friend/static/stages.js";

function fixture(name) {
  const url = new URL(`./fixtures/${name}.json`, import.meta.url);
  return JSON.parse(readFileSync(url, "utf8"));
}

test("a boolean schema yields a checkbox model", async () => {
  const { fieldModels } = await import(FORMS);
  const [model] = fieldModels(fixture("boolean"), false, "review.fastPath.enabled");
  assert.equal(model.kind, "boolean");
  assert.equal(model.path, "review.fastPath.enabled");
  assert.equal(model.label, "Enabled");
  assert.equal(model.isDefault, false);
});

test("an enum schema yields a select with its values", async () => {
  const { fieldModels } = await import(FORMS);
  const [model] = fieldModels(fixture("enum"), "all", "review.rosterRequired");
  assert.equal(model.kind, "select");
  assert.deepEqual(model.options, ["all", "marked"]);
});

test("an integer schema yields a number input with its bounds", async () => {
  const { fieldModels } = await import(FORMS);
  const [model] = fieldModels(fixture("integer"), 3, "review.maxReviewRounds");
  assert.equal(model.kind, "number");
  assert.equal(model.minimum, 0);
});

test("a string schema yields a text input", async () => {
  const { fieldModels } = await import(FORMS);
  const [model] = fieldModels(fixture("string"), "", "review.fastPath.lite.provider");
  assert.equal(model.kind, "text");
});

test("a nullable schema exposes the not-set state", async () => {
  const { fieldModels } = await import(FORMS);
  const [model] = fieldModels(fixture("nullable"), null, "reviewerBotLogin");
  assert.equal(model.kind, "text");
  assert.equal(model.nullable, true);
});

test("an array of strings yields a one-per-line list", async () => {
  const { fieldModels } = await import(FORMS);
  const [model] = fieldModels(fixture("list"), [], "trust.sandboxTrustedAuthors");
  assert.equal(model.kind, "list");
});

test("an object with properties yields a group of child models", async () => {
  const { fieldModels } = await import(FORMS);
  const [model] = fieldModels(fixture("object"), { enabled: true }, "review.fastPath");
  assert.equal(model.kind, "group");
  const paths = model.children.map((child) => child.path);
  assert.ok(paths.includes("review.fastPath.enabled"));
  const enabled = model.children.find((child) => child.path === "review.fastPath.enabled");
  assert.equal(enabled.kind, "boolean");
});

test("nesting past depth three yields the YAML kind", async () => {
  const { fieldModels } = await import(FORMS);
  let [model] = fieldModels(fixture("deep"), {}, "");
  while (model.children && model.children.length) {
    model = model.children[0];
  }
  assert.equal(model.kind, "yaml");
});

test("an absent key is a default and carries the default as placeholder", async () => {
  const { fieldModels } = await import(FORMS);
  const [model] = fieldModels(fixture("default"), undefined, "review.maxReviewRounds");
  assert.equal(model.isDefault, true);
  assert.ok(model.placeholder.includes("3"));
  assert.ok(model.placeholder.includes("default"));
});

test("issuesFor keeps the issues under a path, with a boundary check", async () => {
  const { issuesFor } = await import(FORMS);
  const issues = [
    { path: "review.fastPath.enabled", severity: "error", message: "bad value" },
    { path: "review.fastPath", severity: "error", message: "bad block" },
    { path: "review.maxReviewRounds", severity: "error", message: "elsewhere" },
  ];
  assert.deepEqual(
    issuesFor(issues, "review.fastPath").map((issue) => issue.message),
    ["bad value", "bad block"],
  );
  assert.deepEqual(issuesFor(issues, "review.fastPat"), []);
});

test("unmatched keeps the issues outside every path", async () => {
  const { unmatched } = await import(FORMS);
  const issues = [
    { path: "review.fastPath.enabled", severity: "error", message: "field" },
    { path: "review", severity: "error", message: "parent" },
  ];
  assert.deepEqual(
    unmatched(issues, ["review.fastPath"]).map((issue) => issue.message),
    ["parent"],
  );
});

test("panelState makes trust read-only on a commented file", async () => {
  const { panelState } = await import(STAGES);
  const state = panelState("trust", { commented: true });
  assert.equal(state.readOnly, true);
  assert.equal(typeof state.reason, "string");
  assert.ok(state.reason.length > 0);
});

test("panelState leaves trust editable without comments", async () => {
  const { panelState } = await import(STAGES);
  assert.deepEqual(panelState("trust", { commented: false }), { readOnly: false });
});

test("panelState never restricts another editable stage", async () => {
  const { panelState } = await import(STAGES);
  for (const stage of ["gates", "analyzers", "verdict", "publish"]) {
    assert.deepEqual(panelState(stage, { commented: true }), { readOnly: false });
  }
});

test("humanise turns settings keys into words", async () => {
  const { humanise } = await import(FORMS);
  assert.equal(humanise("maxReviewRounds"), "Max review rounds");
  assert.equal(humanise("trustedCheckApps"), "Trusted check apps");
  assert.equal(humanise("skipLLM"), "Skip LLM");
  assert.equal(humanise("enabled"), "Enabled");
  assert.equal(humanise("self_review"), "Self review");
});

test("a generated schema title gives way to the humanised key", async () => {
  const { fieldModels } = await import(FORMS);
  const [generated] = fieldModels(
    { type: "integer", title: "Maxreviewrounds", default: 3 },
    undefined,
    "review.maxReviewRounds",
  );
  assert.equal(generated.label, "Max review rounds");
  const [written] = fieldModels(
    { type: "string", title: "Reviewer model" },
    undefined,
    "review.model",
  );
  assert.equal(written.label, "Reviewer model");
});

test("analyzer filters preserve explicit overrides and respect a disabled group", async () => {
  const { analyzerRows } = await import(STAGES);
  const registry = Array.from({length: 70}, (_, i) => ({
    id: "tool-" + i, category: i < 10 ? "quality" : "lint", default: true,
  }));
  const config = { enabled: false, overrides: {
    "tool-1": { enabled: true, ignore: ["generated"] },
    "tool-2": { enabled: true }, "tool-3": { enabled: true }, unknown: { enabled: true },
  }};
  const before = structuredClone(config);
  const all = analyzerRows(registry, config, {});
  assert.equal(all.filter(row => row.active === true).length, 3);
  const found = analyzerRows(registry, config, { query: "TOOL-1", category: "quality", status: "on" });
  assert.deepEqual(found.map(row => row.id), ["tool-1"]);
  assert.equal(found[0].source, "override");
  assert.deepEqual(config, before);
  delete config.overrides["tool-1"].enabled;
  assert.equal(analyzerRows(registry, config, {status: "on"}).length, 2);
  assert.equal(analyzerRows(registry, config, {status: "off"}).length, 68);
  assert.equal(analyzerRows([{id: "auto", default: "auto"}], {}, {})[0].active, "auto");
});

test("preset scope ignores filters and excludes locked, unavailable and unrelated entries", async () => {
  const { analyzerPreset } = await import(STAGES);
  assert.equal(typeof analyzerPreset, "function", "missing analyzer preset preview");
  const registry = ["first", "second", "held", "absent", "other"].map((id) => ({
    id, default: "auto", category: id === "other" ? "lint" : "ci",
    files: [".github/workflows/*.{yml,yaml}"], unavailable: id === "absent" ? "unsupported" : null,
  }));
  const config = { enabled: false, overrides: {
    second: { enabled: false, timeout: 123 }, held: {enabled: false}, outside: { enabled: true },
  } };
  const original = JSON.stringify(config);
  const context = {
    analyzerFilters: { query: "other" },
    lockModels: (models) => models.map((m) => ({...m, locked: m.path.includes(".held.")})),
  };
  const plan = (name, replace, options = {}) =>
    analyzerPreset(registry, config, name, replace, {...context, ...options}).operations;
  const first = { kind: "stage.set", path: "analyzers.overrides.first.enabled", value: true };
  const second = { kind: "stage.set", path: "analyzers.overrides.second.enabled", value: true };
  assert.deepEqual(plan("workflow", false), [first]);
  assert.deepEqual(plan("workflow", true), [first, second]);
  assert.deepEqual(plan("defaults", false), []);
  assert.deepEqual(plan("defaults", true), [{kind: "stage.set", path: second.path, unset: true}]);
  assert.deepEqual(plan("workflow", true, {readOnly: true}), []);
  assert.deepEqual(analyzerPreset([], {}, "workflow", true, context).operations, []);
  assert.equal(JSON.stringify(config), original);
});

test("stage headings describe settings rather than schema classes", async () => {
  const { fieldModels } = await import(FORMS);
  const [group] = fieldModels({type: "object", properties: {
    analyzers: {type: "object", title: "AnalyzersSettings", properties: {
      pattern: {type: "object", title: "AnalyzerPatternSettings", properties: {
        enabled: {type: "boolean"},
      }},
    }},
  }}, {}, "");
  assert.equal(group.label, "Analyzers");
  assert.equal(group.children[0].label, "Pattern");
});
