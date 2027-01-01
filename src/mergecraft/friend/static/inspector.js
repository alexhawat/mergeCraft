/**
 * The inspector: renders the fields of screen S1 for the selected agent or
 * stage from the server's view and catalog. It never edits the document; every
 * control calls the page's `edit` handler with one operation, and the page
 * posts that operation to the server.
 */

import { element, explain, slotDetails, slotLabel } from "./widgets.js";
import { modelPicker } from "./model-picker.js";

const PRIMARY_NAMES = ["reviewer", "verifier", "orchestrator"];

export function agentRestrictions(agent) {
  const renameReason = !agent.explicit
    ? "An implicit binding cannot be renamed"
    : PRIMARY_NAMES.includes(agent.name)
      ? "A role-named primary agent cannot be renamed"
      : null;
  const deleteReason = !agent.explicit
    ? "An implicit binding cannot be deleted"
    : !agent.deletable
      ? `The pipeline needs at least one ${agent.role}`
      : null;
  return { rename: renameReason, remove: deleteReason };
}

function button(id, label, onClick, reason) {
  const node = element("button", "small", label, id);
  node.type = "button";
  if (reason) {
    node.disabled = true;
    node.setAttribute("title", reason);
  } else {
    node.addEventListener("click", onClick);
  }
  return node;
}

function field(labelText, control, id, catalog) {
  explain(control, id, labelText, { catalog });
  const label = element("label", "field");
  label.appendChild(element("span", "field-label", labelText));
  label.appendChild(control);
  return label;
}

function select(options, value, onChange) {
  const control = element("select");
  for (const option of options) {
    const item = element("option", null, option.label);
    item.value = option.value;
    if (option.value === value) {
      item.selected = true;
    }
    control.appendChild(item);
  }
  control.addEventListener("change", () => onChange(control.value));
  return control;
}

function chainRows(agent, catalog, handlers) {
  const chain = agent.modelChain || [];
  const list = element("ul", "chain-rows");
  chain.forEach((entry, index) => {
    const row = element("li", "chain-row");
    row.appendChild(element("strong", null, slotLabel(index) + " " + entry.slug));
    row.appendChild(slotDetails(entry.slot, entry.slug));
    if (catalog?.models || handlers.hosted) {
      row.appendChild(modelPicker(catalog, entry.slug, (slug) =>
        handlers.edit?.({ kind: "chain.assign", name: agent.name, slot: `p${index}`, slug }),
      { base: true, serverValidation: handlers.hosted, refreshCatalog: handlers.refreshCatalog }));
    }
    row.appendChild(
      button(
        "slot.up", "Move up",
        () =>
          handlers.edit?.({
            kind: "chain.move",
            name: agent.name,
            from: `p${index}`,
            to: `p${index - 1}`,
          }),
        index === 0 ? "The first model has nothing to move above" : null,
      ),
    );
    row.appendChild(
      button(
        "slot.down", "Move down",
        () =>
          handlers.edit?.({
            kind: "chain.move",
            name: agent.name,
            from: `p${index}`,
            to: `p${index + 1}`,
          }),
        index >= chain.length - 1 ? "The last model has nothing to move below" : null,
      ),
    );
    row.appendChild(
      button(
        "slot.remove", "Remove",
        () => handlers.edit?.({ kind: "chain.remove", name: agent.name, slot: entry.slot }),
        chain.length === 1 ? "A model chain must keep one model" : null,
      ),
    );
    list.appendChild(row);
  });
  if (!chain.length) {
    list.appendChild(element("li", "muted", "No model"));
  }
  return list;
}

function addFallback(agent, catalog, handlers) {
  if (catalog?.models || handlers.hosted) {
    const row = element("div", "chain-add");
    const first = handlers.hosted && agent.lens && !agent.modelChain?.length;
    const label = first ? "Primary model" : "Fallback model";
    const add = button(first ? null : "slot.fallback", first ? "+ Add primary model" : "+ Add fallback model", () =>
      handlers.edit?.({ kind: "chain.assign", name: agent.name,
        slot: `p${agent.modelChain?.length || 0}`, slug: add.value }),
    );
    if (first) explain(add, "lens.primary", "Add primary model", {
      text: "Choose a registered model to start the lens chain in the base configuration.",
    });
    add.disabled = true;
    row.appendChild(modelPicker(catalog, "", (slug) => {
      add.value = slug;
      add.disabled = false;
      add.textContent = `+ Add ${slug}`;
    }, { base: true, serverValidation: handlers.hosted, refreshCatalog: handlers.refreshCatalog, label }));
    row.appendChild(add);
    return row;
  }
  const slugs = [];
  for (const provider of (catalog && catalog.providers) || []) {
    for (const slug of provider.models || []) {
      slugs.push(slug);
    }
  }
  const row = element("div", "chain-add");
  if (!slugs.length) {
    row.appendChild(element("p", "muted", "No registered model is available to add."));
    return row;
  }
  const control = select(
    slugs.map((slug) => ({ value: slug, label: slug })),
    slugs[0],
    () => {},
  );
  row.appendChild(field("Fallback model", control, "model", catalog));
  row.appendChild(
    button("slot.fallback", "+ Add fallback model", () =>
      handlers.edit?.({ kind: "chain.add", name: agent.name, slug: control.value }),
    ),
  );
  return row;
}

