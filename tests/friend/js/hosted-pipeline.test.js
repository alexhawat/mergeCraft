import test from "node:test";
import assert from "node:assert/strict";

import { installDom, allElements, textOf } from "./dom-stub.js";
import { createFakeHost, flush, PAGE_CONTRACT, prepareHostedPage, slotAt } from "./fake-host.js";

const ORIGIN = "http://localhost:8787";
const COMMIT = "abcdef1234567890abcdef1234567890abcdef12";
const BASE_TEXT = [
  "agents:",
  "  verifier: {role: verifier}",
  "  security: {role: reviewer}",
  "  tests: {role: reviewer}",
  "providers:",
  "  - {label: acme, envIndex: 3}",
  "runBounds: {tokenBudget: 2000000, tokenBudgetTolerance: 0.1}",
  "review:",
  "  skipWhenOnly:",
  "    - docs/**",
  "",
].join("\n");

const SLOT = { label: "Primary", model: "openai/gpt-5", credential: "OPENAI_API_KEY" };

const CATALOG = {
  roles: ["reviewer", "verifier"],
  lenses: [{ id: "security", title: "Security" }],
  providers: [],
  limits: { agentName: "^[a-z][a-z0-9_-]{0,31}$", timeoutS: { max: 900 } },
  models: [
    { slug: "openai/gpt-5", provider: "openai", freeTier: false },
    { slug: "anthropic/claude-sonnet", provider: "anthropic", freeTier: false },
  ],
  templates: [],
  notes: [],
};

const SETTINGS = {
  review: true,
  failureThreshold: "major",
  ciRequiresReview: true,
  timeoutSeconds: 600,
  tokenCeiling: null,
  publishWorkflowReview: false,
  runBotPrs: false,
};

const EFFECTIVE = {
  config: {
    agents: {
      reviewer: { role: "reviewer", modelChain: ["openai/gpt-5"] },
      verifier: { role: "verifier", modelChain: ["anthropic/claude-sonnet"] },
      security: { role: "reviewer", modelChain: ["openai/gpt-5"] },
      tests: { role: "reviewer", lens: "tests", modelChain: ["anthropic/claude-sonnet"] },
    },
  },
  origins: {
    agents: { reviewer: "my-ci", verifier: "base", security: "base", tests: "base" },
    keys: { push: "fixed", prApproveEnabled: "fixed" },
  },
  fixed: [
    { key: "push", value: "disabled", reason: "my-ci reviews never push" },
    { key: "prApproveEnabled", value: false, reason: "my-ci never approves a pull request" },
  ],
  blockers: [],
  secretNames: ["OPENAI_API_KEY"],
  base: { branch: "main", commit: COMMIT, present: true },
};

function boxes(ids) {
  const nodes = {};
  ids.forEach((id, index) => {
    nodes[id] = { x: 32 + index * 250, y: 88, w: 232, h: 96 };
  });
  return { width: 32 + ids.length * 250, height: 400, nodes, paths: [] };
}

const VIEW = {
  stages: [
    { id: "my-ci", title: "my-ci", summary: "Major or Critical · CI waits · 600 s", editable: true, keys: [], doc: "docs/friend.md" },
    { id: "trust", title: "Trust tier", summary: "dispatch: off", editable: true, keys: ["trust"], doc: "docs/trust-policy.md" },
    { id: "publish", title: "Publish", summary: "comments + check", editable: true, keys: ["prApproveEnabled"], doc: "docs/workflows.md" },
  ],
  agents: [
    {
      name: "reviewer",
      role: "reviewer",
      lens: null,
      after: null,
      level: 0,
      required: false,
      explicit: true,
      origin: "my-ci",
      locked: false,
      modelChain: [{ slot: "p0", slug: "openai/gpt-5", provider: "openai", credential: "stored", credentialName: "OPENAI_API_KEY" }],
    },
    {
      name: "verifier",
      role: "verifier",
      lens: null,
      after: null,
      level: 1,
      required: false,
      explicit: true,
      origin: "base",
      locked: false,
      modelChain: [{ slot: "p0", slug: "anthropic/claude-sonnet", provider: "anthropic", credential: "not-applicable" }],
    },
    {
      name: "security",
      role: "reviewer",
      lens: null,
      after: null,
      level: 1,
      required: false,
      explicit: true,
      origin: "base",
      locked: false,
      modelChain: [{ slot: "p0", slug: "openai/gpt-5", provider: "openai", credential: "not-applicable" }],
    },
    {
      name: "tests",
      role: "reviewer",
      lens: "tests",
      after: null,
      level: 2,
      required: false,
      explicit: true,
      origin: "base",
      locked: false,
      modelChain: [{ slot: "p0", slug: "anthropic/claude-sonnet", provider: "anthropic", credential: "not-applicable" }],
    },
  ],
  issues: [],
  layout: boxes(["my-ci", "trust", "publish", "reviewer", "verifier", "security", "tests"]),
};

