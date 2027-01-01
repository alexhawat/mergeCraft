import test from "node:test";
import assert from "node:assert/strict";

const MODEL = "../../../src/mergecraft/friend/static/hosted-model.js";
const BRIDGE = "../../../src/mergecraft/friend/static/bridge.js";

const SLOT = { label: "Primary", model: "openai/gpt-5", credential: "OPENAI_API_KEY" };
const SLOT_2 = { label: "Backup", model: "anthropic/claude-sonnet", credential: "ANTHROPIC_API_KEY" };

function shapeOne() {
  return [[{ ...SLOT }], [{ ...SLOT_2 }, { ...SLOT }]];
}

function reviewers() {
  return [
    {
      name: "reviewer",
      label: "Primary",
      after: null,
      lens: null,
      required: true,
      timeoutSeconds: null,
      chain: [{ ...SLOT }],
    },
    {
      name: "reviewer-2",
      label: "Second",
      after: "reviewer",
      lens: null,
      required: true,
      timeoutSeconds: null,
      chain: [{ ...SLOT_2 }],
    },
    {
      name: "reviewer-3",
      label: "Third",
      after: "reviewer-2",
      lens: "security",
      required: false,
      timeoutSeconds: 300,
      chain: [{ ...SLOT }],
    },
  ];
}

function expectBadOp(call) {
  try {
    call();
  } catch (error) {
    assert.equal(error.code, "bad-op", error.message);
    return error;
  }
  assert.fail("the operation was accepted");
}

function expectBadReply(call) {
  try {
    call();
  } catch (error) {
    assert.equal(error.code, "bad-reply", error.message);
    return error;
  }
  assert.fail("the reply was accepted");
}

test("toShape2 reads a shape 1 pipeline and fills the positional names", async () => {
  const { toShape2 } = await import(MODEL);
  const shaped = toShape2(shapeOne());
  assert.deepEqual(
    shaped.map((reviewer) => reviewer.name),
    ["reviewer", "reviewer-2"],
  );
  assert.deepEqual(
    shaped.map((reviewer) => reviewer.after),
    [null, "reviewer"],
  );
  assert.equal(shaped[0].label, "Primary");
  assert.equal(shaped[0].required, true);
  assert.equal(shaped[0].lens, null);
  assert.equal(shaped[0].timeoutSeconds, null);
  assert.equal(shaped[1].chain.length, 2);
});

test("toShape2 leaves a shape 2 pipeline as it is and does not mutate its input", async () => {
  const { toShape2 } = await import(MODEL);
  const input = reviewers();
  const frozen = JSON.parse(JSON.stringify(input));
  assert.deepEqual(toShape2(input), input);
  assert.deepEqual(input, frozen);
});

test("pipeline.set writes each key on a three reviewer draft", async () => {
  const { applyPipelineOperation } = await import(MODEL);
  const cases = [
    ["label", "Renamed", "Renamed"],
    ["after", null, null],
    ["after", "reviewer", "reviewer"],
    ["lens", "security", "security"],
    ["lens", null, null],
    ["required", false, false],
    ["timeoutSeconds", 120, 120],
    ["timeoutSeconds", null, null],
  ];
  const original = reviewers();
  const frozen = JSON.parse(JSON.stringify(original));
  for (const [key, value, expected] of cases) {
    const next = applyPipelineOperation(original, {
      kind: "pipeline.set",
      index: 2,
      key,
      value,
    });
    assert.notEqual(next, original);
    assert.equal(next[2][key], expected, key);
    assert.equal(next[2].name, "reviewer-3", "pipeline.set never renames a reviewer");
  }
  assert.deepEqual(original, frozen);
});

test("pipeline.set refuses an out-of-range index and an unknown key", async () => {
  const { applyPipelineOperation } = await import(MODEL);
  for (const operation of [
    { kind: "pipeline.set", index: 9, key: "label", value: "x" },
    { kind: "pipeline.set", index: -1, key: "label", value: "x" },
    { kind: "pipeline.set", index: 0, key: "name", value: "x" },
    { kind: "pipeline.set", index: 0, key: "chain", value: [] },
  ]) {
    expectBadOp(() => applyPipelineOperation(reviewers(), operation));
  }
});

test("removing the middle reviewer re-points its follower", async () => {
  const { applyPipelineOperation } = await import(MODEL);
  const next = applyPipelineOperation(reviewers(), { kind: "pipeline.remove", index: 1 });
  assert.deepEqual(
    next.map((reviewer) => reviewer.name),
    ["reviewer", "reviewer-3"],
  );
  assert.equal(next[1].after, "reviewer");
  assert.equal(next[0].after, null);
});

