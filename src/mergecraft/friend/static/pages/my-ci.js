/**
 * The laptop page for one repository my-ci reviews. It builds the same draft
 * the hosted page builds from my-ci's `load`, draws the hosted pipeline and
 * save screens with a context over the loopback routes, and hands a base change
 * to the laptop's own Review-and-save page. Every string my-ci sends is drawn
 * as text; the page decides no validity and writes no YAML itself.
 */

import {
  applyPipelineOperation,
  checkReply,
  createRefresher,
  ownerOf,
} from "../hosted-model.js";
import { stageApi } from "../bridge.js";
import { validateSetting } from "../setting-editor.js";
import { matchRoute } from "../router.js";
import { createStore } from "../store.js";
import { element, notice } from "../widgets.js";
import {
  contractAccepted,
  createLaptopHost,
  MY_CI_CONTRACTS,
} from "../my-ci-laptop.js";
import { render as renderPipeline } from "./hosted-pipeline.js";
import { render as renderSave } from "./hosted-save.js";

// Only the currently mounted shell can resume the same repository's save
// or edit view. A new page or API session always starts from a fresh load.
const mounted = new WeakMap();
const ROUTES = [{ path: "/my-ci/:owner/:name" }];
const THEMES = ["light", "dark"];
const READ_ONLY = "my-ci does not run this repository; nothing can be saved from here";

