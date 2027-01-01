/**
 * The hosted pipeline screen: the toolbar, the graph the host's `view` answer
 * describes, the inspector for the selection and the issue list. It edits only
 * through the page's handlers and decides nothing about validity: my-ci's
 * `effective` answer and the compute API do.
 */

import {
  checkReply,
  draftStatus,
  isCredentialName,
  lockFields,
  isSlot,
  PIPELINE_LIMITS,
  reviewerIndex,
  reviewerRoster,
  templateCanApply,
} from "../hosted-model.js";
import { baseEditKey } from "../setting-editor.js";
import { addModelField, modelChoices } from "../model-picker.js";
import { edgeLabel, renderGraph } from "../graph.js";
import { agentRestrictions, renderInspector } from "../inspector.js";
import { element, explain, issueList, notice } from "../widgets.js";
import { stagePanelEntries } from "../stages.js";
import {
  credentialHelp,
  renderConvertForm,
  renderLockedSummary,
  renderMyCiPanel,
  renderReviewerForm,
} from "../my-ci.js";

/** Return the save page's hash: the host supplies its own, hosted keeps `#/save`. */
export function saveTarget(context) {
  return (context && context.saveHref) || "#/save";
}

function button(id, label, onClick, disabledReason) {
  const node = element("button", "toolbar-item", label, id);
  node.type = "button";
  if (disabledReason) {
    node.disabled = true;
    node.setAttribute("title", disabledReason);
  } else {
    node.addEventListener("click", onClick);
  }
  return node;
}

function selectField(labelText, ariaLabel, options, value, onChange, id, catalog) {
  const label = element("label", "field-label", labelText);
  const select = element("select");
  select.setAttribute("aria-label", ariaLabel);
  for (const [optionValue, optionLabel] of options) {
    const option = element("option", null, optionLabel);
    option.value = optionValue;
    if (optionValue === value) {
      option.setAttribute("selected", "selected");
    }
    select.appendChild(option);
  }
  select.value = value;
  select.addEventListener("change", () => onChange(select.value));
  explain(select, id, labelText, {
    catalog,
    choice: id === "template" ? (key) => key
      ? catalog.templates.find((entry) => entry.id === key)?.summary || "No description available."
      : "Choose a template to preview its roster." : undefined,
  });
  label.appendChild(select);
  return label;
}

/** Return the template the operator chose, or null. */
function chosenTemplate(state) {
  const templates = (state.catalog && state.catalog.templates) || [];
  return templates.find((template) => template.id === state.templateId) || null;
}

/** Return the chosen template's pipeline with the names the operator typed. */
export function filledTemplate(state) {
  const template = chosenTemplate(state);
  if (!template) {
    return null;
  }
  const names = state.templateNames || {};
  return {
    ...template,
    pipeline: (template.pipeline || []).map((reviewer, reviewerIndex) => ({
      ...reviewer,
      chain: (reviewer.chain || []).map((slot, slotIndex) => ({
        ...slot,
        credential: names[`${reviewerIndex}:${slotIndex}`] || "",
      })),
    })),
  };
}

export function missingTemplateModels(template, catalog) {
  const available = modelChoices(catalog);
  const models = template.pipeline.flatMap((reviewer) => reviewer.chain.map((slot) => slot.model));
  return [...new Set(models.filter((model) => !available.has(model)))];
}

