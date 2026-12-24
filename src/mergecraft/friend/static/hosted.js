/**
 * The hosted entry page: handshake with the host, the draft and its edit loop,
 * then the two routed screens (the pipeline and the review-and-save page),
 * inside the host's frame. It talks only through `bridge.js`, keeps no key
 * value and draws every string the host sends as text.
 */

import { HOST_ORIGIN } from "./host-origin.js";
import { createBridge } from "./bridge.js";
import {
  absentControls,
  applyPipelineOperation,
  applySettingsOperation,
  checkReply,
  createRefresher,
  hideAfterRefusal,
  ownerOf,
  toShape2,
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
const CONTRACT = 2;
const OUTSIDE_FRAME = "This page works only inside my-ci";
const CHANGED_ELSEWHERE = "my-ci's stored data changed elsewhere";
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
  status: null,
  banner: null,
  needsReload: false,
  writing: false,
  reloadAsked: false,
  rejectedSetting: null,
  loadBaseText: null,
  loadSettings: null,
  loadPipeline: null,
  catalog: null,
  absent: absentControls(),
  templateId: "",
  templateNames: {},
  pulls: [],
  pullsLoaded: false,
  previewSequence: 0,
  effectiveDraft: null,
  retryPending: false,
  saveResults: {},
  previewPull: null,
  previewSkip: null,
  plan: null,
  pullError: null,
  runId: null,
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
  for (const result of Object.values(state.saveResults)) {
    const status = notice(result);
    status.setAttribute("role", "status");
    shell.appendChild(status);
  }
  if (state.status) {
    const status = notice(state.status);
    status.setAttribute("role", "status");
    shell.appendChild(status);
  }
  if (state.banner) {
    shell.appendChild(notice(state.banner));
  }
  if (state.needsReload) {
    const reload = element("button", "small", "Reload");
    reload.type = "button";
    reload.addEventListener("click", () => {
      context.reloadAll().catch(() => {});
    });
    shell.appendChild(reload);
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
  clearPreview();
  state.effectiveDraft = null;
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
    state.effectiveDraft = draft;
    state.effective = effective;
    state.view = view;
    state.message = null;
  } catch (error) {
    state.message = error.message;
  }
  await draw();
}

const scheduleRefresh = createRefresher(() => refresh());

/** Take a reload the host asked for: at once, or on request when the draft has edits. */
function hostReload() {
  if (state.store && state.store.isDirty()) {
    state.banner = CHANGED_ELSEWHERE;
    state.needsReload = true;
    redraw();
  } else {
    context.reloadAll().catch(() => {});
  }
}

/**
 * Ask the host for a write and return its answer. A `reload` event that arrives
 * before the answer is about this write, not a change made elsewhere; it is taken
 * afterwards only when the write changed nothing.
 */
async function hostWrite(type, payload) {
  state.writing = true;
  state.reloadAsked = false;
  state.status = null;
  let wrote = false;
  try {
    const answer = await bridge.request(type, payload);
    wrote = !(answer && answer.stored === false);
    return answer;
  } finally {
    state.writing = false;
    if (state.reloadAsked && !wrote) {
      hostReload();
    }
  }
}

/** Drop what the page said about an earlier action: the draft has moved on. */
function clearFeedback() {
  clearPreview();
  state.saveResults = {};
  state.status = null;
  state.rejectedSetting = null;
}

