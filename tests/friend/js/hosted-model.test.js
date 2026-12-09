import test from "node:test";
import assert from "node:assert/strict";

const MODEL = "../../../src/mergecraft/friend/static/hosted-model.js";
const FORMS = "../../../src/mergecraft/friend/static/forms.js";
const STORE = "../../../src/mergecraft/friend/static/store.js";

const SLOT_OPENAI = { label: "Primary", model: "openai/gpt-5", credential: "OPENAI_API_KEY" };
const SLOT_ANTHROPIC = {
  label: "Backup",
  model: "anthropic/claude-sonnet",
  credential: "ANTHROPIC_API_KEY",
};
const SLOT_TEAM_B = { label: "Backup 2", model: "anthropic/claude-haiku", credential: "TEAM_B_API_KEY" };

const EFFECTIVE = {
  config: {
    agents: {
      reviewer: { role: "reviewer", modelChain: ["openai/gpt-5"] },
      verifier: { role: "verifier", modelChain: ["anthropic/claude-sonnet"] },
    },
  },
  origins: {
    agents: { reviewer: "my-ci", verifier: "base" },
    keys: { push: "fixed", review: "my-ci" },
  },
  fixed: [{ key: "push", value: "disabled", reason: "my-ci reviews never push" }],
  blockers: [],
  secretNames: ["OPENAI_API_KEY"],
  base: { branch: "main", commit: "0".repeat(40), present: true },
};

const BASE_REVISION = {
  branch: "main",
  commit: "0".repeat(40),
  present: true,
  error: null,
};

const LOAD = {
  settings: {
    review: true,
    failureThreshold: "major",
    ciRequiresReview: true,
    timeoutSeconds: 600,
    tokenCeiling: null,
    publishWorkflowReview: false,
    runBotPrs: false,
  },
  pipeline: [[SLOT_OPENAI]],
  revision: "rev-1",
  baseText: "agents:\n  reviewer: {role: reviewer}\n",
  base: BASE_REVISION,
  secretNames: ["OPENAI_API_KEY"],
};

function badReply(call) {
  try {
    call();
  } catch (error) {
    return error;
  }
  assert.fail("the reply was accepted");
}

test("checkReply accepts a well-formed ready, load and effective", async () => {
  const { checkReply } = await import(MODEL);
  const ready = { contract: 1, theme: "dark", repo: "owner/name", readOnly: false };
  assert.deepEqual(checkReply("ready", ready), ready);
  assert.deepEqual(checkReply("load", LOAD), LOAD);
  assert.deepEqual(checkReply("effective", EFFECTIVE), EFFECTIVE);
});

test("checkReply refuses three malformed shapes for each reply type", async () => {
  const { checkReply } = await import(MODEL);
  const ready = { contract: 1, theme: "dark", repo: "owner/name", readOnly: false };
  const { readOnly: _r, ...readyWithout } = ready;
  for (const bad of [readyWithout, { ...ready, theme: "sepia" }, { ...ready, extra: true }]) {
    const error = badReply(() => checkReply("ready", bad));
    assert.equal(error.code, "bad-reply");
  }

  const { baseText: _b, ...loadWithout } = LOAD;
  const badBase = { branch: "main", present: true };
  for (const bad of [loadWithout, { ...LOAD, baseText: "x".repeat(512 * 1024 + 1) }, { ...LOAD, base: badBase }]) {
    const error = badReply(() => checkReply("load", bad));
    assert.equal(error.code, "bad-reply");
  }

  const { secretNames: _s, ...effectiveWithout } = EFFECTIVE;
  for (const bad of [
    effectiveWithout,
    { ...EFFECTIVE, origins: { ...EFFECTIVE.origins, agents: { reviewer: "elsewhere" } } },
    { ...EFFECTIVE, extra: true },
  ]) {
    const error = badReply(() => checkReply("effective", bad));
    assert.equal(error.code, "bad-reply");
  }
});

