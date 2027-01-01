/**
 * The my-ci panel: the reviewer chains my-ci will run, its stored review
 * settings, the settings my-ci fixes (with the reason), and the skip paths.
 * Every control here edits the draft through `hosted-model.js` helpers and the
 * page's handlers; this module decides nothing about validity.
 */

import { addModelField, modelPicker } from "./model-picker.js";
import { fieldModels, renderForm } from "./forms.js";
import { applySettingsOperation, isCredentialName, isSlot, PIPELINE_LIMITS, reviewerIndex } from "./hosted-model.js";
import { element, explain, slotDetails, slotLabel } from "./widgets.js";

const SKIP_SENTENCE =
  "A pull request that only touches these paths is not reviewed. A skip by this rule counts as a pass for 'CI waits for a passing review'.";

//: The words the failure threshold options get in the panel.
const THRESHOLD_WORDS = {
  major: "Major or Critical",
  minor: "Minor and above",
  trivial: "Any finding",
};

//: The schema the skip-path list field is drawn from.
const SKIP_SCHEMA = {
  type: "object",
  properties: {
    skipPaths: {
      type: "array",
      title: "Skip paths",
      items: { type: "string" },
    },
  },
};

/** Return the option label a my-ci settings field shows for *value*. */
export function optionLabel(path, value) {
  if (String(path).endsWith("failureThreshold") && THRESHOLD_WORDS[value]) {
    return THRESHOLD_WORDS[value];
  }
  return value;
}

/** Return the skip globs the checked base document holds, or none. */
export function skipPathsOf(state) {
  const document = state.checkDocument || {};
  const review = (document && document.review) || {};
  if (Array.isArray(review.skipWhenOnly)) {
    return review.skipWhenOnly;
  }
  const config = (state.effective && state.effective.config) || {};
  const own = (config.review && config.review.skipWhenOnly) || null;
  return Array.isArray(own) ? own : [];
}

let nextCredential = 0;

// The host owns key values. Only a syntactically valid reference can leave the form.
export function credentialHelp(input, container) {
  const hint = element("p", "muted");
  hint.id = "credential-rule-" + ++nextCredential;
  input.setAttribute("aria-describedby", hint.id);
  const rule = "Use API_KEY or an uppercase name ending in _API_KEY, e.g. UI_AUDIT_API_KEY. Start with a letter and use only A–Z, digits and underscores (101 characters maximum). A name does not store a key.";
  const check = () => {
    const valid = isCredentialName(input.value.trim());
    hint.textContent = valid ? rule : "Invalid credential name. " + rule;
    hint.className = valid ? "muted" : "error";
    input.setAttribute("aria-invalid", String(!valid));
    input.setCustomValidity?.(valid ? "" : rule);
    return valid;
  };
  hint.textContent = rule;
  if (input.value) check();
  input.addEventListener("input", check);
  container.appendChild(hint);
  return check;
}

function textInput(label, value, onInput, onInvalid) {
  const wrapper = element("div", "field");
  const fieldLabel = element("label", "field-label", label);
  const input = element("input");
  input.type = "text";
  input.value = value === undefined || value === null ? "" : String(value);
  input.setAttribute("aria-label", label);
  input.addEventListener("change", () => {
    if (!check || check()) onInput(check ? input.value.trim() : input.value);
    else onInvalid?.(input.value);
  });
  explain(input, label === "Label" ? "slot.label" : "credential", label);
  fieldLabel.appendChild(input);
  wrapper.appendChild(fieldLabel);
  const check = label === "Credential" ? credentialHelp(input, wrapper) : null;
  return wrapper;
}

function reviewSelect(id, labelText, options, value, onChange, catalog) {
  const wrapper = element("label", "field-label", labelText);
  const select = element("select");
  select.setAttribute("aria-label", labelText);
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
  explain(select, id, labelText, { catalog });
  wrapper.appendChild(select);
  return wrapper;
}