function templateCard(state, context, roster) {
  const card = element("div", "card catalog-tools");
  card.appendChild(element("h2", null, "Starter templates"));
  const templates = (state.catalog && state.catalog.templates) || [];
  card.appendChild(
    selectField(
      "Starter template",
      "Starter template",
      [["", "choose a template"], ...templates.map((template) => [template.id, template.title])],
      state.templateId || "",
      (value) => context.chooseTemplate(value), "template", state.catalog,
    ),
  );
  const chosen = chosenTemplate(state);
  if (!chosen) {
    return card;
  }
  card.appendChild(element("p", "muted", chosen.summary));
  const filled = filledTemplate(state);
  const describe = (agent) => {
    const source = agent.locked ? "fixed" : agent.origin || "unknown source";
    const inherited = source === "base" && agent.explicit === false ? " · inherited" : "";
    return agent.name + " (" + source + ")" + inherited;
  };
  const names = (agents) => agents.map(describe).join(", ") || "none";
  card.appendChild(element("h3", null, "Before"));
  card.appendChild(element("p", null, "Reviewers: " + names(roster.reviewers)));
  card.appendChild(element("p", null, "Verifiers: " + names(roster.verifiers)));
  const managed = roster.reviewers.filter((agent) => agent.origin === "my-ci");
  card.appendChild(element("h3", null, "After applying to the draft"));
  card.appendChild(element("p", null, managed.length
    ? "Replaces these my-ci reviewers: " + names(managed) + "."
    : "Creates a my-ci roster."));
  card.appendChild(element("p", null,
    "The my-ci roster takes precedence over base reviewers. The base file stays unchanged. " +
    "Verifiers and fixed bindings stay under their current owner."));
  const flow = element("ul", "template-flow");
  for (const agent of filled.pipeline) {
    const peers = filled.pipeline.some((other) => other !== agent && other.after === agent.after);
    const start = agent.after ? "After " + agent.after : "Start";
    const models = agent.chain.map((slot) => slot.model +
      " (" + (slot.credential || "credential name required") + ")").join(" → fallback ");
    const role = agent.lens ? agent.name + " · " + agent.lens : agent.name;
    flow.appendChild(element("li", null, start + (peers ? " in parallel" : "") +
      " → " + role + " (my-ci) · " + models));
  }
  card.appendChild(flow);
  const missing = missingTemplateModels(filled, state.catalog);
  if (missing.length) {
    card.appendChild(element("p", "error", "Unavailable models: " + missing.join(", ") + ". Choose another template or add a custom reviewer."));
  }
  card.appendChild(element("p", "muted", "Enter credential names only, such as TEAM_API_KEY. Applying changes the draft. Undo restores the previous roster."));

  filled.pipeline.forEach((reviewer, reviewerIndex) => {
    (reviewer.chain || []).forEach((slot, slotIndex) => {
      const label = element("label", "field-label", `Credential for ${slot.label}`);
      const input = element("input");
      input.type = "text";
      explain(input, "credential", "Credential");
      input.setAttribute("aria-label", `Credential for ${slot.label}`);
      input.value = slot.credential;
      input.addEventListener("change", () =>
        context.nameTemplateSlot(reviewerIndex, slotIndex, input.value.trim()),
      );
      label.appendChild(input);
      card.appendChild(label);
      credentialHelp(input, card);
      if (isCredentialName(slot.credential) && !(state.secretNames || []).includes(slot.credential)) {
        const setKey = element("button", "small", "Set key", "credential.set");
        setKey.type = "button";
        setKey.addEventListener("click", () => context.setKey(slot.credential));
        card.appendChild(setKey);
      }
    });
  });
  const apply = element("button", "small", "Apply template", "template.apply");
  apply.type = "button";
  if (missing.length || !templateCanApply(filled)) {
    apply.disabled = true;
    apply.setAttribute("title", missing.length ? "Unavailable models" : "Every slot needs a valid credential name");
  } else {
    apply.addEventListener("click", () => context.applyTemplate(filled.pipeline));
  }
  card.appendChild(apply);
  for (const note of chosen.notes || []) {
    card.appendChild(element("p", "muted", note));
  }
  return card;
}

function lensCard(state, context, roster) {
  const card = element("div", "card catalog-tools");
  card.appendChild(element("h2", null, "Lens agents"));
  const lenses = (state.catalog && state.catalog.lenses) || [];
  // agent.create resolves its predecessor in the base document. A host
  // slot is not evidence that the same name exists in that document.
  const eligible = roster.reviewers.filter((agent) => agent.origin === "base" && !agent.locked);
  const reviewers = eligible.map((agent) => [agent.name, agent.name]);
  let lens = "";
  let after = "";
  const search = element("input");
  search.type = "search";
  search.placeholder = "Search lenses";
  search.setAttribute("aria-label", "Search lenses");
  explain(search, "lens.search", "Search lenses");
  card.appendChild(search);
  const choices = element("div");
  card.appendChild(choices);
  const add = element("button", "small", "Add lens agent", "lens.add");
  function filterLenses() {
    const query = (search.value || "").trim().toLowerCase();
    const matches = lenses.filter((entry) =>
      [entry.id, entry.title].join(" ").toLowerCase().includes(query));
    lens = "";
    add.disabled = true;
    choices.replaceChildren(selectField(
      "Lens", "New lens agent lens",
      [["", matches.length ? "choose a lens" : "No matching lenses"], ...matches.map((entry) => [entry.id, entry.title || entry.id])],
      "", (value) => {
        lens = value;
        add.disabled = !value;
      }, "lens", state.catalog,
    ));
  }
  search.addEventListener("input", filterLenses);
  filterLenses();
  card.appendChild(element("p", "muted",
    "Check the new lens before saving. Without an override it inherits the default model chain " +
    "if one resolves. If the chain is empty, assign a primary model. " +
    "Runs after controls timing only. Choose nothing to run in parallel."));
  if (eligible.length !== roster.reviewers.length || !eligible.length) {
    card.appendChild(element("p", "muted",
      "Only editable base reviewers can be selected here. A my-ci or locked reviewer " +
      "cannot be used as a dependency in the base configuration." +
      (eligible.length ? "" : " No eligible base reviewer is available.")));
  }
  if (eligible.some((agent) => agent.explicit === false)) {
    card.appendChild(element("p", "muted",
      "Choosing an inherited reviewer records its binding in the base draft."));
  }
  card.appendChild(
    selectField(
      "Runs after",
      "New lens agent runs after",
      [["", "nothing"], ...reviewers],
      "",
      (value) => {
        after = value;
      }, "dependency", state.catalog,
    ),
  );
  add.type = "button";
  add.addEventListener("click", () => {
    if (lens) {
      context.addLensAgent(lens, after === "" ? null : after);
    }
  });
  card.appendChild(add);
  return card;
}

