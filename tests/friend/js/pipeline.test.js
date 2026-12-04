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
  assert.match(text, /p0 anthropic\/claude-sonnet/);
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
