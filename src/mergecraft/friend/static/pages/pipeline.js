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

const stores = new Map();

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

export async function render({ api, session, workspaceId, reload }) {
  if (!workspaceId) {
    return notice(
      "No local workspace is open. Start `mergecraft friend` inside a git checkout.",
    );
  }
  const data = await api(`/api/workspaces/${workspaceId}/pipeline`);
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
  reloadButton.addEventListener("click", () => reload());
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

  let selectedId = null;
  const edit = () => {};

  const context = {
    api,
    workspaceId,
    store,
    view: data.view,
    catalog,
    edit,
    redraw: () => drawSelection(),
  };

  const tools = element("div", "toolbar");
  for (const entry of toolbar) {
    tools.appendChild(toolbarNode(entry, context));
  }
  section.appendChild(tools);

  const workspace = element("div", "editor");
  const graphPane = element("div", "graph-pane");
  const inspectorPane = element("aside", "inspector-pane");
  workspace.appendChild(graphPane);
  workspace.appendChild(inspectorPane);
  section.appendChild(workspace);

  function selectionModel() {
    if (!selectedId) {
      return null;
    }
    const isAgent = (data.view.agents || []).some((agent) => agent.name === selectedId);
    return { id: selectedId, kind: isAgent ? "agent" : "stage" };
  }

  function drawSelection() {
    status.textContent = store.isDirty() ? "Unsaved changes" : "Saved";
    graphPane.replaceChildren();
    renderGraph(graphPane, data.view, selectedId, {
      select: (id) => {
        selectedId = id;
        drawSelection();
      },
    });
    inspectorPane.replaceChildren();
    const selection = selectionModel();
    renderInspector(inspectorPane, selection, data.view, catalog, { edit });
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
    inspectorPane.appendChild(
      issueList(issuesFor(data.issues, selection, data.view)),
    );
  }

  drawSelection();
  return section;
}