/** Return whether the host gave the page a catalog to draw from. */
export function catalogAvailable(state) {
  return modelChoices(state.catalog).size > 0;
}

function toolbar(state, context) {
  const bar = element("div", "toolbar");
  const reviewers = (state.draft.pipeline || []).length;
  const addReason =
    reviewers >= PIPELINE_LIMITS.reviewers
      ? `A pipeline carries at most ${PIPELINE_LIMITS.reviewers} reviewers in contract 1`
      : null;
  bar.appendChild(button("reviewer.open", "+ Reviewer", () => context.beginAddReviewer(), addReason));
  if (catalogAvailable(state) && !state.readOnly && context.showSetup) {
    if (state.catalog.templates?.length) {
      bar.appendChild(button("template.open", "Templates", () => context.showSetup("templates")));
    }
    if (state.catalog.lenses?.length) {
      bar.appendChild(button("lens.open", "Add lens", () => context.showSetup("lenses")));
    }
  }
  bar.appendChild(button("undo", "Undo", () => context.undo(), null));
  bar.appendChild(button("redo", "Redo", () => context.redo(), null));
  if (!state.readOnly) {
    const save = element("a", "toolbar-item", "Review and save", "review.open");
    save.setAttribute("href", saveTarget(context));
    if (context.openReview) save.addEventListener("click", context.openReview);
    bar.appendChild(save);
  }
  return bar;
}

function addForm({ confirmLabel, onConfirm, catalog, refreshCatalog }) {
  const form = element("div", "card add-slot");
  const fields = {};
  for (const name of ["Label", "Model", "Credential"]) {
    if (name === "Model") {
      fields.Model = addModelField(form, catalog, refreshCatalog);
      continue;
    }
    const label = element("label", "field-label", name);
    const input = element("input");
    input.type = "text";
    input.setAttribute("aria-label", name);
    explain(input, name === "Label" ? "slot.label" : "credential", name);
    label.appendChild(input);
    form.appendChild(label);
    fields[name] = input;
  }
  const check = credentialHelp(fields.Credential, form);
  const error = element("p", "key-missing");
  error.setAttribute("role", "alert");
  form.appendChild(error);
  const confirm = element("button", "small", confirmLabel, confirmLabel === "Insert reviewer" ? "reviewer.insert" : "reviewer.add");
  confirm.type = "button";
  confirm.addEventListener("click", () => {
    const slot = {
      label: fields.Label.value.trim(),
      model: fields.Model.value.trim(),
      credential: fields.Credential.value.trim(),
    };
    if (fields.Model.reportValidity?.() === false) return;
    if (!check()) return;
    if (!isSlot(slot)) {
      error.textContent = "Enter a label (1–80 characters), a model ID (1–180) and a credential name such as TEAM_API_KEY (up to 101).";
      return;
    }
    onConfirm(slot);
  });
  form.appendChild(confirm);
  return form;
}

function stageContext(state, context) {
  const draft = state.draft;
  const view = state.view || { stages: [], agents: [], issues: [] };
  return {
    api: context.api,
    mode: "hosted",
    analyzerFilters: state.analyzerFilters,
    readOnly: state.readOnly,
    applyAnalyzerPreset: context.applyAnalyzerPreset &&
      ((operations) => context.applyAnalyzerPreset(operations, draft)),
    state: { view, commented: false, issues: view.issues || [] },
    effective: state.effective,
    formValues: () => (state.effective && state.effective.config) || {},
    lockModels: (models) => lockFields(models, state.effective),
    setStageValue: (path, value, unset) => context.setStageValue(path, value, unset),
  };
}

// Re-read through the existing host, never substitute a newer base under edits.
function catalogReader(state, context) {
  if (!context.host?.request || context.catalogSupported === false) return undefined;
  return async () => {
    const draft = state.draft;
    const before = state.catalog;
    const loaded = checkReply("load", await context.host.request("load", {}));
    if (loaded.baseText !== state.loadBaseText || loaded.revision !== state.revision) {
      throw new Error("The repository changed. Preserve your edits and reopen it to use the new configuration.");
    }
    const next = checkReply("catalog", await context.host.request("compute", {
      name: "catalog", body: { configText: draft.baseText },
    }));
    if (state.draft !== draft || state.catalog !== before) {
      throw new Error("The draft or catalog changed. Refresh again.");
    }
    state.catalog = next;
    return next;
  };
}

