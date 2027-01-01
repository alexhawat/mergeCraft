/**
 * Screen S1's stage panels: one panel per editable stage, drawn from the
 * settings schema the server sends and edited through the page's document
 * loop. `panelState` is pure; `load` is the only DOM entry point and it is
 * registered through `extensions.js`.
 */

import { explain } from "./widgets.js";
import { setPath, unsetPath } from "./doc.js";
import { fieldModels, renderForm } from "./forms.js";

const EDITABLE_STAGES = ["trust", "gates", "analyzers", "verdict", "publish"];
const TRUST_NOTE = "These settings decide what an untrusted pull request may do.";
const TRUST_REFUSAL =
  "This configuration file has comments, so the trust block can only be edited by hand.";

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

/**
 * Decide whether a panel is read-only. Trust is read-only on a commented file
 * (the writer refuses to rewrite that block); every other stage is editable.
 */
export function panelState(stage, pipeline) {
  const commented = Boolean(pipeline && pipeline.commented);
  if (stage !== "trust" || !commented) {
    return { readOnly: false };
  }
  const issues = pipeline && Array.isArray(pipeline.issues) ? pipeline.issues : [];
  const refusal = issues.find((issue) => {
    const path = typeof issue.path === "string" ? issue.path : "";
    return (
      (issue.code === "settings" || issue.code === "writer") &&
      (path === "" || path === "trust" || path.startsWith("trust."))
    );
  });
  return {
    readOnly: true,
    reason: refusal ? refusal.message : TRUST_REFUSAL,
  };
}

function stageView(stage, context) {
  const stages = (context.state && context.state.view && context.state.view.stages) || [];
  return stages.find((item) => item.id === stage) || null;
}

async function prepareYaml(models, context) {
  for (const model of models) {
    if (model.kind === "group") {
      await prepareYaml(model.children, context);
      continue;
    }
    if (model.kind !== "yaml" || model.value === undefined) {
      continue;
    }
    const answer = await context.api("/api/stages/render", {
      method: "POST",
      body: { value: model.value },
    });
    model.text = answer.text;
  }
}

function stageRoots(stage, context) {
  const view = stageView(stage, context);
  return view && Array.isArray(view.keys) ? view.keys : [];
}

function under(issuePath, root) {
  return issuePath === root || issuePath.startsWith(`${root}.`);
}

/** Match the server's analyzers_summary precedence. Auto depends on the diff. */
export function analyzerRows(registry, config, filters) {
  const query = (filters.query || "").trim().toLowerCase();
  return registry.map((tool) => {
    const override = config.overrides?.[tool.id];
    const explicit = override && Object.hasOwn(override, "enabled");
    const source = explicit ? "override" : config.enabled === false ? "disabled" : "inherited";
    const active = explicit ? override.enabled === true : config.enabled !== false && tool.default;
    const status = active === "auto" ? "auto" : active ? "on" : "off";
    return { ...tool, source, status, active };
  }).filter((row) =>
    (!filters.category || row.category === filters.category) &&
    (!filters.status || row.status === filters.status) &&
    (!filters.source || row.source === filters.source) &&
    [row.id, row.category, ...(row.languages || [])].join(" ").toLowerCase().includes(query)
  );
}

function presetScope(row, name) {
  if (name === "defaults") return row.source === "override";
  return name === "workflow" && row.category === "ci" && !row.unavailable &&
    row.files?.some((pattern) => pattern.startsWith(".github/workflows/"));
}

const analyzerPath = (row) => "analyzers.overrides." + row.id + ".enabled";

/** Filters affect discovery only. Use the same change list for preview and replay. */
export function analyzerPreset(registry, config, name, replace, context) {
  const rows = analyzerRows(registry, config, {});
  const changes = [];
  for (const row of rows) {
    if (!presetScope(row, name)) continue;
    const path = analyzerPath(row);
    const [model] = context.lockModels([{path, kind: "boolean"}]);
    let reason = "";
    if (context.readOnly) reason = "Read-only preview";
    else if (model.locked) reason = model.locked.reason || "Locked";
    else if (row.source === "override" && !replace) reason = "Keep explicit override";
    else if (name === "workflow" && row.source === "override" && row.active) reason = "Already on";
    const operation = name === "defaults"
      ? { kind: "stage.set", path, unset: true }
      : { kind: "stage.set", path, value: true };
    changes.push({ row, reason, operation });
  }
  const operations = changes.filter((change) => !change.reason).map((change) => change.operation);
  return { changes, operations };
}

