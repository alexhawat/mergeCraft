import test from "node:test";
import assert from "node:assert/strict";

import { allElements, installDom } from "./dom-stub.js";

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

test("renderGraph sync updates edge geometry via the d attribute", async () => {
  installDom();
  globalThis.matchMedia = (query) => ({
    matches: query.includes("reduce"),
    media: query,
    addEventListener() {},
    removeEventListener() {},
  });
  const { renderGraph, edgeModels } = await graph();
  const container = globalThis.document.createElement("div");
  const initial = structuredClone(VIEW);
  renderGraph(container, initial, null, {});
  const path = allElements(container).find(
    (node) => node.tagName === "PATH" && node.getAttribute("data-edge"),
  );
  assert.ok(path);
  const edgeId = path.getAttribute("data-edge");
  const moved = structuredClone(VIEW);
  moved.layout.nodes.reviewer.x = 64;
  moved.layout.paths[0].points = [
    [296, 304],
    [336, 304],
    [336, 304],
    [343, 304],
  ];
  renderGraph(container, moved, null, {});
  const expected = edgeModels(moved).find((edge) => edge.id === edgeId);
  assert.ok(expected);
  assert.equal(path.getAttribute("d"), expected.d);
});

test("renderGraph sync keeps fit scale layout current on the mount", async () => {
  installDom();
  globalThis.matchMedia = (query) => ({
    matches: query.includes("reduce"),
    media: query,
    addEventListener() {},
    removeEventListener() {},
  });
  const { renderGraph } = await graph();
  const container = globalThis.document.createElement("div");
  const initial = structuredClone(VIEW);
  renderGraph(container, initial, null, {});
  const mount = container.querySelector("[data-graph-mount]");
  assert.ok(mount);
  assert.equal(mount._layout.width, initial.layout.width);
  const taller = structuredClone(VIEW);
  taller.layout.height = 920;
  renderGraph(container, taller, null, {});
  assert.equal(mount._layout.height, 920);
  assert.equal(mount._fitTools, true);
});

test("hosted reflow leaves configuration alone and reconnects wrapped, offset cards", async () => {
  const { reflowCards } = await graph();
  const view = structuredClone(VIEW);
  view.layout.nodes.parallel = { x: 32, y: 380, w: 232, h: 96 };
  view.agents.push({ name: "parallel", role: "reviewer", level: 0 });
  const original = structuredClone(view);
  const layout = reflowCards(view, new Map([["reviewer", 278]]), new Map([["reviewer", 48]]));
  assert.deepEqual(view, original);
  assert.equal(layout.nodes.reviewer.y, 304);
  assert.equal(layout.nodes.reviewer.h, 278);
  assert.ok(layout.nodes.parallel.y > 582);
  assert.equal(layout.nodes.reviewer2.y, 256);
  assert.deepEqual(layout.paths[0].points[0], [264, 443]);
  assert.deepEqual(layout.paths[0].points[1], [304, 443]);
  assert.deepEqual(layout.paths[0].points.at(-1), [343, 304]);
  assert.ok(layout.height >= layout.nodes.parallel.y + 96);
});

test("hosted graph exposes edit from keyboard and context menu", async () => {
  installDom();
  const { renderGraph } = await graph();
  const pane = document.createElement("div");
  const selections = [];
  renderGraph(pane, VIEW, "reviewer", {
    select: (id) => selections.push(id),
    menu: (id) => selections.push(id + ":menu"),
    expand: (id) => selections.push(id + ":edit"),
    presentation: { offsets: new Map() },
  });
  const node = pane.querySelector('[data-node="reviewer"]');
  node.fire("click");
  node.fire("contextmenu");
  node.fire("keydown", { shiftKey: true, key: "F10" });
  pane.querySelector('[data-actions-for="reviewer"]')?.fire("click");
  node.fire("dblclick");
  assert.deepEqual(selections, ["reviewer", "reviewer:menu", "reviewer:menu", "reviewer:menu", "reviewer:edit"]);
  assert.ok(pane.querySelector(".graph-tool-layout"));
  assert.ok(pane.querySelector(".graph-tool-find"));
});

test("hosted bounds include edge corridors and an off-left publish stage", async () => {
  const { reflowCards } = await graph();
  const view = structuredClone(VIEW);
  view.layout.nodes.publish = { x: -140, y: 600, w: 176, h: 64 };
  view.stages.push({ id: "publish" });
  view.layout.paths[0].points[1][0] = 1600;
  const layout = reflowCards(view, new Map(), new Map());
  assert.ok(layout.nodes.publish.x >= 0);
  assert.ok(layout.width > layout.paths[0].points[1][0]);
  assert.equal(view.layout.nodes.publish.x, -140);
});

test("agent cards label repeated models by position without changing slot IDs", async () => {
  const { nodeModels } = await graph();
  const view = structuredClone(VIEW);
  const slug = "provider/" + "LongModel".repeat(12);
  for (const [index, agent] of view.agents.entries()) {
    agent.origin = index ? "my-ci" : "base";
    agent.timeoutS = 90;
    agent.required = index === 0;
    agent.modelChain = ["p0", "p1", "p2"].map((slot) => ({ slot, slug }));
  }
  const before = JSON.stringify(view);
  const cards = nodeModels(view).filter((model) => model.kind === "agent");
  assert.ok(cards.length >= 2);
  for (const card of cards) {
    for (const label of ["Primary", "Backup 1", "Backup 2"]) {
      assert.ok(card.lines.includes(label + " " + slug), card.lines);
    }
    assert.doesNotMatch(card.lines.join(" "), /\bp\d+\b/);
    assert.match(card.label, /90s/);
    assert.match(card.label, /2 backups/i);
    assert.match(card.label, card.id === "reviewer" ? /required/i : /optional/i);
  }
  assert.equal(JSON.stringify(view), before);
});