// A picker that rejects a manual ID sets custom validity without emitting
// a slot operation. Keep that text outside the accepted pipeline.
function connectModelFields(page, state, context) {
  const name = state.selection?.id;
  if (!name || !state.modelEdits) return;
  page.querySelectorAll(".slot-row, .chain-row").forEach((row, index) => {
    const field = row.querySelector('[aria-label="Other model"]');
    if (!field) return;
    const owner = row.classList.contains("slot-row") ? "my-ci" : "base";
    const path = `agents.${name}.modelChain.${index}`;
    const assignment = baseEditKey({ kind: "chain.assign", name, slot: "p" + index });
    const key = owner + ":" + path;
    const edit = state.modelEdits.get(key) || (owner === "base" && state.baseEdits.get(assignment));
    if (edit) {
      field.value = edit.value ?? edit.operations[0].slug;
      if (edit.message) {
        field.setAttribute("aria-invalid", "true");
        field.setCustomValidity?.(edit.message);
        row.querySelector('[role="status"]').textContent = edit.message;
      }
    }
    function validate(target) {
      // Invalid or cleared manual input does not start a new server request.
      // Retire any older assignment before its reply can replace this field.
      const cleared = target === field && !field.value.trim();
      if (field.validity?.customError || cleared) {
        const retired = owner === "base" && state.baseEdits.delete(assignment);
        if (cleared) {
          if (state.modelEdits.delete(key) || retired) {
            context.sendDirty();
            context.reload();
          }
          return;
        }
        const model = state.view.agents.find((agent) => agent.name === name)?.modelChain[index]?.slug;
        state.modelEdits.set(key, { owner, path, name, index, model, value: field.value, message: field.validationMessage });
        context.sendDirty();
        context.reload();
      } else if (state.modelEdits.delete(key)) {
        context.sendDirty();
      }
    }
    const select = row.querySelector('[aria-label="Model"]');
    row.addEventListener("change", (event) => {
      if (event.target === field || (event.target === select && select.value && select.value !== "*")) {
        validate(event.target);
      }
    });
  });
}

function inspectorHandlers(state, context) {
  return {
    schema: (id) => context.api(`/api/stages/${id}/schema`),
    setSetting: (path, value) => context.setSetting(path, value),
    setSkipPaths: (lines) => context.setSkipPaths(lines),
    refreshCatalog: catalogReader(state, context),
    rejectCredential(path, value, name, index, model) {
      // Retain the rejected text only in this session. Publish the same boolean
      // used by Review and keep the last accepted reference in the pipeline.
      state.modelEdits.set(path, {
        owner: "my-ci", path, value, name, index, model,
        message: "Invalid credential name. Use API_KEY or an uppercase name ending in _API_KEY.",
      });
      context.sendDirty();
      context.reload();
    },
    setKey: (name) => context.setKey(name),
    setSlot: (name, index, slot) => context.setSlot(name, index, slot),
    setReviewer: (index, key, value) => context.setReviewer(index, key, value),
    moveSlot: (name, from, to) => context.moveSlot(name, from, to),
    removeSlot: (name, index) => context.removeSlot(name, index),
    addBackup: (name) => context.beginAddBackup(name),
    addBackupSlot: (name, index, slot) => context.addBackupSlot(name, index, slot),
    moveReviewer: (from, to) => context.moveReviewer(from, to),
    removeReviewer: (index) => context.removeReviewer(index),
    convert: (name, chain) => context.convert(name, chain),
  };
}

function drawInspector(container, state, context, connect, connectionError) {
  const selection = state.selection;
  const view = state.view || { stages: [], agents: [], issues: [] };
  if (!selection) {
    renderInspector(container, null, view, null, {});
    return;
  }
  const agent = (view.agents || []).find((item) => item.name === selection.id);
  const stage = (view.stages || []).find((item) => item.id === selection.id);
  if (selection.kind === "stage" && stage) {
    if (stage.id === "my-ci") {
      container.appendChild(
        renderMyCiPanel(container, state, inspectorHandlers(state, context)),
      );
      return;
    }
    const entry = stagePanelEntries.find((item) => item.stage === stage.id);
    if (entry) {
      container.appendChild(entry.load(stageContext(state, context)));
      return;
    }
    renderInspector(container, { kind: "stage", id: stage.id }, view, null, {});
    return;
  }
  if (!agent) {
    renderInspector(container, { kind: "agent", id: selection.id }, view, null, {});
    return;
  }
  if (state.convertTo === agent.name) {
    container.appendChild(
      renderConvertForm(agent, {
        convert: (name, chain) => context.convert(name, chain),
      }),
    );
    return;
  }
  if (agent.origin === "fixed" || agent.locked) {
    const entry = ((state.effective && state.effective.fixed) || []).find(
      (item) => item.key === `agents.${agent.name}`,
    );
    container.appendChild(
      renderLockedSummary(
        agent.name,
        (entry && entry.reason) || "my-ci fixes this agent; it cannot be changed here.",
      ),
    );
    return;
  }
  if (agent.origin === "my-ci") {
    container.appendChild(
      renderReviewerForm(agent, state, {
        ...inspectorHandlers(state, context),
        setReviewer: (index, key, value) => key === "after"
          ? connect(agent.name, value) : context.setReviewer(index, key, value),
      }),
    );
    return;
  }
  renderInspector(container, { kind: "agent", id: agent.name }, view, state.catalog, {
    hosted: true,
    refreshCatalog: catalogReader(state, context),
    connectionError,
    binding: state.effective?.config?.agents?.[agent.name],
    edit: (operation) => operation.field === "after"
      ? connect(agent.name, operation.value) : context.editBase([operation]),
  });
  if (agent.role === "reviewer" && !agent.lens) {
    const manage = element("button", "small", "Manage in my-ci", "reviewer.manage");
    manage.type = "button";
    manage.addEventListener("click", () => context.setConvert(agent.name));
    container.appendChild(manage);
  }
}

