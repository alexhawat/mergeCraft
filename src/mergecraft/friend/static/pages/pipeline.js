/**
 * The read-only pipeline page. It draws the document, the stages, the agents
 * grouped by dispatch level, and the issues the server reported. No rule is
 * evaluated here and every repository string is written with `textContent`.
 */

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

export async function render({ api, workspaceId, reload }) {
  if (!workspaceId) {
    return element(
      "p",
      "notice",
      "No local workspace is open. Start `mergecraft friend` inside a git checkout.",
    );
  }
  const data = await api(`/api/workspaces/${workspaceId}/pipeline`);
  const section = element("section");

  const header = element("div", "card");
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
  const reloadButton = element("button", null, "Reload");
  reloadButton.type = "button";
  reloadButton.addEventListener("click", () => reload());
  header.appendChild(reloadButton);
  section.appendChild(header);

  section.appendChild(element("h2", null, "Stages"));
  section.appendChild(stageList(data.view.stages));
  section.appendChild(element("h2", null, "Agents"));
  section.appendChild(agentsByLevel(data.view.agents));
  section.appendChild(element("h2", null, "Issues"));
  section.appendChild(issueList(data.issues));
  return section;
}