function presetControls(library, registry, config, context) {
  const preview = element("section", "preset-preview");
  function button(label, id, text, action) {
    const node = element("button", "small", label);
    node.type = "button";
    explain(node, "analyzer.preset." + id, label, { text });
    node.addEventListener("click", action);
    return node;
  }
  const choices = [
    ["workflow", "Preview workflow checks", "Turn on available CI checks for GitHub workflow files."],
    ["defaults", "Preview catalog defaults", "Reset catalog overrides to inherit group and catalog settings."],
  ];
  const launchers = [];
  for (const [name, label, description] of choices) {
    const opener = button(label, name, description, () => open(name, description, opener));
    launchers.push(opener);
    library.appendChild(opener);
  }
  library.appendChild(preview);

  function open(name, description, opener) {
    const title = element("h4", null, description);
    title.tabIndex = -1;
    const label = element("label", null, "Replace explicit overrides");
    const replace = element("input");
    replace.type = "checkbox";
    replace.style.width = "auto";
    replace.disabled = context.readOnly;
    explain(replace, "analyzer.preset.replace", label.textContent, {
      text: "Include editable On and Off choices in this preview. Locked and unknown settings stay unchanged.",
    });
    label.prepend(replace);
    const summary = element("p");
    summary.setAttribute("role", "status");
    const changes = element("ul", "analyzer-results");
    changes.tabIndex = 0;
    const error = element("p", "error");
    error.setAttribute("role", "alert");
    const cancel = button("Cancel", "cancel", "Discard this preview without editing the draft.", () => {
      preview.replaceChildren();
      opener.focus();
    });
    let operations;
    const apply = button("Apply preset", "apply", "Validate all changes together and stage one base edit for review.", async () => {
      error.textContent = "";
      const controls = [...launchers, apply, cancel, replace];
      for (const control of controls) control.disabled = true;
      try {
        await context.applyAnalyzerPreset(operations);
      } catch (failure) {
        error.textContent = "Preset not applied. " + failure.message;
        for (const control of controls) control.disabled = false;
      }
    });
    function update() {
      error.textContent = "";
      const plan = analyzerPreset(registry, config, name, replace.checked, context);
      operations = plan.operations;
      changes.replaceChildren();
      for (const {row, reason} of plan.changes) {
        const before = row.status + " (" + row.source + ")";
        const inherited = config.enabled === false ? "off (disabled group)"
          : (row.default === "auto" ? "auto" : row.default ? "on" : "off") + " (inherited)";
        const after = name === "defaults" ? inherited : "on (override)";
        changes.appendChild(element("li", null, row.id + " · " + before +
          (reason ? " · unchanged — " + reason : " → " + after)));
      }
      const n = operations.length;
      summary.textContent = n + (n === 1 ? " change" : " changes") +
        " across the full catalog, regardless of filters. The group switch stays unchanged.";
      if (context.readOnly) summary.textContent += " Read-only preview.";
      if (config.enabled === false && name === "workflow") {
        summary.textContent += " On overrides take priority even with the group off.";
      }
      apply.disabled = !n;
      apply.title = n ? apply.getAttribute("aria-description") : "There are no editable changes in this preview.";
    }
    replace.addEventListener("change", update);
    preview.replaceChildren(title, label, summary, changes, error, apply, cancel);
    update();
    title.focus();
  }
}