function baseAnswers(overrides = {}) {
  return {
    ready: { contract: PAGE_CONTRACT, theme: "light", repo: "o/r", readOnly: false },
    load: {
      settings: SETTINGS,
      pipeline: [[SLOT]],
      revision: "rev-1",
      baseText: BASE_TEXT,
      base: { branch: "main", commit: COMMIT, present: true, error: null },
      secretNames: ["OPENAI_API_KEY"],
    },
    effective: EFFECTIVE,
    compute(name, body) {
      if (name === "check") {
        return { issues: [], document: {} };
      }
      if (name === "view") {
        return VIEW;
      }
      if (name === "edit") {
        return { configText: body.configText, diff: "", issues: [], commentWarnings: [] };
      }
      if (name === "route") {
        return { base: [], myCi: [], refused: [] };
      }
      if (name === "stage-schema") {
        return { stage: body.id, keys: [], schema: { type: "object", properties: {} } };
      }
      if (name === "stage-parse") {
        return { value: JSON.parse(body.text) };
      }
      if (name === "stage-render") {
        return { text: "" };
      }
      if (name === "catalog") {
        return CATALOG;
      }
      return {};
    },
    ...overrides,
  };
}

async function start({ answers = baseAnswers(), hash = "#/pipeline" } = {}) {
  const dom = installDom();
  const page = createFakeHost({ origin: ORIGIN, answers, hash });
  globalThis.window = page;
  const copy = prepareHostedPage({ origin: ORIGIN });
  try {
    await copy.import("hosted.js");
    await flush();
  } catch (error) {
    copy.cleanup();
    delete globalThis.window;
    throw error;
  }
  return {
    page,
    dom,
    copy,
    done() {
      copy.cleanup();
      delete globalThis.window;
    },
  };
}

function protocolNames(page) {
  return page
    .messages()
    .filter((message) => !["dirty", "open"].includes(message.type))
    .map((message) => (message.type === "compute" ? message.payload.name : message.type))
    // The catalog is asked only once the page has one to ask for: before it is
    // part of the contract the same session has one message fewer.
    .filter((name) => name !== "catalog");
}

function control(root, labelText) {
  const label = allElements(root).find(
    (element) => element.tagName === "LABEL" && textOf(element).includes(labelText),
  );
  if (label) {
    const nested = label.querySelector("input, select, textarea");
    if (nested) {
      return nested;
    }
    const sibling = label.parentElement
      ? label.parentElement.querySelector("input, select, textarea")
      : null;
    if (sibling) {
      return sibling;
    }
  }
  const field = allElements(root).find(
    (element) => element.hasAttribute("data-field") && textOf(element).includes(labelText),
  );
  return field ? field.querySelector("input, select, textarea") : null;
}

function buttonByText(root, text) {
  return allElements(root).find(
    (element) => (element.tagName === "BUTTON" || element.tagName === "A") && textOf(element) === text,
  );
}

test("a first render sends ready, load, check, effective and view and nothing else", async () => {
  const running = await start();
  try {
    assert.deepEqual(protocolNames(running.page), [
      "ready",
      "load",
      "check",
      "effective",
      "view",
    ]);
    assert.equal(running.page.violations.length, 0);
  } finally {
    running.done();
  }
});

test("the header shows the base branch and the short commit", async () => {
  const running = await start();
  try {
    const text = textOf(running.dom.app);
    assert.ok(text.includes("Base config:"), text);
    assert.ok(text.includes("main"), text);
    assert.ok(text.includes(COMMIT.slice(0, 7)), text);
  } finally {
    running.done();
  }
});

test("the toolbar has four entries and no dry-run or repository entry", async () => {
  const running = await start();
  try {
    const labels = allElements(running.dom.app)
      .filter((element) => element.tagName === "BUTTON" || element.tagName === "A")
      .map((element) => textOf(element))
      .filter((text) => ["+ Reviewer", "Undo", "Redo", "Review and save"].includes(text));
    assert.deepEqual(labels, ["+ Reviewer", "Undo", "Redo", "Review and save"]);
    const text = textOf(running.dom.app);
    for (const hidden of ["Dry-run", "Repositories", "Library"]) {
      assert.ok(!text.includes(hidden), hidden);
    }
  } finally {
    running.done();
  }
});