test("checkReply refuses a load that breaks the settings, pipeline, keys or revision bounds", async () => {
  const { checkReply } = await import(MODEL);
  assert.deepEqual(checkReply("load", LOAD), LOAD);
  const seventeenChains = Array.from({ length: 17 }, () => [{ ...SLOT_OPENAI }]);
  const fourSlots = [
    [{ ...SLOT_OPENAI }, { ...SLOT_ANTHROPIC }, { ...SLOT_TEAM_B }, { ...SLOT_OPENAI }],
  ];
  const bads = [
    { ...LOAD, pipeline: 5 },
    { ...LOAD, pipeline: seventeenChains },
    { ...LOAD, pipeline: fourSlots },
    { ...LOAD, settings: "x" },
    { ...LOAD, settings: { ...LOAD.settings, timeoutSeconds: 59 } },
    { ...LOAD, secretNames: "x" },
    { ...LOAD, revision: 5 },
  ];
  for (const bad of bads) {
    const error = badReply(() => checkReply("load", bad));
    assert.equal(error.code, "bad-reply");
  }
});

test("checkReply refuses a whitespace-only or non-contract credential name in a load", async () => {
  const { checkReply } = await import(MODEL);
  const blankCredential = {
    ...LOAD,
    pipeline: [[{ ...LOAD.pipeline[0][0], credential: "   " }]],
  };
  const hyphenatedCredential = {
    ...LOAD,
    pipeline: [[{ ...LOAD.pipeline[0][0], credential: "TEAM-B_API_KEY" }]],
  };
  for (const bad of [blankCredential, hyphenatedCredential]) {
    const error = badReply(() => checkReply("load", bad));
    assert.equal(error.code, "bad-reply");
  }
  assert.deepEqual(checkReply("load", LOAD), LOAD);
});

test("load.base is accepted with and without an error", async () => {
  const { checkReply } = await import(MODEL);
  const withError = { ...LOAD, base: { ...BASE_REVISION, error: "no config" } };
  const withoutError = { ...LOAD, base: { ...BASE_REVISION, error: null } };
  assert.deepEqual(checkReply("load", withError), withError);
  assert.deepEqual(checkReply("load", withoutError), withoutError);
});

function pipeline() {
  return [
    [{ ...SLOT_OPENAI }],
    [{ ...SLOT_ANTHROPIC }, { ...SLOT_TEAM_B }],
  ];
}

test("each pipeline operation returns a new list and leaves its input unchanged", async () => {
  const { applyPipelineOperation } = await import(MODEL);
  const original = pipeline();
  const frozen = JSON.parse(JSON.stringify(original));
  const cases = [
    [{ kind: "pipeline.add", index: 0, chain: [{ ...SLOT_TEAM_B }] }],
    [{ kind: "pipeline.remove", index: 1 }],
    [{ kind: "pipeline.move", from: 0, to: 1 }],
    [{ kind: "slot.set", reviewer: "reviewer", index: 0, slot: { ...SLOT_ANTHROPIC } }],
    [{ kind: "slot.set", reviewer: "reviewer", index: 1, slot: { ...SLOT_TEAM_B } }],
    [{ kind: "slot.remove", reviewer: "reviewer-2", index: 0 }],
    [{ kind: "slot.move", reviewer: "reviewer", from: 0, to: 0 }],
    [{ kind: "agent.convert", name: "security", chain: [{ ...SLOT_OPENAI }] }],
  ];
  for (const [operation] of cases) {
    const next = applyPipelineOperation(original, operation);
    assert.notEqual(next, original);
    assert.ok(Array.isArray(next));
    assert.deepEqual(original, frozen);
  }
});

test("pipeline.add inserts a chain at the index", async () => {
  const { applyPipelineOperation } = await import(MODEL);
  const next = applyPipelineOperation(pipeline(), {
    kind: "pipeline.add",
    index: 1,
    chain: [{ ...SLOT_TEAM_B }],
  });
  assert.equal(next.length, 3);
  assert.deepEqual(next[1], [{ ...SLOT_TEAM_B }]);
});

test("pipeline.remove and pipeline.move reorder the chains", async () => {
  const { applyPipelineOperation } = await import(MODEL);
  const removed = applyPipelineOperation(pipeline(), { kind: "pipeline.remove", index: 0 });
  assert.equal(removed.length, 1);
  assert.deepEqual(removed[0][0], SLOT_ANTHROPIC);
  const moved = applyPipelineOperation(pipeline(), { kind: "pipeline.move", from: 0, to: 1 });
  assert.deepEqual(moved[0][0], SLOT_ANTHROPIC);
  assert.deepEqual(moved[1][0], SLOT_OPENAI);
});

