import test from "node:test";
import assert from "node:assert/strict";

import { checkReply } from "../../../src/mergecraft/friend/static/hosted-model.js";
import {
  badge,
  contractAccepted,
  createLaptopHost,
  keyLink,
  MY_CI_CONTRACTS,
} from "../../../src/mergecraft/friend/static/my-ci-laptop.js";

const REPO = "o/r";
const ORIGIN = "https://my-ci.example";
const TAB = `${ORIGIN}/?view=mergecraft`;
const COMMIT = "c".repeat(40);

const SLOT = { label: "Primary", model: "openai/gpt-5", credential: "OPENAI_API_KEY" };
const SETTINGS = {
  review: true,
  failureThreshold: "major",
  ciRequiresReview: false,
  timeoutSeconds: 3000,
  tokenCeiling: null,
  publishWorkflowReview: false,
  runBotPrs: false,
};

const LOAD = {
  repo: REPO,
  revision: "a4ff1559f95837bf",
  settings: SETTINGS,
  pipeline: [[SLOT]],
  secretNames: ["OPENAI_API_KEY"],
  baseText: "agents:\n  verifier: {role: verifier}\n",
  base: { branch: "main", commit: COMMIT, present: true, error: null },
};

const EFFECTIVE = {
  config: { agents: { reviewer: { role: "reviewer", modelChain: ["openai/gpt-5"] } } },
  origins: { agents: { reviewer: "my-ci" }, keys: {} },
  fixed: [],
  blockers: [],
  secretNames: ["OPENAI_API_KEY"],
  base: { branch: "main", commit: COMMIT, present: true },
};

const VIEW = { agents: [], edges: [], issues: [], layout: { nodes: {} }, stages: [] };

function fakeApi(answers = {}) {
  const calls = [];
  async function api(path, options = {}) {
    calls.push({ path, method: options.method || "GET", body: options.body });
    if (path.endsWith("/my-ci/compute/check")) {
      return { document: { agents: { verifier: { role: "verifier" } } }, issues: [] };
    }
    if (path.endsWith("/pipeline/check")) {
      return { document: { agents: { verifier: { role: "verifier" } } }, issues: [] };
    }
    if (path.endsWith("/effective")) {
      return EFFECTIVE;
    }
    if (path.includes("/compute/")) {
      return VIEW;
    }
    if (path.endsWith("/review")) {
      if (answers.reviewError) {
        const error = new Error(answers.reviewError.message);
        error.code = answers.reviewError.code;
        throw error;
      }
      return { revision: "b5" };
    }
    return LOAD;
  }
  return { api, calls };
}

function host(options = {}) {
  const { api, calls } = fakeApi(options.answers);
  const stored = [];
  const went = [];
  const opened = [];
  const dirty = [];
  const instance = createLaptopHost({
    api,
    repo: REPO,
    mode: options.mode || "run",
    theme: "light",
    origin: ORIGIN,
    tab: TAB,
    workspace: options.workspace === undefined ? { id: "local", commit: COMMIT } : options.workspace,
    storeDocument: (document) => stored.push(document),
    go: (hash) => went.push(hash),
    onDirty: (value) => dirty.push(value),
    onOpen: (url) => opened.push(url),
  });
  return { instance, calls, stored, went, opened, dirty };
}

test("the laptop page accepts my-ci's agent contracts 1 and 2", () => {
  assert.deepEqual(MY_CI_CONTRACTS, [1, 2]);
  assert.equal(contractAccepted(1), true);
  assert.equal(contractAccepted(2), true);
  for (const value of [0, 3, null, "1", undefined]) {
    assert.equal(contractAccepted(value), false, String(value));
  }
});

test("ready answers the shape checkReply accepts", async () => {
  const { instance } = host();
  const reply = checkReply("ready", await instance.request("ready", { contract: 1 }));
  assert.equal(reply.contract, 1);
  assert.equal(reply.repo, REPO);
  assert.equal(reply.readOnly, false);
});

