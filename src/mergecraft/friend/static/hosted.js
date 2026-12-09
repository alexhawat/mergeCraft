/**
 * The hosted entry page: handshake with the host, the draft and its edit loop,
 * then the two routed screens (the pipeline and the review-and-save page),
 * inside the host's frame. It talks only through `bridge.js`, keeps no key
 * value and draws every string the host sends as text.
 */

import { HOST_ORIGIN } from "./host-origin.js";
import { createBridge } from "./bridge.js";
import {
  applyPipelineOperation,
  applySettingsOperation,
  checkReply,
  createRefresher,
  ownerOf,
} from "./hosted-model.js";
import { createStore } from "./store.js";
import { matchRoute } from "./router.js";
import { element, notice } from "./widgets.js";
import { render as renderPipeline } from "./pages/hosted-pipeline.js";
import { render as renderSave } from "./pages/hosted-save.js";

const ROUTES = [
  { path: "/pipeline", render: renderPipeline },
  { path: "/save", render: renderSave },
];
const OUTSIDE_FRAME = "This page works only inside my-ci";
const READ_ONLY = "my-ci does not run this repository; nothing can be saved from here";
const THEMES = ["light", "dark"];

const main = document.getElementById("app");
const bridge = createBridge(window, HOST_ORIGIN);

const state = {
  repo: "",
  readOnly: false,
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
  message: null,
};

function drawText(tag, className, text) {
  const node = element(tag, className);
  node.textContent = text;
  return node;
}

/** Set the theme class from a value the host sent; an unknown one sets none. */
function setTheme(value) {
  for (const theme of THEMES) {
    document.documentElement.classList.remove(`theme-${theme}`);
  }
  if (THEMES.includes(value)) {
    document.documentElement.classList.add(`theme-${value}`);
  }
}

/** Draw the shell: the repository, the base revision and a content slot. */
function drawShell() {
  const shell = element("section", "hosted-shell");
  const header = element("header", "card page-head");
  header.appendChild(drawText("h1", "repo-name", state.repo));
  shell.appendChild(header);
  if (state.readOnly) {
    shell.appendChild(notice(READ_ONLY));
  }
  if (state.message) {
    shell.appendChild(notice(state.message));
  }
  const content = element("div", "hosted-content");
  shell.appendChild(content);
  main.replaceChildren(shell);
  return { header, content };
}

function drawBaseLine(header) {
  const base = state.base;
  if (!base) {
    return;
  }
  const line = element("p", "base-revision");
  if (base.present) {
    line.textContent = `Base config: ${base.branch} @ ${base.commit.slice(0, 7)}`;
  } else {
    line.textContent = `No \`.mergecraft/config.yaml\` on ${base.branch}`;
  }
  header.appendChild(line);
  if (base.error) {
    header.appendChild(drawText("p", "error", base.error));
  }
}

function draftNow() {
  return state.store.current();
}

function sendDirty() {
  const dirty = state.store.isDirty();
  if (dirty === state.lastDirty) {
    return;
  }
  state.lastDirty = dirty;
  bridge.request("dirty", { dirty }).catch(() => {});
}

/**
 * Ask my-ci for the effective config of the current draft, then the view, and
 * draw. Failures keep the draft and are shown as a notice.
 */