test("slot.set replaces a slot and appends a backup at the chain length", async () => {
  const { applyPipelineOperation } = await import(MODEL);
  const replaced = applyPipelineOperation(pipeline(), {
    kind: "slot.set",
    reviewer: "reviewer",
    index: 0,
    slot: { ...SLOT_ANTHROPIC },
  });
  assert.deepEqual(replaced[0][0], SLOT_ANTHROPIC);

  const appended = applyPipelineOperation(pipeline(), {
    kind: "slot.set",
    reviewer: "reviewer",
    index: 1,
    slot: { ...SLOT_TEAM_B },
  });
  assert.equal(appended[0].length, 2);
  assert.deepEqual(appended[0][1], SLOT_TEAM_B);
});

test("slot.remove and slot.move act inside one chain", async () => {
  const { applyPipelineOperation } = await import(MODEL);
  const removed = applyPipelineOperation(pipeline(), {
    kind: "slot.remove",
    reviewer: "reviewer-2",
    index: 0,
  });
  assert.equal(removed[1].length, 1);
  assert.deepEqual(removed[1][0], SLOT_TEAM_B);

  const moved = applyPipelineOperation(pipeline(), {
    kind: "slot.move",
    reviewer: "reviewer-2",
    from: 1,
    to: 0,
  });
  assert.deepEqual(moved[1][0], SLOT_TEAM_B);
  assert.deepEqual(moved[1][1], SLOT_ANTHROPIC);
});

test("agent.convert appends a chain for the converted agent", async () => {
  const { applyPipelineOperation } = await import(MODEL);
  const next = applyPipelineOperation(pipeline(), {
    kind: "agent.convert",
    name: "security",
    chain: [{ ...SLOT_OPENAI }],
  });
  assert.equal(next.length, 3);
  assert.deepEqual(next[2], [{ ...SLOT_OPENAI }]);
});

test("an out-of-range index is refused", async () => {
  const { applyPipelineOperation } = await import(MODEL);
  for (const operation of [
    { kind: "pipeline.remove", index: 9 },
    { kind: "pipeline.move", from: 0, to: 9 },
    { kind: "slot.set", reviewer: "reviewer", index: 9, slot: { ...SLOT_ANTHROPIC } },
    { kind: "slot.remove", reviewer: "reviewer", index: 9 },
    { kind: "slot.remove", reviewer: "reviewer", index: 0 },
  ]) {
    const error = badReply(() => applyPipelineOperation(pipeline(), operation));
    assert.equal(error.code, "bad-op");
  }
});

test("settings.set returns new settings and keeps the input", async () => {
  const { applySettingsOperation } = await import(MODEL);
  const settings = JSON.parse(JSON.stringify(LOAD.settings));
  const next = applySettingsOperation(settings, {
    kind: "settings.set",
    path: "timeoutSeconds",
    value: 1200,
  });
  assert.equal(next.timeoutSeconds, 1200);
  assert.equal(settings.timeoutSeconds, 600);
  assert.notEqual(next, settings);
});

const MIXED_ORIGINS = {
  agents: { reviewer: "my-ci", "reviewer-2": "my-ci", security: "base", ghost: "fixed" },
  keys: { push: "fixed", "runBounds.tokenBudget": "my-ci", review: "base" },
};

const MIXED_OPERATIONS = [
  { kind: "pipeline.add", index: 1, chain: [{ ...SLOT_ANTHROPIC }], owner: "my-ci" },
  { kind: "agent.set", name: "security", field: "required", value: true, owner: "base" },
  { kind: "slot.set", reviewer: "reviewer", index: 0, slot: { ...SLOT_OPENAI }, owner: "my-ci" },
  { kind: "stage.set", path: "push", value: "disabled", owner: "fixed" },
  { kind: "agent.convert", name: "security", chain: [{ ...SLOT_OPENAI }], owner: "my-ci" },
  { kind: "agent.set", name: "ghost", field: "required", value: true, owner: "fixed" },
  { kind: "skipPaths.set", value: ["docs/**"], owner: "base" },
  { kind: "mystery.op", owner: "unknown" },
];

test("ownerOf agrees with every recorded route operation", async () => {
  const { ownerOf } = await import(MODEL);
  for (const { owner, ...operation } of MIXED_OPERATIONS) {
    assert.equal(ownerOf(operation, MIXED_ORIGINS), owner, operation.kind);
  }
});

test("ownerOf takes the longest dotted key prefix and defaults to base", async () => {
  const { ownerOf } = await import(MODEL);
  const origins = {
    agents: {},
    keys: { "runBounds": "base", "runBounds.tokenBudget": "my-ci" },
  };
  assert.equal(ownerOf({ kind: "stage.set", path: "runBounds.tokenBudget", value: 1 }, origins), "my-ci");
  assert.equal(ownerOf({ kind: "stage.set", path: "runBounds.maxRounds", value: 1 }, origins), "base");
  assert.equal(ownerOf({ kind: "stage.set", path: "review.maxReviewRounds", value: 1 }, origins), "base");
});