/**
 * Return *view* with each my-ci chain entry carrying the credential name of the
 * draft slot it belongs to. The host's `view` answer names the status only; the
 * name is the draft's own data.
 */
export function withCredentialNames(view, pipeline) {
  return {
    ...view,
    agents: (view.agents || []).map((agent) => {
      if (!Array.isArray(agent.modelChain)) {
        return agent;
      }
      const index = reviewerIndex(pipeline, agent.name);
      const reviewer = index >= 0 ? (pipeline || [])[index] : undefined;
      const chain = Array.isArray(reviewer)
        ? reviewer
        : (reviewer && reviewer.chain) || [];
      return {
        ...agent,
        ...(agent.origin === "my-ci" && reviewer?.label ? { reviewerLabel: reviewer.label } : {}),
        modelChain: agent.modelChain.map((entry, position) => {
          const slot = chain[position];
          if (
            entry.credential === "missing" &&
            !entry.credentialName &&
            slot &&
            slot.credential
          ) {
            return { ...entry, credentialName: slot.credential };
          }
          return entry;
        }),
      };
    }),
  };
}

// The store is replaced on a fresh load. Coordinates never enter the draft or
// follow another repository, including on the laptop's hosted preview screen.
const presentations = new WeakMap();

// A native dialog contains focus even when the graph itself is expanded.
// Each item has a visible explanation, including unavailable actions.
function actionMenu(parent, trigger, title, items, note) {
  const dialog = element("dialog", "graph-menu");
  dialog.setAttribute("aria-label", title);
  const menu = element("div");
  menu.setAttribute("role", "menu");
  menu.setAttribute("aria-label", title);
  menu.appendChild(element("h3", null, title));
  if (note) menu.appendChild(element("p", "muted", note));
  const close = () => {
    dialog.close?.();
    dialog.remove();
    trigger?.focus();
  };
  dialog.addEventListener("keydown", (event) => {
    if (event.key === "Escape") event.stopPropagation();
  });
  dialog.addEventListener("cancel", (event) => {
    event.preventDefault();
    close();
  });
  const enabled = [];
  for (const [id, label, help, run, reason] of [
    ...items, ["close", "Close", "Return without changing the draft.", () => {}],
  ]) {
    const item = element("button", null, label);
    item.type = "button";
    item.setAttribute("role", "menuitem");
    item.setAttribute("data-help-id", "graph." + id);
    item.setAttribute("aria-description", reason || help);
    item.title = reason || help;
    item.disabled = Boolean(reason);
    if (!reason) {
      enabled.push(item);
      item.addEventListener("click", () => {
        close();
        run();
      });
    }
    menu.appendChild(item);
    menu.appendChild(element("small", "muted", reason || help));
  }
  menu.addEventListener("keydown", (event) => {
    const index = enabled.indexOf(event.target);
    const targets = {
      ArrowDown: (index + 1) % enabled.length,
      ArrowUp: (index + enabled.length - 1) % enabled.length,
      Home: 0, End: enabled.length - 1,
    };
    if (Object.hasOwn(targets, event.key)) {
      event.preventDefault();
      enabled[targets[event.key]].focus();
    }
  });
  dialog.appendChild(menu);
  parent.appendChild(dialog);
  dialog.showModal?.();
  enabled[0].focus();
}