test("changing a slot's model changes the draft and sends effective then view, never an edit", async () => {
  const running = await start();
  try {
    running.dom.app.querySelector('[data-node="reviewer"]').fire("click");
    await flush();
    const input = allElements(running.dom.app).find(
      (element) =>
        (element.tagName === "INPUT" || element.tagName === "SELECT") &&
        element.value === "openai/gpt-5",
    );
    assert.ok(input, "the my-ci reviewer form holds the model as a control");
    input.value = "anthropic/claude-sonnet";
    input.fire("change");
    await flush();

    assert.deepEqual(protocolNames(running.page).slice(5), ["effective", "view"]);
    const effective = running.page.sent("effective").at(-1);
    assert.equal(slotAt(effective.payload.pipeline, 0, 0).model, "anthropic/claude-sonnet");
    assert.equal(
      running.page.messages().filter((message) => message.type === "compute" && message.payload.name === "edit").length,
      0,
    );
  } finally {
    running.done();
  }
});

test("changing a lens agent sends compute edit with the base text, then effective then view", async () => {
  const running = await start();
  try {
    running.dom.app.querySelector('[data-node="tests"]').fire("click");
    await flush();
    const required = control(running.dom.app, "Required");
    assert.ok(required, "the base agent inspector draws a Required control");
    required.checked = true;
    required.fire("change");
    await flush();

    const edits = running.page
      .messages()
      .filter((message) => message.type === "compute" && message.payload.name === "edit");
    assert.equal(edits.length, 1);
    assert.equal(edits[0].payload.body.configText, BASE_TEXT);
    assert.deepEqual(edits[0].payload.body.operations, [
      { kind: "agent.set", name: "tests", field: "required", value: true },
    ]);
    assert.deepEqual(protocolNames(running.page).slice(-2), ["effective", "view"]);
  } finally {
    running.done();
  }
});

test("dirty is sent once per flip", async () => {
  const running = await start();
  try {
    assert.equal(running.page.sent("dirty").length, 0);
    running.dom.app.querySelector('[data-node="reviewer"]').fire("click");
    await flush();
    const input = allElements(running.dom.app).find(
      (element) =>
        (element.tagName === "INPUT" || element.tagName === "SELECT") &&
        element.value === "openai/gpt-5",
    );
    input.value = "anthropic/claude-sonnet";
    input.fire("change");
    await flush();
    assert.deepEqual(
      running.page.sent("dirty").map((message) => message.payload.dirty),
      [true],
    );

    buttonByText(running.dom.app, "Undo").fire("click");
    await flush();
    assert.deepEqual(
      running.page.sent("dirty").map((message) => message.payload.dirty),
      [true, false],
    );
  } finally {
    running.done();
  }
});

test("template requirements use exact catalog slugs including backup slots", async () => {
  const { missingTemplateModels } = await import("../../../src/mergecraft/friend/static/pages/hosted-pipeline.js");
  const template = {pipeline: [{chain: [{model: "a/M"}, {model: "b/M"}]}]};
  assert.deepEqual(missingTemplateModels(template, {models: [{slug: "a/M"}, {slug: "b/m"}]}), ["b/M"]);
});
test("duplicate after creates one undoable reviewer and an explicit dependency", async () => {
  const running = await start();
  try {
    const { app } = running.dom;
    app.querySelector('[data-node="reviewer"]').fire("contextmenu");
    await flush();
    buttonByText(app, "Duplicate after").fire("click");
    await flush();
    const effective = running.page.sent("effective").at(-1).payload.pipeline;
    assert.equal(effective[1].after, effective[0].name);
    assert.notEqual(effective[1].name, effective[0].name);
    assert.deepEqual(effective[1].chain, effective[0].chain);
    buttonByText(app, "Undo").fire("click");
    await flush();
    assert.deepEqual(running.page.sent("dirty").map((m) => m.payload.dirty), [true, false]);
  } finally {
    running.done();
  }
});

