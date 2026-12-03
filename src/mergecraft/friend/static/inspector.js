/**
 * The inspector: renders the fields of screen S1 for the selected agent or
 * stage from the server's view and catalog. It never edits the document; every
 * control calls the page's `edit` handler with one operation.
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

function field(labelText, control) {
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

function agentSection(agent, view, catalog, handlers) {
  const section = element("section", "inspector");
  section.appendChild(element("h2", null, agent.name));
  section.appendChild(
    element("p", "muted", agent.lens ? `lens: ${agent.lens}` : `role: ${agent.role}`),
  );

  const others = (view.agents || [])
    .filter((other) => other.name !== agent.name && other.role === agent.role)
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
      ),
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
      ),
    ),
  );

  const timeout = element("input");
  timeout.type = "number";
  timeout.min = "1";
  timeout.max = String((catalog && catalog.limits && catalog.limits.timeoutS.max) || 900);
  timeout.value = String(agent.timeoutS);
  timeout.addEventListener("change", () =>
    handlers.edit?.({
      kind: "agent.set",
      name: agent.name,
      field: "timeoutS",
      value: timeout.value === "" ? null : Number(timeout.value),
    }),
  );
  section.appendChild(field("Timeout (seconds)", timeout));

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
  section.appendChild(field("Required", required));

  section.appendChild(element("h3", null, "Model chain"));
  const chain = element("ul", "chain");
  for (const entry of agent.modelChain || []) {
    chain.appendChild(element("li", null, `${entry.slot} ${entry.slug}`));
  }
  if (!agent.modelChain || !agent.modelChain.length) {
    chain.appendChild(element("li", "muted", "No model"));
  }
  section.appendChild(chain);
  return section;
}

function stageSection(stage) {
  const section = element("section", "inspector");
  section.appendChild(element("h2", null, stage.title));
  section.appendChild(element("p", "muted", stage.summary));
  if (stage.keys && stage.keys.length) {
    section.appendChild(element("p", "mono muted", stage.keys.join(", ")));
  }
  section.appendChild(element("p", "muted", "This stage's settings arrive in a later release."));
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
    container.appendChild(stage ? stageSection(stage) : element("p", "muted", "Unknown stage."));
    return;
  }
  const agent = (view.agents || []).find((item) => item.name === selection.id);
  container.appendChild(agent ? agentSection(agent, view, catalog, handlers) : element("p", "muted", "Unknown agent."));
}
