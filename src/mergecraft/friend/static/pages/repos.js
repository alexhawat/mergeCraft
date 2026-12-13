/**
 * Screen S2: the repositories page. It lists the account's repositories, fills
 * each visible row's status lazily, searches and filters, and opens a repository
 * (or scaffolds it) into a workspace the pipeline page can edit. Every string
 * that comes from GitHub is written with `textContent`.
 */

import { seedStore } from "./pipeline.js";
import { actionFor, filterRepos, repoParts } from "../repos.js";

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

function cell(row, text) {
  const node = element("td", null, text);
  row.appendChild(node);
  return node;
}

export async function render({ api, session }) {
  const section = element("section");
  const head = element("div", "card page-head");
  head.appendChild(element("h1", null, "Repositories"));
  section.appendChild(head);

  const available = Boolean(session && session.github && session.github.available);
  if (!available) {
    section.appendChild(
      notice("Run `gh auth login` to list and edit your GitHub repositories."),
    );
    section.appendChild(localWorkspaces(session));
    section.appendChild(explanations());
    return section;
  }

  head.appendChild(
    element("p", "muted", `Signed in as ${session.github.login || "your account"}.`),
  );
  if ((session.features || []).includes("my-ci")) {
    try {
      const myCi = await api("/api/my-ci");
      if (myCi.state !== "ok") {
        section.appendChild(
          notice(myCi.reason || "my-ci cannot be reached; the repositories are unchanged."),
        );
      }
    } catch {
      // The route is absent when the connection was never mounted.
    }
  }

  const controls = element("div", "repo-controls");
  const searchLabel = element("label", "field");
  searchLabel.appendChild(element("span", "field-label", "Search"));
  const search = element("input");
  search.type = "search";
  search.setAttribute("aria-label", "Search repositories");
  searchLabel.appendChild(search);
  controls.appendChild(searchLabel);

  const filterLabel = element("label", "field");
  filterLabel.appendChild(element("span", "field-label", "Show"));
  const filter = element("select");
  filter.setAttribute("aria-label", "Filter repositories");
  for (const [value, label] of [
    ["all", "All repositories"],
    ["with", "With a pipeline"],
    ["without", "Without a pipeline"],
    ["local", "Local clones"],
  ]) {
    const option = element("option", null, label);
    option.value = value;
    filter.appendChild(option);
  }
  filterLabel.appendChild(filter);
  controls.appendChild(filterLabel);
  section.appendChild(controls);

  const error = element("p", "error");
  section.appendChild(error);

  const table = element("table", "repos");
  const headRow = element("tr");
  for (const title of ["Repository", "Runs on", "Pipeline", "Local clone", "Action"]) {
    headRow.appendChild(element("th", null, title));
  }
  table.appendChild(headRow);
  const body = element("tbody");
  table.appendChild(body);
  section.appendChild(table);

  const more = element("button", null, "Load more");
  more.type = "button";
  more.hidden = true;
  section.appendChild(more);
  section.appendChild(explanations());

  let rows = [];
  let next = null;
  let query = "";
  let chosen = "all";

  function applyAction(tr, row, actionCell) {
    actionCell.replaceChildren();
    const parts = repoParts(row.repo);
    if (row.myCi && parts) {
      const link = element("a", "toolbar-item", "Edit my-ci pipeline");
      link.setAttribute(
        "href",
        `#/my-ci/${encodeURIComponent(parts.owner)}/${encodeURIComponent(parts.name)}`,
      );
      actionCell.appendChild(link);
      return;
    }
    const action = actionFor(row);
    if (action === "none") {
      const reason = row.archived ? "archived" : "read only";
      actionCell.appendChild(element("span", "muted", reason));
      return;
    }
    const button = element(
      "button",
      "toolbar-item",
      action === "edit" ? "Edit pipeline" : "Add reviewer",
    );
    button.type = "button";
    button.addEventListener("click", () => open(row, action));
    actionCell.appendChild(button);
  }

  async function fillStatus(row, tr, cells, actionCell) {
    const parts = repoParts(row.repo);
    if (!parts) {
      return;
    }
    try {
      const status = await api(
        `/api/repos/${encodeURIComponent(parts.owner)}/${encodeURIComponent(parts.name)}/status`,
      );
      row.hasConfig = status.hasConfig;
      row.hasWorkflow = status.hasWorkflow;
      row.shape = status.shape;
      row.runsOn = status.runsOn;
    } catch (failure) {
      cells.runsOn.textContent = "status unavailable";
      cells.pipeline.textContent = failure.message || "status unavailable";
      return;
    }
    if (row.myCi) {
      cells.runsOn.textContent = "my-ci";
      cells.pipeline.textContent = `reviewers: ${row.myCi.reviewers || "base"}`;
    } else {
      cells.runsOn.textContent = row.runsOn || "Not set up";
      cells.pipeline.textContent = row.shape || "not set up";
    }
    applyAction(tr, row, actionCell);
  }

  function draw() {
    body.replaceChildren();
    const visible = filterRepos(rows, query, chosen);
    if (!visible.length) {
      const tr = element("tr");
      const empty = cell(tr, "No repository matches.");
      empty.colSpan = 5;
      body.appendChild(tr);
      return;
    }
    for (const row of visible) {
      const tr = element("tr");
      const repoCell = element("td");
      repoCell.appendChild(element("div", null, row.repo));
      const details = [];
      if (row.private) {
        details.push("private");
      }
      if (row.defaultBranch) {
        details.push(row.defaultBranch);
      }
      repoCell.appendChild(element("div", "muted", details.join(" · ")));
      if (row.myCi) {
        repoCell.appendChild(element("span", "badge my-ci-badge", "runs on my-ci"));
        if ((row.myCi.blockers || []).length) {
          repoCell.appendChild(element("div", "muted", row.myCi.blockers[0]));
        }
      }
      tr.appendChild(repoCell);
      const cells = {
        runsOn: cell(tr, "…"),
        pipeline: cell(tr, "…"),
        clone: cell(tr, row.clone ? row.clone.workspace : "—"),
        action: element("td"),
      };
      tr.appendChild(cells.action);
      body.appendChild(tr);
      fillStatus(row, tr, cells, cells.action);
    }
  }

  async function open(row, action) {
    error.textContent = "";
    const parts = repoParts(row.repo);
    if (!parts) {
      error.textContent = "This repository has no owner and name.";
      return;
    }
    try {
      const workspace = await api(
        `/api/repos/${encodeURIComponent(parts.owner)}/${encodeURIComponent(parts.name)}/open`,
        { method: "POST" },
      );
      if (action === "add") {
        const scaffolded = await api(`/api/workspaces/${workspace.id}/scaffold`, {
          method: "POST",
          body: { template: "default" },
        });
        seedStore(workspace.id, scaffolded.document || {});
      }
      window.location.hash = `#/pipeline/${workspace.id}`;
    } catch (failure) {
      error.textContent = failure.message || "The repository could not be opened.";
    }
  }

  async function load(page) {
    error.textContent = "";
    try {
      const answer = await api(`/api/repos?page=${page}`);
      rows = rows.concat(answer.repos || []);
      next = answer.next;
      more.hidden = next === null;
      draw();
    } catch (failure) {
      error.textContent = failure.message || "The repositories could not be listed.";
    }
  }

  search.addEventListener("input", () => {
    query = search.value;
    draw();
  });
  filter.addEventListener("change", () => {
    chosen = filter.value;
    draw();
  });
  more.addEventListener("click", () => {
    if (next !== null) {
      load(next);
    }
  });

  await load(1);
  return section;
}

