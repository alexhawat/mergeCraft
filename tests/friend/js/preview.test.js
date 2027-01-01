import test from "node:test";
import assert from "node:assert/strict";

const PREVIEW = "../../../src/mergecraft/friend/static/preview.js";

const SLOT = { label: "Primary", model: "openai/gpt-5", credential: "OPENAI_API_KEY" };

function reviewer(overrides = {}) {
  return {
    name: "reviewer",
    label: "Primary",
    after: null,
    lens: null,
    required: true,
    timeoutSeconds: null,
    chain: [{ ...SLOT }],
    ...overrides,
  };
}

const PLAN = {
  levels: [
    [
      {
        agent: "reviewer",
        origin: "my-ci",
        lens: null,
        required: true,
        firstModel: "openai/gpt-5",
        credential: "stored",
        runs: "yes",
      },
      {
        agent: "reviewer-2",
        origin: "my-ci",
        lens: null,
        required: true,
        firstModel: "anthropic/claude-sonnet",
        credential: "missing",
        runs: "yes",
      },
    ],
    [
      {
        agent: "security",
        origin: "base",
        lens: "security",
        required: false,
        firstModel: "anthropic/claude-sonnet",
        credential: "not-applicable",
        runs: "decided-at-run-time",
      },
    ],
  ],
  verifier: {
    agent: "verifier",
    origin: "base",
    lens: null,
    required: false,
    firstModel: "anthropic/claude-sonnet",
    credential: "not-applicable",
    runs: "yes",
  },
};

const CATALOG = {
  models: [
    { slug: "opencode/big-pickle", provider: "opencode", freeTier: true },
    { slug: "openai/gpt-5", provider: "openai", freeTier: false },
  ],
};

test("previewRows flattens the levels in order and keeps the level", async () => {
  const { previewRows } = await import(PREVIEW);
  const { rows, skip } = previewRows(PLAN, null);
  assert.equal(skip, null);
  assert.deepEqual(
    rows.map((row) => [row.agent, row.level]),
    [
      ["reviewer", 0],
      ["reviewer-2", 0],
      ["security", 1],
    ],
  );
  assert.ok(rows[0].text.includes("openai/gpt-5"), rows[0].text);
  assert.ok(rows[0].text.includes("stored"), rows[0].text);
  assert.ok(rows[2].text.includes("Conditional"), rows[2].text);
});

test("previewRows answers the verifier's line beside the levels", async () => {
  const { previewRows } = await import(PREVIEW);
  const { verifier } = previewRows(PLAN, null);
  assert.equal(verifier, "verifier · Primary anthropic/claude-sonnet · no my-ci key check");
});

test("previewRows shows my-ci's skip sentence above the rows as text", async () => {
  const { previewRows } = await import(PREVIEW);
  const skip = { code: "skip-paths", message: "only paths in review.skipWhenOnly changed" };
  const answer = previewRows(PLAN, skip);
  assert.ok(answer.skip.includes("Skipped"), answer.skip);
  assert.ok(answer.skip.includes("only paths in review.skipWhenOnly changed"), answer.skip);
  assert.equal(answer.rows.length, 3);
});

test("previewRows answers no rows for an empty plan", async () => {
  const { previewRows } = await import(PREVIEW);
  const empty = { skip: null, rows: [], verifier: null };
  assert.deepEqual(previewRows({ levels: [], verifier: null }, null), empty);
  assert.deepEqual(previewRows(null, null), empty);
});

test("the free-tier warning follows only the catalog's first-level first slot", async () => {
  const { freeTierWarning } = await import(PREVIEW);
  const draft = {
    pipeline: [
      reviewer({ chain: [{ ...SLOT, model: "opencode/big-pickle" }] }),
      reviewer({ name: "reviewer-2", after: "reviewer" }),
    ],
  };
  assert.equal(freeTierWarning(draft, CATALOG), true);

  // A free model in a backup slot is not where the diff goes first.
  const backup = {
    pipeline: [reviewer({ chain: [{ ...SLOT }, { ...SLOT, label: "Backup", model: "opencode/big-pickle" }] })],
  };
  assert.equal(freeTierWarning(backup, CATALOG), false);

  // A reviewer that runs after another is not first level.
  const second = {
    pipeline: [
      reviewer(),
      reviewer({ name: "reviewer-2", after: "reviewer", chain: [{ ...SLOT, model: "opencode/big-pickle" }] }),
    ],
  };
  assert.equal(freeTierWarning(second, CATALOG), false);
});

test("the free-tier warning is false without a catalog or an unlisted model", async () => {
  const { freeTierWarning } = await import(PREVIEW);
  const draft = { pipeline: [reviewer({ chain: [{ ...SLOT, model: "acme/unknown" }] })] };
  assert.equal(freeTierWarning(draft, null), false);
  assert.equal(freeTierWarning(draft, undefined), false);
  assert.equal(freeTierWarning(draft, { models: [] }), false);
  assert.equal(freeTierWarning(draft, CATALOG), false);
  assert.equal(freeTierWarning({ pipeline: [] }, CATALOG), false);
});

test("the free-tier warning reads a shape 1 draft too", async () => {
  const { freeTierWarning } = await import(PREVIEW);
  const draft = { pipeline: [[{ ...SLOT, model: "opencode/big-pickle" }]] };
  assert.equal(freeTierWarning(draft, CATALOG), true);
});

test("fallbacks come only from the matching effective chain and verifier is unique", async () => {
  const { previewRows } = await import(PREVIEW);
  const plan = structuredClone(PLAN);
  plan.levels[1].push(plan.verifier);
  const view = {
    agents: [
      { name: "reviewer", origin: "my-ci", modelChain: [{ slug: "openai/gpt-5" }, { slug: "example/backup" }] },
      { name: "reviewer-2", origin: "my-ci", modelChain: [{ slug: "other/primary" }, { slug: "other/stale" }] },
    ],
  };
  const result = previewRows(plan, null, view);
  assert.match(result.rows[0].text, /Backup 1 example\/backup/);
  assert.doesNotMatch(result.rows[1].text, /stale/);
  assert.ok(result.rows.every((row) => row.agent !== "verifier"));
  assert.match(result.verifier, /^verifier ·/);
});

test("plan statuses reflect missing keys, conditional triggers, skips and unknown values", async () => {
  const { previewRows } = await import(PREVIEW);
  const plan = structuredClone(PLAN);
  plan.levels[0][0].runs = "future-state";
  const { rows, blocker } = previewRows(plan, null);
  assert.match(blocker, /key missing for reviewer-2/i);
  assert.match(rows[1].text, /key missing/i);
  assert.doesNotMatch(rows[1].text, /Planned/);
  assert.match(rows[0].text, /Unknown/);
  assert.match(rows[2].text, /Conditional/);
  const skipped = previewRows(PLAN, { code: "skip-paths", message: "Only docs changed" });
  assert.match(skipped.skip, /Skipped/);
  assert.doesNotMatch(JSON.stringify(skipped), /\byes\b|not-applicable|decided-at-run-time/);
  const planned = previewRows({ levels: [[PLAN.levels[0][0]]] }, null);
  assert.match(planned.rows[0].text, /Planned/);
});