function graphWorkspace(state, context, view) {
  const workspace = element("div", "graph-workspace");
  const graph = element("div", "graph-pane");
  const inspector = element("dialog", "inspector-pane inspector-pane--open");
  inspector.open = true;
  const feedback = element("p", "key-missing");
  feedback.setAttribute("role", "alert");
  inspector.setAttribute("aria-label", "Edit selection");
  inspector.tabIndex = -1;
  const store = state.store || state;
  if (!presentations.has(store)) presentations.set(store, { offsets: new Map() });
  const presentation = presentations.get(store);
  const selected = state.selection?.id;
  const agents = new Map((view.agents || []).map((agent) => [agent.name, agent]));
  const pipeline = state.draft.pipeline || [];
  const show = (id, focus) => {
    presentation.dismissed = null;
    presentation.focus = focus;
    presentation.expanded = focus === "expanded" ? id : null;
    context.select(id);
  };
  const connectionError = (name, after) => {
    const source = agents.get(name);
    const target = agents.get(after);
    if (!source || source.locked || source.origin === "fixed") {
      return "This agent is fixed. Choose an editable reviewer.";
    }
    if (after && (!target || target.role !== source.role)) {
      return "Choose an agent with the same role, not a stage.";
    }
    if (source.origin === "my-ci") {
      const index = reviewerIndex(pipeline, name);
      if (!context.setReviewer || !pipeline[index]?.name) return "This pipeline uses a fixed sequence.";
      if (after && !pipeline.slice(0, index).some((other) => other.name === after)) {
        return "Choose an earlier my-ci reviewer. A reviewer cannot depend on itself or a later reviewer.";
      }
    } else {
      if (target && (target.origin === "my-ci" || target.origin === "fixed" || target.locked)) {
        return "Choose an agent in the base configuration.";
      }
      const seen = new Set([name]);
      for (let item = target; item; item = agents.get(item.after)) {
        if (seen.has(item.name)) return "That dependency would create a cycle.";
        seen.add(item.name);
      }
    }
    return "";
  };
  const connect = (name, after) => {
    feedback.textContent = connectionError(name, after);
    if (feedback.textContent) return;
    if (agents.get(name).origin === "my-ci") {
      context.setReviewer(reviewerIndex(pipeline, name), "after", after);
    } else {
      context.editBase([{ kind: "agent.set", name, field: "after", value: after }]);
    }
  };
  // Duplicate and insert use the existing page-only replacement operation.
  // The host sees the resulting roster, never a new command.
  const limit = pipeline.length >= PIPELINE_LIMITS.reviewers ? "Reviewer limit reached" : null;
  const insertAfter = (index, item, dependent) => {
    const copy = structuredClone(item);
    let suffix = index + 2;
    do {
      copy.name = "reviewer-" + suffix++;
    } while (agents.has(copy.name) || pipeline.some((entry) => entry.name === copy.name));
    copy.after = pipeline[index].name;
    const next = pipeline.slice();
    if (dependent !== undefined) {
      next[dependent] = { ...next[dependent], after: copy.name };
    }
    next.splice(index + 1, 0, copy);
    context.applyTemplate(next, true);
  };
  const menu = (id, trigger, reset) => {
    presentation.click = null;
    const agent = agents.get(id);
    const index = reviewerIndex(pipeline, id);
    const managed = agent?.origin === "my-ci";
    const blocked = !agent ? "Fixed stage. Configure its available settings in the inspector."
      : agent.locked || agent.origin === "fixed" ? "Locked by my-ci."
      : managed && !pipeline[index]?.name ? "This host uses a fixed sequence." : null;
    const roster = blocked || (!managed ? "Edit the base configuration to add agents."
      : !context.applyTemplate ? "Roster insertion is unavailable here." : limit);
    const reasons = agent && !managed ? agentRestrictions(agent) : {};
    const last = managed && pipeline.length === 1;
    actionMenu(graph, trigger, "Actions for " + id, [
      ["configure", "Configure", "Show the inspector and available settings.", () => show(id, "inspector")],
      ["expandEditor", "Expand editor", "Open a larger inspector.", () => show(id, "expanded")],
      ["rename", "Rename", managed ? "Change the reviewer label. Its ID stays fixed." : "Edit the base agent name.",
        () => show(id, "rename"), blocked || reasons.rename],
      ["duplicate", "Duplicate after", "Copy this reviewer and run the copy after it.",
        () => insertAfter(index, pipeline[index]), roster],
      ["insert", "Insert after", "Choose a new reviewer to run after this one.",
        () => show(id, "insert"), roster],
      ["remove", "Remove", last ? "Removing the last my-ci reviewer restores the base roster."
        : "Remove this agent and reconnect its dependents.",
        () => managed ? context.removeReviewer(index) : context.editBase([{ kind: "agent.delete", name: id }]),
        blocked || reasons.remove],
      ["resetPosition", "Reset position", "Clear only this card’s vertical offset.", reset,
        presentation.offsets.get(id) ? null : "Already at its automatic position."],
    ]);
  };
  const edgeMenu = (edge, trigger) => {
    const { from, to } = edge;
    const fixed = edge.kind !== "after" ? "Stage order is fixed." : connectionError(to, null);
    const index = reviewerIndex(pipeline, from);
    const dependent = reviewerIndex(pipeline, to);
    const insertReason = fixed || connectionError(to, from) ||
      (!context.applyTemplate || !pipeline[index]?.name || !pipeline[dependent]?.name ||
      agents.get(from)?.locked ? "Insert between two editable my-ci reviewers only." : limit);
    const alternate = [...agents.keys()].some((name) => name !== from && !connectionError(to, name));
    actionMenu(graph, trigger, edgeLabel(edge), [
      ["inspect", "Inspect", "Open the destination card.", () => show(to, "inspector")],
      ["redirect", "Redirect", "Choose another predecessor in Runs after.",
        () => show(to, "dependency"), fixed || (!alternate && "No other eligible predecessor.")],
      ["between", "Insert between", "Duplicate " + from + " and make " + to + " wait for the copy.",
        () => insertAfter(index, pipeline[index], dependent), insertReason],
      ["disconnect", "Disconnect", "Clear the Runs after dependency.", () => connect(to, null), fixed],
    ]);
  };
  const dependencies = (edges, trigger) => {
    const items = edges.map((edge) => [
      "edge", edgeLabel(edge), "Inspect this connection and its available actions.",
      () => edgeMenu(edge, trigger),
    ]);
    actionMenu(graph, trigger, "Dependencies", items,
      "A → B means B runs after A. Stage flow is fixed.");
  };
  renderGraph(graph, view, selected, {
    presentation,
    workspace: context.workspace,
    menu,
    dependencies,
    edgeMenu,
    select: (id, event) => {
      // Selection redraws the graph between the two native clicks.
      const last = presentation.click;
      const twice = event.detail === 2 || (event.detail && last?.id === id && event.timeStamp - last.time < 400);
      if (!twice && id === selected && !presentation.dismissed && workspace.clientWidth > 760 && !state.convertTo) {
        return;
      }
      presentation.click = event.detail && !twice ? { id, time: event.timeStamp } : null;
      show(id, twice ? "expanded" : "node");
    },
    expand: (id) => show(id, "expanded"),
    connect,
    connectionError,
  });
  const card = [...graph.querySelectorAll(".graph-node")]
    .find((node) => node.getAttribute("data-node") === selected);
  const focus = presentation.focus;
  presentation.focus = null;
  if (card) {
    inspector.classList.toggle("expanded-editor", presentation.expanded === selected);
    const back = () => {
      presentation.expanded = null;
      presentation.click = null;
      inspector.classList.remove("expanded-editor");
      if (inspector.matches(":modal")) {
        presentation.dismissed = selected;
        inspector.close();
        if (workspace.clientWidth > 760) inspector.open = true;
      }
      card.focus();
      card.scrollIntoView({ block: "nearest", inline: "nearest" });
    };
    inspector.appendChild(button("graph.back", "Back to graph", back));
    inspector.addEventListener("cancel", (event) => {
      event.preventDefault();
      back();
    });

    // Keep the same fields when the frame rotates. Native modal focus
    // containment applies only while the inspector replaces the graph.
    if (typeof ResizeObserver !== "undefined") {
      let initial = true;
      const observer = new ResizeObserver(() => {
        if (!workspace.isConnected) {
          observer.disconnect();
          return;
        }
        const narrow = workspace.clientWidth <= 760 || presentation.expanded === selected;
        const active = inspector.contains(document.activeElement) && document.activeElement;
        if (narrow && !inspector.matches(":modal")) {
          inspector.open = false;
          if (presentation.dismissed !== selected || state.focusInvalidSetting || active) {
            if (active) active.autofocus = true;
            inspector.showModal();
            if (active) active.autofocus = false;
          }
        } else if (!narrow) {
          if (inspector.matches(":modal")) inspector.close();
          inspector.open = true;
          if (active) active.focus();
        }
        if (initial && focus && !active) {
          const field = {
            dependency: 'select[data-help-id="dependency"]',
            rename: '.rename-row input',
            insert: '.insert-reviewer input',
          }[focus];
          if (field) inspector.querySelector(field)?.focus();
          else if (focus === "node" && !narrow) card.focus();
          else inspector.focus();
        }
        initial = false;
      });
      observer.observe(workspace);
    }
  }
  drawInspector(inspector, state, context, connect, connectionError);
  const agent = agents.get(selected);
  const index = reviewerIndex(pipeline, selected);
  const reviewer = pipeline[index];
  if (agent?.origin === "my-ci" && !agent.locked && reviewer?.name && context.setReviewer) {
    const rename = element("div", "rename-row");
    const label = element("input");
    label.value = reviewer.label;
    label.maxLength = 80;
    label.setAttribute("aria-label", "Reviewer label");
    explain(label, "reviewer.label", "Reviewer label", {
      text: "Choose a display label of 1–80 characters. Dependencies use the unchanged ID.",
    });
    rename.appendChild(label);
    const apply = button(null, "Rename", () => context.setReviewer(index, "label", label.value));
    explain(apply, "reviewer.rename", "Rename", { text: "Apply this reviewer label without changing its ID." });
    rename.appendChild(apply);
    inspector.appendChild(rename);
  }
  if (agent?.origin === "my-ci" && !agent.locked && reviewer?.name && context.applyTemplate) {
    const actions = element("div", "toolbar");
    if (reviewer.after) actions.appendChild(button("dependency.remove", "Disconnect", () => connect(selected, null)));
    const insert = (item) => insertAfter(index, item);
    actions.appendChild(button("reviewer.duplicate", "Duplicate after", () => insert(reviewer), limit));
    const details = element("details", "insert-reviewer");
    details.open = focus === "insert";
    details.appendChild(element("summary", null, "Insert reviewer after " + reviewer.name, "reviewer.insert"));
    if (limit) {
      details.appendChild(element("p", "muted", limit));
    } else {
      details.appendChild(addForm({
        catalog: state.catalog,
        refreshCatalog: catalogReader(state, context),
        confirmLabel: "Insert reviewer",
        onConfirm: (slot) => insert({
          label: slot.label, chain: [slot], lens: null, required: true, timeoutSeconds: null,
        }),
      }));
    }
    inspector.appendChild(actions);
    inspector.appendChild(details);
    if (pipeline.length === 1) {
      inspector.appendChild(element("p", "muted",
        "Removing the last my-ci reviewer returns reviewer selection to the base configuration."));
    }
  }
  workspace.appendChild(graph);
  workspace.appendChild(inspector);
  workspace.appendChild(feedback);
  return workspace;
}