function agentSection(agent, view, catalog, handlers) {
  const section = element("section", "inspector");
  section.appendChild(element("h2", null, agent.name));
  section.appendChild(
    element("p", "muted", agent.lens ? `lens: ${agent.lens}` : `role: ${agent.role}`),
  );

  if (handlers.hosted && agent.lens) {
    const binding = handlers.binding;
    if (!agent.modelChain?.length) {
      const warning = element("p", "key-missing",
        "No usable model for this lens. Assign a registered model or check the default model chain before saving.");
      warning.setAttribute("role", "alert");
      section.appendChild(warning);
    } else if (binding) {
      const source = binding.modelChain?.length || binding.model
        ? "This lens uses a model configured on its base binding."
        : "This lens inherits the default model chain from the base configuration.";
      section.appendChild(element("p", "muted", source));
    }
  }

  const others = (view.agents || [])
    .filter((other) => other.name !== agent.name && other.role === agent.role &&
      (other.name === agent.after || !handlers.connectionError?.(agent.name, other.name)))
    .map((other) => ({ value: other.name, label: other.name }));
  section.appendChild(
    field(
      "Runs after",
      select(
        [{ value: "", label: "No dependency" }, ...others],
        agent.after || "",
        (value) =>
          handlers.edit?.({
            kind: "agent.set",
            name: agent.name,
            field: "after",
            value: value || null,
          }),
      ), "dependency",
    ),
  );

  const lenses = ((catalog && catalog.lenses) || []).map((lens) => ({
    value: lens.id,
    label: lens.title || lens.id,
  }));
  section.appendChild(
    field(
      "Lens",
      select(
        [{ value: "", label: "No lens" }, ...lenses],
        agent.lens || "",
        (value) =>
          handlers.edit?.({
            kind: "agent.set",
            name: agent.name,
            field: "lens",
            value: value || null,
          }),
      ), "lens", catalog,
    ),
  );

  const timeout = element("input");
  timeout.type = "number";
  timeout.min = "1";
  timeout.max = String((catalog && catalog.limits && catalog.limits.timeoutS?.max) || 900);
  timeout.value = String(agent.timeoutS);
  timeout.addEventListener("change", () =>
    handlers.edit?.({
      kind: "agent.set",
      name: agent.name,
      field: "timeoutS",
      value: timeout.value === "" ? null : Number(timeout.value),
    }),
  );
  section.appendChild(field("Timeout (seconds)", timeout, "agent.timeout"));

  const required = element("input");
  required.type = "checkbox";
  required.checked = Boolean(agent.required);
  required.addEventListener("change", () =>
    handlers.edit?.({
      kind: "agent.set",
      name: agent.name,
      field: "required",
      value: required.checked,
    }),
  );
  section.appendChild(field("Required", required, "agent.required"));

  section.appendChild(element("h3", null, "Model chain"));
  section.appendChild(chainRows(agent, catalog, handlers));
  section.appendChild(addFallback(agent, catalog, handlers));

  section.appendChild(element("h3", null, "Agent"));
  const renameRow = element("div", "rename-row");
  const renameInput = element("input");
  renameInput.type = "text";
  renameInput.value = agent.name;
  explain(renameInput, "agent.name", "New agent name");
  renameInput.setAttribute("aria-label", "New agent name");
  renameRow.appendChild(renameInput);
  const { rename: renameReason, remove: deleteReason } = agentRestrictions(agent);
  const renameButton = button(
    "agent.rename", "Rename",
    () =>
      handlers.edit?.({
        kind: "agent.rename",
        name: agent.name,
        to: renameInput.value.trim(),
      }),
    renameReason,
  );
  renameButton.disabled = Boolean(renameReason) || renameInput.value === agent.name;
  renameInput.addEventListener("input", () => {
    renameButton.disabled =
      Boolean(renameReason) || renameInput.value.trim() === agent.name;
  });
  renameRow.appendChild(renameButton);
  section.appendChild(renameRow);

  const deleteRow = element("div", "delete-row");
  if (deleteReason) {
    deleteRow.appendChild(element("p", "muted", deleteReason));
  }
  deleteRow.appendChild(
    button(
      "agent.delete", "Delete agent",
      () => handlers.edit?.({ kind: "agent.delete", name: agent.name }),
      deleteReason,
    ),
  );
  section.appendChild(deleteRow);
  return section;
}

function stageSection(stage) {
  const section = element("section", "inspector");
  section.appendChild(element("h2", null, stage.title));
  section.appendChild(element("p", "muted", stage.summary));
  if (stage.keys && stage.keys.length) {
    section.appendChild(element("p", "mono muted", stage.keys.join(", ")));
  }
  if (!stage.editable) {
    section.appendChild(element("p", "muted", "This stage has no editable settings."));
  }
  return section;
}

/**
 * Render the inspector for *selection* (a node model, or null) into *container*.
 */
export function renderInspector(container, selection, view, catalog, handlers = {}) {
  if (!selection) {
    container.appendChild(
      element("p", "muted", "Select an agent or a stage to inspect it."),
    );
    return;
  }
  if (selection.kind === "stage") {
    const stage = (view.stages || []).find((item) => item.id === selection.id);
    container.appendChild(
      stage ? stageSection(stage) : element("p", "muted", "Unknown stage."),
    );
    return;
  }
  const agent = (view.agents || []).find((item) => item.name === selection.id);
  container.appendChild(
    agent
      ? agentSection(agent, view, catalog, handlers)
      : element("p", "muted", "Unknown agent."),
  );
}
