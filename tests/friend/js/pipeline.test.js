import test from "node:test";
import assert from "node:assert/strict";

import { findButton, installDom, textOf } from "./dom-stub.js";

const PIPELINE = {
  commented: true,
  view: {
    stages: [
      {
        id: "trust",
        title: "Trust tier",
        summary: "self-review off",
        editable: true,
        keys: ["trust"],
      },
    ],
    agents: [
      {
        name: "reviewer",
        role: "reviewer",
        lens: null,
        after: null,
        required: false,
        timeoutS: 600,
        level: 0,
        explicit: true,
        deletable: true,
        modelChain: [
          { slot: "p0", slug: "anthropic/claude-sonnet", provider: "anthropic", credential: "unknown" },
        ],
      },
    ],
    edges: [],
  },
  issues: [],
};

test("the reload button re-renders in place instead of navigating", async () => {
  const { created } = installDom();
  globalThis.window = {
    location: {
      reload() {
        throw new Error("the page must not reload and drop the session token");
      },
    },
  };
  const { render } = await import(
    "../../../src/mergecraft/friend/static/pages/pipeline.js"
  );

  let reloads = 0;
  const api = async (path) => {
    assert.equal(path, "/api/workspaces/local/pipeline");
    return PIPELINE;
  };
  const section = await render({
    api,
    workspaceId: "local",
    reload: () => {
      reloads += 1;
    },
  });

  const button = findButton(created);
  assert.equal(button.textContent, "Reload");
  button.listeners.click();
  assert.equal(reloads, 1);
  const text = textOf(section);
  assert.match(text, /Trust tier/);
  assert.match(text, /reviewer/);
  assert.match(text, /Primary anthropic\/claude-sonnet/);
});


test("the pipeline page remembers the hashes it loaded", async () => {
  const page = await import(
    "../../../src/mergecraft/friend/static/pages/pipeline.js"
  );
  page.rememberHashes("local", { config: "captured", workflow: "captured" });
  assert.deepEqual(page.hashesFor("local"), { config: "captured", workflow: "captured" });
  page.forgetStore("local");
  assert.equal(page.hashesFor("local"), null);
});


test("a seeded scaffold document survives the first pipeline render", async () => {
  const { created } = installDom();
  const page = await import(
    "../../../src/mergecraft/friend/static/pages/pipeline.js"
  );
  const seeded = { models: ["anthropic/claude-sonnet"], push: "restricted" };
  page.seedStore("remote-9", seeded);
  const previewBodies = [];
  const view = { ...PIPELINE.view, layout: { width: 600, height: 400, nodes: {}, paths: [] } };
  const api = async (path, options = {}) => {
    if (path.endsWith("/catalog")) {
      return { lenses: [], providers: [], limits: { timeoutS: { max: 900 } } };
    }
    if (path.endsWith("/pipeline/check")) {
      assert.deepEqual(options.body.document, seeded);
      return { view, issues: [] };
    }
    if (path.endsWith("/pipeline/preview")) {
      previewBodies.push(options.body);
      return { files: [], issues: [] };
    }
    if (path.endsWith("/pipeline")) {
      return { commented: false, view, document: {}, hashes: {}, issues: [] };
    }
    throw new Error(`unexpected request: ${path}`);
  };
  await page.render({
    api,
    workspaceId: "remote-9",
    reload: () => {},
    session: { features: ["pipeline"] },
  });
  for (let index = 0; index < 4; index += 1) {
    await new Promise((resolve) => setImmediate(resolve));
  }
  assert.deepEqual(previewBodies[previewBodies.length - 1].document, seeded);
  assert.ok(created.length > 0);
});

test("a changed file offers the dirty draft before checking or applying it", async () => {
  const { created } = installDom();
  const page = await import("../../../src/mergecraft/friend/static/pages/pipeline.js");
  const workspaceId = "lib-team";
  const draft = { push: "restricted" };
  page.seedStore(workspaceId, draft);
  page.rememberHashes(workspaceId, { config: "old" });
  const reads = [];
  const api = async (path) => {
    reads.push(path);
    return { ...PIPELINE, document: {}, hashes: { config: "changed" } };
  };
  let reloads = 0;
  const section = await page.render({ api, workspaceId, reload() { reloads += 1; } });
  assert.match(textOf(section), /Recover draft/);
  assert.deepEqual(reads, ["/api/workspaces/lib-team/pipeline"]);
  assert.deepEqual(page.storeFor(workspaceId).current(), draft);
  created.find((node) => node.textContent === "Reload from disk").listeners.click();
  assert.equal(reloads, 1);
  assert.equal(page.storeFor(workspaceId), null);
});
