import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

import { installDom, allElements, textOf } from "./dom-stub.js";
import { chainAt, createFakeHost, flush, PAGE_CONTRACT, prepareHostedPage } from "./fake-host.js";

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

const SKIP_SENTENCE =
  "A pull request that only touches these paths is not reviewed. A skip by this rule counts as a pass for 'CI waits for a passing review'.";
const READ_ONLY = "my-ci does not run this repository; nothing can be saved from here";

const SLOT = { label: "Primary", model: "openai/gpt-5", credential: "OPENAI_API_KEY" };

const CATALOG = {
  roles: ["reviewer", "verifier"],
  lenses: [{ id: "security", title: "Security" }, { id: "tests", title: "Tests" }],
  providers: [],
  limits: { agentName: "^[a-z][a-z0-9_-]{0,31}$", timeoutS: { max: 900 } },
  models: [
    { slug: "openai/gpt-5", provider: "openai", freeTier: false },
    { slug: "anthropic/claude-sonnet", provider: "anthropic", freeTier: false },
    { slug: "security/reviewer", provider: "security", freeTier: false },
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
  blockers: [
    {
      code: "provider-not-registered",
      message: "<img src=x onerror=alert(1)> is not a registered provider",
      agent: "reviewer",
      slot: 0,
    },
  ],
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

const ISSUE = {
  severity: "error",
  code: "provider-not-registered",
  path: "agents.reviewer.modelChain.0",
  message: "<img src=x onerror=alert(1)> is not a registered provider",
  source: "my-ci",
};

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
  issues: [ISSUE],
  layout: boxes(["my-ci", "trust", "publish", "reviewer", "verifier", "security", "tests"]),
};

const STAGE_SCHEMAS = {
  "my-ci": {
    stage: "my-ci",
    keys: [],
    schema: {
      type: "object",
      properties: {
        review: { type: "boolean", title: "Run review on pull requests" },
        timeoutSeconds: {
          type: "integer",
          title: "Review timeout (seconds)",
          minimum: 60,
          maximum: 3000,
        },
      },
    },
  },
  trust: {
    stage: "trust",
    keys: ["trust"],
    schema: {
      type: "object",
      properties: {
        trust: {
          type: "object",
          properties: {
            selfReview: { type: "string", enum: ["off", "on"], title: "Self review" },
          },
        },
      },
    },
  },
  publish: {
    stage: "publish",
    keys: ["prApproveEnabled"],
    schema: {
      type: "object",
      properties: {
        prApproveEnabled: { type: "boolean", title: "Approve pull requests" },
      },
    },
  },
};

function answersFor({ pipeline = [[SLOT]], readOnly = false, state, view = VIEW } = {}) {
  const status = state || { refuseParse: null };
  return {
    ready: { contract: PAGE_CONTRACT, theme: "light", repo: "o/r", readOnly },
    load: {
      settings: SETTINGS,
      pipeline,
      revision: "rev-1",
      baseText: BASE_TEXT,
      base: { branch: "main", commit: COMMIT, present: true, error: null },
      secretNames: ["OPENAI_API_KEY"],
    },
    effective: EFFECTIVE,
    compute(name, body) {
      if (name === "check") {
        return { issues: [ISSUE], document: { review: { skipWhenOnly: ["docs/**"] } } };
      }
      if (name === "view") {
        return view;
      }
      if (name === "edit") {
        return { configText: body.configText, diff: "", issues: [], commentWarnings: [] };
      }
      if (name === "route") {
        return { base: [], myCi: [], refused: [] };
      }
      if (name === "stage-schema") {
        return STAGE_SCHEMAS[body.id] || { stage: body.id, keys: [], schema: { type: "object", properties: {} } };
      }
      if (name === "stage-parse") {
        if (status.refuseParse) {
          return { __refuse: { code: "settings", message: status.refuseParse } };
        }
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
    state: status,
  };
}

async function start(options = {}) {
  const answers = answersFor(options);
  const dom = installDom();
  const page = createFakeHost({ origin: ORIGIN, answers, hash: "#/pipeline" });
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
    state: answers.state,
    done() {
      copy.cleanup();
      delete globalThis.window;
    },
  };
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

function inputByAria(root, label) {
  return allElements(root).find(
    (element) =>
      (element.tagName === "INPUT" || element.tagName === "TEXTAREA") &&
      element.getAttribute("aria-label") === label,
  );
}

function computeMessages(page, name) {
  return page
    .messages()
    .filter((message) => message.type === "compute" && message.payload.name === name);
}

test("the stage schema is asked with its id in the compute body", async () => {
  const running = await start();
  try {
    running.dom.app.querySelector('[data-node="my-ci"]').fire("click");
    await flush();
    const asked = computeMessages(running.page, "stage-schema");
    assert.ok(asked.length >= 1);
    assert.deepEqual(asked[0].payload.body, { id: "my-ci" });
  } finally {
    running.done();
  }
});

test("the my-ci panel is drawn from the schema and validates a change with stage-parse", async () => {
  const running = await start();
  try {
    running.dom.app.querySelector('[data-node="my-ci"]').fire("click");
    await flush();
    const field = control(running.dom.app, "Review timeout (seconds)");
    assert.ok(field, "the panel draws the schema's timeout field");
    field.value = "1200";
    field.fire("change");
    await flush();

    const parsed = computeMessages(running.page, "stage-parse");
    assert.ok(parsed.length >= 1);
    assert.equal(parsed.at(-1).payload.body.stage, "my-ci");
    assert.equal(JSON.parse(parsed.at(-1).payload.body.text).timeoutSeconds, 1200);
    const effective = running.page.sent("effective").at(-1);
    assert.equal(effective.payload.settings.timeoutSeconds, 1200);
  } finally {
    running.done();
  }
});

test("a refused parse leaves the draft unchanged and shows the message", async () => {
  const running = await start();
  try {
    running.dom.app.querySelector('[data-node="my-ci"]').fire("click");
    await flush();
    running.state.refuseParse = "timeoutSeconds: this value is not accepted";
    const before = running.page.sent("effective").length;
    const field = control(running.dom.app, "Review timeout (seconds)");
    field.value = "900";
    field.fire("change");
    await flush();

    assert.equal(running.page.sent("effective").length, before);
    assert.ok(textOf(running.dom.app).includes("timeoutSeconds: this value is not accepted"));
  } finally {
    running.done();
  }
});

test("skip paths show the globs and the pass sentence, and a change sends skipPaths.set", async () => {
  const running = await start();
  try {
    running.dom.app.querySelector('[data-node="my-ci"]').fire("click");
    await flush();
    const text = textOf(running.dom.app);
    assert.ok(text.includes("docs/**"), text);
    assert.ok(text.includes("A pull request that only touches these paths is not reviewed."));
    assert.ok(text.includes("counts as a pass for 'CI waits for a passing review'"));

    const area = allElements(running.dom.app).find(
      (element) => element.tagName === "TEXTAREA" && String(element.value).includes("docs/**"),
    );
    assert.ok(area, "the skip paths are a list field");
    area.value = "docs/**\nlegacy/**";
    area.fire("change");
    await flush();

    const edits = computeMessages(running.page, "edit");
    assert.equal(edits.length, 1);
    const operations = edits[0].payload.body.operations;
    assert.ok(operations.some((operation) => operation.kind === "skipPaths.set"));
    assert.ok(!operations.some((operation) => operation.kind === "stage.set"));
    const skip = operations.find((operation) => operation.kind === "skipPaths.set");
    assert.deepEqual(skip.value, ["docs/**", "legacy/**"]);
  } finally {
    running.done();
  }
});

test("the fixed list shows each key, value and reason as text", async () => {
  const running = await start();
  try {
    running.dom.app.querySelector('[data-node="my-ci"]').fire("click");
    await flush();
    const text = textOf(running.dom.app);
    for (const value of ["push", "disabled", "my-ci reviews never push", "prApproveEnabled", "my-ci never approves a pull request"]) {
      assert.ok(text.includes(value), value);
    }
  } finally {
    running.done();
  }
});

test("blockers are listed in my-ci's words as text and markup stays text", async () => {
  const running = await start();
  try {
    running.dom.app.querySelector('[data-node="reviewer"]').fire("click");
    await flush();
    const text = textOf(running.dom.app);
    assert.ok(text.includes("<img src=x onerror=alert(1)>"), text);
    const images = allElements(running.dom.app).filter((element) => element.tagName === "IMG");
    assert.deepEqual(images, []);
  } finally {
    running.done();
  }
});

test("the add buttons are disabled at sixteen reviewers", async () => {
  const pipeline = Array.from({ length: 16 }, () => [{ ...SLOT }]);
  const running = await start({ pipeline });
  try {
    const add = buttonByText(running.dom.app, "+ Reviewer");
    assert.ok(add, "the toolbar draws + Reviewer");
    assert.equal(add.disabled, true);
    assert.ok(String(add.getAttribute("title") || "").length > 0);
  } finally {
    running.done();
  }
});

test("the add backup button is disabled at three slots", async () => {
  const pipeline = [[{ ...SLOT }, { ...SLOT }, { ...SLOT }]];
  const running = await start({ pipeline });
  try {
    running.dom.app.querySelector('[data-node="reviewer"]').fire("click");
    await flush();
    const add = buttonByText(running.dom.app, "Add backup");
    assert.ok(add, "the reviewer form draws Add backup");
    assert.equal(add.disabled, true);
    assert.ok(String(add.getAttribute("title") || "").length > 0);
  } finally {
    running.done();
  }
});

test("a slot is logged only when label, model and credential are all filled", async () => {
  const running = await start();
  try {
    buttonByText(running.dom.app, "+ Reviewer").fire("click");
    await flush();
    const label = inputByAria(running.dom.app, "Label");
    const model = inputByAria(running.dom.app, "Model");
    const credential = inputByAria(running.dom.app, "Credential");
    assert.ok(label && model && credential, "the add form names its three fields");

    const add = allElements(running.dom.app).find(
      (element) => element.tagName === "BUTTON" && /^Add reviewer$/i.test(textOf(element)),
    );
    assert.ok(add, "the add form has its confirm button");
    for (const [input, value] of [
      [label, ""],
      [model, ""],
      [credential, ""],
    ]) {
      input.value = value;
      input.fire("change");
    }
    const before = running.page.sent("effective").length;
    add.fire("click");
    await flush();
    assert.equal(running.page.sent("effective").length, before);

    label.value = "Security";
    model.value = "security/reviewer";
    credential.value = "SECURITY_API_KEY";
    for (const input of [label, model, credential]) {
      input.fire("change");
    }
    add.fire("click");
    await flush();
    const effective = running.page.sent("effective").at(-1);
    assert.equal(effective.payload.pipeline.length, 2);
    assert.deepEqual(chainAt(effective.payload.pipeline, 1), [
      { label: "Security", model: "security/reviewer", credential: "SECURITY_API_KEY" },
    ]);
  } finally {
    running.done();
  }
});

test("Manage in my-ci states that plain base reviewers are replaced", async () => {
  const running = await start();
  try {
    running.dom.app.querySelector('[data-node="security"]').fire("click");
    await flush();
    const manage = buttonByText(running.dom.app, "Manage in my-ci");
    assert.ok(manage, "a base plain reviewer offers Manage in my-ci");
    manage.fire("click");
    await flush();
    assert.ok(textOf(running.dom.app).includes("will then replace all plain base reviewers"));
  } finally {
    running.done();
  }
});

test("a stage form change sends stage.set", async () => {
  const running = await start();
  try {
    running.dom.app.querySelector('[data-node="trust"]').fire("click");
    await flush();
    const field = control(running.dom.app, "Self review");
    assert.ok(field, "the trust stage form is drawn from the schema");
    field.value = "on";
    field.fire("change");
    await flush();
    const edits = computeMessages(running.page, "edit");
    assert.equal(edits.length, 1);
    assert.deepEqual(edits[0].payload.body.operations, [
      { kind: "stage.set", path: "trust.selfReview", value: "on" },
    ]);
  } finally {
    running.done();
  }
});

test("a fixed key's control is disabled with its reason and sends nothing", async () => {
  const running = await start();
  try {
    running.dom.app.querySelector('[data-node="publish"]').fire("click");
    await flush();
    const field = control(running.dom.app, "Approve pull requests");
    assert.ok(field, "the publish form draws the fixed key");
    assert.equal(field.disabled, true);
    assert.ok(textOf(running.dom.app).includes("my-ci never approves a pull request"));
    const before = computeMessages(running.page, "edit").length;
    field.checked = true;
    field.fire("change");
    await flush();
    assert.equal(computeMessages(running.page, "edit").length, before);
  } finally {
    running.done();
  }
});

test("with readOnly the page has no save or Set key control and says why", async () => {
  const running = await start({ readOnly: true });
  try {
    const text = textOf(running.dom.app);
    assert.ok(text.includes(READ_ONLY), text);
    assert.equal(buttonByText(running.dom.app, "Review and save"), undefined);
    assert.equal(buttonByText(running.dom.app, "Set key"), undefined);
    assert.equal(running.page.sent("save-my-ci").length, 0);
    assert.equal(running.page.sent("save-base").length, 0);
    assert.equal(running.page.sent("set-key").length, 0);
  } finally {
    running.done();
  }
});

/** Return the recorded body of one contract document under tests/friend/hosted. */
function recordedBody(name) {
  const url = new URL(`../hosted/contract/compute/${name}.json`, import.meta.url);
  return JSON.parse(readFileSync(url, "utf8")).body;
}

async function pageModule() {
  const copy = prepareHostedPage({ origin: ORIGIN });
  try {
    return await copy.import("pages/hosted-pipeline.js");
  } finally {
    copy.cleanup();
  }
}

function nodeLines(root) {
  return root.querySelectorAll(".node-line").map(textOf);
}

test("a my-ci reviewer named security is edited by name in a reordered pipeline", async () => {
  const securityPipeline = [
    {
      name: "security",
      label: "Security",
      after: null,
      lens: "security",
      required: true,
      timeoutSeconds: null,
      chain: [{ label: "Primary", model: "anthropic/claude-sonnet", credential: "ANTHROPIC_API_KEY" }],
    },
    {
      name: "reviewer",
      label: "Primary",
      after: null,
      lens: null,
      required: true,
      timeoutSeconds: null,
      chain: [{ ...SLOT }],
    },
  ];
  const securityView = {
    ...VIEW,
    agents: [
      {
        name: "security",
        role: "reviewer",
        lens: "security",
        after: null,
        level: 0,
        required: true,
        explicit: true,
        origin: "my-ci",
        locked: false,
        modelChain: [
          { slot: "p0", slug: "anthropic/claude-sonnet", provider: "anthropic", credential: "stored" },
        ],
      },
      {
        name: "reviewer",
        role: "reviewer",
        lens: null,
        after: null,
        level: 0,
        required: true,
        explicit: true,
        origin: "my-ci",
        locked: false,
        modelChain: [
          { slot: "p0", slug: "openai/gpt-5", provider: "openai", credential: "stored" },
        ],
      },
      VIEW.agents.find((agent) => agent.name === "verifier"),
    ],
    issues: [],
    layout: boxes(["security", "reviewer", "verifier"]),
  };
  const running = await start({ pipeline: securityPipeline, view: securityView });
  try {
    running.dom.app.querySelector('[data-node="security"]').fire("click");
    await flush();
    const inspector = running.dom.app.querySelector(".inspector-pane");
    const model = allElements(inspector).find(
      (element) =>
        (element.tagName === "INPUT" || element.tagName === "SELECT") &&
        element.value === "anthropic/claude-sonnet",
    );
    assert.ok(model, textOf(inspector));
    model.value = "anthropic/claude-haiku";
    model.fire("change");
    await flush();

    const effective = running.page.sent("effective").at(-1);
    assert.equal(effective.payload.pipeline[0].name, "security");
    assert.equal(effective.payload.pipeline[0].chain[0].model, "anthropic/claude-haiku");
    assert.equal(effective.payload.pipeline[1].chain[0].model, "openai/gpt-5");

    const inspectorAfter = running.dom.app.querySelector(".inspector-pane");
    const required = control(inspectorAfter, "Required");
    assert.ok(required, "the security reviewer draws its own controls");
    required.checked = false;
    required.fire("change");
    await flush();
    const edited = running.page.sent("effective").at(-1);
    assert.equal(edited.payload.pipeline[0].required, false);
    assert.equal(edited.payload.pipeline[1].required, true);
  } finally {
    running.done();
  }
});

test("a contract 1 chain reviewer draws its models and adds a backup after them", async () => {
  installDom();
  const { renderReviewerForm } = await import(
    "../../../src/mergecraft/friend/static/my-ci.js"
  );
  const calls = [];
  const handlers = {
    schema: () => Promise.resolve({ schema: { properties: {} } }),
    setSetting: () => {},
    setSkipPaths: () => {},
    setKey: () => {},
    setSlot: (name, index, slot) => calls.push(["setSlot", name, index, slot]),
    moveSlot: () => {},
    removeSlot: () => {},
    addBackup: (name) => calls.push(["addBackup", name]),
    addBackupSlot: (name, index, slot) => calls.push(["addBackupSlot", name, index, slot]),
    moveReviewer: () => {},
    removeReviewer: () => {},
    setReviewer: (index, key, value) => calls.push(["setReviewer", index, key, value]),
  };
  const agent = {
    name: "reviewer",
    modelChain: [
      { slot: "p0", slug: "openai/gpt-5", provider: "openai", credential: "stored" },
    ],
  };
  const state = {
    draft: { pipeline: [[SLOT]], settings: {}, baseText: "" },
    effective: EFFECTIVE,
    catalog: null,
    secretNames: [],
    readOnly: false,
    addingBackup: null,
  };
  const section = renderReviewerForm(agent, state, handlers);
  const rows = allElements(section).filter((element) =>
    String(element.className).includes("slot-row"),
  );
  assert.equal(rows.length, 1, "the chain's one model is drawn");
  const model = allElements(section).find(
    (element) =>
      (element.tagName === "INPUT" || element.tagName === "SELECT") &&
      element.value === "openai/gpt-5",
  );
  assert.ok(model, "the chain's model is editable");
  assert.equal(control(section, "Runs after"), null, "no contract 2 controls");

  buttonByText(section, "Add backup").fire("click");
  assert.deepEqual(calls.find((call) => call[0] === "addBackup"), ["addBackup", "reviewer"]);

  state.addingBackup = "reviewer";
  const withForm = renderReviewerForm(agent, state, handlers);
  const backup = allElements(withForm).find((element) =>
    String(element.className).includes("add-slot"),
  );
  assert.ok(backup, "the backup form is drawn");
  inputByAria(backup, "Label").value = "Backup";
  inputByAria(backup, "Model").value = "anthropic/claude-sonnet";
  inputByAria(backup, "Credential").value = "TEAM_B_API_KEY";
  buttonByText(backup, "Add backup model").fire("click");
  const added = calls.find((call) => call[0] === "addBackupSlot");
  assert.ok(added, "the backup slot was requested");
  assert.equal(added[2], 1, "it is appended after the chain, not over the primary");
  assert.equal(added[3].model, "anthropic/claude-sonnet");
});

test("a reviewer the view names but the draft does not is drawn as a notice, not as another reviewer's form", async () => {
  const staleView = {
    ...VIEW,
    agents: [
      {
        name: "reviewer-2",
        role: "reviewer",
        lens: null,
        after: null,
        level: 0,
        required: true,
        explicit: true,
        origin: "my-ci",
        locked: false,
        modelChain: [
          { slot: "p0", slug: "openai/gpt-5", provider: "openai", credential: "stored" },
        ],
      },
      VIEW.agents.find((agent) => agent.name === "verifier"),
    ],
    issues: [],
    layout: boxes(["reviewer-2", "verifier"]),
  };
  const running = await start({ pipeline: [[SLOT]], view: staleView });
  try {
    // The view names reviewer-2 (my-ci's stored pipeline); the draft only has reviewer.
    running.dom.app.querySelector('[data-node="reviewer-2"]').fire("click");
    await flush();
    const inspector = running.dom.app.querySelector(".inspector-pane");
    const text = textOf(inspector);
    assert.ok(text.includes("not in the draft pipeline"), text);
    const model = allElements(inspector).find(
      (element) => element.tagName === "INPUT" || element.tagName === "SELECT",
    );
    assert.equal(model, undefined, "no control edits another reviewer's chain");
  } finally {
    running.done();
  }
});

test("the graph names the key a my-ci chain entry is missing from the draft slot", async () => {
  const view = recordedBody("view-two-my-ci-reviewers.answer");
  const pipeline = recordedBody("view-two-my-ci-reviewers.request").pipeline;
  const running = await start({ pipeline, view });
  try {
    const node = running.dom.app.querySelector('[data-node="reviewer-2"]');
    assert.ok(node, textOf(running.dom.app));
    const lines = nodeLines(running.dom.app);
    assert.ok(
      lines.every((line) => !/^key missing:\s*$/.test(line)),
      lines.join(" | "),
    );
    assert.ok(lines.includes("key missing: ANTHROPIC_API_KEY"), lines.join(" | "));
    assert.ok(lines.includes("key missing: TEAM_B_API_KEY"), lines.join(" | "));
    assert.ok(
      String(node.getAttribute("aria-label")).includes("key missing: TEAM_B_API_KEY"),
      String(node.getAttribute("aria-label")),
    );
  } finally {
    running.done();
  }
});

test("withCredentialNames names the missing key from the draft slot and leaves the other agents alone", async () => {
  const view = recordedBody("view-two-my-ci-reviewers.answer");
  const pipeline = recordedBody("view-two-my-ci-reviewers.request").pipeline;
  const { withCredentialNames } = await pageModule();
  const filled = withCredentialNames(view, pipeline);
  const reviewer = filled.agents.find((agent) => agent.name === "reviewer-2");
  assert.deepEqual(
    reviewer.modelChain.map((entry) => entry.credentialName),
    ["ANTHROPIC_API_KEY", "TEAM_B_API_KEY"],
  );
  for (const name of ["reviewer", "verifier"]) {
    assert.deepEqual(
      filled.agents.find((agent) => agent.name === name),
      view.agents.find((agent) => agent.name === name),
    );
  }
});

test("withCredentialNames keeps a name the view already carries and does not mutate its input", async () => {
  const view = recordedBody("view-two-my-ci-reviewers.answer");
  const pipeline = recordedBody("view-two-my-ci-reviewers.request").pipeline;
  view.agents.find((agent) => agent.name === "reviewer-2").modelChain[0].credentialName =
    "RECORDED_NAME";
  const before = JSON.parse(JSON.stringify(view));
  const { withCredentialNames } = await pageModule();
  const filled = withCredentialNames(view, pipeline);
  assert.notEqual(filled, view);
  assert.notEqual(filled.agents, view.agents);
  const chain = filled.agents.find((agent) => agent.name === "reviewer-2").modelChain;
  assert.equal(chain[0].credentialName, "RECORDED_NAME");
  assert.equal(chain[1].credentialName, "TEAM_B_API_KEY");
  assert.deepEqual(view, before);
});