function analyzerLibrary(body, registry, config, context, applyValue) {
  const library = element("section", "analyzer-library");
  const filters = context.analyzerFilters || {};
  const count = element("p", "muted");
  count.setAttribute("role", "status");
  const list = element("div", "analyzer-results");
  const all = analyzerRows(registry, config, {});
  const on = all.filter((row) => row.active === true).length;
  function refresh() {
    const rows = analyzerRows(registry, config, filters);
    count.textContent = rows.length + " shown · " + on + " of " + all.length + " on. Auto depends on changed files.";
    list.replaceChildren();
    for (const row of rows) {
      const path = analyzerPath(row);
      const [model] = context.lockModels([{path, kind: "boolean"}]);
      const item = element("details");
      item.open = filters.selected === row.id;
      const summary = element("summary", null, row.id + " · " + row.status + " · " + row.source);
      if (model.locked) summary.textContent += " · locked";
      explain(summary, "analyzer." + row.id, row.id, {
        text: "Inspect " + row.id + " defaults and overrides. " + (model.locked?.reason || "Overrides change the base configuration."),
      });
      item.appendChild(summary);
      if (row.purpose && row.example && row.remedy) {
        item.appendChild(element("p", null, row.purpose));
        item.appendChild(element("p", null, "Example: " + row.example));
        item.appendChild(element("p", null, "Remedy: " + row.remedy));
      } else {
        item.appendChild(element("p", "muted", "Guidance unavailable for this analyzer."));
      }
      item.appendChild(element("p", "muted", [
        row.category, row.scope, ...(row.languages || []),
        "Matches " + (row.files?.join(", ") || "any file"),
        "Severity: " + (row.severity || "no mapping supplied"),
        "Default: " + (row.default === "auto" ? "auto" : row.default ? "on" : "off"),
        "Effective: " + row.status + " (" + row.source + ")",
        row.trust === "trusted" ? "Requires a trusted run" : "",
      ].filter(Boolean).join(" · ")));
      if (row.unavailable) item.appendChild(element("p", "warning-line", row.unavailable));
      if (model.locked) {
        item.appendChild(element("p", null, model.locked.reason));
      } else {
        for (const [label, value] of [["On", true], ["Off", false], ["Reset", undefined]]) {
          const button = element("button", "small", label);
          button.type = "button";
          button.setAttribute("aria-label", row.id + " " + label);
          button.disabled = row.source === "override" ? value === config.overrides[row.id].enabled : value === undefined;
          if (button.disabled) button.setAttribute("title", value === undefined ? "There is no override to reset." : "This override is already selected.");
          explain(button, "analyzer." + label.toLowerCase(), row.id + " " + label);
          button.addEventListener("click", () => {
            filters.selected = row.id;
            applyValue(path, value, value === undefined);
          });
          item.appendChild(button);
        }
      }
      list.appendChild(item);
    }
  }
  library.appendChild(element("h3", null, "Analyzer library"));
  library.appendChild(element("p", "muted", "Disabling the group turns off inherited checks. Explicit overrides take priority. Reset inherits the group and catalog defaults."));
  library.appendChild(element("p", "muted", "On counts settings, not runs. Files must match. Auto also checks project configuration where required. Trust, tool availability and scanner selection can limit execution."));
  const known = new Set(all.map((row) => row.id));
  const unknown = Object.keys(config.overrides || {}).filter((key) => !known.has(key));
  if (unknown.length) {
    library.appendChild(element("p", "muted",
      "Outside this catalog, excluded from counts and left unchanged: " + unknown.join(", ")));
  }
  if (config.enabled === false) {
    const restored = analyzerRows(registry, { ...config, enabled: true }, {})
      .filter((row) => row.source === "inherited");
    const enabled = restored.filter((row) => row.active === true).length;
    const automatic = restored.filter((row) => row.active === "auto").length;
    library.appendChild(element("p", "warning-line",
      "Turning on the group will enable " + enabled + " inherited checks and restore " +
      automatic + " automatic checks. Explicit overrides stay unchanged."));
  }
  if (context.applyAnalyzerPreset) presetControls(library, registry, config, context);
  function filter(key, label, options) {
    const input = element(options ? "select" : "input");
    input.setAttribute("aria-label", label);
    if (options) {
      for (const value of ["", ...options]) {
        const option = element("option", null, value || label);
        option.value = value;
        input.appendChild(option);
      }
    } else {
      input.type = "search";
      input.placeholder = label;
    }
    input.value = filters[key] || "";
    input.addEventListener(options ? "change" : "input", () => {
      filters.selected = null;
      filters[key] = input.value;
      refresh();
    });
    explain(input, "analyzer." + key, label, { choice: (value) => {
      if (!value) return "Show all matching checks regardless of " + key + ".";
      if (key === "category") return "Only show checks in the " + value + " category.";
      const meanings = {
        on: "Enabled checks.", off: "Disabled checks.", auto: "Checks activated by matching files.",
        inherited: "Using group and catalog defaults.", override: "Explicitly set for this repository.",
        disabled: "Disabled by the parent group.",
      };
      return meanings[value] || "Unknown analyzer filter.";
    } });
    library.appendChild(input);
  }
  filter("query", "Search analyzers");
  filter("category", "All categories", [...new Set(all.map((row) => row.category))].sort());
  filter("status", "All states", ["on", "off", "auto"]);
  filter("source", "All sources", ["inherited", "override", "disabled"]);
  library.appendChild(count);
  library.appendChild(list);
  body.appendChild(library);
  refresh();
}

