import test from "node:test";
import assert from "node:assert/strict";

const GRAPH = "../../../src/mergecraft/friend/static/graph.js";

function view({ withOrigins = true } = {}) {
  const reviewer = {
    name: "reviewer",
    role: "reviewer",
    lens: null,
    after: null,
    level: 0,
    required: false,
    explicit: true,
    modelChain: [
      {
        slot: "p0",
        slug: "openai/gpt-5",
        provider: "openai",
        credential: "stored",
        credentialName: "OPENAI_API_KEY",
      },
      {
        slot: "p1",
        slug: "anthropic/claude-sonnet",
        provider: "anthropic",
        credential: "missing",
        credentialName: "TEAM_B_API_KEY",
      },
      {
        slot: "p2",
        slug: "claude-sonnet-5",
        provider: "claude-sonnet-5",
        credential: "not-applicable",
      },
    ],
  };
  const verifier = {
    name: "verifier",
    role: "verifier",
    lens: "security",
    after: null,
    level: 1,
    required: false,
    explicit: true,
    modelChain: [
      { slot: "p0", slug: "anthropic/claude-sonnet", provider: "anthropic", credential: "stored" },
    ],
  };
  const pinned = {
    name: "fixed-agent",
    role: "reviewer",
    lens: null,
    after: null,
    level: 2,
    required: false,
    explicit: true,
    modelChain: [{ slot: "p0", slug: "openai/gpt-5", provider: "openai", credential: "not-applicable" }],
  };
  if (withOrigins) {
    reviewer.origin = "my-ci";
    verifier.origin = "base";
    pinned.origin = "fixed";
  }
  return {
    stages: [],
    agents: [reviewer, verifier, pinned],
    issues: [
      {
        severity: "error",
        code: "provider-not-api-key",
        path: "agents.reviewer.modelChain.0",
        message: "this provider needs a subscription",
        source: "my-ci",
      },
    ],
    layout: {
      width: 1000,
      height: 500,
      nodes: {
        reviewer: { x: 32, y: 88, w: 232, h: 120 },
        verifier: { x: 344, y: 88, w: 232, h: 96 },
        "fixed-agent": { x: 656, y: 88, w: 232, h: 96 },
      },
      paths: [],
    },
  };
}

function byId(models) {
  return Object.fromEntries(models.map((model) => [model.id, model]));
}

test("the three origin lines are drawn for agents with an origin", async () => {
  const { nodeModels } = await import(GRAPH);
  const models = byId(nodeModels(view()));
  assert.ok(models.reviewer.lines.includes("my-ci"), models.reviewer.lines.join(" | "));
  assert.ok(models.verifier.lines.includes("base config"));
  assert.ok(models["fixed-agent"].lines.includes("fixed by my-ci"));
});

test("key status lines name the stored or missing credential", async () => {
  const { nodeModels } = await import(GRAPH);
  const models = byId(nodeModels(view()));
  assert.ok(models.reviewer.lines.includes("key stored"));
  assert.ok(models.reviewer.lines.includes("key missing: TEAM_B_API_KEY"));
});

test("a slot blocked as provider-not-api-key says so", async () => {
  const { nodeModels } = await import(GRAPH);
  const models = byId(nodeModels(view()));
  assert.ok(models.reviewer.lines.includes("not usable with an API key"));
});

test("a missing entry with no credential name still says key missing", async () => {
  const { nodeModels } = await import(GRAPH);
  const keyless = {
    stages: [],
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
        modelChain: [
          { slot: "p0", slug: "openai/gpt-5", provider: "openai", credential: "missing" },
        ],
      },
    ],
    issues: [],
    layout: {
      width: 400,
      height: 300,
      nodes: { reviewer: { x: 32, y: 88, w: 232, h: 96 } },
      paths: [],
    },
  };
  const models = byId(nodeModels(keyless));
  assert.ok(models.reviewer.lines.includes("key missing"), models.reviewer.lines.join(" | "));
  assert.ok(
    models.reviewer.lines.every((line) => !/^key missing:\s*$/.test(line)),
    models.reviewer.lines.join(" | "),
  );
});

test("the accessible label carries the same origin and key words", async () => {
  const { nodeModels } = await import(GRAPH);
  const models = byId(nodeModels(view()));
  assert.ok(models.reviewer.label.includes("my-ci"));
  assert.ok(models.reviewer.label.includes("key missing: TEAM_B_API_KEY"));
  assert.ok(models.verifier.label.includes("base config"));
  assert.ok(models["fixed-agent"].label.includes("fixed by my-ci"));
});

test("a view without an origin gives exactly the base models", async () => {
  const { nodeModels } = await import(GRAPH);
  const models = byId(nodeModels(view({ withOrigins: false })));
  for (const model of Object.values(models)) {
    for (const word of ["my-ci", "base config", "fixed by my-ci", "key stored", "key missing"]) {
      assert.ok(
        model.lines.every((line) => !line.includes(word)),
        `${model.id}: ${model.lines.join(" | ")}`,
      );
      assert.ok(!model.label.includes(word), model.label);
    }
  }
});