function reviewerControls(agent, index, reviewer, state, handlers, pipeline) {
  const block = element("div", "reviewer-controls");
  const earlier = [["", "nothing"]];
  pipeline.forEach((other, position) => {
    if (position < index && other && other.name) {
      earlier.push([other.name, other.name]);
    }
  });
  block.appendChild(
    reviewSelect("dependency", "Runs after", earlier, reviewer.after || "", (value) =>
      handlers.setReviewer(index, "after", value === "" ? null : value),
    ),
  );
  const lenses = [["", "none"]];
  for (const lens of (state.catalog && state.catalog.lenses) || []) {
    lenses.push([lens.id, lens.title || lens.id]);
  }
  block.appendChild(
    reviewSelect("lens", "Lens", lenses, reviewer.lens || "", (value) =>
      handlers.setReviewer(index, "lens", value === "" ? null : value), state.catalog,
    ),
  );
  const requiredLabel = element("label", "field-label", "Required");
  const required = element("input");
  required.type = "checkbox";
  required.setAttribute("aria-label", "Required");
  required.checked = Boolean(reviewer.required);
  required.addEventListener("change", () =>
    handlers.setReviewer(index, "required", required.checked),
  );
  explain(required, "agent.required", "Required");
  requiredLabel.appendChild(required);
  block.appendChild(requiredLabel);

  const timeoutLabel = element("label", "field-label", "Timeout (seconds)");
  const timeout = element("input");
  timeout.type = "number";
  timeout.setAttribute("aria-label", "Timeout");
  timeout.setAttribute("min", "60");
  timeout.setAttribute("max", "900");
  timeout.value =
    reviewer.timeoutSeconds === null || reviewer.timeoutSeconds === undefined
      ? ""
      : String(reviewer.timeoutSeconds);
  timeout.addEventListener("change", () =>
    handlers.setReviewer(
      index,
      "timeoutSeconds",
      timeout.value === "" ? null : Number(timeout.value),
    ),
  );
  explain(timeout, "reviewer.timeout", "Timeout");
  timeoutLabel.appendChild(timeout);
  block.appendChild(timeoutLabel);
  return block;
}

function slotRow(slot, index, agent, state, handlers) {
  const row = element("li", "slot-row");
  row.setAttribute("data-slot", String(index));
  row.appendChild(element("strong", null, slotLabel(index)));
  row.appendChild(slotDetails(agent.modelChain?.[index]?.slot ?? "p" + index, slot.model));
  row.appendChild(textInput("Label", slot.label, (value) =>
    handlers.setSlot(agent.name, index, { ...slot, label: value }),
  ));
  row.appendChild(modelPicker(state.catalog, slot.model, (model) =>
    handlers.setSlot(agent.name, index, { ...slot, model }), { refreshCatalog: handlers.refreshCatalog },
  ));
  const path = `agents.${agent.name}.modelChain.${index}.credential`;
  const pending = state.modelEdits?.get(path);
  row.appendChild(textInput("Credential", pending?.value ?? slot.credential, (value) => {
    state.modelEdits?.delete(path);
    handlers.setSlot(agent.name, index, { ...slot, credential: value });
  }, (value) => handlers.rejectCredential?.(path, value, agent.name, index, slot.model)));
  if (pending) {
    row.appendChild(element("p", "error", "Correct this name first. The draft still uses " + slot.credential + "."));
  }

  const chainEntry = ((agent.modelChain || [])[index]) || {};
  if (chainEntry.credential === "stored") {
    row.appendChild(element("p", "muted", "key stored"));
  } else if (chainEntry.credential === "missing") {
    row.appendChild(
      element("p", "warning-line", `key missing: ${chainEntry.credentialName || slot.credential}`),
    );
    if (!state.readOnly && !pending) {
      const setKey = element("button", "small", "Set key", "credential.set");
      setKey.type = "button";
      setKey.addEventListener("click", () => handlers.setKey(slot.credential));
      row.appendChild(setKey);
    }
  }
  const moveUp = element("button", "small", "Move up", "slot.up");
  moveUp.type = "button";
  moveUp.addEventListener("click", () => handlers.moveSlot(agent.name, index, index - 1));
  row.appendChild(moveUp);
  const moveDown = element("button", "small", "Move down", "slot.down");
  moveDown.type = "button";
  moveDown.addEventListener("click", () => handlers.moveSlot(agent.name, index, index + 1));
  row.appendChild(moveDown);
  const remove = element("button", "small", "Remove model", "slot.remove");
  remove.type = "button";
  remove.addEventListener("click", () => handlers.removeSlot(agent.name, index));
  if ([...state.modelEdits?.values() || []].some((edit) => edit.owner === "my-ci" && edit.name === agent.name)) {
    for (const action of [moveUp, moveDown, remove]) {
      action.disabled = true;
      action.setAttribute("title", "Correct the pending slot before changing the chain order.");
    }
  }
  row.appendChild(remove);
  return row;
}