function routeFromHash() {
  const hash = window.location.hash.replace(/^#/, "") || "/";
  const [path, query] = hash.split("?");
  const matched = matchRoute(ROUTES, path);
  if (!matched) {
    return null;
  }
  return {
    owner: matched.params.owner,
    name: matched.params.name,
    save: query === "save",
  };
}

function drawText(tag, className, text) {
  const node = element(tag, className);
  node.textContent = text;
  return node;
}

function themeName() {
  if (typeof window.matchMedia !== "function") {
    return "light";
  }
  return window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
}

/** Return the laptop save view for one my-ci repository. */
export function myCiSaveHref(owner, name) {
  return `#/my-ci/${encodeURIComponent(owner)}/${encodeURIComponent(name)}?save`;
}

/**
 * Take one `load` answer as the new baseline and draft. Reload is the only
 * caller that applies a fresh load; a stale refusal must not.
 */
export function applyLoadState(state, load, { preserveEdits = false } = {}) {
  if (!preserveEdits) state.settingEdits?.clear();
  state.base = load.base;
  state.revision = load.revision;
  state.secretNames = load.secretNames;
  state.loadBaseText = load.baseText;
  state.loadSettings = load.settings;
  state.loadPipeline = load.pipeline;
  state.draft = {
    baseText: load.baseText,
    settings: load.settings,
    pipeline: load.pipeline,
    log: [],
  };
  state.store = createStore(state.draft);
  state.lastDirty = false;
  return state;
}

/**
 * Record a stale refusal without touching the draft or its undo history; the
 * Reload button applies the fresh load through `applyLoadState`.
 */
export function staleState(state, fresh) {
  const moved = [];
  if (fresh.revision !== state.revision) {
    moved.push("my-ci's stored settings changed");
  }
  if (state.base && fresh.base.commit !== state.base.commit) {
    moved.push(
      `the default branch moved from ${state.base.commit.slice(0, 7)} to ${fresh.base.commit.slice(0, 7)}`,
    );
  }
  state.message = moved.join("; ") || "my-ci's stored data changed";
  state.needsReload = true;
  return state;
}

/**
 * Render the page for one my-ci repository and return its element.
 */
export async function render({ api, session, previous }) {
  const route = routeFromHash();
  if (!route) {
    return notice("Unknown page.");
  }
  const repo = `${route.owner}/${route.name}`;
  const active = mounted.get(previous);
  if (active?.repo === repo && active.api === api && active.route.save !== route.save) {
    active.route.save = route.save;
    await active.draw();
    return previous;
  }
  const shell = element("section", "hosted-shell");
  const header = element("header", "card page-head");
  header.appendChild(drawText("h1", "repo-name", repo));
  shell.appendChild(header);
  const content = element("div", "hosted-content");
  shell.appendChild(content);

  let meta;
  try {
    meta = await api("/api/my-ci");
  } catch (error) {
    content.appendChild(notice(error.message));
    return shell;
  }
  if (meta.state !== "ok") {
    content.appendChild(
      notice(meta.reason || "my-ci cannot serve this repository right now."),
    );
    const back = element("a", "small", "Back to the repositories");
    back.setAttribute("href", "#/repos");
    content.appendChild(back);
    return shell;
  }

  let row = null;
  try {
    const rows = await api("/api/my-ci/repos");
    row = (rows || []).find((item) => String(item.repo).toLowerCase() === repo.toLowerCase());
  } catch (error) {
    content.appendChild(notice(error.message));
    return shell;
  }
  if (!row) {
    content.appendChild(notice("my-ci does not list this repository."));
    return shell;
  }

  let workspace = (session.workspaces || []).find(
    (item) =>
      String(item.repo || "").toLowerCase() === repo.toLowerCase() && item.baseCommit,
  );
  if (workspace === undefined) {
    try {
      workspace = await api(`/api/repos/${route.owner}/${route.name}/open`, { method: "POST" });
    } catch {
      workspace = null;
    }
  }

  const state = {
    repo,
    readOnly: row.mode !== "run" || meta.writable === false,
    base: null,
    revision: null,
    secretNames: [],
    draft: null,
    store: null,
    effective: null,
    view: null,
    baseIssues: [],
    checkDocument: null,
    selection: null,
    convertTo: null,
    addingReviewer: false,
    addingBackup: null,
    lastDirty: false,
    settingEdits: new Map(),
    analyzerFilters: {},
    absent: { preview: true, try: true },
    message: null,
    banner: null,
    needsReload: false,
    loadBaseText: null,
    loadSettings: null,
    loadPipeline: null,
  };

  const host = createLaptopHost({
    api,
    repo,
    mode: row.mode,
    theme: themeName(),
    origin: meta.origin,
    tab: meta.tab,
    workspace: workspace ? { id: workspace.id, commit: workspace.baseCommit } : null,
    readOnly: state.readOnly,
    storeDocument: (document) => {
      import("./pipeline.js").then((module) => {
        module.seedStore(workspace.id, document);
      });
    },
    go: (hash) => {
      window.location.hash = hash;
    },
    onDirty: () => {},
    onOpen: (url) => window.open(url, "_blank", "noopener,noreferrer"),
  });

  const draftNow = () => state.store.current();
  const refresh = createRefresher(() => reloadView());
  const sendDirty = () => {
    const dirty = state.store.isDirty() || state.settingEdits.size > 0;
    if (dirty === state.lastDirty) {
      return;
    }
    state.lastDirty = dirty;
    host.request("dirty", { dirty }).catch(() => {});
  };

  function applyLoad(load, options) {
    const previous = state.base;
    applyLoadState(state, load, options);
    if (previous && previous.commit !== load.base.commit) {
      state.banner = "The default branch has moved since this page read it";
    }
  }

  let renderId = 0;
  async function draw() {
    const id = ++renderId;
    const headerNode = problemHeader();
    shell.replaceChildren(headerNode, content);
    const page = route.save ? renderSave : renderPipeline;
    try {
      const node = await page(state, context);
      if (id === renderId) content.replaceChildren(node);
    } catch (error) {
      if (id === renderId) content.replaceChildren(notice(error.message));
    }
  }

  function problemHeader() {
    const node = element("header", "card page-head");
    node.appendChild(drawText("h1", "repo-name", repo));
    if (state.base) {
      const line = element("p", "base-revision");
      line.textContent = state.base.present
        ? `Base config: ${state.base.branch} @ ${String(state.base.commit).slice(0, 7)}`
        : `No \`.mergecraft/config.yaml\` on ${state.base.branch}`;
      node.appendChild(line);
    }
    if (state.readOnly) {
      node.appendChild(notice(state.readOnlyReason || READ_ONLY));
    }
    if (state.message) {
      node.appendChild(notice(state.message));
    }
    if (state.banner) {
      node.appendChild(notice(state.banner));
    }
    if (state.needsReload) {
      const reloadButton = element("button", "small", "Reload");
      reloadButton.type = "button";
      reloadButton.addEventListener("click", () => {
        context.reloadAll().catch(() => {});
      });
      node.appendChild(reloadButton);
    }
    return node;
  }

  async function reloadView() {
    const draft = draftNow();
    try {
      const effective = checkReply(
        "effective",
        await host.request("effective", {
          baseText: draft.baseText,
          settings: draft.settings,
          pipeline: draft.pipeline,
        }),
      );
      const view = checkReply(
        "view",
        await host.request("compute", {
          name: "view",
          body: {
            effective,
            settings: draft.settings,
            pipeline: draft.pipeline,
            baseIssues: state.baseIssues,
          },
        }),
      );
      state.effective = effective;
      state.view = view;
      state.message = null;
    } catch (error) {
      state.message = error.message;
    }
    await draw();
  }

  function commit(next, logEntries) {
    const draft = draftNow();
    state.store.push({
      baseText: next.baseText === undefined ? draft.baseText : next.baseText,
      settings: next.settings === undefined ? draft.settings : next.settings,
      pipeline: next.pipeline === undefined ? draft.pipeline : next.pipeline,
      log: [...(draft.log || []), ...(logEntries || [])],
    });
    state.draft = state.store.current();
    sendDirty();
    refresh().catch(() => {});
  }

  async function editBase(operations) {
    const draft = draftNow();
    try {
      const answer = await host.request("compute", {
        name: "edit",
        body: { configText: draft.baseText, operations },
      });
      if (typeof answer.configText !== "string") {
        throw new Error("my-ci's edit answer did not carry a configuration text");
      }
      commit({ baseText: answer.configText }, operations);
    } catch (error) {
      state.message = error.message;
      await draw();
    }
  }

  function commitPipeline(operation) {
    const draft = draftNow();
    try {
      const pipeline = applyPipelineOperation(draft.pipeline, operation);
      commit({ pipeline }, [operation]);
    } catch (error) {
      state.message = error.message;
      draw().catch(() => {});
    }
  }

  function setSetting(path, value) {
    return validateSetting({ state, host, commit, draw, sendDirty }, path, value);
  }

  function setStageValue(path, value, unset) {
    const operation = { kind: "stage.set", path, value };
    if (unset) {
      operation.unset = true;
    }
    const origins = (state.effective && state.effective.origins) || { agents: {}, keys: {} };
    if (ownerOf(operation, origins) !== "base") {
      return;
    }
    editBase([operation]);
  }

  function handleRefusal(error) {
    if (error.code === "stale") {
      // Keep the draft and its log; the Reload button applies a fresh load.
      host
        .request("load", {})
        .then((load) => {
          staleState(state, checkReply("load", load));
          return draw();
        })
        .catch((failure) => {
          state.message = failure.message;
          return draw();
        });
      return;
    }
    if (error.code === "read-only") {
      state.readOnly = true;
      state.readOnlyReason = error.message;
    }
    if (error.code !== "cancelled") {
      state.message = error.message;
    }
    draw().catch(() => {});
  }

  async function afterSave(keep) {
    const log = (state.draft && state.draft.log) || [];
    const origins = (state.effective && state.effective.origins) || { agents: {}, keys: {} };
    const baseOps = (log || []).filter((operation) => ownerOf(operation, origins) === "base");
    const load = checkReply("load", await host.request("load", {}));
    applyLoad(load, { preserveEdits: true });
    if (keep === "base" && baseOps.length) {
      try {
        const answer = await host.request("compute", {
          name: "edit",
          body: { configText: state.draft.baseText, operations: baseOps },
        });
        if (typeof answer.configText === "string") {
          state.store.push({ ...state.draft, baseText: answer.configText, log: baseOps });
          state.draft = state.store.current();
        }
      } catch (error) {
        state.message = error.message;
      }
    }
    await reloadView();
  }

  const context = {
    mode: "hosted",
    host,
    api: stageApi(host.request),
    pipelineHref: myCiSaveHref(route.owner, route.name).split("?")[0],
    saveHref: myCiSaveHref(route.owner, route.name),
    readOnly: state.readOnly,
    reload: () => draw().catch(() => {}),
    select: (id) => {
      const isAgent = ((state.view && state.view.agents) || []).some((agent) => agent.name === id);
      state.selection = { kind: isAgent ? "agent" : "stage", id };
      state.convertTo = null;
      draw().catch(() => {});
    },
    beginAddReviewer: () => {
      state.addingReviewer = true;
      draw().catch(() => {});
    },
    addChain: (slot) => {
      const draft = draftNow();
      state.addingReviewer = false;
      commitPipeline({ kind: "pipeline.add", index: draft.pipeline.length, chain: [slot] });
    },
    setSlot: (name, index, slot) =>
      commitPipeline({ kind: "slot.set", reviewer: name, index, slot }),
    moveSlot: (name, from, to) =>
      commitPipeline({ kind: "slot.move", reviewer: name, from, to }),
    removeSlot: (name, index) => commitPipeline({ kind: "slot.remove", reviewer: name, index }),
    beginAddBackup: (name) => {
      state.addingBackup = state.addingBackup === name ? null : name;
      draw().catch(() => {});
    },
    addBackupSlot: (name, index, slot) => {
      state.addingBackup = null;
      commitPipeline({ kind: "slot.set", reviewer: name, index, slot });
    },
    moveReviewer: (from, to) => commitPipeline({ kind: "pipeline.move", from, to }),
    removeReviewer: (index) => commitPipeline({ kind: "pipeline.remove", index }),
    convert: (name, chain) => {
      state.convertTo = null;
      commitPipeline({ kind: "agent.convert", name, chain });
    },
    setConvert: (name) => {
      state.convertTo = name;
      draw().catch(() => {});
    },
    setReviewer: (index, key, value) => commitPipeline({
      kind: "pipeline.set", reviewer: draftNow().pipeline[index]?.name, index, key, value,
    }),
    setSetting,
    setStageValue,
    editBase,
    setSkipPaths: (lines) => editBase([{ kind: "skipPaths.set", value: lines }]),
    setKey: async (name) => {
      if (state.readOnly) {
        return;
      }
      try {
        await host.request("set-key", { name });
      } catch (error) {
        state.message = error.message;
      }
    },
    route: (operations, origins) =>
      host.request("compute", { name: "route", body: { operations, origins } }),
    recomputeBase: (operations) =>
      host.request("compute", {
        name: "edit",
        body: { configText: state.loadBaseText, operations },
      }),
    saveMyCi: async (summary) => {
      if (state.readOnly || state.settingEdits.size) {
        return;
      }
      const draft = draftNow();
      try {
        const answer = await host.request("save-my-ci", {
          revision: state.revision,
          settings: draft.settings,
          pipeline: draft.pipeline,
          summary,
        });
        if (answer && answer.revision) {
          state.revision = answer.revision;
        }
        state.message = null;
        await afterSave("base");
      } catch (error) {
        handleRefusal(error);
      }
    },
    saveBase: async (summary) => {
      if (state.readOnly || state.settingEdits.size) {
        return;
      }
      const draft = draftNow();
      try {
        await host.request("save-base", {
          baseCommit: state.base.commit,
          configText: draft.baseText,
          summary,
        });
        state.message = null;
        await afterSave("my-ci");
      } catch (error) {
        handleRefusal(error);
      }
    },
    reloadAll: async () => {
      state.needsReload = false;
      state.banner = null;
      state.message = null;
      try {
        applyLoad(checkReply("load", await host.request("load", {})));
      } catch (error) {
        state.message = error.message;
      }
      await reloadView();
    },
    undo: () => {
      if (!state.store.undo()) {
        return;
      }
      state.draft = draftNow();
      sendDirty();
      refresh().catch(() => {});
    },
    redo: () => {
      if (!state.store.redo()) {
        return;
      }
      state.draft = draftNow();
      sendDirty();
      refresh().catch(() => {});
    },
  };

  let ready;
  try {
    ready = checkReply("ready", await host.request("ready", { contract: 1 }));
  } catch (error) {
    content.appendChild(notice(error.message));
    return shell;
  }
  if (!contractAccepted(ready.contract)) {
    content.appendChild(
      notice(
        `This page accepts my-ci contracts ${MY_CI_CONTRACTS.join(" and ")}; ` +
          `my-ci speaks contract ${ready.contract}.`,
      ),
    );
    return shell;
  }
  state.readOnly = ready.readOnly;
  context.readOnly = ready.readOnly;

  let load;
  try {
    load = checkReply("load", await host.request("load", {}));
  } catch (error) {
    content.appendChild(notice(error.message));
    return shell;
  }
  applyLoad(load);
  try {
    const check = checkReply(
      "check",
      await host.request("compute", { name: "check", body: { configText: state.draft.baseText } }),
    );
    state.baseIssues = check.issues;
    state.checkDocument = check.document;
  } catch (error) {
    state.message = error.message;
  }
  await reloadView();
  mounted.set(shell, { api, repo, route, draw });
  return shell;
}
