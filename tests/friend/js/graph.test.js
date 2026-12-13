import test from "node:test";
import assert from "node:assert/strict";

const GRAPH = "../../../src/mergecraft/friend/static/graph.js";

const VIEW = {
  stages: [
    { id: "trust", title: "Trust tier", summary: "self-review off", editable: true, keys: ["trust"] },
  ],
  agents: [
    {
      name: "reviewer",
      role: "reviewer",
      lens: null,
      after: null,
      level: 0,
      modelChain: [
        { slot: "p0", slug: "anthropic/claude-sonnet", provider: "anthropic", credential: "unknown" },
      ],
    },
    {
      name: "reviewer2",
      role: "reviewer",
      lens: null,
      after: "reviewer",
      level: 1,
      modelChain: [
        { slot: "p0", slug: "anthropic/claude-haiku", provider: "anthropic", credential: "unknown" },
      ],
    },
  ],
  edges: [{ from: "reviewer", to: "reviewer2", kind: "after" }],
  layout: {
    width: 1000,
    height: 844,
    nodes: {
      trust: { x: 32, y: 88, w: 144, h: 64 },
      reviewer: { x: 32, y: 256, w: 232, h: 96 },
      reviewer2: { x: 344, y: 256, w: 232, h: 96 },
    },
    paths: [
      {
        from: "reviewer",
        to: "reviewer2",
        kind: "after",
        points: [
          [264, 304],
          [304, 304],
          [304, 304],
          [343, 304],
        ],
      },
      {
        from: "context",
        to: "reviewer",
        kind: "flow",
        points: [
          [104, 152],
          [104, 200],
          [148, 200],
          [148, 255],
        ],
      },
    ],
  },
};

async function graph() {
  return import(GRAPH);
}

test("nodeModels returns one plain object per stage and agent", async () => {
  const { nodeModels } = await graph();
  const models = nodeModels(VIEW);
  assert.equal(models.length, VIEW.stages.length + VIEW.agents.length);
  assert.deepEqual(
    models.map((model) => model.id).sort(),
    ["reviewer", "reviewer2", "trust"],
  );
  for (const model of models) {
    assert.equal(typeof model.id, "string");
    assert.ok(["stage", "agent"].includes(model.kind));
    assert.deepEqual(model.box, VIEW.layout.nodes[model.id]);
    assert.equal(typeof model.title, "string");
    assert.ok(Array.isArray(model.lines));
    assert.equal(typeof model.label, "string");
  }
  const reviewer = models.find((model) => model.id === "reviewer");
  assert.equal(reviewer.kind, "agent");
  assert.ok(reviewer.lines.some((line) => line.includes("anthropic/claude-sonnet")));
  assert.ok(reviewer.label.includes("reviewer"));
  assert.ok(reviewer.label.includes("anthropic/claude-sonnet"));
});

test("edgeModels returns an SVG path string and a kind for every path", async () => {
  const { edgeModels } = await graph();
  const edges = edgeModels(VIEW);
  assert.equal(edges.length, VIEW.layout.paths.length);
  for (const [index, edge] of edges.entries()) {
    assert.equal(edge.kind, VIEW.layout.paths[index].kind);
    assert.match(edge.d, /^M\s*-?\d+\s+-?\d+/);
    const numbers = edge.d.match(/-?\d+/g).map(Number);
    assert.deepEqual(numbers.slice(0, 2), VIEW.layout.paths[index].points[0]);
    assert.ok(edge.d.includes("L"));
  }
});

test("a selected id marks exactly one model", async () => {
  const { nodeModels } = await graph();
  const models = nodeModels(VIEW, "reviewer");
  const selected = models.filter((model) => model.selected);
  assert.equal(selected.length, 1);
  assert.equal(selected[0].id, "reviewer");
  assert.ok(
    models.filter((model) => model.id !== "reviewer").every((model) => !model.selected),
  );
});