test("ready is readOnly for a mode other than run", async () => {
  const { instance } = host({ mode: "watch" });
  const reply = await instance.request("ready", { contract: 1 });
  assert.equal(reply.readOnly, true);
});

test("load reads the repository route and drops the extra repo key", async () => {
  const { instance, calls } = host();
  const reply = checkReply("load", await instance.request("load", {}));
  assert.deepEqual(calls[0], { path: `/api/my-ci/repos/${REPO}`, method: "GET", body: undefined });
  assert.equal(reply.revision, "a4ff1559f95837bf");
  assert.equal("repo" in reply, false);
});

test("effective relays the draft", async () => {
  const { instance, calls } = host();
  const draft = { baseText: LOAD.baseText, settings: SETTINGS, pipeline: [[SLOT]] };
  const reply = checkReply("effective", await instance.request("effective", draft));
  assert.deepEqual(calls[0], {
    path: `/api/my-ci/repos/${REPO}/effective`,
    method: "POST",
    body: draft,
  });
  assert.equal(reply.secretNames[0], "OPENAI_API_KEY");
});

test("compute maps every name to the loopback compute route only", async () => {
  const { instance, calls } = host();
  const reply = checkReply("view", await instance.request("compute", { name: "view", body: { x: 1 } }));
  assert.deepEqual(calls, [
    { path: "/api/my-ci/compute/view", method: "POST", body: { x: 1 } },
  ]);
  assert.deepEqual(reply, VIEW);
});

test("save-my-ci sends one PUT with the revision and drops the summary", async () => {
  const { instance, calls } = host();
  const payload = { revision: "a4ff1559f95837bf", settings: SETTINGS, pipeline: [[SLOT]], summary: ["x"] };
  assert.deepEqual(await instance.request("save-my-ci", payload), { revision: "b5" });
  assert.deepEqual(calls, [
    {
      path: `/api/my-ci/repos/${REPO}/review`,
      method: "PUT",
      body: { revision: "a4ff1559f95837bf", settings: SETTINGS, pipeline: [[SLOT]] },
    },
  ]);
});

test("a refused save is read-only afterwards and names the missing scope", async () => {
  const { instance } = host({ answers: { reviewError: { code: "forbidden", message: "bad" } } });
  await assert.rejects(
    instance.request("save-my-ci", { revision: "x", settings: SETTINGS, pipeline: [] }),
    (error) => /write-config/.test(error.message),
  );
  const reply = await instance.request("ready", { contract: 1 });
  assert.equal(reply.readOnly, true);
});

test("save-base hands the checked document to the store and replies cancelled", async () => {
  const { instance, calls, stored, went } = host();
  await assert.rejects(
    instance.request("save-base", {
      baseCommit: COMMIT,
      configText: "agents:\n  verifier: {role: verifier}\n",
      summary: [],
    }),
    (error) => error.code === "cancelled",
  );
  assert.equal(calls[0].path, "/api/my-ci/compute/check");
  assert.equal(calls[0].method, "POST");
  assert.equal(calls[0].body.configText, "agents:\n  verifier: {role: verifier}\n");
  assert.deepEqual(stored, [{ agents: { verifier: { role: "verifier" } } }]);
  assert.deepEqual(went, ["#/save/local"]);
});

test("save-base does nothing when the two commits differ", async () => {
  const { instance, calls, stored, went } = host({
    workspace: { id: "local", commit: "d".repeat(40) },
  });
  await assert.rejects(
    instance.request("save-base", { baseCommit: COMMIT, configText: "x", summary: [] }),
    (error) => error.code === "stale",
  );
  assert.deepEqual(calls, []);
  assert.deepEqual(stored, []);
  assert.deepEqual(went, []);
});

test("set-key opens the my-ci tab and stores nothing", async () => {
  const { instance, opened } = host();
  assert.deepEqual(await instance.request("set-key", { name: "OPENAI_API_KEY" }), { stored: false });
  assert.deepEqual(opened, [`${TAB}&repo=${encodeURIComponent(REPO)}`]);
});