async function refresh() {
  const draft = draftNow();
  try {
    const effective = checkReply(
      "effective",
      await bridge.request("effective", {
        baseText: draft.baseText,
        settings: draft.settings,
        pipeline: draft.pipeline,
      }),
    );
    const view = checkReply(
      "view",
      await bridge.request("compute", {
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

const scheduleRefresh = createRefresher(() => refresh());

function commit(next, logEntries) {
  const draft = draftNow();
  state.store.push({
    baseText: next.baseText === undefined ? draft.baseText : next.baseText,
    settings: next.settings === undefined ? draft.settings : next.settings,
    pipeline: next.pipeline === undefined ? draft.pipeline : next.pipeline,
    log: [...(draft.log || []), ...(logEntries || [])],
  });
  sendDirty();
  scheduleRefresh().catch(() => {});
}

async function editBase(operations) {
  const draft = draftNow();
  try {
    const answer = await bridge.request("compute", {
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
    draw();
  }
}

function setSetting(path, value) {
  const draft = draftNow();
  let candidate;
  try {
    candidate = applySettingsOperation(draft.settings, {
      kind: "settings.set",
      path,
      value,
    });
  } catch (error) {
    state.message = error.message;
    draw();
    return;
  }
  bridge
    .request("compute", {
      name: "stage-parse",
      body: { stage: "my-ci", text: JSON.stringify(candidate) },
    })
    .then(() => commit({ settings: candidate }, [{ kind: "settings.set", path, value }]))
    .catch(async (error) => {
      state.message = error.message;
      await draw();
    });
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

function redraw() {
  draw().catch((error) => {
    state.message = error.message;
    draw();
  });
}

const context = {
  mode: "hosted",
  host: bridge,
  api: bridge.call,
  readOnly: false,
  reload: redraw,
  select: (id) => {
    const isAgent = ((state.view && state.view.agents) || []).some((agent) => agent.name === id);
    state.selection = { kind: isAgent ? "agent" : "stage", id };
    state.convertTo = null;
    redraw();
  },
  beginAddReviewer: () => {
    state.addingReviewer = true;
    redraw();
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
  removeSlot: (name, index) =>
    commitPipeline({ kind: "slot.remove", reviewer: name, index }),
  beginAddBackup: (name) => {
    state.addingBackup = state.addingBackup === name ? null : name;
    redraw();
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
    redraw();
  },
  setSetting,
  setStageValue,
  editBase,
  setSkipPaths: (lines) => editBase([{ kind: "skipPaths.set", value: lines }]),
  setKey: async (name) => {
    try {
      await bridge.request("set-key", { name });
      await reloadBase();
    } catch (error) {
      state.message = error.message;
      redraw();
    }
  },
  undo: () => {
    if (!state.store.undo()) {
      return;
    }
    sendDirty();
    scheduleRefresh().catch(() => {});
  },
  redo: () => {
    if (!state.store.redo()) {
      return;
    }
    sendDirty();
    scheduleRefresh().catch(() => {});
  },
};

async function draw() {
  const shell = drawShell();
  drawBaseLine(shell.header);
  const matched = matchRoute(ROUTES, window.location.hash || "#/pipeline");
  if (!matched) {
    shell.content.replaceChildren(notice("Unknown page."));
    return;
  }
  try {
    const page = await matched.route.render(state, context);
    shell.content.replaceChildren(page);
  } catch (error) {
    shell.content.replaceChildren(notice(error.message));
  }
}

async function reloadBase() {
  const load = checkReply("load", await bridge.request("load", {}));
  state.base = load.base;
  state.revision = load.revision;
  state.secretNames = load.secretNames;
  state.draft = {
    baseText: load.baseText,
    settings: load.settings,
    pipeline: load.pipeline,
    log: [],
  };
  state.store = createStore(state.draft);
  state.lastDirty = false;
  await refresh();
}

async function start() {
  if (window.parent === window) {
    main.replaceChildren(notice(OUTSIDE_FRAME));
    return;
  }
  let ready;
  try {
    ready = checkReply("ready", await bridge.request("ready", { contract: 1 }));
  } catch (error) {
    main.replaceChildren(notice(error.message));
    return;
  }
  if (ready.contract !== 1) {
    main.replaceChildren(
      notice(`This page speaks contract 1; my-ci speaks contract ${ready.contract}.`),
    );
    return;
  }
  state.repo = ready.repo;
  state.readOnly = ready.readOnly;
  context.readOnly = ready.readOnly;
  setTheme(ready.theme);
  bridge.onHostEvent((event) => {
    if (event.type === "theme") {
      setTheme(event.payload.theme);
    }
  });
  drawShell();

  let load;
  try {
    load = checkReply("load", await bridge.request("load", {}));
  } catch (error) {
    const shell = drawShell();
    shell.content.replaceChildren(notice(error.message));
    return;
  }
  state.base = load.base;
  state.revision = load.revision;
  state.secretNames = load.secretNames;
  state.draft = {
    baseText: load.baseText,
    settings: load.settings,
    pipeline: load.pipeline,
    log: [],
  };
  state.store = createStore(state.draft);

  try {
    const check = checkReply(
      "check",
      await bridge.request("compute", {
        name: "check",
        body: { configText: state.draft.baseText },
      }),
    );
    state.baseIssues = check.issues;
    state.checkDocument = check.document;
  } catch (error) {
    main.replaceChildren(notice(error.message));
    return;
  }
  await refresh();
  window.addEventListener("hashchange", () => {
    draw().catch(() => {});
  });
}

start();
