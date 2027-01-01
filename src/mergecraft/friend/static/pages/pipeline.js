/**
 * Screen S1: the pipeline editor page. It loads the document and catalog from
 * the server, keeps the unsaved document in a per-workspace store, draws the
 * graph the server laid out and renders the inspector for the selection. Every
 * roster edit is posted as an operation; this page never changes the roster by
 * itself and writes repository text with `textContent`.
 */

import { inspectorSections, stagePanels, toolbar } from "../extensions.js";
import { renderGraph } from "../graph.js";
import { renderInspector } from "../inspector.js";
import { createStore } from "../store.js";
import {
  closeDialog,
  element,
  issueList,
  issuesFor,
  notice,
  openDialog,
  renderDiff,
  slotDetails,
  slotLabel,
  toolbarNode,
} from "../widgets.js";

const stores = new Map();
const hashes = new Map();

/** The unsaved document this page holds for *workspaceId*, or `null`. */
export function storeFor(workspaceId) {
  return stores.get(workspaceId) || null;
}

/** Start *workspaceId* with a document that is not on disk yet (scaffolding). */
export function seedStore(workspaceId, document) {
  const store = createStore({});
  store.push(document || {});
  stores.set(workspaceId, store);
  hashes.delete(workspaceId);
}

/** Remember the file hashes the editor loaded for *workspaceId*. */
export function rememberHashes(workspaceId, value) {
  hashes.set(workspaceId, value || {});
}

/** The file hashes the editor loaded for *workspaceId*, or `null`. */
export function hashesFor(workspaceId) {
  return hashes.get(workspaceId) || null;
}

/** Drop the unsaved document and its captured hashes for *workspaceId*. */
export function forgetStore(workspaceId) {
  stores.delete(workspaceId);
  hashes.delete(workspaceId);
}

const DIFF_PATH = ".mergecraft/config.yaml";
const DIFF_DEBOUNCE_MS = 400;

if (typeof window !== "undefined" && typeof window.addEventListener === "function") {
  window.addEventListener("beforeunload", (event) => {
    for (const store of stores.values()) {
      if (store.isDirty()) {
        event.preventDefault();
        event.returnValue = "";
        return;
      }
    }
  });
}

function stageList(stages) {
  const list = element("ul", "stages");
  for (const stage of stages) {
    const item = element("li", "card");
    item.appendChild(element("div", "stage-title", stage.title));
    item.appendChild(element("div", "muted", stage.summary));
    if (stage.keys.length) {
      item.appendChild(element("div", "mono muted", stage.keys.join(", ")));
    }
    list.appendChild(item);
  }
  return list;
}

function agentCard(agent) {
  const item = element("li", "card");
  item.setAttribute("data-agent", agent.name);
  item.appendChild(element("div", "agent-name", agent.name));
  const role = agent.lens ? `lens: ${agent.lens}` : `role: ${agent.role}`;
  item.appendChild(element("div", "muted", role));
  if (agent.required) {
    item.appendChild(element("div", "muted", "required"));
  }
  if (!agent.explicit) {
    item.appendChild(element("div", "muted", "implicit"));
  }
  const chain = element("ul", "chain");
  agent.modelChain.forEach((entry, index) => {
    const row = element("li", null, slotLabel(index) + " " + entry.slug);
    row.appendChild(slotDetails(entry.slot, entry.slug));
    chain.appendChild(row);
  });
  if (!agent.modelChain.length) {
    chain.appendChild(element("li", null, "no model"));
  }
  item.appendChild(chain);
  return item;
}

function agentsByLevel(agents) {
  const container = element("div");
  const levels = new Map();
  for (const agent of agents) {
    if (!levels.has(agent.level)) {
      levels.set(agent.level, []);
    }
    levels.get(agent.level).push(agent);
  }
  for (const level of [...levels.keys()].sort((left, right) => left - right)) {
    container.appendChild(element("h2", null, `Level ${level}`));
    const list = element("ul", "agents");
    for (const agent of levels.get(level)) {
      list.appendChild(agentCard(agent));
    }
    container.appendChild(list);
  }
  return container;
}

