/**
 * The small DOM builders the two pipeline pages share: elements, notices, issue
 * lists, toolbar entries, the YAML diff and the dialog helpers. They are pure
 * builders of plain data into elements and read no page state.
 */

import { classifyDiffLines } from "./diff.js";
import { motionAllowed } from "./motion.js";

/** Leave composition, editing and already handled keys to the focused control. */
export function workspaceShortcutAllowed(event) {
  // Some IMEs report the processing key (229) at composition boundaries.
  if (event.defaultPrevented || event.isComposing || event.keyCode === 229 ||
      event.repeat || event.altKey || event.shiftKey) return false;
  const editing = (node) => node?.isContentEditable ||
    node?.closest?.('input, textarea, select, [role="textbox"], [role="searchbox"]');
  return !editing(event.target) && !editing(document.activeElement);
}

/** Return a new element of *tag* with an optional class and text. */
export function element(tag, className, text, helpId) {
  const node = document.createElement(tag);
  if (className) {
    node.className = className;
  }
  if (text !== undefined) {
    node.textContent = text;
  }
  if (tag === "button" && !helpId) {
    // Shared shell buttons are built before either routed page.
    if (text === "Search repositories") helpId = "repo.search";
    if (text === "Reload") helpId = "reload";
    if (text === "Back to editor") helpId = "review.back";
  }
  return helpId ? explain(node, helpId, text) : node;
}

/** Return a one-line notice paragraph. */
export function notice(text) {
  return element("p", "notice", text);
}

export function slotLabel(index) {
  return index === 0 ? "Primary" : "Backup " + index;
}

function identifiers(kind, title, raw) {
  const details = element("details", kind + "-details");
  const summary = element("summary", null, title);
  explain(summary, "details." + kind, title, { text: "Show the original identifiers for copying." });
  details.appendChild(summary);
  details.appendChild(element("code", null, raw));
  return details;
}

export function slotDetails(slot, model) {
  return identifiers("slot", "Model identifiers", slot + " · " + model);
}

export function issueLocation(path) {
  const parts = path.split(".");
  const words = [];
  if (parts[0] === "agents" && parts.length > 1) {
    parts.shift();
    words.push(parts.shift());
  }
  if (parts[0] === "modelChain" && /^p?\d+$/.test(parts[1])) {
    parts.shift();
    words.push(slotLabel(Number(parts.shift().replace(/^p/, ""))));
  }
  for (const part of parts) {
    const text = part.replace(/([a-z])([A-Z])/g, "$1 $2").replace(/[_-]/g, " ");
    words.push(text.charAt(0).toUpperCase() + text.slice(1));
  }
  return words.join(" › ");
}

/** Return the list of issues, or "No issues." when there are none. */
export function issueList(issues) {
  if (!issues.length) {
    return element("p", "muted", "No issues.");
  }
  const list = element("ul", "issues");
  for (const issue of issues) {
    const item = element("li", "issue");
    item.setAttribute("data-severity", issue.severity);
    const severity = {error: "Error", warning: "Warning", info: "Information"}[issue.severity] || "Issue";
    item.appendChild(element("strong", null, issue.path ? severity + " · " + issueLocation(issue.path) : severity));
    item.appendChild(element("div", null, issue.message));
    const raw = [issue.code, issue.path].filter(Boolean).join(" · ");
    if (raw) item.appendChild(identifiers("issue", "Diagnostic details", raw));
    list.appendChild(item);
  }
  return list;
}