function panelBody(stage, context, body, readOnly) {
  const panelError = element("p", "error");
  body.appendChild(panelError);

  let yamlTicket = 0;

  function fail(error) {
    panelError.textContent = error.message || "The document could not be checked.";
  }

  function applyValue(path, value, unset) {
    panelError.textContent = "";
    if (typeof context.setStageValue === "function") {
      try {
        context.setStageValue(path, value, unset);
      } catch (error) {
        fail(error);
      }
      return;
    }
    try {
      const next = unset
        ? unsetPath(context.store.current(), path)
        : setPath(context.store.current(), path, value);
      context.applyDocument(next);
    } catch (error) {
      fail(error);
    }
  }

  async function parseYaml(path, text) {
    const ticket = ++yamlTicket;
    const answer = await context.api("/api/stages/parse", {
      method: "POST",
      body: { text },
    });
    if (ticket !== yamlTicket) {
      return;
    }
    applyValue(path, answer.value, false);
  }

  async function build() {
    let answer;
    try {
      answer = await context.api(`/api/stages/${stage}/schema`);
    } catch (error) {
      body.replaceChildren(panelError);
      fail(error);
      return;
    }
    const schema = answer.schema || { type: "object", properties: {} };
    const values =
      typeof context.formValues === "function" ? context.formValues() : context.store.current();
    let models = fieldModels(schema, values, "");
    if (typeof context.lockModels === "function") {
      models = context.lockModels(models);
    }
    try {
      await prepareYaml(models, context);
    } catch (error) {
      body.replaceChildren(panelError);
      fail(error);
      return;
    }
    body.replaceChildren(panelError);
    const registry = schema.properties?.analyzers?.["x-analyzers"];
    if (stage === "analyzers" && context.mode === "hosted" && Array.isArray(registry)) {
      analyzerLibrary(body, registry, values.analyzers || {}, context, applyValue);
    }
    const roots = stageRoots(stage, context);
    const issues = (context.state && context.state.issues ? context.state.issues : []).filter(
      (issue) => roots.some((root) => under(typeof issue.path === "string" ? issue.path : "", root)),
    );
    renderForm(body, models, {
      issues,
      optionLabel: context.optionLabel,
      onChange: (path, value) => applyValue(path, value, false),
      onUnset: (path) => applyValue(path, undefined, true),
      onYaml: (path, text) => parseYaml(path, text),
    });
  }

  if (readOnly.readOnly) {
    const warning = element("div", "panel-readonly");
    warning.appendChild(element("p", "warning-line", readOnly.reason));
    warning.appendChild(
      element(
        "p",
        "muted",
        "Edit the trust block by hand in .mergecraft/config.yaml.",
      ),
    );
    body.appendChild(warning);
    return;
  }
  build().catch(fail);
}

function renderPanel(stage, context) {
  const panel = element("section", "stage-panel");
  panel.setAttribute("data-stage", stage);
  const view = stageView(stage, context);
  panel.appendChild(element("h2", null, view ? view.title : stage));
  if (stage === "trust") {
    panel.appendChild(element("p", "stage-note", TRUST_NOTE));
    if (view && view.doc) {
      panel.appendChild(
        element("p", "muted", `Operator policy: ${view.doc} (repository file).`),
      );
    }
  }
  const body = element("div", "stage-panel-body");
  panel.appendChild(body);
  const state = panelState(stage, {
    commented: context.state && context.state.commented,
    issues: context.state && context.state.issues,
  });
  panelBody(stage, context, body, state);
  return panel;
}

export const stagePanelEntries = EDITABLE_STAGES.map((stage) => ({
  stage,
  load: (context) => renderPanel(stage, context),
}));