test("preview and try are unknown-type", async () => {
  const { instance } = host();
  for (const type of ["preview", "try"]) {
    await assert.rejects(instance.request(type, {}), (error) => error.code === "unknown-type");
  }
});

test("dirty and open reach the page callbacks", async () => {
  const { instance, dirty, opened } = host();
  await instance.request("dirty", { dirty: true });
  await instance.request("open", { target: "configure" });
  assert.deepEqual(dirty, [true]);
  assert.equal(opened.length, 1);
});

test("badge marks only a row my-ci reviews", () => {
  assert.equal(badge({ repo: "o/r", myCi: { mode: "run", review: true } }), "runs on my-ci");
  assert.equal(badge({ repo: "o/other" }), null);
  assert.equal(badge({ repo: "o/off", myCi: { mode: "off", review: false } }), null);
});

test("keyLink refuses a tab that is not the my-ci origin", () => {
  assert.equal(keyLink(TAB, REPO), `${TAB}&repo=${encodeURIComponent(REPO)}`);
  assert.equal(keyLink("javascript:alert(1)", REPO), null);
  assert.equal(keyLink("", REPO), null);
});

test("laptop validation survives save navigation, preserves newer edits and hides unavailable preview", async () => {
  const { readFileSync } = await import("node:fs");
  const { installDom, textOf, allElements } = await import("./dom-stub.js");
  const { flush } = await import("./fake-host.js");
  const { render } = await import("../../../src/mergecraft/friend/static/pages/my-ci.js");
  installDom();
  const address = "#/my-ci/o/r";
  globalThis.window = { location: { hash: address } };
  const fixture = (kind) => JSON.parse(readFileSync(
    new URL(`../hosted/contract/compute/view-shape-two.${kind}.json`, import.meta.url), "utf8",
  )).body;
  const { pipeline, effective } = fixture("request");
  const calls = [];
  let refuseFirst;
  let acknowledge;
  let saved;
  const api = async (path, { body } = {}) => {
    calls.push({ path, body });
    if (path === "/api/my-ci") return { state: "ok", writable: true };
    if (path === "/api/my-ci/repos") return [{ repo: REPO, mode: "run" }];
    if (path.endsWith("/o/r")) return { ...LOAD, pipeline, ...saved };
    if (path.endsWith("/review")) {
      return new Promise((resolve) => {
        acknowledge = () => {
          saved = { ...body, revision: "changed" };
          resolve({ revision: saved.revision });
        };
      });
    }
    if (path.endsWith("/effective")) return effective;
    if (path.endsWith("/check")) return { issues: [], document: {} };
    if (path.endsWith("/view")) return fixture("answer");
    if (path.endsWith("/edit")) return { configText: LOAD.baseText + "# analyzer change", issues: [] };
    if (path.endsWith("/route")) return { base: [], myCi: [], refused: [] };
    if (path.endsWith("/stage-schema")) {
      const properties = body.id === "my-ci"
        ? { timeoutSeconds: { type: "integer", maximum: 3000 } }
        : { analyzers: { type: "object", properties: {}, "x-analyzers": [
          { id: "actionlint", category: "CI", default: false, files: ["*.yml"] },
        ] } };
      return { schema: { type: "object", properties } };
    }
    if (path.endsWith("/stage-parse")) {
      const timeout = JSON.parse(body.text).timeoutSeconds;
      if (timeout === 3060) return new Promise((resolve, reject) => { refuseFirst = reject; });
      if (timeout > 3000) throw new Error("Maximum is 3000");
      return {};
    }
    throw new Error(`Unexpected request ${path}`);
  };
  const args = { api, session: { workspaces: [{ repo: REPO, id: "local", baseCommit: COMMIT }] } };
  try {
    let shell = await render(args);
    const select = async (id) => {
      shell.querySelector(`[data-node="${id}"]`).fire("click");
      await flush();
    };
    const field = () => shell.querySelector('[data-field="timeoutSeconds"]').querySelector("input");
    const change = async (value) => {
      field().value = value;
      field().fire("change");
      await flush();
    };
    const navigate = async (hash) => {
      window.location.hash = hash;
      shell = await render({ ...args, previous: shell });
      await flush();
    };
    await select("reviewer");
    const credential = () => shell.querySelector('[aria-label="Credential"]');
    const original = credential().value;
    const enter = async (value) => {
      credential().value = value;
      credential().fire("change");
      await flush();
    };
    await enter("invalid-key");
    assert.match(textOf(shell), /Unsaved changes/);
    await navigate(address + "?save");
    assert.match(textOf(shell), /Invalid credential name/);
    assert.doesNotMatch(textOf(shell), /Nothing has changed/);
    await navigate(address);
    assert.equal(credential().value, "invalid-key");
    await enter(original);
    assert.doesNotMatch(textOf(shell), /Unsaved changes|Invalid credential name/);
    assert.ok(!JSON.stringify(calls).includes("invalid-key"));
    const required = shell.querySelector('[aria-label="Required"]');
    required.checked = false;
    required.fire("change");
    await flush();
    const effectiveCalls = () => calls.filter(({ path }) => path.endsWith("/effective"));
    assert.equal(effectiveCalls().at(-1).body.pipeline[0].required, false);
    await select("analyzers");
    assert.ok(textOf(shell).includes("Analyzer library"), textOf(shell));
    shell.querySelector('[aria-label="actionlint On"]').fire("click");
    await flush();
    const edit = calls.find(({ path }) => path.endsWith("/edit"));
    assert.deepEqual(edit.body.operations, [{
      kind: "stage.set", path: "analyzers.overrides.actionlint.enabled", value: true,
    }]);
    await select("my-ci");
    await change("3060");
    await change("2500");
    refuseFirst(new Error("Late refusal"));
    await flush();
    assert.equal(field().value, "2500");
    assert.ok(!textOf(shell).includes("Late refusal"));
    await change("3100");
    assert.equal(field().value, "3100");
    assert.equal(field().getAttribute("aria-invalid"), "true");
    await navigate(address + "?save");
    assert.ok(!textOf(shell).includes("Preview"));
    const buttons = () => allElements(shell).filter((node) => node.tagName === "BUTTON");
    assert.equal(buttons().find((node) => textOf(node).startsWith("Save in my-ci")).disabled, true);
    assert.equal(buttons().find((node) => textOf(node).startsWith("Open a pull request")).disabled, true);
    buttons().find((node) => textOf(node) === "Review unresolved my-ci settings").fire("click");
    assert.equal(window.location.hash, address);
    await navigate(address);
    assert.equal(field().value, "3100");
    await change("3000");
    await navigate(address + "?save");
    assert.ok(!buttons().find((node) => textOf(node).startsWith("Save in my-ci")).disabled);
    assert.equal(calls.filter(({ path }) => path.endsWith("/o/r")).length, 1);
    assert.ok(!calls.some(({ path }) => /\/(preview|try|review)$/.test(path)));
    const save = buttons().find((node) => textOf(node).startsWith("Save in my-ci"));
    save.fire("click");
    await flush();
    await navigate(address);
    await change("2800");
    await select("reviewer");
    const updated = shell.querySelector('[aria-label="Required"]');
    updated.checked = true;
    updated.fire("change");
    await flush();
    acknowledge();
    await flush();
    const latest = effectiveCalls().at(-1).body;
    assert.equal(latest.settings.timeoutSeconds, 2800);
    assert.equal(latest.pipeline[0].required, true);
    assert.ok(latest.baseText.includes("# analyzer change"));
    await navigate(address + "?save");
    assert.ok(buttons().some((node) => textOf(node).startsWith("Save in my-ci")));
    assert.equal(calls.filter(({ path }) => path.endsWith("/review")).length, 1);
  } finally {
    delete globalThis.window;
  }
});
