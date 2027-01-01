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
  checkReply,
  createRefresher,
  draftChanges,
  draftStatus,
  hideAfterRefusal,
  ownerOf,
  toShape2,
  validBaseOutput,
} from "./hosted-model.js";
import { operationsFor, reconcileSave, validateSetting } from "./setting-editor.js";
import { createStore } from "./store.js";
import { matchRoute } from "./router.js";
import { element, notice, workspaceShortcutAllowed } from "./widgets.js";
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
  settingEdits: new Map(),
  baseEdits: new Map(),
  requireBaseDiff: true,
  modelEdits: new Map(),
  loadBaseText: null,
  loadSettings: null,
  loadPipeline: null,
  catalog: null,
  absent: absentControls(),
  analyzerFilters: {},
  templateId: "",
  templateNames: {},
  pulls: [],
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

// Optional host chrome. A refusal leaves the local canvas and draft intact.
let legacyWorkspace = false;
const shortcutHint = element("span", "muted");
shortcutHint.setAttribute("role", "status");

async function workspace(action) {
  if (legacyWorkspace) return;
  try {
    await bridge.request("workspace", { action });
    shortcutHint.textContent = "";
  } catch (error) {
    if (error.code === "unknown-type") legacyWorkspace = true;
    shortcutHint.textContent = "Use Search repositories outside the editor.";
  }
}

/** Draw the shell: the repository, the base revision and a content slot. */
function drawShell() {
  const shell = element("section", "hosted-shell");
  const header = element("header", "card page-head");
  header.appendChild(drawText("h1", "repo-name", state.repo));
  const search = element("button", "small", "Search repositories");
  search.type = "button";
  search.setAttribute("aria-keyshortcuts", "Control+k Meta+k");
  search.addEventListener("click", () => workspace("search"));
  header.appendChild(search);
  header.appendChild(shortcutHint);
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
  const dirty = draftStatus(state).dirty;
  if (dirty === state.lastDirty) {
    return;
  }
  state.lastDirty = dirty;
  bridge.request("dirty", { dirty }).catch(() => {});
}

let refreshSequence = 0;

/**
 * Ask my-ci for the effective config of the current draft, then the view, and
 * draw. Failures keep the draft and are shown as a notice.
 */
async function refresh() {
  const sequence = ++refreshSequence;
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
    if (sequence !== refreshSequence || draft !== draftNow()) return;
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
    if (sequence !== refreshSequence || draft !== draftNow()) return;
    state.effectiveDraft = draft;
    state.refreshFailure = null;
    state.effective = effective;
    state.view = { ...view };
    state.viewIssues = view.issues || [];
    state.message = null;
  } catch (error) {
    if (sequence !== refreshSequence || draft !== draftNow()) return;
    state.message = error.message;
    state.refreshFailure = { draft, message: error.message };
  }
  sendDirty();
  await draw();
}

const scheduleRefresh = createRefresher(() => refresh());