test("template requirements include models registered in the base document", async () => {
  const { missingTemplateModels, catalogAvailable } = await import(
    "../../../src/mergecraft/friend/static/pages/hosted-pipeline.js"
  );
  const catalog = { models: [], providers: [{ label: "Acme", models: ["acme/only"] }] };
  const template = { pipeline: [{ chain: [{ model: "acme/only" }] }] };
  assert.equal(catalogAvailable({ catalog }), true);
  assert.deepEqual(missingTemplateModels(template, catalog), []);
});

test("a legacy lens without guidance has an honest fallback for its option", async () => {
  const running = await start();
  try {
    buttonByText(running.dom.app, "Add lens").fire("click");
    await flush();
    const lens = running.dom.app.querySelector('[aria-label="New lens agent lens"]');
    assert.ok(lens);
    const security = lens.children.find((entry) => entry.value === "security");
    assert.equal(security.getAttribute("data-help-id"), "lens.security");
    assert.match(security.getAttribute("title"), /no description/i);
    assert.equal(lens.value, "");
  } finally {
    running.done();
  }
});

test("card menu explains role and ownership restrictions without editing", async () => {
  const running = await start();
  try {
    const { app } = running.dom;
    for (const [id, reason] of [
      ["publish", /fixed stage/i], ["security", /base configuration/i],
      ["verifier", /primary agent/i], ["reviewer", /last my-ci reviewer/i],
    ]) {
      app.querySelector('[data-node="' + id + '"]').fire("contextmenu");
      const menu = app.querySelector(".graph-menu");
      assert.ok(menu, id);
      assert.match(textOf(menu), reason);
      assert.equal(buttonByText(menu, "Duplicate after").disabled === true, id !== "reviewer");
      buttonByText(menu, "Close").fire("click");
    }
    assert.equal(running.page.sent("dirty").length, 0);
  } finally {
    running.done();
  }
});

test("locked agents cannot be changed from the graph menu", async () => {
  const answers = baseAnswers();
  const view = structuredClone(VIEW);
  view.agents[0].locked = true;
  const running = await start({ answers: {
    ...answers, compute: (name, body) => name === "view" ? view : answers.compute(name, body),
  } });
  try {
    const { app } = running.dom;
    app.querySelector('[data-node="reviewer"]').fire("contextmenu");
    const menu = app.querySelector(".graph-menu");
    assert.match(textOf(menu), /Locked by my-ci/);
    for (const action of ["Rename", "Remove", "Insert after", "Duplicate after"]) {
      assert.equal(buttonByText(menu, action).disabled, true, action);
    }
    buttonByText(menu, "Configure").fire("click");
    await flush();
    assert.equal(app.querySelector(".reviewer-form"), null);
  } finally {
    running.done();
  }
});

const prompt = "Set up your first reviewer";
const baseReviewer = { ...VIEW.agents[2], name: "audit" };
const verifier = VIEW.agents[1];

function rosterAnswers(agents, { managed = false, review = true, readOnly = false, failure = false } = {}) {
  const answers = baseAnswers();
  const names = agents.map((item) => item.name);
  return {
    ...answers,
    ready: { ...answers.ready, readOnly },
    load: {
      ...answers.load, pipeline: managed ? [[SLOT]] : [],
      settings: { ...SETTINGS, review },
    },
    effective: {
      ...EFFECTIVE,
      origins: { ...EFFECTIVE.origins, agents: Object.fromEntries(agents.map((a) => [a.name, a.origin])) },
      config: { agents: Object.fromEntries(agents.map((a) =>
        [a.name, { role: a.role, modelChain: a.modelChain.map((m) => m.slug) }])) },
    },
    compute(name, body) {
      if (name !== "view") return answers.compute(name, body);
      if (failure) return { __refuse: { code: "invalid", message: "Unavailable view" } };
      return { ...VIEW, agents, layout: boxes([...names, "my-ci", "trust", "publish"]) };
    },
  };
}