function localWorkspaces(session) {
  const card = element("section", "card");
  card.appendChild(element("h2", null, "Local checkouts"));
  const workspaces = ((session && session.workspaces) || []).filter(
    (workspace) => workspace.kind === "local",
  );
  if (!workspaces.length) {
    card.appendChild(notice("No local checkout is open."));
    return card;
  }
  const list = element("ul", "repos-local");
  for (const workspace of workspaces) {
    const item = element("li");
    const link = element("a", null, workspace.label || workspace.id);
    link.setAttribute("href", `#/pipeline/${workspace.id}`);
    item.appendChild(link);
    item.appendChild(
      element(
        "span",
        "muted",
        workspace.hasConfig ? "has a pipeline" : "no pipeline yet",
      ),
    );
    list.appendChild(item);
  }
  card.appendChild(list);
  return card;
}

function explanations() {
  const wrap = element("div", "repo-help");
  const boxes = [
    [
      "Add reviewer",
      "Add reviewer fills in mergeCraft's configuration and workflow in this page; nothing is written to the repository until you save.",
    ],
    [
      "Without GitHub",
      "Without `gh`, this page still edits the checkout you started the editor in. Run `gh auth login` to list and edit your GitHub repositories.",
    ],
    [
      "Open a folder",
      "Start `mergecraft friend --cwd <folder>` to edit another checkout, and pass `--repos-dir <folder>` so the clones inside it are found.",
    ],
  ];
  for (const [title, text] of boxes) {
    const box = element("section", "card");
    box.appendChild(element("h2", null, title));
    box.appendChild(element("p", null, text));
    wrap.appendChild(box);
  }
  return wrap;
}