/** Return the issues that belong to *selection*, or every issue without one. */
export function issuesFor(issues, selection, view) {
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

/** Return one toolbar entry as a link or a button. */
export function toolbarNode(entry, context) {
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

/** Open *dialog* modally where the platform supports it. */
export function openDialog(dialog) {
  dialog.classList.add("motion-dialog");
  if (typeof dialog.showModal === "function") {
    dialog.showModal();
  } else {
    dialog.open = true;
  }
}

/** Close *dialog*. */
export function closeDialog(dialog) {
  if (typeof dialog.close === "function") {
    dialog.close();
  } else {
    dialog.open = false;
  }
}

/** Draw the YAML diff of *file* into *container*, with *warning* above it. */
export function renderDiff(container, file, warning) {
  container.replaceChildren();
  container.appendChild(element("h3", null, "YAML diff"));
  if (warning) {
    container.appendChild(element("p", "warning-line", warning.message));
  }
  if (!file || !file.diff) {
    container.appendChild(element("p", "muted", "No changes to save."));
    return;
  }
  const block = element("div", "diff-block motion-reveal");
  const lines = classifyDiffLines(file.diff);
  lines.forEach((line, index) => {
    const row = element("div", `diff-line diff-${line.kind}`, line.text || " ");
    if (motionAllowed() && index < 24) {
      row.style.animationDelay = `${Math.min(index, 12) * 18}ms`;
    }
    block.appendChild(row);
  });
  container.appendChild(block);
}

// IDs describe the operation, independent of the visible label and current value.
const HELP = {
  "repo.search": "Ask my-ci to search repositories. Use Ctrl+K or Cmd+K, or search outside the editor.",
  reload: "Load the latest repository state. Review outstanding edits before reloading.",
  "review.open": "Compare the draft with the loaded settings and preview a pull request before saving.",
  "review.back": "Return to the same draft with its selection and undo history.",
  "review.invalid": "Return to the rejected my-ci setting and correct it before saving.",
  "review.pull": "Choose an open pull request to preview this draft. Preview does not start a run.",
  "review.run": "Ask my-ci to confirm a new run using saved settings. Resolve any draft changes first.",
  "review.result": "Open the run in my-ci to follow progress and read its result.",
  "save.host": "Ask my-ci to confirm changes to repository settings and reviewer chains. Base edits stay separate.",
  "save.base": "Propose the base configuration in a pull request. It takes effect after merge.",
  "reset.host": "Discard only the draft my-ci settings and reviewer changes, including unresolved input.",
  "reset.base": "Discard base configuration edits and keep the draft my-ci settings and reviewers.",
  undo: "Reverse the latest draft edit. Saved changes stay in place.",
  redo: "Reapply an undone draft edit before making a different edit.",
  "setup.cancel": "Close setup without applying the proposed template or lens.",
  "template.open": "Explore starter reviewer chains. Opening a template leaves the draft unchanged.",
  template: "Compare reviewer arrangements before replacing the my-ci roster.",
  "template.apply": "Replace the draft my-ci pipeline in one undoable step. Each slot needs an available model and a credential name.",
  "lens.open": "Choose a specialist review to add to the base configuration.",
  "lens.add": "Add the selected specialist to the base draft. Choose a lens first.",
  "lens.search": "Filter the review lenses by name or ID, for example security. Clear the search to see all lenses.",
  lens: "Choose what the reviewer checks. Runs after controls scheduling separately.",
  dependency: "Choose which reviewer must finish first. With no dependency, reviewers can run in parallel.",
  "dependency.remove": "Remove this ordering constraint so the reviewer can run independently.",
  "agent.name": "Choose a distinct agent ID such as backend-review. Use the base configuration naming rules.",
  "agent.rename": "Update this base agent’s name and references. Enter a different name first.",
  "agent.delete": "Remove the base binding and reconnect its dependents. Required roles must keep a binding.",
  "agent.required": "Require this agent’s result for review to succeed. Clear to allow an optional result.",
  "agent.timeout": "Limit this base agent to 1–900 seconds. Clear the value to inherit the timeout.",
  "reviewer.timeout": "Allow 60–900 seconds for this my-ci reviewer. Leave blank for the default.",
  "reviewer.open": "Draft a custom my-ci reviewer. Start with its primary model and credential name.",
  "reviewer.add": "Add this reviewer to the my-ci draft. A managed pipeline replaces plain base reviewers at runtime.",
  "reviewer.insert": "Create a reviewer that waits for the selected reviewer. Undo reverses this insertion.",
  "reviewer.duplicate": "Copy this reviewer’s models and credential references into a new dependent reviewer.",
  "reviewer.earlier": "Move the reviewer one place earlier in the my-ci roster. Dependencies still determine when it runs.",
  "reviewer.later": "Move the reviewer one place later in the my-ci roster. Check its dependencies afterward.",
  "reviewer.remove": "Remove this my-ci reviewer. Removing the last one returns selection to the base roster.",
  "reviewer.manage": "Prepare a my-ci copy of this base reviewer. Supply a credential name before converting.",
  "reviewer.convert": "Use this chain in my-ci instead of plain base reviewers. Enter a credential name first.",
  "slot.label": "Name this slot for operators, for example Primary. Use 1–80 characters.",
  credential: "Enter the name of a host credential such as TEAM_API_KEY, up to 101 characters. Keep key values in my-ci.",
  "credential.set": "Open my-ci’s key dialog for this name. A credential name alone does not store a key.",
  "slot.up": "Try this model earlier. Moving it to the first position makes it primary.",
  "slot.down": "Try this model later as a backup if an earlier model fails.",
  "slot.remove": "Remove this model from the chain and close the gap in the attempt order.",
  "slot.open": "Prepare another backup for this my-ci chain. Each chain holds at most three models.",
  "slot.add": "Append this backup to the my-ci chain. The primary model is tried first.",
  "slot.fallback": "Append a registered model to the base fallback chain. Choose a model first.",
  "model.search": "Narrow the catalog by provider or model ID. Filtering leaves the chosen model unchanged.",
  provider: "Filter models by the service that runs them. Registration and key availability are checked separately.",
  model: "Choose the model for this slot. The first slot runs first, followed by backups in order.",
  "model.manual": "Enter a full provider/model ID such as openai/gpt-5, up to 180 characters. Base models must already be registered.",
  "analyzer.query": "Find checks by ID, category or language. Searching does not enable them.",
  "analyzer.category": "Filter by the kind of check. Clear to show every category.",
  "analyzer.status": "Filter by effective state. Automatic checks depend on changed files.",
  "analyzer.source": "See where each state comes from. Individual overrides take precedence over group settings.",
  "analyzer.on": "Enable this check explicitly in the base configuration, even if its group is off.",
  "analyzer.off": "Disable this check explicitly in the base configuration.",
  "analyzer.reset": "Remove the override to inherit the group and catalog defaults.",
  "graph.fit": "Fit the graph below the tools. Compact cards show warning counts. Scroll to reach distant cards.",
  "graph.reset": "Return to 100% to read full model names and credential warnings.",
  "graph.find": "Search card names and model IDs. Press Enter to focus the first match.",
  "graph.search": "Move focus to the first matching card without editing it.",
  "graph.reveal": "Scroll to the selected card and return keyboard focus to it.",
  "graph.in": "Enlarge cards by 25 percentage points, up to 300%.",
  "graph.out": "Reduce card size by 25 percentage points, down to 50%.",
  "graph.layout": "Clear manual spacing. Dependencies and execution order stay the same.",
  "graph.expand": "Toggle the expanded graph. Escape restores the previous size.",
  "graph.back": "Return focus to the selected card and close the inspector sheet on small screens.",
  "graph.connect": "Drag to a same-role agent to wait for it, or use Runs after in the inspector.",
};

const SETTING_HELP = {
  review: "Turn mergeCraft review on or off for this repository.",
  ciRequiresReview: "Wait for the review result before completing CI.",
  timeoutSeconds: "Maximum review time in seconds. For example, 600 allows ten minutes.",
  tokenCeiling: "Limit the number of tokens a review may consume.",
  publishWorkflowReview: "Publish a review from the workflow on the pull request.",
  runBotPrs: "Include pull requests opened by bots.",
  skipPaths: "Skip review when every changed path matches these patterns.",
};

const THRESHOLD_HELP = {
  minor: "Minor, major and critical findings fail the review.",
  major: "Major and critical findings fail the review.",
  critical: "Only critical findings fail the review.",
  trivial: "Any finding fails the review.",
};

const OPTION_LABELS = {
  frequency: { everyPush: "Every push", oncePerPr: "Once per pull request", onRequest: "Only on request" },
  rosterRequired: { all: "All reviewers", marked: "Only required reviewers" },
  selfReview: { off: "Off", analyzers: "Analyzers only", full: "Full review" },
  agentSandbox: {
    never: "Never", "merged-only": "Default branch only",
    dispatch: "Manual dispatch only", "same-repo": "Same repository only",
  },
};

export function settingOptionLabel(model, value) {
  const labels = model.path.startsWith("gates.")
    ? { shadow: "Report only", enforce: "Enforce" }
    : OPTION_LABELS[model.path.split(".").at(-1)];
  return labels && Object.hasOwn(labels, value) ? labels[value] : value;
}

const OPTION_HELP = {
  selfReview: {
    off: "Keep the normal untrusted review restrictions.",
    analyzers: "Allow trusted-tier analyzers only.",
    full: "Also grant authority trust. Requires explicit confirmation.",
  },
  agentSandbox: {
    never: "Keep Codex sandboxed on every run.",
    "merged-only": "Allow an exception only for a head commit on the default branch.",
    dispatch: "Allow the exception on manual dispatch for a non-fork head.",
    "same-repo": "Allow the exception for any non-fork head. Fork heads always refuse.",
  },
  frequency: {
    everyPush: "Review each push to the pull request.",
    oncePerPr: "Start automatic review once per pull request.",
    onRequest: "Wait for an explicit review request.",
  },
  rosterRequired: {
    all: "Any reviewer failure or timeout makes the run inconclusive.",
    marked: "Only required reviewers must succeed. Other failures are recorded as degradation.",
  },
};
const GATE_HELP = { shadow: "Record the decision without enforcing it.", enforce: "Apply the decision to the run." };

// Keep stage-specific copy separate from schema-driven control construction.
export function settingDescription(model, value) {
  const key = model.path.split(".").at(-1);
  if (key === "failureThreshold" && Object.hasOwn(THRESHOLD_HELP, value)) return THRESHOLD_HELP[value];
  if (Object.hasOwn(SETTING_HELP, key)) return SETTING_HELP[key];
  if (key === "thermostat") return model.description;
  const choices = model.path.startsWith("gates.") ? GATE_HELP : OPTION_HELP[key];
  if (choices && Object.hasOwn(choices, value)) return choices[value];
  if (model.kind === "select" && value) return "No description available for " + value + ". " + model.description;
  return model.description || `Custom setting for ${model.label}. Check the configuration reference for supported values.`;
}

export function lensDescription(catalog, id) {
  if (!id) return "No specialist lens selected.";
  const lens = catalog?.lenses?.find((item) => item.id === id);
  if (!lens?.purpose) return "This catalog provides no description for " + id + ".";
  return lens.purpose + (lens.example ? " Example: " + lens.example : "");
}

export function explain(node, id, label, { text = HELP[id], choice, catalog } = {}) {
  const purpose = text || "No description is available for this control.";
  node.setAttribute("data-help-id", id);
  const describe = (value) => {
    if (choice) return choice(value);
    if (id === "lens") return lensDescription(catalog, value);
    if (id === "dependency") return value ? "Wait for " + value + " to finish first." : "Run without waiting for another reviewer.";
    return "No description is available for " + value + ".";
  };
  const update = () => {
    for (const option of node.querySelectorAll("option")) {
      option.setAttribute("data-help-id", id + "." + (option.value || "unset"));
      option.setAttribute("title", describe(option.value));
    }
    const selected = node.tagName === "SELECT" ? describe(node.value) : "";
    const short = [purpose, selected].filter(Boolean).join(" ");
    node.setAttribute("aria-description", short);
    if (!node.getAttribute("title") || node.tagName === "SELECT") node.setAttribute("title", short);
  };
  update();
  // Builders finish attaching labels synchronously before this microtask.
  if (node.closest && node.after) {
    queueMicrotask(() => mountHelp(node, id, label, purpose, describe));
  }
  if (node.tagName === "SELECT") {
    node.addEventListener("input", update);
    // Filtering the catalog replaces options without firing a selection event.
    if (typeof MutationObserver !== "undefined") {
      new MutationObserver(update).observe(node, { childList: true });
    }
  }
  return node;
}

// Mount beside a completed control, outside its label. An About disclosure
// remains keyboard reachable even when its associated button is disabled.
function mountHelp(node, id, label, purpose, describe) {
  const anchor = node.closest("label") || node;
  const parent = anchor.parentElement;
  if (!parent) return;
  const reason = () => {
    if (!node.disabled) return "";
    const title = node.getAttribute("title");
    if (title && title !== purpose) return title;
    return node.querySelector(".muted")?.textContent || "";
  };
  const brief = () => [purpose, reason()].filter(Boolean).join(" ");
  const hint = element("span", "help-hint");
  hint.setAttribute("aria-hidden", "true");
  hint.hidden = true;
  const hide = () => hint.remove();
  const show = () => {
    if (!node.isConnected || !hint.showPopover) return;
    if (hint.isConnected) return;
    document.querySelector(".help-hint")?.remove();
    hint.textContent = brief();
    hint.popover = "manual";
    hint.hidden = false;
    hint.style.pointerEvents = "none";
    hint.style.position = "fixed";
    hint.style.margin = "0";
    hint.style.inset = "auto";
    hint.style.maxWidth = "min(28rem, 95%)";
    hint.style.maxHeight = "30%";
    hint.style.overflowWrap = "anywhere";
    parent.appendChild(hint);
    hint.showPopover();
    const box = node.getBoundingClientRect();
    const bounds = hint.getBoundingClientRect();
    const scale = bounds.width / hint.offsetWidth || 1;
    const left = Math.max(0, Math.min(box.left, innerWidth - bounds.width));
    const top = box.bottom + bounds.height + 5 <= innerHeight ? box.bottom + 5 : box.top - bounds.height - 5;
    hint.style.left = left / scale + "px";
    hint.style.top = Math.max(0, top) / scale + "px";
  };
  node.addEventListener("focus", show);
  node.addEventListener("mouseenter", show);
  for (const event of ["blur", "mouseleave", "pointerdown", "keydown"]) node.addEventListener(event, hide);

  // Schema fields already have About and analyzer rows are disclosures.
  if (id.startsWith("setting.") || node.tagName === "SUMMARY") return;
  const canvas = node.closest(".graph-canvas");
  if (canvas) return;
  const tools = node.closest(".graph-tools");
  const toolbar = node.closest(".toolbar");
  const group = tools || toolbar;
  if (group && group.querySelector(".control-help")) return;
  const details = element("details", "control-help");
  details.setAttribute("data-about", tools ? "graph" : toolbar ? "actions" : id);
  const title = tools ? "graph" : toolbar ? "actions" : label;
  const summary = element("summary", null, "About " + title);
  details.appendChild(summary);
  const body = element("div", "help-body");
  body.tabIndex = 0;
  details.appendChild(body);
  const list = element("ul");
  const entry = (key, name, explanation) => {
    const item = element("li", null, name + " — " + explanation);
    item.setAttribute("data-choice", key);
    list.appendChild(item);
  };
  const render = () => {
    body.replaceChildren();
    list.replaceChildren();
    if (group) {
      const area = tools ? tools.closest(".graph-mount") : toolbar;
      for (const control of area.querySelectorAll("[data-help-id]")) {
        const name = control.getAttribute("aria-label") || control.textContent;
        const description = control.getAttribute("aria-description");
        const title = control.getAttribute("title");
        const disabled = control.disabled && title !== description ? title : "";
        entry(control.dataset.helpId, name, [description, disabled].filter(Boolean).join(" "));
      }
    } else {
      body.appendChild(element("p", null, brief()));
      for (const option of node.querySelectorAll("option")) {
        entry(option.value, option.textContent, describe(option.value));
      }
    }
    if (list.childElementCount) body.appendChild(list);
  };
  details.addEventListener("toggle", () => {
    if (details.open) render();
  });
  details.addEventListener("keydown", (event) => {
    if (event.key !== "Escape" || !details.open) return;
    event.preventDefault();
    event.stopPropagation();
    details.open = false;
    summary.focus();
  });
  if (group) group.appendChild(details);
  else anchor.after(details);
  if (node.tagName === "SELECT" && !group && id !== "template") {
    const selected = element("p", "muted selected-help");
    selected.setAttribute("data-selected-help", id);
    selected.setAttribute("role", "status");
    anchor.after(selected);
    const refresh = () => {
      selected.textContent = node.value ? describe(node.value) : "";
      if (details.open) render();
    };
    node.addEventListener("input", refresh);
    new MutationObserver(refresh).observe(node, { childList: true });
    refresh();
  }
}