/** Take a reload the host asked for: at once, or on request when the draft has edits. */
function hostReload() {
  if (state.store && draftStatus(state).dirty) {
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
  if (state.writing) throw new Error("Wait for the current write to finish.");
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

// A preset is a review of one specific revision. Never rebase it silently
// or retain a refused batch as pending input for an individual field.
async function applyAnalyzerPreset(operations, draft) {
  if (!operations.length || state.readOnly || state.writing || state.needsReload ||
      draft !== draftNow() || draftStatus(state).blocked) {
    throw new Error("Resolve pending edits and preview again on the current draft.");
  }
  const origins = state.effective.origins;
  if (operations.some((op) => ownerOf(op, origins) !== "base")) {
    throw new Error("The host controls one of these settings. Preview again.");
  }
  const replay = [...operationsFor(draft.log, origins, "base"), ...operations];
  if (replay.length > 64) {
    throw new Error("The editor accepts up to 64 base edits together. Review existing edits or change fewer checks individually.");
  }
  const key = Symbol("preset");
  state.baseEdits.set(key, { operations, path: "analyzers" });
  sendDirty();
  try {
    const answer = await context.recomputeBase(replay);
    if (!state.baseEdits.has(key) || draft !== draftNow() || state.effectiveDraft !== draft ||
        state.needsReload || state.baseEdits.size !== 1) {
      throw new Error("The draft changed. Preview the preset again.");
    }
    const issue = answer?.issues?.find((item) => item.severity === "error");
    if (issue) throw new Error(issue.message);
    if (!validBaseOutput(answer, state.loadBaseText) || answer.configText === draft.baseText) {
      throw new Error("The editor could not confirm the requested configuration changes.");
    }
    state.baseEdits.delete(key);
    commit({ baseText: answer.configText }, operations);
  } finally {
    if (state.baseEdits.delete(key)) sendDirty();
  }
}

async function editBase(operations) {
  const [op] = operations;
  // Only edits that replace a field supersede one another. Keep separate
  // requests for additive operations such as adding two lens agents.
  const key = op.path || op.field || op.kind === "chain.assign" || op.kind === "skipPaths.set"
    ? JSON.stringify([op.kind, op.path, op.name, op.field, op.slot])
    : Symbol(op.kind);
  const entry = { operations, path: op.path || op.name || op.kind };
  state.baseEdits.set(key, entry);
  sendDirty();
  // Rebuild from the loaded text so Reset compares against the same YAML
  // as Review. A correction supersedes the older request for that field.
  while (state.baseEdits.get(key) === entry) {
    const draft = draftNow();
    const previous = operationsFor(draft.log, state.effective.origins, "base");
    try {
      const answer = await context.recomputeBase([...previous, ...operations]);
      if (state.baseEdits.get(key) !== entry) return;
      if (draft !== draftNow()) continue;
      if (!validBaseOutput(answer, state.loadBaseText)) {
        throw new Error("The base edit did not return consistent configuration text and diff.");
      }
      state.baseEdits.delete(key);
      commit({ baseText: answer.configText }, operations);
    } catch (error) {
      if (state.baseEdits.get(key) !== entry) return;
      if (draft !== draftNow()) continue;
      entry.message = error.message;
      state.message = error.message;
      await draw();
      return;
    }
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
  return validateSetting({ state, host: bridge, commit, draw, sendDirty }, path, value);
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
  if (draftStatus(state).blocked) {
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
      (state.previewSkip && state.previewSkip.code !== "skip-paths-undetermined") || draftStatus(state).dirty ||
      state.retryPending || state.needsReload) return;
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
  // validateSetting checks the exact map entry again after each await.
  // Clearing it also retires any responses still in flight.
  if (group === "base") state.baseEdits.clear();
  for (const [path, edit] of state.modelEdits) {
    if (edit.owner === group) state.modelEdits.delete(path);
  }
  if (group === "my-ci") {
    state.settingEdits.clear();
    state.focusInvalidSetting = false;
  }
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

// Keep only route metadata in history. If the browser restricts history
// updates, the links can still use ordinary same-document fragments.
function writeRoute(route, push = false) {
  const history = window.history;
  const method = push ? "pushState" : "replaceState";
  if (!history?.[method]) return false;
  try {
    history[method]({ route, fromEditor: push }, "", "#/" + route);
    return true;
  } catch (error) {
    if (error.name !== "SecurityError") throw error;
    return false;
  }
}

function openReview(event) {
  if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
  if (window.location.hash === "#/save") {
    event.preventDefault();
    return;
  }
  if (writeRoute("save", true)) {
    event.preventDefault();
    redraw();
  }
}

// A direct load (including a reload on #/save) has no known editor entry
// behind it. Only step back from an entry this document pushed.
let returning = false;
function backToEditor() {
  if (returning) return;
  const history = window.history;
  if (history?.state?.fromEditor && history.back) {
    returning = true;
    history.back();
  } else if (writeRoute("pipeline")) {
    routeChanged();
  } else {
    window.location.hash = "#/pipeline";
  }
}

function routeChanged() {
  returning = false;
  if (window.location.hash !== "#/save") clearPreview();
  redraw();
}

const context = {
  mode: "hosted",
  openReview,
  backToEditor,
  workspace,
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
    state.setupPanel = "";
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
  showSetup: (panel) => {
    state.setupPanel = panel;
    state.templateId = "";
    state.templateNames = {};
    state.addingReviewer = false;
    redraw();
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
    state.setupPanel = "";
    state.templateId = "";
    state.templateNames = {};
    const next = toShape2(pipeline);
    // The replacement is logged like any other my-ci edit, so a later reload
    // replays it; `local` keeps it off the wire (the host has no such operation).
    commit({ pipeline: next }, [{ kind: "template.apply", local: true, pipeline: next }]);
  },
  addLensAgent: (lens, after) => {
    state.setupPanel = "";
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
  applyAnalyzerPreset,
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
  saveMyCi: async (summary, reviewed) => {
    const status = draftStatus(state);
    if (state.readOnly || state.needsReload || status.blocked || !status.myCi || reviewed !== draftNow()) {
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
      await afterSave("base", draft);
    } catch (error) {
      await handleRefusal(error);
    }
  },
  saveBase: async (summary, reviewed) => {
    const status = draftStatus(state);
    if (state.readOnly || state.needsReload || status.blocked || !status.base || reviewed !== draftNow()) {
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
      await afterSave("my-ci", draft);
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
    state.draft = draftNow();
    clearFeedback();
    sendDirty();
    scheduleRefresh().catch(() => {});
  },
  redo: () => {
    if (!state.store.redo()) {
      return;
    }
    state.draft = draftNow();
    clearFeedback();
    sendDirty();
    scheduleRefresh().catch(() => {});
  },
};

// Like selection and undo history, scroll positions belong to this session.
let editorPosition = null;
let pullsRequest;
let drawSequence = 0;

function rememberEditor() {
  const page = main.querySelector(".hosted-pipeline");
  if (!page) return;
  const graph = page.querySelector(".graph-viewport") ? ".graph-viewport" : ".graph-pane";
  const panes = [graph, ".inspector-pane"].map((selector) => {
    const pane = page.querySelector(selector);
    return { selector, x: pane.scrollLeft, y: pane.scrollTop };
  });
  editorPosition = { panes, x: window.scrollX, y: window.scrollY };
}

function restoreEditor(page) {
  const position = editorPosition;
  editorPosition = null;
  if (!position || state.focusInvalidSetting) return;
  for (const { selector, x, y } of position.panes) {
    page.querySelector(selector)?.scrollTo?.(x, y);
  }
  window.scrollTo?.(position.x, position.y);
  page.querySelector("a.toolbar-item")?.focus?.({ preventScroll: true });
}

// A picker that rejects a manual ID sets custom validity without emitting
// a slot operation. Keep that text outside the accepted pipeline.
function connectModelFields(page) {
  const name = state.selection?.id;
  if (!name) return;
  page.querySelectorAll(".slot-row, .chain-row").forEach((row, index) => {
    const field = row.querySelector('[aria-label="Other model"]');
    if (!field) return;
    const owner = row.classList.contains("slot-row") ? "my-ci" : "base";
    const path = `agents.${name}.modelChain.${index}`;
    const refused = Array.from(state.baseEdits.values()).find(({ operations }) => {
      const [op] = operations;
      return op.kind === "chain.assign" && op.name === name && op.slot === "p" + index;
    });
    const edit = state.modelEdits.get(path) || refused;
    if (edit) {
      field.value = edit.value ?? edit.operations[0].slug;
      if (edit.message) {
        field.setAttribute("aria-invalid", "true");
        field.setCustomValidity?.(edit.message);
        row.querySelector('[role="status"]').textContent = edit.message;
      }
    }
    function validate() {
      if (field.validity?.customError) {
        state.modelEdits.set(path, { owner, path, value: field.value, message: field.validationMessage });
        sendDirty();
        redraw();
      } else if (state.modelEdits.delete(path)) {
        sendDirty();
      }
    }
    const select = row.querySelector('[aria-label="Model"]');
    row.addEventListener("change", (event) => {
      if (event.target === field || (event.target === select && select.value && select.value !== "*")) {
        validate();
      }
    });
  });
}

async function draw() {
  const sequence = ++drawSequence;
  const matched = matchRoute(ROUTES, window.location.hash || "#/pipeline");
  const reviewing = matched?.route === ROUTES[1];
  // Leaving a field can schedule a draft refresh after the inspector has
  // already returned focus to its card. Preserve that focus across redraw.
  const focusedCard = document.activeElement?.matches?.(".graph-node.selected");
  if (reviewing) rememberEditor();
  const shell = drawShell();
  drawBaseLine(shell.header);
  if (!matched) {
    shell.content.replaceChildren(notice("Unknown page."));
    return;
  }
  if (reviewing) {
    // Navigation stays available while the host computes the summary.
    const back = element("button", "small", "Back to editor");
    back.type = "button";
    back.addEventListener("click", context.backToEditor);
    shell.content.appendChild(back);
    pullsRequest ??= loadPulls();
    await pullsRequest;
    if (sequence !== drawSequence) return;
  }
  try {
    if (state.view) {
      state.view.issues = [...state.viewIssues, ...draftStatus(state).issues];
    }
    const page = await matched.route.render(state, reviewing ? {
      ...context,
      comparison(draft, error) {
        if (sequence !== drawSequence || draft !== draftNow()) return;
        state.comparison = { draft, error };
        sendDirty();
      },
    } : context);
    if (sequence !== drawSequence) return;
    shell.content.appendChild(page);
    if (!reviewing) {
      connectModelFields(page);
      restoreEditor(page);
      if (focusedCard) page.querySelector(".graph-node.selected")?.focus();
    }
  } catch (error) {
    shell.content.appendChild(notice(error.message));
  }
}

async function reloadBase() {
  const load = checkReply("load", await bridge.request("load", {}));
  // Only an explicit reload discards uncommitted input. Save acknowledgements
  // must preserve newer pending validations and rejected text across applyLoad.
  state.settingEdits.clear();
  state.baseEdits.clear();
  state.modelEdits.clear();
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
  state.store = createStore(state.draft, (live, original) => !draftChanges(live, original).dirty);
  state.draft = draftNow();
  if (previous && previous.commit !== load.base.commit) {
    state.banner = "The default branch has moved since this page read it";
  }
}

function afterSave(keep, submitted) {
  return reconcileSave({
    state, host: bridge, applyLoad, sendDirty, refresh, draw,
  }, keep, submitted);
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
  const shortcut = (event) => {
    if (event.key.toLowerCase() !== "k" || event.ctrlKey === event.metaKey ||
        !workspaceShortcutAllowed(event)) return;
    event.preventDefault();
    workspace("search");
  };
  window.addEventListener("keydown", shortcut);
  bridge.onHostEvent((event) => {
    if (event.type === "closing") window.removeEventListener("keydown", shortcut);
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
  drawShell().content.appendChild(notice("Checking reviewer roster…"));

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
  const hash = window.location.hash || "#/pipeline";
  const matched = matchRoute(ROUTES, hash);
  if (matched) {
    writeRoute(matched.route.path.slice(1));
  }
  window.addEventListener("hashchange", routeChanged);
  await refresh();
}

start();
