/**
 * Screen S1: the pipeline editor page. It loads the document and catalog from
 * the server, keeps the unsaved document in a per-workspace store, draws the
 * graph the server laid out and renders the inspector for the selection. Every
 * roster edit is posted as an operation; this page never changes the roster by
 * itself and writes repository text with `textContent`.
 */

import { classifyDiffLines } from "../diff.js";
import { inspectorSections, stagePanels, toolbar } from "../extensions.js";
import { renderGraph } from "../graph.js";
import { renderInspector } from "../inspector.js";
import { createStore } from "../store.js";

const stores = new Map();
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

function element(tag, className, text) {
  const node = document.createElement(tag);
  if (className) {
    node.className = className;
  }
  if (text !== undefined) {
    node.textContent = text;
  }
  return node;
}

function notice(text) {
  return element("p", "notice", text);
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
  for (const entry of agent.modelChain) {
    chain.appendChild(element("li", null, `${entry.slot} ${entry.slug}`));
  }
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

function issueList(issues) {
  if (!issues.length) {
    return element("p", "muted", "No issues.");
  }
  const list = element("ul", "issues");
  for (const issue of issues) {
    const item = element("li", "issue");
    item.setAttribute("data-severity", issue.severity);
    item.appendChild(element("div", null, `${issue.severity}: ${issue.code}`));
    if (issue.path) {
      item.appendChild(element("div", "mono muted", issue.path));
    }
    item.appendChild(element("div", null, issue.message));
    list.appendChild(item);
  }
  return list;
}

function issuesFor(issues, selection, view) {
  if (!selection) {
    return issues;
  }
  if (selection.kind === "agent") {
    const prefix = `agents.${selection.id}`;
    return issues.filter(
      (issue) => issue.path === prefix || issue.path.startsWith(`${prefix}.`),
    );
  }
  const stage = (view.stages || []).find((item) => item.id === selection.id);
  const keys = (stage && stage.keys) || [];
  return issues.filter((issue) =>
    keys.some((key) => issue.path === key || issue.path.startsWith(`${key}.`)),
  );
}

function toolbarNode(entry, context) {
  if (entry.href) {
    const link = element("a", "toolbar-item", entry.label);
    link.setAttribute("href", entry.href(context));
    return link;
  }
  const button = element("button", "toolbar-item", entry.label);
  button.type = "button";
  const disabled = typeof entry.disabled === "function" ? entry.disabled(context) : false;
  if (disabled) {
    button.disabled = true;
    button.setAttribute("title", String(disabled));
  }
  button.addEventListener("click", () => entry.onClick(context));
  return button;
}

function openDialog(dialog) {
  if (typeof dialog.showModal === "function") {
    dialog.showModal();
  } else {
    dialog.open = true;
  }
}

function closeDialog(dialog) {
  if (typeof dialog.close === "function") {
    dialog.close();
  } else {
    dialog.open = false;
  }
}

function renderDiff(container, file, warning) {
  container.replaceChildren();
  container.appendChild(element("h3", null, "YAML diff"));
  if (warning) {
    container.appendChild(element("p", "warning-line", warning.message));
  }
  if (!file || !file.diff) {
    container.appendChild(element("p", "muted", "No changes to save."));
    return;
  }
  const block = element("div", "diff-block");
  for (const line of classifyDiffLines(file.diff)) {
    block.appendChild(element("div", `diff-line diff-${line.kind}`, line.text || " "));
  }
  container.appendChild(block);
}

export async function render({ api, session, workspaceId, reload }) {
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
  if (!store || (data.document && !store.isDirty())) {
    store = createStore(data.document ?? (store && store.current()) ?? {});
    stores.set(workspaceId, store);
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

  const saveButton = element("button", null, "Review and save");
  saveButton.type = "button";
  header.appendChild(saveButton);

  const dialog = element("dialog", "save-dialog");
  const dialogTitle = element("h2", null, "Review and save");
  const dialogError = element("p", "error");
  const dialogBody = element("div", "save-body");
  const saveToCheckout = element("button", null, "Save to this checkout");
  saveToCheckout.type = "button";
  const closeSave = element("button", "secondary", "Close");
  closeSave.type = "button";
  closeSave.addEventListener("click", () => closeDialog(dialog));
  saveToCheckout.addEventListener("click", () => save());
  dialog.append(dialogTitle, dialogError, dialogBody, saveToCheckout, closeSave);
  section.appendChild(dialog);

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

  async function refreshDiff() {
    try {
      const preview = await previewDocument();
      const warning = (preview.issues || []).find(
        (issue) => issue.code === "comments-removed",
      );
      renderDiff(diffBox, configFile(preview), warning);
    } catch (error) {
      diffBox.replaceChildren(element("p", "error", error.message));
    }
  }

  async function openSave() {
    dialogError.textContent = "";
    saveToCheckout.disabled = false;
    try {
      const preview = await previewDocument();
      dialogBody.replaceChildren();
      for (const file of preview.files || []) {
        if (file.before === file.after) {
          continue;
        }
        const block = element("div", "diff-block");
        for (const line of classifyDiffLines(file.diff)) {
          block.appendChild(element("div", `diff-line diff-${line.kind}`, line.text || " "));
        }
        dialogBody.appendChild(element("h3", null, file.path));
        dialogBody.appendChild(block);
      }
      dialogBody.appendChild(issueList(preview.issues || []));
      saveToCheckout.disabled = (preview.issues || []).some(
        (issue) => issue.severity === "error",
      );
    } catch (error) {
      dialogError.textContent = error.message;
      saveToCheckout.disabled = true;
    }
    openDialog(dialog);
  }

  async function save() {
    dialogError.textContent = "";
    try {
      const answer = await api(pipelinePath, {
        method: "PUT",
        body: { document: store.current(), hashes: state.hashes },
      });
      state.hashes = answer.hashes || state.hashes;
      store.saved(store.current());
      closeDialog(dialog);
      redraw();
    } catch (error) {
      if (error.status === 409) {
        dialogError.textContent = "The files changed on disk.";
        dialogBody.replaceChildren(
          element("p", "muted", "Reload from disk, or keep the version in this page."),
        );
        const reloadNow = element("button", null, "Reload");
        reloadNow.type = "button";
        reloadNow.addEventListener("click", () => {
          closeDialog(dialog);
          stores.delete(workspaceId);
          reload();
        });
        const keepMine = element("button", "secondary", "Keep my version open");
        keepMine.type = "button";
        keepMine.addEventListener("click", () => closeDialog(dialog));
        dialogBody.append(reloadNow, keepMine);
        saveToCheckout.disabled = true;
      } else {
        dialogError.textContent = error.message;
        saveToCheckout.disabled = true;
      }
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

  saveButton.addEventListener("click", () => openSave());

  function redraw() {
    status.textContent = store.isDirty() ? "Unsaved changes" : "Saved";
    toolbarEl.replaceChildren();
    for (const entry of toolbar) {
      toolbarEl.appendChild(toolbarNode(entry, context));
    }
    graphPane.replaceChildren();
    renderGraph(graphPane, state.view, selectedId, {
      select: (id) => {
        selectedId = id;
        redraw();
      },
      connect,
    });
    inspectorPane.replaceChildren();
    inspectorPane.appendChild(inspectorError);
    const selection = selectionModel();
    renderInspector(inspectorPane, selection, state.view, catalog, { edit });
    for (const extra of inspectorSections) {
      extra.render(inspectorPane, { ...context, selection });
    }
    for (const panel of stagePanels) {
      if (panel.stage === selectedId) {
        const node = panel.load({ ...context, selection });
        if (node) {
          inspectorPane.appendChild(node);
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
