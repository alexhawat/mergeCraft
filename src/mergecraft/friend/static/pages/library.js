/**
 * Screen S4: the pipeline library. It draws the four template cards and the
 * saved pipelines, and it offers the "Apply template" toolbar control on the
 * pipeline page. It never decides validity, layout or file content: the server
 * resolves a template, checks the document and stores the roster keys.
 */

import { nextCopyName, validName } from "../library.js";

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

function button(label, onClick) {
  const node = element("button", "toolbar-item", label);
  node.type = "button";
  node.addEventListener("click", onClick);
  return node;
}

function closeDialog(dialog) {
  if (typeof dialog.close === "function") {
    dialog.close();
  } else {
    dialog.open = false;
  }
}

function openDialog(dialog) {
  if (typeof dialog.showModal === "function") {
    dialog.showModal();
  } else {
    dialog.open = true;
  }
}

async function seedPipeline(workspaceId, document) {
  const page = await import("./pipeline.js");
  page.seedStore(workspaceId, document);
}

async function applyToWorkspace(api, workspaceId, source) {
  const answer = await api(`/api/workspaces/${workspaceId}/apply`, {
    method: "POST",
    body: { source },
  });
  await seedPipeline(workspaceId, answer.document);
  window.location.hash = `#/pipeline/${workspaceId}`;
}

async function openLibraryEntry(api, name) {
  await api(`/api/library/${encodeURIComponent(name)}`);
  window.location.hash = `#/pipeline/lib-${name}`;
}

export async function openApplyTemplate(context) {
  const dialog = element("dialog", "template-dialog");
  const status = element("p", "error");
  dialog.appendChild(element("h2", null, "Apply template"));
  dialog.appendChild(
    element(
      "p",
      "muted",
      "Replaces the roster keys only, as one undoable step. Nothing is saved.",
    ),
  );
  dialog.appendChild(status);
  dialog.appendChild(button("Close", () => closeDialog(dialog)));

  async function choose(source) {
    status.textContent = "Applying…";
    try {
      const answer = await context.api(`/api/workspaces/${context.workspaceId}/apply`, {
        method: "POST",
        body: { source, document: context.store.current() },
      });
      context.store.push(answer.document);
      context.state.view = answer.view;
      context.state.issues = answer.issues;
      closeDialog(dialog);
      context.redraw();
      context.scheduleDiff();
    } catch (error) {
      status.textContent = error.message || "The pipeline was not applied.";
    }
  }

  try {
    const [templates, entries] = await Promise.all([
      context.api("/api/templates"),
      context.api("/api/library"),
    ]);
    const templateList = element("ul", "dialog-list");
    for (const card of templates) {
      const item = element("li");
      item.appendChild(element("span", null, card.title));
      item.appendChild(button("Use template", () => choose({ template: card.id })));
      templateList.appendChild(item);
    }
    dialog.appendChild(element("h3", null, "Templates"));
    dialog.appendChild(templateList);

    const savedList = element("ul", "dialog-list");
    for (const entry of entries.filter((item) => !item.error)) {
      const item = element("li");
      item.appendChild(element("span", null, `${entry.name} — ${entry.summary}`));
      item.appendChild(button("Use saved pipeline", () => choose({ library: entry.name })));
      savedList.appendChild(item);
    }
    dialog.appendChild(element("h3", null, "Saved pipelines"));
    dialog.appendChild(savedList);
  } catch (error) {
    status.textContent = error.message || "The templates could not be loaded.";
  }
  document.body.appendChild(dialog);
  openDialog(dialog);
}

function sketch(shape) {
  const row = element("div", "shape-sketch");
  for (const kind of shape || []) {
    row.appendChild(element("span", "shape-node", kind));
  }
  return row;
}