function commit(next, logEntries) {
  clearFeedback();
  const draft = draftNow();
  state.store.push({
    baseText: next.baseText === undefined ? draft.baseText : next.baseText,
    settings: next.settings === undefined ? draft.settings : next.settings,
    pipeline: next.pipeline === undefined ? draft.pipeline : next.pipeline,
    log: [...(draft.log || []), ...(logEntries || [])],
  });
  state.draft = state.store.current();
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
    const pipeline = toShape2(applyPipelineOperation(draft.pipeline, operation));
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
      const kept = `The draft keeps ${JSON.stringify(draft.settings[path] ?? null)}.`;
      state.message = error.message;
      state.rejectedSetting = { path, value, message: `${error.message}. ${kept}` };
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

async function loadCatalog() {
  try {
    const catalog = checkReply(
      "catalog",
      await bridge.request("compute", {
        name: "catalog",
        body: { configText: state.draft.baseText },
      }),
    );
    state.catalog = catalog;
  } catch (error) {
    state.catalog = null;
    if (error.code !== "unknown-type") {
      state.message = error.message;
    }
  }
}

async function loadPulls() {
  if (state.pullsLoaded) {
    return;
  }
  state.pullsLoaded = true;
  if (state.absent.preview) {
    return;
  }
  const draft = draftNow();
  try {
    const answer = checkReply(
      "preview",
      await bridge.request("preview", {
        pull: null,
        settings: draft.settings,
        pipeline: draft.pipeline,
        baseText: draft.baseText,
      }),
    );
    state.pulls = answer.pulls;
    state.pullError = null;
  } catch (error) {
    state.absent = hideAfterRefusal(state.absent, "preview", error);
    if (error.code !== "unknown-type") {
      state.pullError = error.message;
    }
  }
}

// A pull selection owns both the skip check and the later plan request.
// Invalidate even on Undo to a previously selected snapshot.
function clearPreview() {
  state.previewSequence += 1;
  state.previewPull = null;
  state.previewSkip = null;
  state.plan = null;
  state.runId = null;
  state.pullError = null;
}

async function previewPull(number) {
  clearPreview();
  if (number === null) return draw();
  const draft = draftNow();
  const sequence = state.previewSequence;
  const current = () => sequence === state.previewSequence && draftNow() === draft;
  state.previewPull = number;
  if (state.effectiveDraft !== draft || state.settingEdits?.size) {
    state.pullError = "Check your draft and resolve pending settings before previewing.";
    return draw();
  }
  try {
    const answer = checkReply(
      "preview",
      await bridge.request("preview", {
        pull: number,
        settings: draft.settings,
        pipeline: draft.pipeline,
        baseText: draft.baseText,
      }),
    );
    if (!current()) return;
    state.previewSkip = answer.skip;
    if (!answer.pull) throw new Error("Pull request unavailable. Choose another pull request.");
    const plan = checkReply(
      "plan",
      await bridge.request("compute", {
        name: "plan",
        body: { effective: state.effective, pull: { ...answer.pull, paths: [] } },
      }),
    );
    if (!current()) return;
    state.plan = plan;
  } catch (error) {
    if (!current()) return;
    state.absent = hideAfterRefusal(state.absent, "preview", error);
    if (error.code !== "unknown-type") state.pullError = "Preview unavailable. " + error.message;
  }
  await draw();
}

async function tryRun(selected) {
  const number = state.previewPull;
  const sequence = state.previewSequence;
  if (number !== selected || number === null || !state.plan || state.readOnly ||
      (state.previewSkip && state.previewSkip.code !== "skip-paths-undetermined") || state.store.isDirty() ||
      state.settingEdits?.size || state.retryPending || state.needsReload) return;
  state.retryPending = true;
  try {
    const answer = checkReply("try", await bridge.request("try", { pull: number }));
    if (sequence !== state.previewSequence) return;
    state.runId = answer.run;
    await bridge.request("open", { target: "run", id: String(answer.run) });
  } catch (error) {
    if (sequence !== state.previewSequence) return;
    state.absent = hideAfterRefusal(state.absent, "try", error);
    if (error.code !== "unknown-type") state.message = error.message;
  } finally {
    state.retryPending = false;
    await draw();
  }
}

function resetGroup(group) {
  if (state.writing) return;
  const draft = draftNow();
  const defaults = group === "base"
    ? { baseText: state.loadBaseText }
    : { pipeline: state.loadPipeline, settings: state.loadSettings };
  const log = draft.log.filter((op) => ownerOf(op, state.effective.origins) !== group);
  state.store.push({ ...draft, ...defaults, log });
  state.draft = draftNow();
  clearFeedback();
  sendDirty();
  scheduleRefresh().catch(() => {});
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
  setReviewer: (index, key, value) => {
    const reviewers = state.draft.pipeline || [];
    const reviewer = reviewers[index];
    commitPipeline({
      kind: "pipeline.set",
      reviewer: reviewer ? reviewer.name : undefined,
      index,
      key,
      value,
    });
  },
  chooseTemplate: (id) => {
    state.templateId = id;
    state.templateNames = {};
    redraw();
  },
  nameTemplateSlot: (reviewerIndex, slotIndex, name) => {
    state.templateNames[`${reviewerIndex}:${slotIndex}`] = name;
    redraw();
  },
  applyTemplate: (pipeline) => {
    state.templateId = "";
    state.templateNames = {};
    const next = toShape2(pipeline);
    // The replacement is logged like any other my-ci edit, so a later reload
    // replays it; `local` keeps it off the wire (the host has no such operation).
    commit({ pipeline: next }, [{ kind: "template.apply", local: true, pipeline: next }]);
  },
  addLensAgent: (lens, after) => {
    const operation = { kind: "agent.create", role: "reviewer", lens };
    if (after) {
      operation.after = after;
    }
    editBase([operation]);
  },
  previewPull,
  resetGroup,
  tryRun,
  openRun: (id) => {
    bridge.request("open", { target: "run", id: String(id) }).catch(() => {});
  },
  setSetting,
  setStageValue,
  editBase,
  setSkipPaths: (lines) => editBase([{ kind: "skipPaths.set", value: lines }]),
  setKey: async (name) => {
    if (state.readOnly) {
      return;
    }
    try {
      const answer = await hostWrite("set-key", { name });
      if (!answer || answer.stored !== true) {
        return;
      }
      // Only the stored key names changed: the draft and its history stay.
      const load = checkReply("load", await bridge.request("load", {}));
      state.secretNames = load.secretNames;
      state.status = `Key ${name} stored.`;
      if (load.revision !== state.revision) {
        state.banner = CHANGED_ELSEWHERE;
        state.needsReload = true;
      }
      await refresh();
    } catch (error) {
      state.message = error.message;
      redraw();
    }
  },
  route: (operations, origins) =>
    bridge.request("compute", {
      name: "route",
      body: { operations, origins },
    }),
  recomputeBase: (operations) =>
    bridge.request("compute", {
      name: "edit",
      body: { configText: state.loadBaseText, operations },
    }),
  saveMyCi: async (summary) => {
    if (state.readOnly) {
      return;
    }
    const draft = draftNow();
    try {
      const answer = await hostWrite("save-my-ci", {
        revision: state.revision,
        settings: draft.settings,
        pipeline: draft.pipeline,
        summary,
      });
      if (answer && answer.revision) {
        state.revision = answer.revision;
      }
      state.message = null;
      state.saveResults.settings = "Saved in my-ci. The change applies from the next run or retry.";
      await afterSave("base");
    } catch (error) {
      await handleRefusal(error);
    }
  },
  saveBase: async (summary) => {
    if (state.readOnly) {
      return;
    }
    const draft = draftNow();
    try {
      const answer = await hostWrite("save-base", {
        baseCommit: state.base.commit,
        configText: draft.baseText,
        summary,
      });
      state.message = null;
      const pull = answer && Number.isInteger(answer.number) ? ` #${answer.number}` : "";
      const url = answer && typeof answer.url === "string" ? `: ${answer.url}` : "";
      state.saveResults.base = `Opened pull request${pull}${url}. The change applies after it merges.`;
      await afterSave("my-ci");
    } catch (error) {
      await handleRefusal(error);
    }
  },
  reloadAll: async () => {
    state.needsReload = false;
    state.banner = null;
    state.message = null;
    clearFeedback();
    await reloadBase();
  },
  undo: () => {
    if (!state.store.undo()) {
      return;
    }
    clearFeedback();
    sendDirty();
    scheduleRefresh().catch(() => {});
  },
  redo: () => {
    if (!state.store.redo()) {
      return;
    }
    clearFeedback();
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
  if (matched.route === ROUTES[1]) {
    await loadPulls();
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
  applyLoad(load);
  sendDirty();
  await refresh();
}

/** Take one `load` answer as the new baseline and draft; the caller sends `dirty`. */
function applyLoad(load) {
  const previous = state.base;
  state.base = load.base;
  state.revision = load.revision;
  state.secretNames = load.secretNames;
  state.loadBaseText = load.baseText;
  state.loadSettings = load.settings;
  state.loadPipeline = toShape2(load.pipeline);
  state.draft = {
    baseText: load.baseText,
    settings: load.settings,
    pipeline: toShape2(load.pipeline),
    log: [],
  };
  state.store = createStore(state.draft);
  state.rejectedSetting = null;
  if (previous && previous.commit !== load.base.commit) {
    state.banner = "The default branch has moved since this page read it";
  }
}

function operationsFor(log, origins, owner) {
  return (log || []).filter((operation) => ownerOf(operation, origins) === owner);
}

/**
 * Reload after a save and keep the other group's edits, then draw. A
 * re-application the compute API refuses is shown with its message.
 */
async function afterSave(keep) {
  const log = (state.draft && state.draft.log) || [];
  const origins = (state.effective && state.effective.origins) || { agents: {}, keys: {} };
  const baseOps = operationsFor(log, origins, "base");
  const load = checkReply("load", await bridge.request("load", {}));
  // This load is everything the host has, whatever changed before it.
  state.banner = null;
  state.needsReload = false;
  applyLoad(load);
  if (keep === "base" && baseOps.length) {
    try {
      const answer = await bridge.request("compute", {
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
  } else if (keep === "my-ci") {
    const myCiOps = operationsFor(log, origins, "my-ci");
    let { pipeline, settings } = state.draft;
    try {
      for (const operation of myCiOps) {
        if (
          ["pipeline.add", "pipeline.remove", "pipeline.move", "pipeline.set", "template.apply", "slot.set", "slot.remove", "slot.move", "agent.convert"].includes(
            operation.kind,
          )
        ) {
          pipeline = applyPipelineOperation(pipeline, operation);
        } else if (operation.kind === "settings.set") {
          settings = applySettingsOperation(settings, operation);
        }
      }
      state.store.push({ ...state.draft, pipeline: toShape2(pipeline), settings, log: myCiOps });
      state.draft = state.store.current();
    } catch (error) {
      state.message = error.message;
    }
  }
  sendDirty();
  await refresh();
}

/** Handle a refused save: `stale` reloads into a side copy, the rest keep the draft. */
async function handleRefusal(error) {
  if (error.code === "stale") {
    const fresh = checkReply("load", await bridge.request("load", {}));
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
  } else if (error.code !== "cancelled") {
    state.message = error.message;
  }
  redraw();
}

async function start() {
  if (window.parent === window) {
    main.replaceChildren(notice(OUTSIDE_FRAME));
    return;
  }
  let ready;
  try {
    ready = checkReply("ready", await bridge.request("ready", { contract: CONTRACT }));
  } catch (error) {
    main.replaceChildren(notice(error.message));
    return;
  }
  if (ready.contract !== CONTRACT) {
    main.replaceChildren(
      notice(`This page speaks contract ${CONTRACT}; my-ci speaks contract ${ready.contract}.`),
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
    } else if (event.type === "reload") {
      if (state.writing) {
        state.reloadAsked = true;
      } else {
        hostReload();
      }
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
  applyLoad(load);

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
  await loadCatalog();
  await refresh();
  window.addEventListener("hashchange", () => {
    draw().catch(() => {});
  });
}

start();