for (const [scenario, agents, options, expected, message] of [
  ["base and verifier", [baseReviewer, verifier], {}, false],
  ["inherited", [{ ...baseReviewer, explicit: false }], {}, false],
  ["fixed", [{ ...baseReviewer, locked: true, origin: "fixed" }], {}, false],
  ["managed", [VIEW.agents[0]], { managed: true }, false],
  ["mixed", [VIEW.agents[0], baseReviewer], { managed: true }, false],
  ["missing key", [{ ...baseReviewer, modelChain: [{ slot: "p0", slug: "a/m", credential: "missing" }] }], {}, false],
  ["empty", [], {}, true],
  ["verifier only", [{ ...verifier, name: "reviewer" }], {}, true, /verifier.*cannot replace a reviewer/i],
  ["review off", [], { review: false }, false, /review is off/i],
  ["read only", [], { readOnly: true }, false],
  ["failed view", [], { failure: true }, false, /roster is unavailable/i],
]) {
  test("effective setup: " + scenario, async () => {
    const running = await start({ answers: rosterAnswers(agents, options) });
    try {
      const content = textOf(running.dom.app);
      assert.equal(content.includes(prompt), expected);
      if (message) assert.match(content, message);
      // M2 keeps the guard active when the host cannot verify the draft.
      assert.equal(running.page.sent("dirty").some((m) => m.payload.dirty), Boolean(options.failure));
    } finally {
      running.done();
    }
  });
}

test("a stale empty view cannot invite setup while a reviewer is pending", async () => {
  const answers = rosterAnswers([]);
  const running = await start({ answers });
  try {
    const { app } = running.dom;
    assert.ok(textOf(app).includes(prompt));
    running.page.withhold();
    buttonByText(app, "+ Reviewer").fire("click");
    await flush();
    const form = app.querySelector(".add-slot");
    for (const [label, value] of [["Label", "Audit"], ["Model", SLOT.model], ["Credential", SLOT.credential]]) {
      const field = form.querySelector('[aria-label="' + label + '"]');
      field.value = value;
    }
    buttonByText(form, "Add reviewer").fire("click");
    await flush();
    running.page.resume();
    assert.equal(running.page.sent("effective").at(-1).payload.pipeline.length, 1);
    app.querySelector('[data-node="trust"]').fire("click");
    await flush();
    const pending = textOf(app);
    for (const msg of running.page.messages().slice(-3).filter((m) => ["dirty", "effective"].includes(m.type))) {
      running.page.deliver({ data: { friend: 1, id: msg.id, ok: true, payload: msg.type === "dirty" ? {} : EFFECTIVE } });
    }
    await flush();
    assert.ok(!pending.includes(prompt));
    assert.match(pending, /checking reviewer roster/i);
  } finally {
    running.done();
  }
});

test("lens setup separates base dependencies from host slots and locked roles", async () => {
  const agents = [VIEW.agents[0], baseReviewer, verifier,
    { ...baseReviewer, name: "policy", origin: "fixed", locked: true }];
  const running = await start({ answers: rosterAnswers(agents, { managed: true }) });
  try {
    const { app } = running.dom;
    buttonByText(app, "Add lens").fire("click");
    await flush();
    const select = app.querySelector('[aria-label="New lens agent runs after"]');
    assert.deepEqual(select.querySelectorAll("option").map((item) => item.value), ["", "audit"]);
    assert.match(textOf(app), /my-ci.*base configuration/i);
    assert.match(textOf(app), /inherits.*default model chain/i);
  } finally {
    running.done();
  }
});

test("an empty lens chain has an actionable explanation", async () => {
  const lens = { ...baseReviewer, lens: "security", modelChain: [] };
  const running = await start({ answers: rosterAnswers([lens]) });
  try {
    const { app } = running.dom;
    app.querySelector('[data-node="audit"]').fire("click");
    await flush();
    assert.match(textOf(app), /no usable model.*assign/i);
  } finally {
    running.done();
  }
});

test("lens inspector distinguishes inherited and assigned models", async () => {
  const lens = { ...baseReviewer, lens: "security" };
  const assigned = { ...lens, name: "audit2" };
  const answers = rosterAnswers([lens, assigned]);
  delete answers.effective.config.agents.audit.modelChain;
  const running = await start({ answers });
  try {
    const { app } = running.dom;
    app.querySelector('[data-node="audit"]').fire("click");
    await flush();
    assert.match(textOf(app), /inherits the default model chain/);
    app.querySelector('[data-node="audit2"]').fire("click");
    await flush();
    assert.match(textOf(app), /configured on its base binding/);
  } finally {
    running.done();
  }
});

test("issues identify the model position and keep the original diagnostic in details", async () => {
  installDom();
  const { issueList } = await import("../../../src/mergecraft/friend/static/widgets.js");
  const path = "agents.reviewer-2.modelChain.1.credential";
  const list = issueList([{severity: "error", code: "missing-credential", path, message: "Add a key"}]);
  assert.match(textOf(list), /Error.*reviewer-2.*Backup 1.*Credential/);
  assert.ok(textOf(list.querySelector("details")).includes(path));
});