export async function render({ api, session, reload }) {
  const section = element("section");
  const head = element("div", "card page-head");
  head.appendChild(element("h1", null, "Library"));
  head.appendChild(
    element(
      "p",
      "muted",
      "Saved pipelines live in your own library on this machine; an entry holds roster keys only.",
    ),
  );
  section.appendChild(head);

  const workspaces = ((session && session.workspaces) || []).filter(
    (workspace) => workspace.kind !== "library",
  );
  const target = element("select");
  target.setAttribute("aria-label", "Apply to a repository");
  for (const workspace of workspaces) {
    const option = element("option", null, workspace.label || workspace.id);
    option.value = workspace.id;
    target.appendChild(option);
  }

  const status = element("p", "error");
  section.appendChild(status);

  const templates = await api("/api/templates");
  const grid = element("div", "template-grid");
  for (const card of templates) {
    const article = element("article", "template-card");
    article.appendChild(sketch(card.shape));
    article.appendChild(element("h2", null, card.title));
    article.appendChild(element("p", "muted", card.summary));
    article.appendChild(button("Use template", () => useTemplate(card, article)));
    article.appendChild(button("Save to library", () => templateToLibrary(card, article)));
    grid.appendChild(article);
  }
  section.appendChild(grid);

  async function useTemplate(card, article) {
    status.textContent = "";
    if (!workspaces.length) {
      article.appendChild(
        notice("Open a repository first, then apply this template to it."),
      );
      return;
    }
    try {
      await applyToWorkspace(api, target.value || workspaces[0].id, {
        template: card.id,
      });
    } catch (error) {
      status.textContent = error.message || "The template was not applied.";
    }
  }

  async function templateToLibrary(card, article) {
    status.textContent = "";
    if (!workspaces.length) {
      article.appendChild(
        notice("Open a repository first, then save this template to the library."),
      );
      return;
    }
    try {
      const answer = await api(
        `/api/workspaces/${target.value || workspaces[0].id}/apply`,
        { method: "POST", body: { source: { template: card.id } } },
      );
      const name = nextCopyName(
        card.id,
        entries.map((item) => item.name),
      );
      await api(`/api/library/${encodeURIComponent(name)}`, {
        method: "PUT",
        body: { document: answer.document, overwrite: false },
      });
      await openLibraryEntry(api, name);
    } catch (error) {
      status.textContent = error.message || "The template was not saved.";
    }
  }

  let entries = [];
  const table = element("table", "library-table");
  const headRow = element("tr");
  for (const title of ["Name", "Shape", "Used by", "Actions"]) {
    headRow.appendChild(element("th", null, title));
  }
  table.appendChild(headRow);
  const body = element("tbody");
  table.appendChild(body);
  section.appendChild(element("h2", null, "Saved pipelines"));
  section.appendChild(table);

  function drawRows() {
    body.replaceChildren();
    if (!entries.length) {
      const row = element("tr");
      const cell = element("td", "muted", "No saved pipeline yet.");
      cell.colSpan = 4;
      row.appendChild(cell);
      body.appendChild(row);
      return;
    }
    for (const entry of entries) {
      const row = element("tr");
      row.appendChild(element("td", null, entry.name));
      row.appendChild(element("td", entry.error ? "error" : null, entry.error || entry.summary));
      const used = entry.usedBy || [];
      row.appendChild(
        element(
          "td",
          "muted",
          used.length ? used.map((item) => item.label).join(", ") : "—",
        ),
      );
      const actions = element("td", "row-actions");
      if (!entry.error) {
        actions.appendChild(button("Edit", () => void openLibraryEntry(api, entry.name)));
        const apply = button("Apply to a repository", () => void applyEntry(entry));
        apply.disabled = !workspaces.length;
        actions.appendChild(apply);
        actions.appendChild(button("Duplicate", () => void duplicate(entry)));
      }
      actions.appendChild(button("Delete", () => confirmDelete(entry)));
      row.appendChild(actions);
      body.appendChild(row);
    }
  }

  async function applyEntry(entry) {
    status.textContent = "";
    try {
      await applyToWorkspace(api, target.value, { library: entry.name });
    } catch (error) {
      status.textContent = error.message || "The pipeline was not applied.";
    }
  }

  async function duplicate(entry) {
    status.textContent = "";
    try {
      const opened = await api(`/api/library/${encodeURIComponent(entry.name)}`);
      const copy = nextCopyName(
        entry.name,
        entries.map((item) => item.name),
      );
      await api(`/api/library/${encodeURIComponent(copy)}`, {
        method: "PUT",
        body: { document: opened.document, overwrite: false },
      });
      await load();
    } catch (error) {
      status.textContent = error.message || "The pipeline was not duplicated.";
    }
  }

  function confirmDelete(entry) {
    const dialog = element("dialog", "confirm-dialog");
    dialog.appendChild(element("h2", null, `Delete ${entry.name}?`));
    dialog.appendChild(element("p", null, "This removes the file from your library."));
    dialog.appendChild(
      button("Cancel", () => closeDialog(dialog)),
    );
    dialog.appendChild(
      button("Delete", async () => {
        try {
          await api(`/api/library/${encodeURIComponent(entry.name)}`, {
            method: "DELETE",
          });
          closeDialog(dialog);
          await load();
        } catch (error) {
          status.textContent = error.message || "The pipeline was not removed.";
        }
      }),
    );
    document.body.appendChild(dialog);
    openDialog(dialog);
  }

  async function load() {
    entries = await api("/api/library");
    drawRows();
  }

  const newCard = element("section", "card");
  newCard.appendChild(element("h2", null, "New blank pipeline"));
  const nameLabel = element("label", "field");
  nameLabel.appendChild(element("span", "field-label", "Name"));
  const nameInput = element("input");
  nameInput.type = "text";
  nameInput.setAttribute("aria-label", "New pipeline name");
  nameLabel.appendChild(nameInput);
  newCard.appendChild(nameLabel);
  const feedback = element("p", "muted");
  newCard.appendChild(feedback);
  newCard.appendChild(
    button("Create", async () => {
      const name = nameInput.value.trim();
      if (!validName(name)) {
        feedback.textContent = "Use lower-case letters, digits and hyphens.";
        return;
      }
      try {
        await api(`/api/library/${encodeURIComponent(name)}`, {
          method: "PUT",
          body: { document: {}, overwrite: false },
        });
        await openLibraryEntry(api, name);
      } catch (error) {
        feedback.textContent = error.message || "The pipeline was not created.";
      }
    }),
  );
  section.appendChild(newCard);

  if (workspaces.length) {
    const targetLabel = element("label", "field");
    targetLabel.appendChild(element("span", "field-label", "Apply to"));
    targetLabel.appendChild(target);
    section.appendChild(targetLabel);
  }

  await load();
  return section;
}