test("a reviewer is resolved by its name, not only by its position", async () => {
  const { applyPipelineOperation, reviewerIndex } = await import(MODEL);
  const sonnet = { label: "Primary", model: "anthropic/claude-sonnet", credential: "ANTHROPIC_API_KEY" };
  const haiku = { label: "Primary", model: "anthropic/claude-haiku", credential: "TEAM_B_API_KEY" };
  const reordered = [
    {
      name: "security",
      label: "Security",
      after: null,
      lens: "security",
      required: true,
      timeoutSeconds: null,
      chain: [{ ...sonnet }],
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
  assert.equal(reviewerIndex(reordered, "security"), 0);
  assert.equal(reviewerIndex(reordered, "reviewer"), 1);
  assert.equal(reviewerIndex(reordered, "reviewer-2"), -1);

  const next = applyPipelineOperation(reordered, {
    kind: "slot.set",
    reviewer: "security",
    index: 0,
    slot: { ...haiku },
  });
  assert.deepEqual(next[0].chain, [{ ...haiku }]);
  assert.deepEqual(next[1].chain, [{ ...SLOT }]);
  const unknown = expectBadOp(() =>
    applyPipelineOperation(reordered, {
      kind: "slot.set",
      reviewer: "reviewer-3",
      index: 0,
      slot: { ...haiku },
    }),
  );
  assert.match(unknown.message, /no reviewer named/);
});

test("a move that would put a reviewer before its predecessor is refused", async () => {
  const { applyPipelineOperation } = await import(MODEL);
  expectBadOp(() => applyPipelineOperation(reviewers(), { kind: "pipeline.move", from: 1, to: 0 }));
  expectBadOp(() => applyPipelineOperation(reviewers(), { kind: "pipeline.move", from: 2, to: 1 }));
  const allowed = applyPipelineOperation(reviewers(), { kind: "pipeline.move", from: 2, to: 2 });
  assert.deepEqual(
    allowed.map((reviewer) => reviewer.name),
    ["reviewer", "reviewer-2", "reviewer-3"],
  );
});

test("pipeline.add gives the new reviewer a positional name and no predecessor", async () => {
  const { applyPipelineOperation } = await import(MODEL);
  const next = applyPipelineOperation(reviewers(), {
    kind: "pipeline.add",
    index: 3,
    chain: [{ ...SLOT }],
  });
  assert.equal(next.length, 4);
  assert.equal(next[3].name, "reviewer-4");
  assert.equal(next[3].after, null);
  assert.equal(next[3].required, true);
  assert.deepEqual(next[3].chain, [{ ...SLOT }]);
});

test("pipelinesEqual says a shape 1 pipeline and its reading are the same", async () => {
  const { pipelinesEqual, toShape2 } = await import(MODEL);
  assert.equal(pipelinesEqual(shapeOne(), toShape2(shapeOne())), true);
  assert.equal(pipelinesEqual(toShape2(shapeOne()), shapeOne()), true);
  const changed = toShape2(shapeOne());
  changed[1].after = null;
  assert.equal(pipelinesEqual(shapeOne(), changed), false);
  const relabelled = toShape2(shapeOne());
  relabelled[0].chain[0].label = "Another";
  assert.equal(pipelinesEqual(shapeOne(), relabelled), false);
  assert.equal(pipelinesEqual([], []), true);
});

test("checkReply accepts the preview and try replies and refuses an extra key", async () => {
  const { checkReply } = await import(MODEL);
  const preview = {
    skip: { code: "skip-paths", message: "only skipped paths changed" },
    pulls: [{ number: 41, title: "Add the panel", author: "octocat", labels: ["review"] }],
    pull: { author: "octocat", labels: ["review"], bot: false },
  };
  assert.deepEqual(checkReply("preview", preview), preview);
  assert.deepEqual(
    checkReply("preview", { skip: null, pulls: [], pull: null }),
    { skip: null, pulls: [], pull: null },
  );
  for (const bad of [
    { ...preview, extra: true },
    { ...preview, skip: { code: "x" } },
    { ...preview, pulls: [{ number: "41", title: "t", author: "a", labels: [] }] },
    { ...preview, pull: { author: "a", labels: [], paths: [], bot: false } },
    { ...preview, pull: { author: "a", labels: [] } },
    { skip: null, pulls: [] },
  ]) {
    expectBadReply(() => checkReply("preview", bad));
  }

  assert.deepEqual(checkReply("try", { run: "run-7" }), { run: "run-7" });
  assert.deepEqual(checkReply("try", { run: 7 }), { run: 7 });
  for (const bad of [{ run: "run-7", extra: true }, { run: true }, {}]) {
    expectBadReply(() => checkReply("try", bad));
  }
});

const ROW = {
  agent: "reviewer",
  origin: "my-ci",
  lens: null,
  required: true,
  firstModel: "openai/gpt-5",
  credential: "stored",
  runs: "yes",
};

const PLAN = { levels: [[{ ...ROW }], [{ ...ROW, agent: "security", runs: "decided-at-run-time" }]], verifier: { ...ROW, agent: "verifier", origin: "base", credential: "not-applicable" } };

test("checkReply accepts the plan reply and refuses an extra key", async () => {
  const { checkReply } = await import(MODEL);
  assert.deepEqual(checkReply("plan", PLAN), PLAN);
  assert.deepEqual(checkReply("plan", { levels: [], verifier: null }), {
    levels: [],
    verifier: null,
  });
  for (const bad of [
    { ...PLAN, extra: true },
    { ...PLAN, levels: [{ ...ROW }] },
    { ...PLAN, levels: [[{ ...ROW, extra: true }]] },
    { ...PLAN, levels: [[{ ...ROW, runs: "maybe" }]] },
    { ...PLAN, levels: [[{ ...ROW, credential: "unknown" }]] },
    { levels: [] },
  ]) {
    expectBadReply(() => checkReply("plan", bad));
  }
});

test("checkReply accepts the catalog reply and refuses an extra key", async () => {
  const { checkReply } = await import(MODEL);
  const catalog = {
    roles: ["reviewer", "verifier"],
    lenses: [{ id: "security", title: "Security" }],
    providers: [],
    limits: { agentName: "^[a-z]", timeoutS: { max: 900 } },
    models: [{ slug: "openai/gpt-5", provider: "openai", freeTier: false }],
    templates: [
      {
        id: "two-reviewers",
        title: "Two reviewers in parallel",
        summary: "Two reviewers read the same diff at once.",
        shape: ["reviewer", "reviewer", "verifier"],
        pipeline: reviewers(),
        notes: ["the verifier stays as the base config has it"],
      },
    ],
    notes: [],
  };
  assert.deepEqual(checkReply("catalog", catalog), catalog);
  for (const bad of [
    { ...catalog, extra: true },
    { ...catalog, models: [{ slug: "openai/gpt-5", provider: "openai" }] },
    { ...catalog, templates: [{ id: "x" }] },
    { ...catalog, notes: "none" },
  ]) {
    expectBadReply(() => checkReply("catalog", bad));
  }
});

test("an unknown-type refusal hides one control and leaves the other", async () => {
  const { hideAfterRefusal, absentControls } = await import(MODEL);
  const absent = absentControls();
  assert.deepEqual(absent, { preview: false, try: false });
  const hiddenPreview = hideAfterRefusal(absent, "preview", {
    code: "unknown-type",
    message: "preview",
  });
  assert.deepEqual(hiddenPreview, { preview: true, try: false });
  assert.deepEqual(absent, { preview: false, try: false });
  assert.deepEqual(
    hideAfterRefusal(absent, "try", { code: "busy", message: "not now" }),
    { preview: false, try: false },
  );
  assert.deepEqual(
    hideAfterRefusal(hiddenPreview, "try", { code: "unknown-type", message: "try" }),
    { preview: true, try: true },
  );
});

test("try and preview are not on the same timeout", async () => {
  const { createBridge } = await import(BRIDGE);
  const fired = [];
  const bridge = createBridge(
    { parent: { postMessage() {} }, addEventListener() {} },
    "http://localhost:8787",
    {
      setTimeout(callback, ms) {
        fired.push(ms);
        return 1;
      },
      clearTimeout() {},
    },
  );
  bridge.request("try", { pull: 41 });
  assert.deepEqual(fired, []);
  bridge.request("preview", { pull: null });
  assert.deepEqual(fired, [20000]);
});

test("a template applies only when every slot names a key", async () => {
  const { templateCanApply } = await import(MODEL);
  const template = {
    pipeline: [
      { name: "reviewer", label: "Primary", chain: [{ label: "Primary", model: "openai/gpt-5", credential: "" }] },
      { name: "security", label: "Security", chain: [{ label: "Primary", model: "anthropic/claude-sonnet", credential: "TEAM_B_API_KEY" }] },
    ],
  };
  assert.equal(templateCanApply(template), false);
  const named = JSON.parse(JSON.stringify(template));
  named.pipeline[0].chain[0].credential = "OPENAI_API_KEY";
  assert.equal(templateCanApply(named), true);
  const hyphenated = JSON.parse(JSON.stringify(named));
  hyphenated.pipeline[1].chain[0].credential = "TEAM-B_API_KEY";
  assert.equal(templateCanApply(hyphenated), false);
  assert.equal(templateCanApply({ pipeline: [] }), false);
});

test("duplicate IDs retain distinct credential references during a move", async () => {
  const { applyPipelineOperation, isSlot } = await import(MODEL);
  const duplicate = { ...SLOT, credential: "UI_AUDIT_API_KEY" };
  assert.equal(isSlot({ ...duplicate, credential: "UI_AUDIT_MISSING" }), false);
  assert.equal(isSlot(duplicate), true);
  const pipeline = [[SLOT, duplicate]];
  const moved = applyPipelineOperation(pipeline, { kind: "slot.move", reviewer: "reviewer", from: 1, to: 0 });
  assert.deepEqual(moved, [[duplicate, SLOT]]);
  assert.deepEqual(pipeline, [[SLOT, duplicate]]);
});