function backupForm(name, index, handlers, catalog) {
  const form = element("div", "card add-slot");
  const fields = {};
  for (const label of ["Label", "Model", "Credential"]) {
    if (label === "Model") {
      fields.Model = addModelField(form, catalog, handlers.refreshCatalog);
      continue;
    }
    const wrapper = element("label", "field-label", label);
    const input = element("input");
    input.type = "text";
    input.setAttribute("aria-label", label);
    explain(input, label === "Label" ? "slot.label" : "credential", label);
    wrapper.appendChild(input);
    form.appendChild(wrapper);
    fields[label] = input;
  }
  const check = credentialHelp(fields.Credential, form);
  const confirm = element("button", "small", "Add backup model", "slot.add");
  confirm.type = "button";
  confirm.addEventListener("click", () => {
    const slot = {
      label: fields.Label.value.trim(),
      model: fields.Model.value.trim(),
      credential: fields.Credential.value.trim(),
    };
    if (fields.Model.reportValidity?.() === false) return;
    if (!check() || !isSlot(slot)) {
      return;
    }
    handlers.addBackupSlot(name, index, slot);
  });
  form.appendChild(confirm);
  return form;
}

/**
 * Draw the reviewer form for one my-ci agent and return its section.
 */export function renderReviewerForm(agent, state, handlers) {
  const section = element("section", "inspector reviewer-form");
  section.appendChild(element("h2", null, agent.name));
  section.appendChild(element("p", "muted", "A reviewer my-ci runs its pipeline with."));

  const index = reviewerIndex(state.draft.pipeline, agent.name);
  const reviewers = state.draft.pipeline || [];
  if (index < 0 || !reviewers[index]) {
    section.appendChild(
      element(
        "p",
        "warning-line",
        "This reviewer is not in the draft pipeline. Reload the page to draw it again.",
      ),
    );
    return section;
  }
  const reviewer = reviewers[index];
  // A contract 1 my-ci stores chains and a contract 2 one stores reviewers; the
  // form draws the same models for both.
  const chain = Array.isArray(reviewer) ? reviewer : reviewer.chain || [];
  const list = element("ul", "slots");
  chain.forEach((slot, slotIndex) => {
    list.appendChild(slotRow(slot, slotIndex, agent, state, handlers));
  });
  section.appendChild(list);

  const addBackup = element("button", "small", "Add backup", "slot.open");
  addBackup.type = "button";
  if (chain.length >= PIPELINE_LIMITS.slots) {
    addBackup.disabled = true;
    addBackup.setAttribute(
      "title",
      `A chain carries at most ${PIPELINE_LIMITS.slots} models in contract 1`,
    );
  } else {
    addBackup.addEventListener("click", () => handlers.addBackup(agent.name));
  }
  section.appendChild(addBackup);

  if (state.addingBackup === agent.name) {
    section.appendChild(backupForm(agent.name, chain.length, handlers, state.catalog));
  }

  const earlier = element("button", "small", "Move earlier", "reviewer.earlier");
  earlier.type = "button";
  earlier.addEventListener("click", () => handlers.moveReviewer(index, index - 1));
  section.appendChild(earlier);
  const later = element("button", "small", "Move later", "reviewer.later");
  later.type = "button";
  later.addEventListener("click", () => handlers.moveReviewer(index, index + 1));
  section.appendChild(later);
  const remove = element("button", "small", "Remove reviewer", "reviewer.remove");
  remove.type = "button";
  remove.addEventListener("click", () => handlers.removeReviewer(index));
  section.appendChild(remove);
  if (Array.isArray(reviewers[index])) {
    // A contract 1 my-ci stores chains: reviewers run in sequence, with no lens,
    // timeout or required flag, so the four options are not offered for it.
    section.appendChild(
      element(
        "p",
        "muted",
        "This my-ci speaks contract 1: its reviewers run in sequence, with no lens, " +
          "timeout or required flag.",
      ),
    );
    return section;
  }
  section.appendChild(
    reviewerControls(agent, index, reviewer, state, handlers, reviewers),
  );
  return section;
}

function fixedList(effective) {
  const list = element("ul", "fixed-list");
  for (const entry of effective.fixed || []) {
    const item = element("li", "fixed-item");
    const value = entry.value === null ? "null" : JSON.stringify(entry.value);
    item.textContent = `${entry.key}: ${value} — ${entry.reason}`;
    list.appendChild(item);
  }
  return list;
}