export async function render({ api, session, workspaceId, reload }, recovered = null) {
  if (!workspaceId) {
    return notice(
      "No local workspace is open. Start `mergecraft friend` inside a git checkout.",
    );
  }
  const pipelinePath = `/api/workspaces/${workspaceId}/pipeline`;
  const data = await api(pipelinePath);
  const features = (session && session.features) || [];
  const catalog = features.includes("catalog")
    ? await api(`/api/workspaces/${workspaceId}/catalog`)
    : null;

  let store = stores.get(workspaceId);
  const previous = hashesFor(workspaceId);
  const versions = data.hashes || {};
  const changed = previous &&
    (previous.config !== versions.config || previous.workflow !== versions.workflow);
  if (store?.isDirty() && changed && recovered !== store) {
    const offer = element("section", "card page-head");
    offer.appendChild(element("h1", null, "Pipeline"));
    offer.appendChild(notice("Files changed on disk. Recover this tab’s unsaved draft or reload the files."));
    const recover = element("button", null, "Recover draft");
    recover.type = "button";
    recover.addEventListener("click", async () => {
      recover.disabled = true;
      try {
        offer.replaceWith(await render({ api, session, workspaceId, reload }, store));
      } catch (error) {
        offer.appendChild(notice(error.message));
        recover.disabled = false;
      }
    });
    const discard = element("button", "secondary", "Reload from disk");
    discard.type = "button";
    discard.addEventListener("click", () => {
      forgetStore(workspaceId);
      reload();
    });
    offer.appendChild(recover);
    offer.appendChild(discard);
    return offer;
  }
  if (store?.isDirty()) {
    const checked = await api(`${pipelinePath}/check`, {
      method: "POST",
      body: { document: store.current() },
    });
    data.view = checked.view;
    data.issues = checked.issues;
  } else {
    store = createStore(data.document ?? {});
    stores.set(workspaceId, store);
    rememberHashes(workspaceId, data.hashes || {});
  }

  const section = element("section");
  const header = element("div", "card page-head");
  header.appendChild(element("h1", null, "Pipeline"));
  header.appendChild(
    element(
      "p",
      "muted",
      data.commented
        ? "The configuration has comments; a save keeps them outside the keys it changes."
        : "The configuration has no comments.",
    ),
  );
  const status = element("span", "status", store.isDirty() ? "Unsaved changes" : "Saved");
  header.appendChild(status);
  const reloadButton = element("button", null, "Reload");
  reloadButton.type = "button";
  reloadButton.addEventListener("click", () => {
    stores.delete(workspaceId);
    reload();
  });
  header.appendChild(reloadButton);
  section.appendChild(header);

  if (!data.view.layout) {
    section.appendChild(element("h2", null, "Stages"));
    section.appendChild(stageList(data.view.stages));
    section.appendChild(element("h2", null, "Agents"));
    section.appendChild(agentsByLevel(data.view.agents));
    section.appendChild(element("h2", null, "Issues"));
    section.appendChild(issueList(data.issues));
    return section;
  }

  const state = {
    commented: data.commented === true,
    view: data.view,
    issues: data.issues,
    hashes: data.hashes || {},
  };
  let selectedId = null;
  let diffTimer = null;

  const editPath = `${pipelinePath}/edit`;
  const checkPath = `${pipelinePath}/check`;
  const previewPath = `${pipelinePath}/preview`;

  const inspectorError = element("p", "error");
  const diffBox = element("div", "diff-pane");
  const toolbarEl = element("div", "toolbar");
  section.appendChild(toolbarEl);

  const workspace = element("div", "editor");
  const graphPane = element("div", "graph-pane");
  const inspectorPane = element("aside", "inspector-pane");
  workspace.appendChild(graphPane);
  workspace.appendChild(inspectorPane);
  section.appendChild(workspace);

  const lensDialog = element("dialog", "lens-dialog");
  const lensSelect = element("select");
  lensSelect.setAttribute("aria-label", "Lens");
  const createLens = element("button", null, "Create lens agent");
  createLens.type = "button";
  const closeLens = element("button", "secondary", "Close");
  closeLens.type = "button";
  closeLens.addEventListener("click", () => closeDialog(lensDialog));
  createLens.addEventListener("click", () => {
    closeDialog(lensDialog);
    edit({ kind: "agent.create", name: null, role: "reviewer", lens: lensSelect.value });
  });
  const lensField = element("label", "field");
  lensField.appendChild(element("span", "field-label", "Lens"));
  lensField.appendChild(lensSelect);
  lensDialog.append(
    element("h2", null, "Add a lens agent"),
    lensField,
    createLens,
    closeLens,
  );
  section.appendChild(lensDialog);

  function selectionModel() {
    if (!selectedId) {
      return null;
    }
    const isAgent = (state.view.agents || []).some((agent) => agent.name === selectedId);
    return { id: selectedId, kind: isAgent ? "agent" : "stage" };
  }

  async function edit(op) {
    cancelPendingCheck();
    const seq = store.begin();
    inspectorError.textContent = "";
    try {
      const answer = await api(editPath, {
        method: "POST",
        body: { document: store.current(), op },
      });
      if (!store.accept(seq)) {
        return false;
      }
      store.push(answer.document);
      state.view = answer.view;
      state.issues = answer.issues;
      redraw();
      scheduleDiff();
      return true;
    } catch (error) {
      if (!store.accept(seq)) {
        return false;
      }
      inspectorError.textContent = error.message || "The edit was refused.";
      return false;
    }
  }

  async function refreshFromHistory() {
    cancelPendingCheck();
    try {
      const answer = await api(checkPath, {
        method: "POST",
        body: { document: store.current() },
      });
      state.view = answer.view;
      state.issues = answer.issues;
    } catch (error) {
      inspectorError.textContent = error.message || "The document could not be checked.";
    }
    redraw();
    scheduleDiff();
  }

  async function undo() {
    if (store.undo()) {
      await refreshFromHistory();
    }
  }

  let checkTimer = null;
  let checkTicket = 0;

  function cancelPendingCheck() {
    checkTicket += 1;
    if (checkTimer !== null) {
      clearTimeout(checkTimer);
      checkTimer = null;
    }
  }

  /**
   * Compose one stage-form edit into the page: push it onto the history first
   * so the next edit, the diff and the save all see it, then check it on a
   * 250 ms debounce. The newest check wins; an answer to an older one is
   * dropped, and a roster edit or undo/redo cancels it.
   */
  function applyDocument(next) {
    store.push(next);
    redraw();
    scheduleDiff();
    if (checkTimer !== null) {
      clearTimeout(checkTimer);
    }
    const ticket = ++checkTicket;
    checkTimer = setTimeout(() => {
      checkTimer = null;
      void checkDocument(store.current(), ticket);
    }, 250);
  }

  async function checkDocument(document, ticket) {
    try {
      const answer = await api(checkPath, {
        method: "POST",
        body: { document },
      });
      if (ticket !== checkTicket) {
        return;
      }
      state.view = answer.view;
      state.issues = answer.issues;
      redraw();
      scheduleDiff();
    } catch (error) {
      if (ticket === checkTicket) {
        inspectorError.textContent = error.message || "The document could not be checked.";
      }
    }
  }

  async function redo() {
    if (store.redo()) {
      await refreshFromHistory();
    }
  }

  async function connect(source, target) {
    await edit({ kind: "agent.set", name: source, field: "after", value: target });
  }

  function scheduleDiff() {
    if (diffTimer !== null) {
      clearTimeout(diffTimer);
    }
    diffTimer = setTimeout(() => {
      diffTimer = null;
      if (!section.isConnected) return;
      refreshDiff();
    }, DIFF_DEBOUNCE_MS);
  }

  async function previewDocument() {
    return api(previewPath, {
      method: "POST",
      body: { document: store.current() },
    });
  }

  function configFile(preview) {
    const files = preview.files || [];
    return files.find((file) => file.path === DIFF_PATH) || files[0];
  }

  let diffSequence = 0;
  async function refreshDiff() {
    const sequence = ++diffSequence;
    const draft = store.current();
    try {
      const preview = await previewDocument();
      if (sequence !== diffSequence || draft !== store.current()) return;
      const warning = (preview.issues || []).find(
        (issue) => issue.code === "comments-removed",
      );
      renderDiff(diffBox, configFile(preview), warning);
    } catch (error) {
      if (sequence !== diffSequence || draft !== store.current()) return;
      diffBox.replaceChildren(element("p", "error", error.message));
    }
  }

  function openLensDialog() {
    lensSelect.replaceChildren();
    for (const lens of (catalog && catalog.lenses) || []) {
      const option = element("option", null, lens.title || lens.id);
      option.value = lens.id;
      lensSelect.appendChild(option);
    }
    openDialog(lensDialog);
  }

  const context = {
    api,
    workspaceId,
    store,
    state,
    catalog,
    edit,
    undo,
    redo,
    openLensDialog,
    redraw,
    scheduleDiff,
    applyDocument,
  };

  function redraw() {
    status.textContent = store.isDirty() ? "Unsaved changes" : "Saved";
    toolbarEl.replaceChildren();
    for (const entry of toolbar) {
      toolbarEl.appendChild(toolbarNode(entry, context));
    }
    renderGraph(graphPane, state.view, selectedId, {
      select: (id) => {
        selectedId = id;
        redraw();
      },
      connect,
    });
    inspectorPane.classList.toggle("inspector-pane--open", Boolean(selectedId));
    inspectorPane.replaceChildren();
    inspectorPane.appendChild(inspectorError);
    const selection = selectionModel();
    const selectionPane = element("div", "inspector-selection");
    inspectorPane.appendChild(selectionPane);
    renderInspector(selectionPane, selection, state.view, catalog, { edit });
    for (const block of selectionPane.querySelectorAll(".inspector")) {
      block.classList.add("motion-swap");
    }
    for (const extra of inspectorSections) {
      extra.render(selectionPane, { ...context, selection });
    }
    for (const panel of stagePanels) {
      if (panel.stage === selectedId) {
        const node = panel.load({ ...context, selection });
        if (node) {
          selectionPane.appendChild(node);
        }
      }
    }
    inspectorPane.appendChild(issueList(issuesFor(state.issues, selection, state.view)));
    inspectorPane.appendChild(diffBox);
  }

  redraw();
  refreshDiff();
  return section;
}
