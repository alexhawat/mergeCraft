import test from "node:test";
import assert from "node:assert/strict";

import { installDom, allElements, textOf } from "./dom-stub.js";
import { createFakeHost, flush, PAGE_CONTRACT, prepareHostedPage, slotAt } from "./fake-host.js";

const ORIGIN = "http://localhost:8787";
const COMMIT = "abcdef1234567890abcdef1234567890abcdef12";
const OTHER_COMMIT = "1234567890abcdef1234567890abcdef12345678";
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
const EDITED_TEXT = BASE_TEXT.replace("{role: verifier}", "{role: verifier, required: true}");
const MY_CI_EFFECT = "takes effect at the next run or retry; queued runs keep their settings";
const BASE_EFFECT = "takes effect after the pull request merges, because my-ci reads the base branch";
const READ_ONLY = "my-ci does not run this repository; nothing can be saved from here";
const LEAK_MARKER = "sk-test-DO-NOT-LEAK-7f3a";

const SLOT = { label: "Primary", model: "openai/gpt-5", credential: "OPENAI_API_KEY" };
const MISSING_SLOT = { label: "Primary", model: "openai/gpt-5", credential: "TEAM_B_API_KEY" };

const CATALOG = {
  roles: ["reviewer", "verifier"],
  lenses: [{ id: "tests", title: "Tests" }],
  providers: [],
  limits: { agentName: "^[a-z][a-z0-9_-]{0,31}$", timeoutS: { max: 900 } },
  models: [
    { slug: "openai/gpt-5", provider: "openai", freeTier: false },
    { slug: "anthropic/claude-sonnet", provider: "anthropic", freeTier: false },
  ],
  templates: [
    {
      id: "two-reviewers",
      title: "Two reviewers in parallel",
      summary: "Two reviewers read the same diff at once.",
      shape: ["reviewer", "reviewer", "verifier"],
      pipeline: [
        {
          name: "reviewer",
          label: "Primary",
          after: null,
          lens: null,
          required: true,
          timeoutSeconds: null,
          chain: [{ label: "Primary", model: "openai/gpt-5", credential: "" }],
        },
        {
          name: "reviewer-2",
          label: "Primary",
          after: null,
          lens: null,
          required: true,
          timeoutSeconds: null,
          chain: [{ label: "Primary", model: "anthropic/claude-sonnet", credential: "" }],
        },
      ],
      notes: ["the verifier stays as the base config has it"],
    },
  ],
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
    keys: { push: "fixed" },
  },
  fixed: [{ key: "push", value: "disabled", reason: "my-ci reviews never push" }],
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
  ],
  agents: [
    {
      name: "reviewer", role: "reviewer", lens: null, after: null, level: 0, required: false, explicit: true,
      origin: "my-ci", locked: false,
      modelChain: [{ slot: "p0", slug: "openai/gpt-5", provider: "openai", credential: "stored", credentialName: "OPENAI_API_KEY" }],
    },
    {
      name: "verifier", role: "verifier", lens: null, after: null, level: 1, required: false, explicit: true,
      origin: "base", locked: false,
      modelChain: [{ slot: "p0", slug: "anthropic/claude-sonnet", provider: "anthropic", credential: "not-applicable" }],
    },
    {
      name: "security", role: "reviewer", lens: null, after: null, level: 1, required: false, explicit: true,
      origin: "base", locked: false,
      modelChain: [{ slot: "p0", slug: "openai/gpt-5", provider: "openai", credential: "not-applicable" }],
    },
    {
      name: "tests", role: "reviewer", lens: "tests", after: null, level: 2, required: false, explicit: true,
      origin: "base", locked: false,
      modelChain: [{ slot: "p0", slug: "anthropic/claude-sonnet", provider: "anthropic", credential: "not-applicable" }],
    },
  ],
  issues: [
    {
      severity: "error",
      code: "provider-not-registered",
      path: "agents.reviewer.modelChain.0",
      message: `host text ${LEAK_MARKER}`,
      source: "my-ci",
    },
  ],
  layout: boxes(["my-ci", "trust", "reviewer", "verifier", "security", "tests"]),
};

function answersFor({ pipeline = [[SLOT]], readOnly = false, state, load } = {}) {
  const status = state || {};
  let editCalls = 0;
  const loadAnswer =
    load ||
    (() => ({
      settings: SETTINGS,
      pipeline,
      revision: "rev-1",
      baseText: BASE_TEXT,
      base: { branch: "main", commit: COMMIT, present: true, error: null },
      secretNames: ["OPENAI_API_KEY"],
    }));
  return {
    ready: { contract: PAGE_CONTRACT, theme: "light", repo: "o/r", readOnly },
    load: loadAnswer,
    effective: EFFECTIVE,
    compute(name, body) {
      if (name === "check") {
        return { issues: status.checkIssues || [], document: {} };
      }
      if (name === "catalog") {
        return CATALOG;
      }
      if (name === "view") {
        return VIEW;
      }
      if (name === "edit") {
        editCalls += 1;
        return {
          configText:
            editCalls > 1 && status.editText !== undefined ? status.editText :
              status.diff === "" ? body.configText : EDITED_TEXT,
          diff: status.diff ?? "--- a/.mergecraft/config.yaml\n+++ b/.mergecraft/config.yaml\n@@ -1 +1 @@\n-old\n+DIFF-SENTINEL\n",
          issues: status.editIssues || [],
          commentWarnings: [],
        };
      }
      if (name === "route") {
        return { base: [], myCi: [], refused: status.routeRefused || [] };
      }
      if (name === "stage-schema") {
        const properties = status.properties || {};
        return { stage: body.id, keys: [], schema: { type: "object", properties } };
      }
      if (name === "plan") {
        return status.plan;
      }
      if (name === "stage-parse") {
        if (status.parseRefusal) {
          return { __refuse: status.parseRefusal };
        }
        return { value: JSON.parse(body.text) };
      }
      return {};
    },
    ...(status.refuse ? { refuse: status.refuse } : {}),
    ...(status.answers || {}),
  };
}

async function start(options = {}) {
  const answers = answersFor(options);
  const dom = installDom();
  const page = createFakeHost({ origin: ORIGIN, answers, hash: options.hash || "#/pipeline" });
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
    state: answers,
    done() {
      copy.cleanup();
      delete globalThis.window;
    },
  };
}

