/**
 * The pure logic behind screens S2 and S3 (D16). No DOM: every function takes
 * and returns plain data, so it runs under `node --test` (K-UI 3).
 */

import test from "node:test";
import assert from "node:assert/strict";

const repos = await import("../../../src/mergecraft/friend/static/repos.js");

const ROWS = [
  {
    repo: "alex/one",
    private: false,
    archived: false,
    defaultBranch: "main",
    hasConfig: true,
    hasWorkflow: true,
    clone: null,
    writable: true,
  },
  {
    repo: "alex/two",
    private: true,
    archived: false,
    defaultBranch: "trunk",
    hasConfig: false,
    hasWorkflow: false,
    clone: { workspace: "clone-0" },
    writable: true,
  },
  {
    repo: "alex/archived",
    private: false,
    archived: true,
    defaultBranch: "main",
    hasConfig: true,
    hasWorkflow: true,
    clone: null,
    writable: false,
  },
];

function names(rows) {
  return rows.map((row) => row.repo);
}

test("filterRepos searches the repository name", () => {
  assert.deepEqual(names(repos.filterRepos(ROWS, "two", "all")), ["alex/two"]);
  assert.deepEqual(names(repos.filterRepos(ROWS, "ALEX", "all")).length, 3);
  assert.deepEqual(names(repos.filterRepos(ROWS, "nothing", "all")), []);
});

test("filterRepos applies each filter", () => {
  assert.deepEqual(names(repos.filterRepos(ROWS, "", "all")).length, 3);
  assert.deepEqual(names(repos.filterRepos(ROWS, "", "with")), ["alex/one", "alex/archived"]);
  assert.deepEqual(names(repos.filterRepos(ROWS, "", "without")), ["alex/two"]);
  assert.deepEqual(names(repos.filterRepos(ROWS, "", "local")), ["alex/two"]);
});

test("actionFor chooses edit, add or none", () => {
  assert.equal(repos.actionFor(ROWS[0]), "edit");
  assert.equal(repos.actionFor(ROWS[1]), "add");
  assert.equal(repos.actionFor(ROWS[2]), "none");
  assert.equal(repos.actionFor({ ...ROWS[1], writable: false }), "none");
  assert.equal(repos.actionFor({ ...ROWS[1], hasConfig: null }), "none");
});

test("targetLabel names the button for each target", () => {
  assert.equal(repos.targetLabel("pull-request"), "Open pull request");
  assert.equal(repos.targetLabel({ target: "commit", branch: "trunk" }), "Commit to trunk");
  assert.equal(repos.targetLabel("clone"), "Write to local clone");
  assert.equal(repos.targetLabel("library"), "Save to library");
});

test("staleChoices keeps the local dialog behaviour", () => {
  const stale = { status: 409, code: "stale" };
  const local = repos.staleChoices(stale, { kind: "local" });
  assert.equal(local.message, "The files changed on disk");
  assert.deepEqual(local.choices, ["reload", "keep"]);

  const differs = repos.staleChoices({ status: 409, code: "clone-differs" }, { kind: "local" });
  assert.equal(differs.message, "The files changed on disk");
  assert.deepEqual(differs.choices, ["reload", "keep"]);

  const remote = repos.staleChoices(stale, { kind: "remote" });
  assert.equal(remote.message, "Reload from GitHub");
  assert.deepEqual(remote.choices, ["reload-remote"]);

  assert.deepEqual(repos.staleChoices({ status: 500, code: null }, { kind: "local" }), {
    message: "",
    choices: [],
  });
});

test("saveFailure explains an error that is not a stale answer", () => {
  const advice = repos.saveFailure(
    {
      status: 502,
      code: "pull-request-failed",
      message: "branch mergecraft/friend-1 was created but the pull request failed: boom",
    },
    { kind: "remote" },
  );
  assert.match(advice.message, /pull request failed/);
  assert.deepEqual(advice.choices, []);

  const stale = repos.saveFailure({ status: 409, code: "stale" }, { kind: "remote" });
  assert.equal(stale.message, "Reload from GitHub");
  assert.deepEqual(stale.choices, ["reload-remote"]);
});

test("openPath builds the request that refreshes a repository", () => {
  assert.equal(repos.openPath({ repo: "alex/sample" }), "/api/repos/alex/sample/open");
  assert.equal(repos.openPath({ repo: "alex/sample" }, true), "/api/repos/alex/sample/open?refresh=1");
  assert.equal(repos.openPath({ repo: null }, true), null);
  assert.equal(repos.openPath({ repo: "alex/sample/extra" }), null);
});


test("chooseHashes keeps the hashes the editor captured", () => {
  assert.deepEqual(
    repos.chooseHashes({ config: "captured" }, { config: "re-read" }),
    { config: "captured" },
  );
  assert.deepEqual(repos.chooseHashes(null, { config: "re-read" }), { config: "re-read" });
  assert.deepEqual(repos.chooseHashes({}, { config: "re-read" }), { config: "re-read" });
});

test("savedMessage states what a finished save did", () => {
  assert.equal(repos.savedMessage("pull-request"), "Pull request opened.");
  assert.equal(repos.savedMessage("commit"), "Committed to the default branch.");
  assert.match(repos.savedMessage("clone"), /Nothing was committed/);
  assert.equal(repos.savedMessage("library"), "Saved to your library.");
});

test("saveFailure shows a path refusal or a write failure by its own message", () => {
  const unsafe = repos.saveFailure(
    {
      status: 409,
      code: "unsafe-path",
      message: ".mergecraft/config.yaml is a symbolic link or leaves the workspace",
    },
    { kind: "local" },
  );
  assert.match(unsafe.message, /symbolic link/);
  assert.deepEqual(unsafe.choices, []);

  const failed = repos.saveFailure(
    {
      status: 500,
      code: "write-failed",
      message: "the pipeline files could not be written; both files are unchanged",
    },
    { kind: "local" },
  );
  assert.match(failed.message, /both files are unchanged/);
  assert.deepEqual(failed.choices, []);
});