test("ownerOf applies each row of the ownership table", async () => {
  const { ownerOf } = await import(MODEL);
  const origins = {
    agents: { reviewer: "my-ci", security: "base" },
    keys: { push: "fixed" },
  };
  const rows = [
    [{ kind: "slot.set", reviewer: "reviewer", index: 0, slot: { ...SLOT_OPENAI } }, "my-ci"],
    [{ kind: "settings.set", path: "review", value: false }, "my-ci"],
    [{ kind: "agent.set", name: "security", field: "required", value: true }, "base"],
    [{ kind: "stage.set", path: "push", value: "disabled" }, "fixed"],
    [{ kind: "skipPaths.set", value: [] }, "base"],
    [{ kind: "agent.convert", name: "security", chain: [] }, "my-ci"],
    [{ kind: "agent.set", name: "ghost", field: "required", value: true }, "base"],
  ];
  for (const [operation, owner] of rows) {
    assert.equal(ownerOf(operation, origins), owner, operation.kind);
  }
});

test("a history entry carries the base text, settings, pipeline and log", async () => {
  const { createStore } = await import(STORE);
  const first = {
    baseText: "a: 1",
    settings: { review: true },
    pipeline: pipeline(),
    log: [],
  };
  const second = {
    baseText: "a: 2",
    settings: { review: false },
    pipeline: [],
    log: [{ kind: "settings.set", path: "review", value: false }],
  };
  const store = createStore(first);
  store.push(second);
  assert.deepEqual(store.current(), second);
  assert.equal(store.isDirty(), true);
  assert.equal(store.undo(), true);
  assert.deepEqual(store.current(), first);
  assert.equal(store.redo(), true);
  assert.deepEqual(store.current(), second);
});

test("createRefresher draws only the newest of three overlapping drafts", async () => {
  const { createRefresher } = await import(MODEL);
  const ran = [];
  let release;
  const run = (draft) => {
    ran.push(draft.id);
    if (ran.length === 1) {
      return new Promise((resolve) => {
        release = () => resolve(draft.id);
      });
    }
    return Promise.resolve(draft.id);
  };
  const schedule = createRefresher(run);
  const promises = [schedule({ id: 1 }), schedule({ id: 2 }), schedule({ id: 3 })];
  assert.deepEqual(ran, [1]);
  release();
  await Promise.all(promises);
  assert.deepEqual(ran, [1, 3]);
});

test("lockFields locks a fixed key and a my-ci key with their reasons", async () => {
  const { lockFields } = await import(MODEL);
  const { fieldModels } = await import(FORMS);
  const schema = {
    type: "object",
    properties: {
      push: { type: "string", enum: ["enabled", "disabled"], title: "Push" },
      review: { type: "boolean", title: "Review" },
      gates: { type: "object", properties: { max: { type: "integer" } } },
    },
  };
  const models = fieldModels(schema, { push: "disabled", review: true }, "");
  const locked = lockFields(models, EFFECTIVE);
  const byPath = Object.fromEntries(locked.map((model) => [model.path, model]));
  assert.equal(byPath.push.locked.reason, "my-ci reviews never push");
  assert.equal(
    byPath.review.locked.reason,
    "Set by my-ci; change it in the my-ci panel",
  );
  assert.equal(byPath.gates.locked, undefined);
});

test("missingKeys lists the credential names the host does not store", async () => {
  const { missingKeys } = await import(MODEL);
  const draft = {
    pipeline: [
      [{ ...SLOT_OPENAI }, { ...SLOT_ANTHROPIC }],
      [{ ...SLOT_ANTHROPIC }, { ...SLOT_TEAM_B }],
    ],
    secretNames: ["OPENAI_API_KEY"],
  };
  assert.deepEqual(missingKeys(draft), ["ANTHROPIC_API_KEY", "TEAM_B_API_KEY"]);
  assert.deepEqual(missingKeys({ pipeline: [], secretNames: [] }), []);
});

test("the pipeline limits match the contract models", async () => {
  const { PIPELINE_LIMITS } = await import(MODEL);
  assert.deepEqual(PIPELINE_LIMITS, { reviewers: 16, slots: 3 });
});
