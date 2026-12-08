/**
 * Credential status and the write-only key field (spec §4.3, §5.6, §7 S1/S3).
 *
 * The module never stores a key. The key field's value is read once when the
 * save page submits, cleared before the request leaves the page, and passed
 * straight to the server route that hands it to `gh secret set` or the `.env`
 * writer. The pure functions below decide text and counting only; they take and
 * return plain data and touch no DOM.
 */

const API_KEY = "api_key";

export function summarise(rows) {
  const totals = { set: 0, missing: 0, unchecked: 0 };
  for (const row of rows || []) {
    if (row.github === "set") {
      totals.set += 1;
    } else if (row.github === "missing") {
      totals.missing += 1;
    } else {
      totals.unchecked += 1;
    }
  }
  return totals;
}

export function cardLine(entry) {
  if (!entry) {
    return "not checked";
  }
  if (entry.credential === "wired") {
    return "credential wired";
  }
  if (entry.credential === "missing") {
    return `needs key: ${entry.provider}`;
  }
  return "not checked";
}

export function saveButtonLabel(targetLabel) {
  return `Set secret and ${targetLabel}`;
}

export function keyFieldAttributes() {
  return { type: "password", name: "value", autocomplete: "off" };
}

export function statusLine(row) {
  if (row.github === "set") {
    return "Secret set";
  }
  if (row.github === "missing") {
    return "Missing on GitHub";
  }
  return "Not checked";
}

export function needsKey(row) {
  return row.authKind === API_KEY && (row.github !== "set" || row.workflow !== "wired");
}

export function wireWorkflowDefault(issues) {
  return (issues || []).some((issue) => issue.code === "unwired-model");
}

export function saveEnabled({ files, errors, target, keyEntered }) {
  if (!target || (errors || []).length > 0) {
    return false;
  }
  const changed = (files || []).some((file) => file.before !== file.after);
  return changed || Boolean(keyEntered);
}

export function defaultScope(workspace) {
  const kind = (workspace && workspace.kind) || "local";
  const repo = workspace && workspace.repo;
  if (kind === "remote") {
    return "github";
  }
  return repo ? "both" : "local";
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

function option(value, label) {
  const node = element("option", null, label);
  node.value = value;
  return node;
}

export const credentialsInspectorSection = {
  id: "credentials",
  render(container, context) {
    const selection = context.selection;
    if (!selection || selection.kind !== "agent") {
      return;
    }
    const agent = ((context.view && context.view.agents) || []).find(
      (item) => item.name === selection.id,
    );
    if (!agent) {
      return;
    }
    const section = element("section", "inspector credentials");
    section.appendChild(element("h2", null, "Credentials"));
    for (const entry of agent.modelChain || []) {
      section.appendChild(
        element(
          "p",
          `credential-line credential-${entry.credential}`,
          cardLine(entry),
        ),
      );
    }
    const link = element("a", null, "Set secret and wire workflow");
    link.setAttribute("href", `#/save/${context.workspaceId}`);
    section.appendChild(link);
    container.appendChild(section);
  },
};

export const credentialsSaveSection = {
  id: "credentials",
  render(container, context) {
    const section = element("section", "save-credentials");
    section.appendChild(element("h2", null, "Credentials"));
    const summary = element("p", "muted");
    const list = element("div", "credential-list");
    section.appendChild(summary);
    section.appendChild(list);

    const field = element("input", "credential-key");
    const attrs = keyFieldAttributes();
    field.type = attrs.type;
    field.name = attrs.name;
    field.autocomplete = attrs.autocomplete;
    field.setAttribute("aria-label", "API key");
    const fieldRow = element("label", "field");
    fieldRow.appendChild(element("span", "field-label", "API key"));
    fieldRow.appendChild(field);

    const providerSelect = element("select");
    providerSelect.setAttribute("aria-label", "Provider");

    const scopeSelect = element("select");
    scopeSelect.setAttribute("aria-label", "Where to store the key");
    scopeSelect.appendChild(option("github", "GitHub Actions secret"));
    scopeSelect.appendChild(option("local", "Local .env"));
    scopeSelect.appendChild(option("both", "Both"));
    scopeSelect.value = defaultScope(context.workspace);

    const wireRow = element("label", "field field-inline");
    const wire = element("input");
    wire.type = "checkbox";
    wire.checked = wireWorkflowDefault(context.issues);
    wireRow.appendChild(wire);
    wireRow.appendChild(element("span", "field-label", "Wire the workflow"));

    const providerRow = fieldable("Provider", providerSelect);
    const scopeRow = fieldable("Store in", scopeSelect);

    let rows = [];

    function redraw() {
      list.replaceChildren();
      for (const row of rows) {
        const line = element("p", `credential-line credential-${row.github}`);
        line.textContent = `${row.provider}: ${statusLine(row)}`;
        list.appendChild(line);
        if (row.terminalCommand) {
          const command = element("code", "terminal-command", row.terminalCommand);
          list.appendChild(command);
        }
      }
      const totals = summarise(rows);
      summary.textContent = `${totals.set} set · ${totals.missing} missing`;
      providerSelect.replaceChildren();
      for (const row of rows.filter(needsKey)) {
        providerSelect.appendChild(option(row.provider, row.provider));
      }
      // Hide a control together with its label: a label left behind reads as
      // a field that lost its input.
      const keyNeeded = providerSelect.options.length > 0;
      fieldRow.hidden = !keyNeeded;
      providerRow.hidden = !keyNeeded;
      scopeRow.hidden = !keyNeeded || context.workspace.kind !== "local";
    }

    async function refresh() {
      rows = await context.api(`/api/workspaces/${context.workspaceId}/credentials`);
      redraw();
    }

    field.addEventListener("input", () => {
      if (context.credentials && context.credentials.onKeyChange) {
        context.credentials.onKeyChange();
      }
    });
    wire.addEventListener("change", () => {
      if (context.onWireWorkflowChange) {
        context.onWireWorkflowChange();
      }
    });

    context.credentials.wireWorkflow = () => wire.checked;
    context.credentials.hasKey = () => String(field.value || "").trim() !== "";
    context.credentials.submit = async () => {
      const value = String(field.value || "");
      field.value = "";
      if (context.credentials.onKeyChange) {
        context.credentials.onKeyChange();
      }
      const provider = providerSelect.value;
      if (!provider || !value) {
        return;
      }
      await context.api(
        `/api/workspaces/${context.workspaceId}/credentials/${provider}`,
        { method: "PUT", body: { value, scope: scopeSelect.value } },
      );
      await refresh();
    };

    section.appendChild(fieldRow);
    section.appendChild(providerRow);
    section.appendChild(scopeRow);
    section.appendChild(wireRow);
    container.appendChild(section);
    refresh().catch((failure) => {
      summary.textContent = failure.message || "Credential status could not be read.";
    });
  },
};

function fieldable(labelText, control) {
  const label = element("label", "field");
  label.appendChild(element("span", "field-label", labelText));
  label.appendChild(control);
  return label;
}