function all(root, tag) {
  return allElements(root).filter((element) => element.tagName === tag);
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

function saveButton(root, needle) {
  return allElements(root).find(
    (element) =>
      (element.tagName === "BUTTON" || element.tagName === "A") &&
      textOf(element).toLowerCase().includes(needle.toLowerCase()),
  );
}

async function makeEdits(running) {
  running.dom.app.querySelector('[data-node="reviewer"]').fire("click");
  await flush();
  const model = allElements(running.dom.app).find(
    (element) =>
      (element.tagName === "INPUT" || element.tagName === "SELECT") &&
      element.value === "openai/gpt-5",
  );
  model.value = "anthropic/claude-sonnet";
  model.fire("change");
  await flush();

  running.dom.app.querySelector('[data-node="verifier"]').fire("click");
  await flush();
  const required = control(running.dom.app, "Required");
  required.checked = true;
  required.fire("change");
  await flush();
}

async function goToSave(running) {
  running.page.location.hash = "#/save";
  await flush();
}

function computeMessages(page, name) {
  return page
    .messages()
    .filter((message) => message.type === "compute" && message.payload.name === name);
}

test("only the groups with changes are drawn and both effect sentences are present", async () => {
  const running = await start();
  try {
    await makeEdits(running);
    await goToSave(running);
    const text = textOf(running.dom.app);
    assert.match(text, /Changes to my-ci/);
    assert.match(text, /Base configuration pull request/);
    assert.doesNotMatch(text, /Saved in my-ci/);
    assert.ok(text.includes(MY_CI_EFFECT), text);
    assert.ok(text.includes(BASE_EFFECT), text);
    assert.ok(saveButton(running.dom.app, "my-ci"));
    assert.ok(saveButton(running.dom.app, "pull request"));
  } finally {
    running.done();
  }
});

test("a my-ci-only draft draws no base pull-request group", async () => {
  const running = await start();
  try {
    running.dom.app.querySelector('[data-node="reviewer"]').fire("click");
    await flush();
    const model = allElements(running.dom.app).find(
      (element) =>
        (element.tagName === "INPUT" || element.tagName === "SELECT") &&
        element.value === "openai/gpt-5",
    );
    model.value = "anthropic/claude-sonnet";
    model.fire("change");
    await flush();
    await goToSave(running);
    assert.ok(saveButton(running.dom.app, "my-ci"));
    assert.equal(saveButton(running.dom.app, "pull request"), undefined);
  } finally {
    running.done();
  }
});

test("route receives the whole log and the last origins", async () => {
  const running = await start();
  try {
    await makeEdits(running);
    await goToSave(running);
    const routes = computeMessages(running.page, "route");
    assert.equal(routes.length, 1);
    const operations = routes[0].payload.body.operations;
    assert.ok(operations.some((operation) => operation.kind === "slot.set"));
    assert.ok(operations.some((operation) => operation.kind === "agent.set"));
    assert.deepEqual(routes[0].payload.body.origins, EFFECTIVE.origins);
  } finally {
    running.done();
  }
});

test("save-my-ci carries revision, settings, pipeline and summary", async () => {
  const running = await start();
  try {
    await makeEdits(running);
    await goToSave(running);
    running.page.withhold();
    saveButton(running.dom.app, "my-ci").fire("click");
    await flush();
    const sent = running.page.sent("save-my-ci").at(-1);
    assert.deepEqual(Object.keys(sent.payload).sort(), ["pipeline", "revision", "settings", "summary"]);
    assert.equal(sent.payload.revision, "rev-1");
    assert.deepEqual(sent.payload.settings, SETTINGS);
    assert.equal(slotAt(sent.payload.pipeline, 0, 0).model, "anthropic/claude-sonnet");
    assert.ok(Array.isArray(sent.payload.summary));
    assert.ok(sent.payload.summary.join(" ").toLowerCase().includes("reviewer"));
    assert.ok(sent.payload.summary.every((line) => line.length <= 200));
    assert.ok(sent.payload.summary.length <= 50);
  } finally {
    running.done();
  }
});

test("save-base carries exactly baseCommit, configText and summary, and the diff stays in the page", async () => {
  const running = await start();
  try {
    await makeEdits(running);
    await goToSave(running);
    assert.ok(textOf(running.dom.app).includes("DIFF-SENTINEL"));
    running.page.withhold();
    saveButton(running.dom.app, "pull request").fire("click");
    await flush();
    const sent = running.page.sent("save-base").at(-1);
    assert.deepEqual(Object.keys(sent.payload).sort(), ["baseCommit", "configText", "summary"]);
    assert.equal(sent.payload.baseCommit, COMMIT);
    assert.equal(sent.payload.configText, EDITED_TEXT);
    assert.ok(Array.isArray(sent.payload.summary));
    assert.ok(!JSON.stringify(running.page.messages()).includes("DIFF-SENTINEL"));
  } finally {
    running.done();
  }
});

test("a refused route entry blocks both saves and is shown", async () => {
  const running = await start({
    state: { routeRefused: [{ operation: { kind: "agent.set" }, reason: "agent.set edits an item fixed by my-ci" }] },
  });
  try {
    await makeEdits(running);
    await goToSave(running);
    assert.ok(textOf(running.dom.app).includes("agent.set edits an item fixed by my-ci"));
    const myCi = saveButton(running.dom.app, "my-ci");
    const base = saveButton(running.dom.app, "pull request");
    assert.equal(myCi.disabled, true);
    assert.equal(base.disabled, true);
  } finally {
    running.done();
  }
});

test("a base error issue disables save-base with its message", async () => {
  const running = await start({
    state: {
      editIssues: [
        { severity: "error", code: "settings", path: "agents.verifier", message: "the base config has an error", fix: null },
      ],
    },
  });
  try {
    await makeEdits(running);
    await goToSave(running);
    const base = saveButton(running.dom.app, "pull request");
    assert.equal(base.disabled, true);
    assert.ok(textOf(running.dom.app).includes("the base config has an error"));
  } finally {
    running.done();
  }
});

test("a text that cannot be reproduced blocks the base group", async () => {
  const running = await start({ state: { editText: "something else entirely\n" } });
  try {
    await makeEdits(running);
    await goToSave(running);
    const base = saveButton(running.dom.app, "pull request");
    assert.equal(base.disabled, true);
    assert.ok(textOf(running.dom.app).includes("the base changes could not be reproduced"));
  } finally {
    running.done();
  }
});

test("each missing key has one Set key button and set-key carries only the name", async () => {
  const running = await start({ pipeline: [[MISSING_SLOT]] });
  try {
    await makeEdits(running);
    await goToSave(running);
    const text = textOf(running.dom.app);
    assert.ok(text.includes("TEAM_B_API_KEY"), text);
    const setKey = allElements(running.dom.app).filter(
      (element) => element.tagName === "BUTTON" && textOf(element) === "Set key",
    );
    assert.ok(setKey.length >= 1);
    setKey[0].fire("click");
    await flush();
    const sent = running.page.sent("set-key");
    assert.equal(sent.length, 1);
    assert.deepEqual(sent[0].payload, { name: "TEAM_B_API_KEY" });
  } finally {
    running.done();
  }
});

test("a stored key is not listed as missing and only the missing key has a Set key button", async () => {
  const running = await start({ pipeline: [[{ ...SLOT }, { ...MISSING_SLOT }]] });
  try {
    await goToSave(running);
    const text = textOf(running.dom.app);
    assert.ok(text.includes("TEAM_B_API_KEY"), text);
    assert.ok(!text.includes("OPENAI_API_KEY"), text);
    const setKey = allElements(running.dom.app).filter(
      (element) => element.tagName === "BUTTON" && textOf(element) === "Set key",
    );
    assert.equal(setKey.length, 1);
  } finally {
    running.done();
  }
});

test("a my-ci edit that is changed back clears dirty and draws no my-ci group", async () => {
  const running = await start();
  try {
    running.dom.app.querySelector('[data-node="reviewer"]').fire("click");
    await flush();
    const model = allElements(running.dom.app).find(
      (element) =>
        (element.tagName === "INPUT" || element.tagName === "SELECT") &&
        element.value === "openai/gpt-5",
    );
    model.value = "anthropic/claude-sonnet";
    model.fire("change");
    await flush();
    const modelBack = allElements(running.dom.app).find(
      (element) =>
        (element.tagName === "INPUT" || element.tagName === "SELECT") &&
        element.value === "anthropic/claude-sonnet",
    );
    modelBack.value = "openai/gpt-5";
    modelBack.fire("change");
    await flush();
    assert.deepEqual(dirtyFlags(running.page), [true, false]);
    await goToSave(running);
    const text = textOf(running.dom.app);
    assert.ok(!text.includes("Changes to my-ci"), text);
    assert.ok(!text.includes(MY_CI_EFFECT), text);
    assert.equal(buttonByText(running.dom.app, "Save in my-ci"), undefined);
    assert.equal(saveButton(running.dom.app, "my-ci"), undefined);
  } finally {
    running.done();
  }
});

test("no message of any type carries the key-shaped marker", async () => {
  const running = await start();
  try {
    await makeEdits(running);
    await goToSave(running);
    assert.ok(!JSON.stringify(running.page.messages()).includes(LEAK_MARKER));
  } finally {
    running.done();
  }
});

test("cancelled changes nothing", async () => {
  const running = await start({
    state: { refuse: { "save-my-ci": { code: "cancelled", message: "cancelled" } } },
  });
  try {
    await makeEdits(running);
    await goToSave(running);
    const loadsBefore = running.page.sent("load").length;
    saveButton(running.dom.app, "my-ci").fire("click");
    await flush();
    assert.equal(running.page.sent("load").length, loadsBefore);
    assert.ok(saveButton(running.dom.app, "my-ci"));
  } finally {
    running.done();
  }
});

test("stale keeps the draft, names what moved and offers Reload", async () => {
  const running = await start({
    state: { refuse: { "save-my-ci": { code: "stale", message: "stale" } } },
    load: (_payload, call) => ({
      settings: SETTINGS,
      pipeline: [[SLOT]],
      revision: call <= 1 ? "rev-1" : "rev-2",
      baseText: BASE_TEXT,
      base: { branch: "main", commit: COMMIT, present: true, error: null },
      secretNames: ["OPENAI_API_KEY"],
    }),
  });
  try {
    await makeEdits(running);
    await goToSave(running);
    saveButton(running.dom.app, "my-ci").fire("click");
    await flush();
    const text = textOf(running.dom.app);
    assert.ok(text.includes("my-ci's stored settings changed"), text);
    assert.ok(buttonByText(running.dom.app, "Reload"));
  } finally {
    running.done();
  }
});

test("busy keeps the draft and shows the host's message as text", async () => {
  const running = await start({
    state: { refuse: { "save-my-ci": { code: "busy", message: "another write awaits confirmation" } } },
  });
  try {
    await makeEdits(running);
    await goToSave(running);
    saveButton(running.dom.app, "my-ci").fire("click");
    await flush();
    assert.ok(textOf(running.dom.app).includes("another write awaits confirmation"));
    assert.ok(saveButton(running.dom.app, "my-ci"));
  } finally {
    running.done();
  }
});

test("a save answered long after the click is still accepted", async () => {
  const running = await start();
  try {
    await makeEdits(running);
    await goToSave(running);
    const loadsBefore = running.page.sent("load").length;
    running.page.withhold();
    saveButton(running.dom.app, "my-ci").fire("click");
    await flush();
    const save = running.page.sent("save-my-ci").at(-1);
    assert.ok(save, "the save was sent");
    assert.equal(running.page.sent("load").length, loadsBefore);
    running.page.resume();
    running.page.deliver({
      data: { friend: 1, id: save.id, ok: true, payload: { revision: "rev-2" } },
    });
    await flush();
    assert.equal(running.page.sent("load").length, loadsBefore + 1);
  } finally {
    running.done();
  }
});

test("after save-my-ci the page reloads and keeps the base edits", async () => {
  const running = await start();
  try {
    await makeEdits(running);
    await goToSave(running);
    const loadsBefore = running.page.sent("load").length;
    saveButton(running.dom.app, "my-ci").fire("click");
    await flush();
    assert.equal(running.page.sent("load").length, loadsBefore + 1);
    assert.ok(saveButton(running.dom.app, "pull request"));
  } finally {
    running.done();
  }
});

test("after a base pull request the save page no longer offers the base group", async () => {
  const running = await start();
  try {
    await makeEdits(running);
    await goToSave(running);
    assert.ok(saveButton(running.dom.app, "pull request"), "the base group is offered before the save");
    saveButton(running.dom.app, "pull request").fire("click");
    await flush();
    const text = textOf(running.dom.app);
    assert.equal(saveButton(running.dom.app, "pull request"), undefined, text);
    assert.ok(!text.includes("Base configuration pull request"), text);
    assert.ok(!text.includes(BASE_EFFECT), text);
    assert.ok(saveButton(running.dom.app, "my-ci"), text);
  } finally {
    running.done();
  }
});

test("applying a template replaces the pipeline and is logged for a later reload", async () => {
  const running = await start();
  try {
    const original = running.page.sent("effective").at(-1).payload.pipeline;
    assert.ok(!textOf(running.dom.app).includes("Starter templates"));
    allElements(running.dom.app).find((el) => textOf(el) === "Templates").fire("click");
    await flush();
    const template = allElements(running.dom.app).find(
      (element) => element.getAttribute("aria-label") === "Starter template",
    );
    assert.ok(template, "the pipeline page offers the starter templates");
    template.value = "two-reviewers";
    template.fire("change");
    await flush();

    const names = allElements(running.dom.app).filter((element) =>
      String(element.getAttribute("aria-label") || "").startsWith("Credential for"),
    );
    assert.equal(names.length, 2);
    names[0].value = "OPENAI_API_KEY";
    names[0].fire("change");
    await flush();
    names[1] = allElements(running.dom.app).filter((element) =>
      String(element.getAttribute("aria-label") || "").startsWith("Credential for"),
    )[1];
    names[1].value = "TEAM_B_API_KEY";
    names[1].fire("change");
    await flush();

    const apply = allElements(running.dom.app).find(
      (element) => element.tagName === "BUTTON" && textOf(element) === "Apply template",
    );
    assert.ok(apply, "the template entry has its Apply button");
    assert.equal(apply.disabled, false, "every slot has a name");
    apply.fire("click");
    await flush();

    const applied = running.page.sent("effective").at(-1).payload.pipeline;
    assert.equal(applied.length, 2);
    assert.deepEqual(
      applied.map((reviewer) => reviewer.name),
      ["reviewer", "reviewer-2"],
    );
    assert.deepEqual(
      applied.map((reviewer) => reviewer.chain[0].credential),
      ["OPENAI_API_KEY", "TEAM_B_API_KEY"],
    );
    assert.deepEqual(running.page.sent("effective").at(-1).payload.settings, SETTINGS);
    allElements(running.dom.app).find((el) => textOf(el) === "Undo").fire("click");
    await flush();
    assert.deepEqual(running.page.sent("effective").at(-1).payload.pipeline, original);
  } finally {
    running.done();
  }
});

test("an applied template survives a base save", async () => {
  const running = await start();
  try {
    assert.ok(!textOf(running.dom.app).includes("Starter templates"));
    allElements(running.dom.app).find((el) => textOf(el) === "Templates").fire("click");
    await flush();
    const template = allElements(running.dom.app).find(
      (element) => element.getAttribute("aria-label") === "Starter template",
    );
    template.value = "two-reviewers";
    template.fire("change");
    await flush();
    let names = allElements(running.dom.app).filter((element) =>
      String(element.getAttribute("aria-label") || "").startsWith("Credential for"),
    );
    for (const [index, name] of ["OPENAI_API_KEY", "TEAM_B_API_KEY"].entries()) {
      names[index].value = name;
      names[index].fire("change");
      await flush();
      names = allElements(running.dom.app).filter((element) =>
        String(element.getAttribute("aria-label") || "").startsWith("Credential for"),
      );
    }
    allElements(running.dom.app)
      .find((element) => element.tagName === "BUTTON" && textOf(element) === "Apply template")
      .fire("click");
    await flush();

    // One base-owned edit, so the pull-request group exists.
    running.dom.app.querySelector('[data-node="verifier"]').fire("click");
    await flush();
    const required = control(running.dom.app, "Required");
    required.checked = true;
    required.fire("change");
    await flush();

    await goToSave(running);
    const route = computeMessages(running.page, "route").at(-1);
    assert.ok(
      route.payload.body.operations.every((operation) => operation.kind !== "template.apply"),
      "a page-only entry never reaches the host",
    );
    running.page.withhold();
    saveButton(running.dom.app, "pull request").fire("click");
    await flush();
    const sent = running.page.sent("save-base").at(-1);
    assert.ok(sent, "save-base was sent");
    running.page.resume();
    running.page.deliver({
      data: {
        friend: 1,
        id: sent.id,
        ok: true,
        payload: { url: "https://example.invalid/pull/9", number: 9 },
      },
    });
    await flush();

    const after = running.page.sent("effective").at(-1).payload.pipeline;
    assert.equal(after.length, 2, "the template pipeline is still the draft");
    assert.deepEqual(
      after.map((reviewer) => reviewer.chain[0].credential),
      ["OPENAI_API_KEY", "TEAM_B_API_KEY"],
    );
  } finally {
    running.done();
  }
});

test("a later my-ci save does not bring the base edits back", async () => {
  const running = await start();
  try {
    await makeEdits(running);
    await goToSave(running);
    assert.ok(saveButton(running.dom.app, "pull request"), "the base group is offered before the save");
    saveButton(running.dom.app, "pull request").fire("click");
    await flush();
    saveButton(running.dom.app, "my-ci").fire("click");
    await flush();
    const text = textOf(running.dom.app);
    assert.equal(saveButton(running.dom.app, "pull request"), undefined, text);
    assert.ok(!text.includes("Base configuration pull request"), text);
    assert.ok(!text.includes(BASE_EFFECT), text);
    assert.ok(!text.includes("DIFF-SENTINEL"), text);
    assert.equal(saveButton(running.dom.app, "my-ci"), undefined, text);
  } finally {
    running.done();
  }
});

test("a moved default branch is warned about", async () => {
  const running = await start({
    load: (_payload, call) => ({
      settings: SETTINGS,
      pipeline: [[SLOT]],
      revision: "rev-1",
      baseText: BASE_TEXT,
      base: {
        branch: "main",
        commit: call <= 1 ? COMMIT : OTHER_COMMIT,
        present: true,
        error: null,
      },
      secretNames: ["OPENAI_API_KEY"],
    }),
  });
  try {
    await makeEdits(running);
    await goToSave(running);
    saveButton(running.dom.app, "my-ci").fire("click");
    await flush();
    assert.ok(
      textOf(running.dom.app).includes("The default branch has moved since this page read it"),
      textOf(running.dom.app),
    );
  } finally {
    running.done();
  }
});

test("a reload event with a dirty draft shows a banner and does not reload", async () => {
  const running = await start();
  try {
    running.dom.app.querySelector('[data-node="reviewer"]').fire("click");
    await flush();
    const model = allElements(running.dom.app).find(
      (element) =>
        (element.tagName === "INPUT" || element.tagName === "SELECT") &&
        element.value === "openai/gpt-5",
    );
    model.value = "anthropic/claude-sonnet";
    model.fire("change");
    await flush();
    const loadsBefore = running.page.sent("load").length;
    running.page.forge({ data: { friend: 1, type: "reload", payload: {} } });
    await flush();
    assert.equal(running.page.sent("load").length, loadsBefore);
    assert.ok(buttonByText(running.dom.app, "Reload"));
  } finally {
    running.done();
  }
});

test("with readOnly the save page lists the groups without write controls", async () => {
  const running = await start({ readOnly: true });
  try {
    await makeEdits(running);
    await goToSave(running);
    const text = textOf(running.dom.app);
    assert.ok(buttonByText(running.dom.app, "Back to editor"));
    assert.ok(text.includes(READ_ONLY) || text.includes(MY_CI_EFFECT), text);
    assert.equal(saveButton(running.dom.app, "my-ci"), undefined);
    assert.equal(saveButton(running.dom.app, "pull request"), undefined);
    assert.equal(running.page.sent("save-my-ci").length, 0);
    assert.equal(running.page.sent("save-base").length, 0);
  } finally {
    running.done();
  }
});

const PULL = { number: 7, title: "Add a parser", author: "octocat", labels: [] };
const VERIFIER_ROW = {
  agent: "verifier", origin: "base", lens: null, required: false,
  firstModel: "anthropic/claude-sonnet", credential: "not-applicable", runs: "yes",
};
const previewAnswer = (payload) => ({
  skip: null,
  pulls: [PULL],
  pull: payload.pull === null ? null : { author: "octocat", labels: [], bot: false },
});

function dirtyFlags(page) {
  return page.sent("dirty").map((message) => message.payload.dirty);
}

function setKeyButton(root) {
  return allElements(root).find(
    (element) => element.tagName === "BUTTON" && textOf(element) === "Set key",
  );
}

test("a cancelled key entry keeps the draft, its history and the page as they are", async () => {
  const running = await start({
    pipeline: [[MISSING_SLOT]],
    state: { answers: { "set-key": { stored: false } } },
  });
  try {
    await makeEdits(running);
    await goToSave(running);
    const loadsBefore = running.page.sent("load").length;
    setKeyButton(running.dom.app).fire("click");
    await flush();
    assert.equal(running.page.sent("load").length, loadsBefore);
    assert.ok(saveButton(running.dom.app, "my-ci"), textOf(running.dom.app));
    assert.ok(saveButton(running.dom.app, "pull request"), textOf(running.dom.app));
    assert.deepEqual(dirtyFlags(running.page), [true]);
  } finally {
    running.done();
  }
});

test("a stored key refreshes the key names and keeps the draft", async () => {
  let stored = false;
  const running = await start({
    load: () => ({
      settings: SETTINGS,
      pipeline: [[MISSING_SLOT]],
      revision: "rev-1",
      baseText: BASE_TEXT,
      base: { branch: "main", commit: COMMIT, present: true, error: null },
      secretNames: stored ? ["OPENAI_API_KEY", "TEAM_B_API_KEY"] : ["OPENAI_API_KEY"],
    }),
    state: {
      answers: {
        "set-key": () => {
          stored = true;
          return { stored: true };
        },
      },
    },
  });
  try {
    await makeEdits(running);
    await goToSave(running);
    setKeyButton(running.dom.app).fire("click");
    await flush();
    const text = textOf(running.dom.app);
    assert.equal(setKeyButton(running.dom.app), undefined, text);
    assert.ok(text.includes("Key TEAM_B_API_KEY stored."), text);
    assert.ok(saveButton(running.dom.app, "my-ci"), text);
    assert.ok(saveButton(running.dom.app, "pull request"), text);
    assert.ok(!text.includes("changed elsewhere"), text);
  } finally {
    running.done();
  }
});

test("a reload event during the page's own save is not reported as a change elsewhere", async () => {
  let page = null;
  const running = await start({
    state: {
      answers: {
        "save-my-ci": () => {
          page.forge({ data: { friend: 1, type: "reload", payload: {} } });
          return { revision: "rev-2" };
        },
      },
    },
  });
  page = running.page;
  try {
    await makeEdits(running);
    await goToSave(running);
    saveButton(running.dom.app, "my-ci").fire("click");
    await flush();
    const text = textOf(running.dom.app);
    assert.ok(!text.includes("changed elsewhere"), text);
    assert.equal(buttonByText(running.dom.app, "Reload"), undefined);
    assert.ok(text.includes("Saved in my-ci."), text);
  } finally {
    running.done();
  }
});

test("a reload event during a cancelled save is taken once the save has ended", async () => {
  let page = null;
  const running = await start({
    state: {
      answers: {
        "set-key": () => {
          page.forge({ data: { friend: 1, type: "reload", payload: {} } });
          return { stored: false };
        },
      },
    },
    pipeline: [[MISSING_SLOT]],
  });
  page = running.page;
  try {
    await makeEdits(running);
    await goToSave(running);
    setKeyButton(running.dom.app).fire("click");
    await flush();
    assert.ok(buttonByText(running.dom.app, "Reload"), textOf(running.dom.app));
  } finally {
    running.done();
  }
});

test("an opened pull request is named with its number and address", async () => {
  const running = await start();
  try {
    await makeEdits(running);
    await goToSave(running);
    saveButton(running.dom.app, "pull request").fire("click");
    await flush();
    const text = textOf(running.dom.app);
    assert.ok(text.includes("Opened pull request #1: https://example.invalid/pull/1."), text);
  } finally {
    running.done();
  }
});

test("the host is told when nothing is unsaved any more", async () => {
  const running = await start();
  try {
    await makeEdits(running);
    await goToSave(running);
    saveButton(running.dom.app, "my-ci").fire("click");
    await flush();
    assert.equal(dirtyFlags(running.page).at(-1), true, "the base edits are still unsaved");
    saveButton(running.dom.app, "pull request").fire("click");
    await flush();
    assert.equal(dirtyFlags(running.page).at(-1), false);
  } finally {
    running.done();
  }
});

test("Reload tells the host that the edits are gone", async () => {
  const running = await start();
  try {
    await makeEdits(running);
    running.page.forge({ data: { friend: 1, type: "reload", payload: {} } });
    await flush();
    buttonByText(running.dom.app, "Reload").fire("click");
    await flush();
    assert.deepEqual(dirtyFlags(running.page), [true, false]);
  } finally {
    running.done();
  }
});

test("a refused setting keeps the typed value with the reason beside the field", async () => {
  const message = "timeoutSeconds: Input should be less than or equal to 3000";
  const running = await start({
    state: {
      properties: { timeoutSeconds: { type: "integer", title: "Timeout", maximum: 3000 } },
      parseRefusal: { code: "invalid", message },
    },
  });
  try {
    running.dom.app.querySelector('[data-node="my-ci"]').fire("click");
    await flush();
    const field = () =>
      allElements(running.dom.app).find(
        (element) => element.getAttribute("data-field") === "timeoutSeconds",
      );
    const input = field().querySelector("input");
    input.value = "3001";
    input.fire("change");
    await flush();
    assert.equal(field().querySelector("input").value, "3001");
    assert.ok(textOf(field()).includes(message), textOf(field()));
    assert.ok(textOf(field()).includes("The draft keeps 600."), textOf(field()));
    assert.deepEqual(dirtyFlags(running.page), [true], "navigation must protect rejected input");
  } finally {
    running.done();
  }
});

test("only the latest preview selection can supply a plan or expose a retry", async () => {
  const running = await start({
    state: {
      plan: { levels: [], verifier: { ...VERIFIER_ROW, runs: "decided-at-run-time" } },
      answers: {
        preview: (payload) => ({
          ...previewAnswer(payload),
          pulls: [PULL, { ...PULL, number: 8, title: "Later change" }],
        }),
      },
    },
  });
  const { page, dom } = running;
  const pull = () => control(dom.app, "Pull request");
  try {
    await goToSave(running);
    page.withhold();
    pull().value = "7";
    pull().fire("change");
    const first = page.sent("preview").at(-1);
    page.resume();
    pull().value = "8";
    pull().fire("change");
    await flush();
    page.deliver({
      data: {
        friend: 1, id: first.id, ok: true,
        payload: { ...previewAnswer({ pull: 7 }), skip: { code: "review-off", message: "old choice" } },
      },
    });
    await flush();
    assert.equal(pull().value, "8");
    assert.equal(computeMessages(page, "plan").length, 1);
    const text = textOf(dom.app);
    assert.ok(!text.includes("old choice"), text);
    assert.equal(text.split("verifier · Primary anthropic").length, 2);
    assert.match(text, /Conditional/);
    assert.match(text, /estimates unavailable/i);
    assert.equal(page.sent("try").length, 0);
    pull().value = "";
    pull().fire("change");
    await flush();
    assert.equal(dom.app.querySelector(".plan-levels"), null);
    assert.equal(page.sent("try").length, 0);
  } finally {
    running.done();
  }
});

test("preview distinguishes unknown paths from a blocked or empty plan", async () => {
  const skip = { code: "skip-paths-undetermined", message: "Wait for the diff" };
  const running = await start({
    state: {
      plan: { levels: [[{ ...VERIFIER_ROW, agent: "security" }]], verifier: null },
      answers: { preview: (payload) => ({ ...previewAnswer(payload), skip }) },
    },
  });
  try {
    await goToSave(running);
    const select = control(running.dom.app, "Pull request");
    select.value = "7";
    select.fire("change");
    await flush();
    const text = textOf(running.dom.app);
    assert.match(text, /Wait for the diff/);
    assert.doesNotMatch(text, /would not start/);
    running.page.location.hash = "#/pipeline";
    await flush();
    await makeEdits(running);
    await goToSave(running);
    assert.equal(running.dom.app.querySelector(".plan-levels"), null);
    assert.equal(running.page.sent("try").length, 0);
  } finally {
    running.done();
  }
});

test("a missing credential keeps the runner's blocker even without reviewer rows", async () => {
  const skip = { code: "no-review-credential", message: "Add a provider credential" };
  const running = await start({
    state: {
      plan: { levels: [], verifier: null },
      answers: { preview: (payload) => ({ ...previewAnswer(payload), skip }) },
    },
  });
  try {
    await goToSave(running);
    const select = control(running.dom.app, "Pull request");
    select.value = "7";
    select.fire("change");
    await flush();
    const text = textOf(running.dom.app);
    assert.match(text, /Add a provider credential/);
    assert.doesNotMatch(text, /names a reviewer, so there is no order/);
    assert.equal(running.page.sent("try").length, 0);
  } finally {
    running.done();
  }
});

test("resetting a single destination preserves the other group and Undo restores both", async () => {
  const running = await start();
  try {
    await makeEdits(running);
    await goToSave(running);
    const { app } = running.dom;
    buttonByText(app, "Reset base edits").fire("click");
    await flush();
    assert.equal(buttonByText(app, "Open a pull request"), undefined);
    assert.ok(buttonByText(app, "Save in my-ci"));
    running.page.location.hash = "#/pipeline";
    await flush();
    buttonByText(app, "Undo").fire("click");
    await flush();
    await goToSave(running);
    assert.ok(buttonByText(app, "Open a pull request"));
    buttonByText(app, "Reset settings and reviewers").fire("click");
    await flush();
    assert.ok(buttonByText(app, "Open a pull request"));
    assert.equal(buttonByText(app, "Save in my-ci"), undefined);
    assert.equal(running.page.sent("save-base").length, 0);
    assert.equal(running.page.sent("save-my-ci").length, 0);
  } finally {
    running.done();
  }
});

async function previewWith(plan) {
  const running = await start({ state: { plan, answers: { preview: previewAnswer } } });
  await goToSave(running);
  const select = allElements(running.dom.app).find(
    (element) => element.getAttribute("aria-label") === "Pull request",
  );
  select.value = "7";
  select.fire("change");
  await flush();
  return running;
}

test("the preview draws the verifier after the reviewers", async () => {
  const reviewer = { ...VERIFIER_ROW, agent: "reviewer", firstModel: "openai/gpt-5" };
  const running = await previewWith({ levels: [[reviewer]], verifier: VERIFIER_ROW });
  try {
    const text = textOf(running.dom.app);
    assert.ok(text.includes("Verifier, after the reviewers"), text);
    assert.ok(text.indexOf("verifier · Primary anthropic") > text.indexOf("reviewer · Primary openai"), text);
  } finally {
    running.done();
  }
});

test("a preview without a reviewer says so", async () => {
  const running = await previewWith({ levels: [], verifier: null });
  try {
    const text = textOf(running.dom.app);
    assert.ok(text.includes("names a reviewer, so there is no order"), text);
  } finally {
    running.done();
  }
});

test("cancelling guided setup neither edits the roster nor prompts for keys", async () => {
  const running = await start();
  try {
    const click = async (label) => {
      allElements(running.dom.app).find((el) => textOf(el) === label).fire("click");
      await flush();
    };
    const before = running.page.sent("effective").length;
    await click("Templates");
    const select = allElements(running.dom.app).find((el) => el.getAttribute("aria-label") === "Starter template");
    select.value = "two-reviewers";
    select.fire("change");
    await flush();
    await click("Cancel setup");
    assert.equal(running.page.sent("effective").length, before);
    assert.equal(running.page.sent("set-key").length, 0);
    assert.equal(running.page.sent("save-my-ci").length, 0);
    assert.ok(!textOf(running.dom.app).includes("Starter templates"));
  } finally {
    running.done();
  }
});

test("two replies to an earlier save leave the newer edit dirty", async () => {
  const running = await start({
    load: (_payload, count) => ({
      ...answersFor().load(),
      revision: count > 1 ? "rev-2" : "rev-1",
    }),
  });
  try {
    await makeEdits(running);
    await goToSave(running);
    const { page, dom } = running;
    page.withhold();
    saveButton(dom.app, "my-ci").fire("click");
    await flush();
    const save = page.sent("save-my-ci").at(-1);
    page.resume();
    page.location.hash = "#/pipeline";
    await flush();
    dom.app.querySelector('[data-node="reviewer"]').fire("click");
    await flush();
    const custom = control(dom.app, "Other model");
    custom.value = "openai/newer";
    custom.fire("change");
    await flush();
    await goToSave(running);
    const reply = { friend: 1, id: save.id, ok: true, payload: { revision: "rev-2" } };
    page.deliver({ data: reply });
    page.deliver({ data: reply });
    await flush();
    const text = textOf(dom.app);
    assert.ok(text.includes("openai/newer"), text);
    assert.equal(text.split("Saved in my-ci.").length, 2);
    assert.equal(dirtyFlags(page).at(-1), true);
  } finally {
    running.done();
  }
});

test("settings help, invalid draft blocking and stale timeout refusals", async () => {
  const state = {
    properties: {
      timeoutSeconds: { type: "integer", title: "Timeout", maximum: 3000 },
      failureThreshold: { type: "string", enum: ["minor", "major"] },
    },
  };
  const running = await start({ state });
  const { page, dom } = running;
  try {
    await makeEdits(running);
    dom.app.querySelector('[data-node="my-ci"]').fire("click");
    await flush();
    const timeout = () => dom.app.querySelector('[data-field="timeoutSeconds"]').querySelector("input");
    const help = dom.app.querySelector('[data-field="failureThreshold"]').querySelector("details");
    assert.ok(textOf(help).includes("Minor, major and critical findings fail the review."));
    help.open = true;
    help.fire("keydown", { key: "Escape" });
    assert.equal(help.open, false);

    const change = (value) => {
      timeout().value = value;
      timeout().fire("change");
    };
    state.parseRefusal = { code: "invalid", message: "Must be at most 3000 seconds" };
    change("3060");
    await flush();
    assert.equal(timeout().getAttribute("aria-invalid"), "true");
    await goToSave(running);
    assert.equal(saveButton(dom.app, "save in my-ci").disabled, true);
    const back = buttonByText(dom.app, "Back to editor");
    assert.ok(back);
    back.fire("click");
    await flush();
    assert.equal(timeout().getAttribute("aria-invalid"), "true");
    assert.equal(timeout().value, "3060");
    page.withhold();
    change("3070");
    await flush();
    const pending = computeMessages(page, "stage-parse").at(-1);
    page.resume();
    state.parseRefusal = null;
    change("3000");
    await flush();
    page.deliver({ data: { friend: 1, id: pending.id, ok: false,
      error: { code: "invalid", message: "Stale rejection" } } });
    await flush();
    assert.equal(timeout().value, "3000");
    assert.ok(!textOf(dom.app).includes("Stale rejection"));
    await goToSave(running);
    assert.ok(!saveButton(dom.app, "save in my-ci").disabled);
  } finally {
    running.done();
  }
});

for (const pending of [false, true]) {
  const phase = pending ? "pending" : "rejected";
  test(`an acknowledged save preserves a newer ${phase} setting`, async () => {
    const state = {
      properties: { timeoutSeconds: { type: "integer", title: "Timeout", maximum: 3000 } },
      parseRefusal: { code: "invalid", message: "Must be at most 3000 seconds" },
    };
    const running = await start({
      state,
      load: (_payload, count) => ({
        ...answersFor().load(),
        revision: count > 1 ? "rev-2" : "rev-1",
      }),
    });
    const { page, dom } = running;
    try {
      await makeEdits(running);
      await goToSave(running);
      page.withhold();
      saveButton(dom.app, "my-ci").fire("click");
      await flush();
      const save = page.sent("save-my-ci").at(-1);
      page.resume();
      page.location.hash = "#/pipeline";
      await flush();
      dom.app.querySelector('[data-node="my-ci"]').fire("click");
      await flush();
      const field = () => dom.app.querySelector('[data-field="timeoutSeconds"]').querySelector("input");
      if (pending) page.withhold();
      field().value = "3060";
      field().fire("change");
      await flush();
      const parse = computeMessages(page, "stage-parse").at(-1);
      page.resume();
      page.deliver({ data: { friend: 1, id: save.id, ok: true, payload: { revision: "rev-2" } } });
      await flush();
      assert.equal(field().value, "3060");
      if (pending) {
        page.deliver({ data: { friend: 1, id: parse.id, ok: false, error: state.parseRefusal } });
        await flush();
      }
      assert.equal(field().getAttribute("aria-invalid"), "true");
      assert.ok(textOf(dom.app).includes(state.parseRefusal.message));
      await goToSave(running);
      assert.equal(saveButton(dom.app, "pull request").disabled, true);
    } finally {
      running.done();
    }
  });
}

for (const pending of [true, false]) {
  test("reset discards " + (pending ? "pending" : "rejected") + " settings without replay", async () => {
    const running = await start({ state: {
      properties: { timeoutSeconds: { type: "integer", title: "Timeout", maximum: 3000 } },
      parseRefusal: { code: "invalid", message: "Above maximum" },
    } });
    const { page, dom } = running;
    try {
      if (pending) await makeEdits(running);
      dom.app.querySelector('[data-node="my-ci"]').fire("click");
      await flush();
      const field = () => dom.app.querySelector('[data-field="timeoutSeconds"]').querySelector("input");
      if (pending) page.withhold();
      field().value = pending ? "777" : "3060";
      field().fire("change");
      await flush();
      const parse = computeMessages(page, "stage-parse").at(-1);
      page.resume();
      await goToSave(running);
      assert.ok(buttonByText(dom.app, "Back to editor"));
      assert.ok(buttonByText(dom.app, "Review unresolved my-ci settings"));
      buttonByText(dom.app, "Reset settings and reviewers").fire("click");
      await flush();
      if (pending) {
        page.deliver({ data: { friend: 1, id: parse.id, ok: true, payload: {} } });
        await flush();
        assert.equal(buttonByText(dom.app, "Open a pull request").disabled, false);
      } else {
        assert.equal(dirtyFlags(page).at(-1), false);
      }
      assert.equal(buttonByText(dom.app, "Review unresolved my-ci settings"), undefined);
      page.location.hash = "#/pipeline";
      await flush();
      assert.equal(field().value, "600");
    } finally {
      running.done();
    }
  });
}

test("direct review entry can return without a prior history entry or open pulls", async () => {
  const running = await start({
    hash: "#/save",
    state: { answers: { preview: () => ({ pulls: [], pull: null, skip: null }) } },
  });
  try {
    const back = buttonByText(running.dom.app, "Back to editor");
    assert.ok(back);
    back.fire("click");
    await flush();
    assert.ok(buttonByText(running.dom.app, "Undo"));
    assert.equal(running.page.sent("ready").length, 1);
  } finally {
    running.done();
  }
});

test("return while pulls load ignores a late preview response", async () => {
  const running = await start({ state: { answers: { preview: previewAnswer } } });
  const { page, dom } = running;
  try {
    page.withhold();
    await goToSave(running);
    const request = page.sent("preview").at(-1);
    const back = buttonByText(dom.app, "Back to editor");
    page.resume();
    back?.fire("click");
    await flush();
    page.deliver({ data: { friend: 1, id: request.id, ok: true, payload: previewAnswer({ pull: null }) } });
    await flush();
    assert.ok(back);
    assert.ok(buttonByText(dom.app, "Undo"));
    assert.equal(buttonByText(dom.app, "Back to editor"), undefined);
  } finally {
    running.done();
  }
});

test("an empty base diff permits retry despite retained operations", async () => {
  const running = await start({ state: {
    diff: "", answers: { preview: previewAnswer }, plan: { levels: [], verifier: VERIFIER_ROW },
  } });
  const { dom, page } = running;
  try {
    dom.app.querySelector('[data-node="verifier"]').fire("click");
    await flush();
    const required = control(dom.app, "Required");
    required.checked = true;
    required.fire("change");
    await flush();
    await goToSave(running);
    assert.ok(textOf(dom.app).includes("Nothing has changed yet."));
    assert.equal(dirtyFlags(page).at(-1), false);
    assert.equal(buttonByText(dom.app, "Open a pull request"), undefined);
    const pull = control(dom.app, "Pull request");
    pull.value = "7";
    pull.fire("change");
    await flush();
    assert.ok(!buttonByText(dom.app, "Run the saved pipeline on this pull request").disabled);
    assert.equal(page.sent("try").length, 0);
    assert.equal(page.sent("save-base").length, 0);
  } finally {
    running.done();
  }
});

test("a replay mismatch blocks both destinations, including a real my-ci change", async () => {
  const running = await start({ state: { editText: "unexpected YAML" } });
  try {
    await makeEdits(running);
    await goToSave(running);
    assert.equal(saveButton(running.dom.app, "save in my-ci").disabled, true);
    assert.equal(dirtyFlags(running.page).at(-1), true);
  } finally {
    running.done();
  }
});

test("Issues keeps rejected timeout separate from the accepted draft until correction", async () => {
  const state = { properties: {
    timeoutSeconds: { type: "integer", title: "Timeout", maximum: 3000 },
  } };
  const running = await start({ state });
  const { page, dom } = running;
  try {
    dom.app.querySelector('[data-node="my-ci"]').fire("click");
    await flush();
    const change = async (value) => {
      const field = dom.app.querySelector('[data-field="timeoutSeconds"]').querySelector("input");
      field.value = value;
      field.fire("change");
      await flush();
    };
    await change("3000");
    const rejection = "Must be at most 3000 seconds";
    state.parseRefusal = { code: "invalid", message: rejection };
    await change("3060");
    assert.equal(page.sent("effective").at(-1).payload.settings.timeoutSeconds, 3000);
    assert.match(textOf(dom.app.querySelector(".issues")), /Must be at most 3000 seconds.*draft keeps 3000/);
    page.withhold();
    await change("3060");
    const old = computeMessages(page, "stage-parse").at(-1);
    page.resume();
    state.parseRefusal = null;
    await change("600");
    page.deliver({ data: { friend: 1, id: old.id, ok: false,
      error: { code: "invalid", message: rejection } } });
    await flush();
    assert.equal(dirtyFlags(page).at(-1), false);
    assert.doesNotMatch(textOf(dom.app), /Must be at most 3000 seconds/);
  } finally {
    running.done();
  }
});

test("late base computation cannot overwrite a corrected field or clear its guard", async () => {
  const running = await start({ state: { diff: "" } });
  const { dom, page } = running;
  try {
    dom.app.querySelector('[data-node="verifier"]').fire("click");
    await flush();
    const required = control(dom.app, "Required");
    page.withhold();
    required.checked = true;
    required.fire("change");
    await flush();
    const pending = computeMessages(page, "edit").at(-1);
    const protectedWhilePending = dirtyFlags(page).at(-1);
    page.resume();
    page.reply(page.sent("dirty").at(-1));
    required.checked = false;
    required.fire("change");
    await flush();
    page.deliver({ data: { friend: 1, id: pending.id, ok: true,
      payload: { configText: EDITED_TEXT, diff: "+required", issues: [], commentWarnings: [] } } });
    await flush();
    assert.equal(page.sent("effective").at(-1).payload.baseText, BASE_TEXT);
    assert.equal(protectedWhilePending, true);
    assert.equal(dirtyFlags(page).at(-1), false);
  } finally {
    running.done();
  }
});

test("failed replay after a partial save cannot replace newer YAML with the baseline", async () => {
  const state = {};
  const running = await start({ state });
  const { dom, page } = running;
  try {
    await makeEdits(running);
    await goToSave(running);
    state.editText = BASE_TEXT;
    saveButton(dom.app, "save in my-ci").fire("click");
    await flush();
    assert.equal(page.sent("save-my-ci").length, 1);
    assert.equal(page.sent("effective").at(-1).payload.baseText, EDITED_TEXT);
    assert.equal(dirtyFlags(page).at(-1), true);
    assert.equal(page.sent("save-base").length, 0);
  } finally {
    running.done();
  }
});

test("a missing primary key leads the plan even when the host says yes", async () => {
  const row = { ...VERIFIER_ROW, agent: "reviewer", origin: "my-ci", credential: "missing" };
  const running = await previewWith({ levels: [[row]], verifier: VERIFIER_ROW });
  try {
    const results = running.dom.app.querySelector(".preview-results");
    const text = textOf(results);
    assert.match(text, /Blocked.*key missing/i);
    assert.ok(text.indexOf("Blocked") < text.indexOf("Level 1"), text);
    assert.doesNotMatch(text, /\byes\b|not-applicable|\$\d/i);
    assert.match(text, /token counts/i);
    assert.match(text, /pricing/i);
    assert.match(text, /saved configuration/);
    assert.ok(results.querySelector(".save-button").disabled);
    assert.equal(running.page.sent("try").length, 0);
  } finally {
    running.done();
  }
});

test("correcting a refused rename retires its failure and ignores late replies", async () => {
  const answers = answersFor();
  const running = await start({ state: { answers: {
    compute(name, body) {
      if (name === "edit" && body.operations.at(-1).to === "reviewer") {
        return { __refuse: { code: "op-refused", message: "Duplicate name" } };
      }
      return answers.compute(name, body);
    },
  } } });
  const { dom, page } = running;
  try {
    dom.app.querySelector('[data-node="security"]').fire("click");
    await flush();
    const rename = async (name) => {
      const field = dom.app.querySelector('[aria-label="New agent name"]');
      field.value = name;
      field.fire("input");
      buttonByText(dom.app, "Rename").fire("click");
      await flush();
    };
    await rename("reviewer");
    assert.match(textOf(dom.app.querySelector(".issues")), /Duplicate name/);
    page.withhold();
    await rename("stale");
    const late = computeMessages(page, "edit").at(-1);
    page.resume();
    await rename("audit");
    page.reply(late);
    await flush();
    await goToSave(running);
    assert.deepEqual(computeMessages(page, "edit").at(-1).payload.body.operations,
      [{kind: "agent.rename", name: "security", to: "audit"}]);
    assert.ok(!saveButton(dom.app, "Open a pull request").disabled);
  } finally {
    running.done();
  }
});

test("a managed save replays the original base edit even under a same-name reviewer", async () => {
  const answers = answersFor();
  const running = await start({ pipeline: [], state: { answers: {
    effective({ pipeline }) {
      const effective = structuredClone(EFFECTIVE);
      effective.origins.agents.reviewer = pipeline.length ? "my-ci" : "base";
      return effective;
    },
    compute(name, body) {
      if (name === "view") {
        const view = structuredClone(VIEW);
        view.agents[0].origin = body.effective.origins.agents.reviewer;
        return view;
      }
      return answers.compute(name, body);
    },
  } } });
  const { dom, page } = running;
  try {
    dom.app.querySelector('[data-node="reviewer"]').fire("click");
    await flush();
    const required = control(dom.app, "Required");
    required.checked = true;
    required.fire("change");
    await flush();
    buttonByText(dom.app, "+ Reviewer").fire("click");
    await flush();
    const form = dom.app.querySelector(".add-slot");
    for (const [label, value] of [["Label", "Audit"], ["Model", SLOT.model], ["Credential", SLOT.credential]]) {
      form.querySelector('[aria-label="' + label + '"]').value = value;
    }
    buttonByText(form, "Add reviewer").fire("click");
    await flush();
    await goToSave(running);
    const route = computeMessages(page, "route").at(-1).payload.body;
    assert.equal(route.origins.agents.reviewer, "base");
    assert.equal(route.operations.length, 2);
    assert.ok(route.operations.every((op) => !("owner" in op)));
    const edits = computeMessages(page, "edit").length;
    saveButton(dom.app, "Save in my-ci").fire("click");
    await flush();
    const replay = computeMessages(page, "edit").slice(edits);
    assert.ok(replay.length > 0);
    for (const request of replay) {
      assert.deepEqual(request.payload.body.operations,
        [{ kind: "agent.set", name: "reviewer", field: "required", value: true }]);
    }
    assert.ok(!saveButton(dom.app, "Open a pull request").disabled);
  } finally {
    running.done();
  }
});

test("a late base slot reply cannot edit a removed binding", async () => {
  const running = await start();
  const { page, dom } = running;
  try {
    dom.app.querySelector('[data-node="security"]').fire("click");
    await flush();
    page.withhold();
    const field = dom.app.querySelector('[aria-label="Other model"]');
    field.value = "anthropic/claude-sonnet";
    field.fire("change");
    await flush();
    const late = computeMessages(page, "edit").at(-1);
    page.resume();
    page.reply(page.sent("dirty").at(-1));
    const rename = dom.app.querySelector('[aria-label="New agent name"]');
    rename.value = "audit";
    rename.fire("input");
    buttonByText(dom.app, "Rename").fire("click");
    await flush();
    page.reply(late);
    await flush();
    await goToSave(running);
    assert.deepEqual(computeMessages(page, "edit").at(-1).payload.body.operations,
      [{kind: "agent.rename", name: "security", to: "audit"}]);
    assert.ok(!saveButton(dom.app, "Open a pull request").disabled);
  } finally {
    running.done();
  }
});