/**
 * Draw the pipeline screen for *state* and return its element.
 */
export async function render(state, context) {
  const section = element("section", "hosted-pipeline");
  section.addEventListener("focusin", ({ target }) => {
    if (!target.matches("input, select, textarea, button, a")) return;
    const box = target.getBoundingClientRect();
    if (box.top < 0 || box.bottom > window.innerHeight) {
      target.scrollIntoView({ block: "nearest", inline: "nearest" });
    }
  });
  section.appendChild(toolbar(state, context));
  const roster = reviewerRoster(state);
  const message = {
    loading: "Checking reviewer roster…",
    unavailable: "The reviewer roster is unavailable. Check the configuration and reload.",
    off: "Review is off. Adding a reviewer leaves review off.",
    "verifier-only": "A verifier checks review findings and cannot replace a reviewer.",
  }[roster.status];
  if (message) section.appendChild(notice(message));
  if (catalogAvailable(state) && !state.readOnly && context.showSetup) {
    if (state.setupPanel) {
      if (!["loading", "unavailable"].includes(roster.status)) {
        section.appendChild(state.setupPanel === "templates"
          ? templateCard(state, context, roster) : lensCard(state, context, roster));
      }
      section.appendChild(button("setup.cancel", "Cancel setup", () => context.showSetup("")));
    } else if (["empty", "verifier-only"].includes(roster.status) && !state.addingReviewer) {
      const start = element("div", "card");
      start.appendChild(element("h2", null, "Set up your first reviewer"));
      if (state.catalog.templates?.length) {
        start.appendChild(button("template.open", "Choose a template", () => context.showSetup("templates")));
      }
      start.appendChild(button("reviewer.open", "Custom reviewer", () => context.beginAddReviewer()));
      section.appendChild(start);
    }
  }

  if (state.addingReviewer) {
    section.appendChild(
      addForm({
        catalog: state.catalog,
        refreshCatalog: catalogReader(state, context),
        confirmLabel: "Add reviewer",
        onConfirm: (slot) => context.addChain(slot),
      }),
    );
  }

  const baseView = state.view || {
    stages: [],
    agents: [],
    issues: [],
    layout: { nodes: {} },
  };
  const view = withCredentialNames(baseView, state.draft && state.draft.pipeline);
  section.appendChild(graphWorkspace(state, context, view));

  if (state.readOnly) {
    section.appendChild(
      notice("my-ci does not run this repository; this is a preview of the pipeline."),
    );
  }
  section.appendChild(element("h2", null, "Issues"));
  const issues = [...(view.issues || [])];
  if (state.store) issues.push(...draftStatus(state).issues);
  // Older hosts may omit per-slot blockers. Use the same key state as the card.
  for (const agent of view.agents || []) {
    if (agent.origin !== "my-ci") continue;
    (agent.modelChain || []).forEach((entry, index) => {
      if (entry.credential !== "missing") return;
      const path = "agents." + agent.name + ".modelChain." + index;
      if (issues.some((issue) => issue.code === "missing-credential" && issue.path === path)) return;
      const name = entry.credentialName ? " for " + entry.credentialName : "";
      issues.push({ severity: "error", code: "missing-credential", path,
        message: "Key missing" + name + ". Use Set key in the reviewer editor." });
    });
  }
  for (const agent of roster.reviewers) {
    if (!agent.lens || agent.modelChain?.length) continue;
    const fix = agent.locked ? "Ask the host administrator to configure this lens."
      : "Open the lens and assign a primary model before saving.";
    issues.push({
      severity: "error", code: "missing-model", path: "agents." + agent.name + ".modelChain",
      message: "No usable model for " + agent.name + ". " + fix,
    });
  }
  connectModelFields(section, state, context);
  section.appendChild(issueList(issues));
  return section;
}