function skipPathsBlock(state, handlers) {
  const block = element("div", "skip-paths");
  block.appendChild(element("h3", null, "Skip paths"));
  block.appendChild(element("p", "muted", SKIP_SENTENCE));
  const globs = skipPathsOf(state);
  if (!globs.length) {
    block.appendChild(element("p", "muted", "No path is skipped."));
  } else {
    block.appendChild(element("p", "mono skip-globs", globs.join(", ")));
  }
  const models = fieldModels(SKIP_SCHEMA, { skipPaths: globs }, "");
  renderForm(block, models, {
    issues: [],
    onChange: (_path, value) => handlers.setSkipPaths(value),
    onUnset: () => handlers.setSkipPaths([]),
    onYaml: () => Promise.resolve(),
  });
  return block;
}

/**
 * Draw the my-ci stage panel into *container* and return the section.
 */
export function renderMyCiPanel(container, state, handlers) {
  const section = element("section", "inspector my-ci-panel");
  section.appendChild(element("h2", null, "my-ci"));
  section.appendChild(
    element("p", "muted", "my-ci stores these review settings for this repository."),
  );

  const form = element("div", "my-ci-settings");
  section.appendChild(form);
  handlers
    .schema("my-ci")
    .then((answer) => {
      // A refused value stays in its field with the reason beside it; the draft does
      // not hold it.
      const edits = Array.from(state.settingEdits?.values() || []);
      const shown = edits.reduce(
        (settings, { path, value }) =>
          applySettingsOperation(settings, { kind: "settings.set", path, value }),
        state.draft.settings,
      );
      const models = fieldModels(answer.schema || { properties: {} }, shown, "");
      renderForm(form, models, {
        destination: "my-ci settings",
        issues: edits.filter((edit) => edit.message).map(({ path, message }) => ({
          severity: "error", code: "not-applied", path, message,
        })),
        optionLabel,
        onChange: (path, value) => handlers.setSetting(path, value),
        onUnset: (path) => handlers.setSetting(path, null),
        onYaml: () => Promise.resolve(),
      });
      if (state.focusInvalidSetting) {
        state.focusInvalidSetting = false;
        form.querySelector('[aria-invalid="true"]')?.focus?.();
      }
    })
    .catch((error) => {
      form.replaceChildren(element("p", "error", error.message));
    });

  section.appendChild(skipPathsBlock(state, handlers));

  section.appendChild(element("h3", null, "Fixed by my-ci"));
  if ((state.effective.fixed || []).length) {
    section.appendChild(fixedList(state.effective));
  } else {
    section.appendChild(element("p", "muted", "my-ci fixes no setting in this repository."));
  }
  return section;
}

/**
 * Draw the read-only summary of one item my-ci fixes, with its reason.
 */
export function renderLockedSummary(title, reason) {
  const section = element("section", "inspector locked-item");
  section.appendChild(element("h2", null, title));
  section.appendChild(element("p", "warning-line", reason));
  section.appendChild(element("p", "muted", "my-ci sets this value; it cannot be changed here."));
  return section;
}

/** Draw the form that converts a base plain reviewer into a my-ci chain. */
export function renderConvertForm(agent, handlers) {
  const section = element("section", "inspector convert-form");
  section.appendChild(element("h2", null, `Manage ${agent.name} in my-ci`));
  section.appendChild(
    element(
      "p",
      "muted",
      "my-ci's pipeline will then replace all plain base reviewers when it runs.",
    ),
  );
  const chain = (agent.modelChain || []).map((entry, position) => ({
    label: position === 0 ? "Primary" : `Backup ${position}`,
    model: entry.slug,
    credential: "",
  }));
  const label = element("label", "field-label", "Credential");
  const credential = element("input");
  credential.type = "text";
  credential.setAttribute("aria-label", "Credential");
  explain(credential, "credential", "Credential");
  label.appendChild(credential);
  section.appendChild(label);
  const check = credentialHelp(credential, section);
  const confirm = element("button", "small", "Convert to my-ci", "reviewer.convert");
  confirm.type = "button";
  confirm.disabled = true;
  credential.addEventListener("change", () => {
    confirm.disabled = !check();
  });
  confirm.addEventListener("click", () => {
    if (!check()) return;
    const name = credential.value.trim();
    handlers.convert(
      agent.name,
      chain.map((slot, position) => ({
        label: slot.label,
        model: slot.model,
        credential: position === 0 ? name : `${name}`,
      })),
    );
  });
  section.appendChild(confirm);
  return section;
}
