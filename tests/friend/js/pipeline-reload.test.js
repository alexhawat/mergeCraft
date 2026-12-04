/**
 * The header "Reload" adopts the document on disk. After it, every request the
 * page makes carries the disk document, never the unsaved document the page was
 * holding before (a save right after a reload must not overwrite the change on
 * disk that the reload just drew).
 */

import test from "node:test";
import assert from "node:assert/strict";

import { installDom } from "./dom-stub.js";

const SESSION = { features: ["pipeline", "catalog"] };

const VIEW = {
  stages: [],
  agents: [],
  edges: [],
  layout: { width: 600, height: 400, nodes: {}, paths: [] },
};

/** Let the page's floating promises and its debounced diff settle. */
async function settle(rounds = 4) {
  for (let index = 0; index < rounds; index += 1) {
    await new Promise((resolve) => setImmediate(resolve));
  }
}

/** The status element the most recent render created is the one on the page. */
function lastStatus(created) {
  const statuses = created.filter((element) => element.className === "status");
  assert.ok(statuses.length > 0, "the page renders a status line");
  return statuses[statuses.length - 1];
}

function buttonWithText(created, label) {
  return created.find(
    (element) => element.tagName === "BUTTON" && element.textContent === label,
  );
}

test("the header Reload adopts the disk document and drops the unsaved edit", async () => {
  const { created } = installDom();
  const { render } = await import(
    "../../../src/mergecraft/friend/static/pages/pipeline.js"
  );

  let onDisk = "disk-1";
  const previewBodies = [];
  const api = async (path, options = {}) => {
    if (path.endsWith("/catalog")) {
      return { lenses: [], providers: [], limits: { timeoutS: { max: 900 } } };
    }
    if (path.endsWith("/pipeline/preview")) {
      previewBodies.push(options.body);
      return { files: [], issues: [] };
    }
    if (path.endsWith("/pipeline/edit")) {
      return { document: { version: "edited" }, view: VIEW, issues: [] };
    }
    if (path.endsWith("/pipeline")) {
      return {
        commented: false,
        view: VIEW,
        document: { version: onDisk },
        hashes: { config: "h1" },
        issues: [],
      };
    }
    throw new Error(`unexpected request: ${path}`);
  };

  let reloaded = null;
  const reload = () => {
    reloaded = render({ api, workspaceId: "local", reload, session: SESSION });
    return reloaded;
  };

  await render({ api, workspaceId: "local", reload, session: SESSION });
  await settle();

  const addReviewer = buttonWithText(created, "+ Reviewer");
  assert.ok(addReviewer, "the toolbar renders a + Reviewer button");
  addReviewer.listeners.click();
  await settle();

  assert.equal(
    lastStatus(created).textContent,
    "Unsaved changes",
    "the edit makes the page's document differ from the one on disk",
  );

  const reloadButton = buttonWithText(created, "Reload");
  assert.ok(reloadButton, "the header renders a Reload button");
  onDisk = "disk-2";
  reloadButton.listeners.click();
  await reloaded;
  await settle();

  assert.deepEqual(
    previewBodies[previewBodies.length - 1],
    { document: { version: "disk-2" } },
    "a reload sends the document it drew, not the page's unsaved edit",
  );
  assert.equal(
    lastStatus(created).textContent,
    "Saved",
    "the page reports no unsaved changes once it holds the disk document again",
  );
});
