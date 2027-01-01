/**
 * The hosted review-and-save screen: the changes saved in my-ci, the changes
 * handed to the host as a pull request, and the missing keys. It sends the two
 * host saves and nothing else; the diff it draws never leaves the page, and no
 * message carries a key value.
 */

import { operationsFor } from "../setting-editor.js";
import { humanise } from "../forms.js";
import { draftStatus, missingKeys, pipelinesEqual, toShape2, validBaseOutput } from "../hosted-model.js";
import { freeTierWarning, previewRows } from "../preview.js";
import { motionAllowed } from "../motion.js";
import { element, explain, issueLocation, notice, renderDiff, slotLabel } from "../widgets.js";

const MY_CI_EFFECT =
  "takes effect at the next run or retry; queued runs keep their settings";
const BASE_EFFECT =
  "takes effect after the pull request merges, because my-ci reads the base branch";
const SUMMARY_MAX = 50;
const FREE_TIER_WARNING =
  "This pipeline starts with a free model. The diff, the source the reviewer reads and CI " +
  "excerpts go to that provider's free endpoint first, for private repositories too. Check " +
  "the provider's terms.";
const NO_REVIEWER =
  "Neither the base config nor my-ci's pipeline names a reviewer, so there is no order or " +
  "model to show. The pipeline page marks mergeCraft's built-in agents as implicit.";
const PATHS_NOTE = "Changed paths are unknown here. File-specific decisions wait for the diff.";
const TRY_LABEL = "Run the saved pipeline on this pull request";
const TRY_DIRTY = "save first: my-ci runs the saved pipeline";

function show(value) {
  if (value === null || value === undefined) {
    return "null";
  }
  if (typeof value === "string") {
    return value;
  }
  return JSON.stringify(value);
}

/** Return a chain of a pipeline in either shape. */
function chainSlots(item) {
  if (!item) {
    return [];
  }
  return Array.isArray(item) ? item : item.chain || [];
}

/** Describe a reviewer's own options when they changed. */
function reviewerOptions(before, after, index) {
  if (Array.isArray(before) || Array.isArray(after)) {
    return [];
  }
  const lines = [];
  for (const [key, word] of [
    ["name", "name"],
    ["label", "label"],
    ["after", "runs after"],
    ["lens", "lens"],
    ["required", "required"],
    ["timeoutSeconds", "timeout"],
  ]) {
    if (JSON.stringify(before[key]) !== JSON.stringify(after[key])) {
      lines.push(
        `Reviewer ${index + 1} ${word}: ${show(before[key])} changes to ${show(after[key])}`,
      );
    }
  }
  return lines;
}

function capped(lines) {
  return lines.slice(0, SUMMARY_MAX).map((line) => String(line).slice(0, 200));
}

/** Describe the my-ci-side changes of the draft in words, never a key value. */
export function describeMyCiChanges(state, display = false) {
  const draft = state.draft || { settings: {}, pipeline: [] };
  const settings = state.loadSettings || {};
  const lines = [];
  for (const key of Object.keys(draft.settings || {})) {
    if (JSON.stringify(draft.settings[key]) !== JSON.stringify(settings[key])) {
      lines.push(
        `Setting ${humanise(key)}: ${show(settings[key])} changes to ${show(draft.settings[key])}`,
      );
    }
  }
  const before = state.loadPipeline || [];
  const after = draft.pipeline || [];
  if (!pipelinesEqual(before, after)) {
    lines.push(...describePipelineChanges(before, after, display));
  }
  return capped(lines);
}

/** Describe the pipeline rows that differ, in words and never a key value. */
export function describePipelineChanges(before, after, display = false) {
  const lines = [];
  const chains = Math.max(before.length, after.length);
  for (let index = 0; index < chains; index += 1) {
    const was = before[index];
    const now = after[index];
    if (!was) {
      lines.push(`Reviewer ${index + 1} added: ${chainSlots(now).map((slot) => slot.model).join(", ")}`);
      continue;
    }
    if (!now) {
      lines.push(`Reviewer ${index + 1} removed: ${chainSlots(was).map((slot) => slot.model).join(", ")}`);
      continue;
    }
    const oldChain = chainSlots(was);
    const newChain = chainSlots(now);
    const slots = Math.max(oldChain.length, newChain.length);
    for (let slot = 0; slot < slots; slot += 1) {
      const old = oldChain[slot];
      const current = newChain[slot];
      const position = display ? slotLabel(slot) : `model ${slot + 1}`;
      const label = display ? position : current?.label || old?.label || position;
      if (!old) {
        lines.push(`Reviewer ${index + 1}, ${position} added: ${current.model}`);
      } else if (!current) {
        lines.push(`Reviewer ${index + 1}, ${position} removed: ${old.model}`);
      } else if (old.model !== current.model) {
        lines.push(
          `Reviewer ${index + 1}, ${label}: ${old.model} changes to ${current.model}`,
        );
      }
      if (old && current && old.label !== current.label) {
        lines.push(
          `Reviewer ${index + 1}, ${position}: label ${old.label} changes to ${current.label}`,
        );
      }
      if (old && current && old.credential !== current.credential) {
        lines.push(
          `Reviewer ${index + 1}, ${display ? position : current.label}: key ${old.credential} changes to ${current.credential}`,
        );
      }
    }
    lines.push(...reviewerOptions(was, now, index));
  }
  return lines;
}

/** Describe the base-side operations of the log in words. */
export function describeBaseChanges(operations, display = false) {
  return capped(
    (operations || []).map((operation) => {
      const kind = operation.kind || "change";
      if (kind === "skipPaths.set") {
        return `Skip paths: ${(operation.value || []).join(", ")}`;
      }
      if (display && kind === "stage.set") {
        return issueLocation(operation.path) + (operation.unset ? " · Reset to inherited" : " · Update setting");
      }
      if (display && operation.name) {
        const action = {
          "agent.set": "Update " + humanise(operation.field || "settings"),
          "agent.create": "Add agent", "agent.delete": "Remove agent",
          "agent.rename": "Rename agent", "chain.move": "Reorder models",
          "chain.remove": "Remove model", "chain.assign": "Assign model",
        }[kind] || "Edit agent";
        return operation.name + " · " + action;
      }
      if (operation.path && operation.value !== undefined) {
        return `${kind} ${operation.path} = ${show(operation.value)}`;
      }
      if (operation.name) {
        return `${kind} ${operation.name}`;
      }
      return kind;
    }),
  );
}

function button(id, label, onClick, reason, readOnly) {
  if (readOnly) {
    return null;
  }
  const node = element("button", "save-button", label, id);
  node.type = "button";
  if (reason) {
    node.disabled = true;
    node.setAttribute("title", reason);
    node.appendChild(element("span", "muted", ` — ${reason}`));
  } else {
    node.addEventListener("click", () => {
      node.disabled = true;
      node.textContent = "Waiting for my-ci";
      onClick();
    });
  }
  return node;
}

function pullSelect(state, context, results) {
  const label = element("label", "field-label", "Pull request");
  const select = element("select");
  select.setAttribute("aria-label", "Pull request");
  const pulls = state.pulls || [];
  const empty = element("option", null, "choose a pull request");
  empty.value = "";
  select.appendChild(empty);
  for (const pull of pulls) {
    const option = element("option", null, `#${pull.number} ${pull.title}`);
    option.value = String(pull.number);
    select.appendChild(option);
  }
  select.value = state.previewPull === null ? "" : String(state.previewPull);
  select.addEventListener("change", () => {
    const number = select.value === "" ? null : Number(select.value);
    const pending = element("p", "muted", number ? "Checking this pull request…" : "");
    pending.setAttribute("role", "status");
    results.replaceChildren(pending);
    context.previewPull(number);
  });
  explain(select, "review.pull", "Pull request", {
    choice: (number) => number ? "Preview the draft against PR #" + number + " without running it." : "No pull request selected.",
  });
  label.appendChild(select);
  return label;
}

/** Draw the preview panel: the pulls, my-ci's skip, the plan and the try button. */
function previewPanel(state, context, status, missing) {
  if (state.absent.preview) {
    return null;
  }
  const panel = group("Preview");
  panel.appendChild(
    element(
      "p",
      "muted",
      "Inspect the draft review order. Preview calls no model and starts nothing.",
    ),
  );
  const card = element("div", "preview-results");
  panel.appendChild(pullSelect(state, context, card));
  panel.appendChild(card);
  if (state.pullError) {
    card.appendChild(notice(state.pullError));
  }
  const preview = previewRows(state.plan, state.previewSkip, state.view, missing, state.effective.blockers);
  if (preview.blocker && state.previewPull != null) {
    const warning = element("p", "preview-blocker", "Blocked · " + preview.blocker);
    warning.setAttribute("role", "alert");
    card.appendChild(warning);
  }
  if (preview.skip) card.appendChild(element("p", "preview-decision", preview.skip));
  if (!state.plan) return panel;
  const stopped = preview.blocker || (state.previewSkip && state.previewSkip.code !== "skip-paths-undetermined");
  card.appendChild(element("p", "muted", "Cost and token estimates unavailable. Preview lacks token counts and model pricing."));
  card.appendChild(element("p", "muted", PATHS_NOTE));
  if (!preview.rows.length && !stopped && !preview.verifier) {
    card.appendChild(notice(NO_REVIEWER));
  }
  if (stopped && (preview.rows.length || preview.verifier)) {
    card.appendChild(element("h3", null, "Configured order for reference"));
  }
  const list = element("ol", "plan-levels");
  const addLevel = (label) => {
    const heading = element("li", "plan-level");
    heading.appendChild(element("span", "plan-level-label", label));
    const rows = element(
      "ul",
      stopped ? "plan-rows skipped motion-reveal" : "plan-rows motion-reveal",
    );
    heading.appendChild(rows);
    list.appendChild(heading);
    return rows;
  };
  let current = null;
  let currentLevel = -1;
  for (const row of preview.rows) {
    if (row.level !== currentLevel) {
      currentLevel = row.level;
      current = addLevel(`Level ${row.level + 1}`);
    }
    const item = element("li", "plan-row", row.text);
    const siblings = current.querySelectorAll(".plan-row").length;
    if (motionAllowed() && siblings < 16) {
      item.style.animationDelay = `${siblings * 24}ms`;
    }
    current.appendChild(item);
  }
  if (preview.verifier) {
    addLevel("Verifier, after the reviewers").appendChild(
      element("li", "plan-row", preview.verifier),
    );
  }
  card.appendChild(list);
  if (!state.readOnly && !state.absent.try) {
    card.appendChild(element("p", "muted", "Retry uses the saved configuration and asks my-ci for confirmation."));
    const run = element("button", "save-button", TRY_LABEL, "review.run");
    run.type = "button";
    if (state.retryPending || stopped) {
      run.disabled = true;
      run.appendChild(element("span", "muted", state.retryPending ? " — retry pending" : " — review blocked or skipped"));
    } else if (state.needsReload || status.blocked) {
      run.disabled = true;
      run.appendChild(element("span", "muted", " — resolve draft conflicts first"));
    } else if (status.dirty) {
      run.disabled = true;
      run.setAttribute("title", TRY_DIRTY);
      run.appendChild(element("span", "muted", ` — ${TRY_DIRTY}`));
    } else {
      const selected = state.previewPull;
      run.addEventListener("click", () => {
        run.disabled = true;
        context.tryRun(selected);
      });
    }
    card.appendChild(run);
  }
  if (state.runId !== null && state.runId !== undefined) {
    const link = element("button", "small run-link", `Open run ${state.runId}`, "review.result");
    link.type = "button";
    link.addEventListener("click", () => context.openRun(state.runId));
    card.appendChild(link);
    card.appendChild(element("p", "muted", "my-ci queued the saved pipeline for this pull request."));
  }
  return panel;
}

function group(title) {
  const section = element("section", "save-group");
  section.appendChild(element("h2", null, title));
  return section;
}

/**
 * Draw the review-and-save screen for *state* and return its element.
 */
export async function render(state, context) {
  const draft = state.draft;
  const origins = structuredClone(state.effective.origins);
  const log = draft.log || [];
  const baseOps = operationsFor(log, "base");
  // Route the base binding under its original owner when the managed roster
  // shadows it. A fixed binding still goes through the host's refusal path.
  const managed = new Set(toShape2(draft.pipeline).map((item) => item.name));
  for (const { name } of baseOps) {
    if (name && origins.agents[name] === "my-ci" && managed.has(name)) {
      origins.agents[name] = "base";
    }
  }
  const summary = describeMyCiChanges(state);

  const section = element("section", "hosted-save");
  section.appendChild(element("h1", null, "Review and save"));
  if (freeTierWarning(draft, state.catalog)) {
    section.appendChild(notice(FREE_TIER_WARNING));
  }

  let refused = [];
  let routeError = null;
  try {
    const route = await context.route(
      log.map((entry) => entry.operation).filter((operation) => !operation.local),
      origins,
    );
    refused = Array.isArray(route.refused) ? route.refused : [];
  } catch (error) {
    routeError = error.message;
  }

  const missing = missingKeys({ ...draft, secretNames: state.secretNames });
  if (missing.length) {
    const keys = element("section", "missing-keys");
    keys.appendChild(element("h2", null, "Missing keys"));
    for (const name of missing) {
      const row = element("div", "missing-key");
      row.appendChild(element("p", "mono", name));
      if (!state.readOnly) {
        const setKey = element("button", "small", "Set key", "credential.set");
        setKey.type = "button";
        setKey.addEventListener("click", () => context.setKey(name));
        row.appendChild(setKey);
      }
      keys.appendChild(row);
    }
    section.appendChild(keys);
  }

  if (refused.length) {
    const list = element("ul", "refused");
    for (const entry of refused) {
      list.appendChild(element("li", "issue", entry.reason));
    }
    section.appendChild(
      notice("my-ci refused these edits; neither group can be saved until they are removed."),
    );
    section.appendChild(list);
  }
  if (routeError) {
    section.appendChild(notice(routeError));
  }

  let baseAnswer = null;
  let baseFailure = null;
  if (baseOps.length) {
    try {
      baseAnswer = await context.recomputeBase(baseOps);
    } catch (error) {
      baseFailure = error.message;
    }
  }
  if (baseOps.length && !baseFailure &&
      (!validBaseOutput(baseAnswer, state.loadBaseText, Boolean(state.requireBaseDiff)) ||
       baseAnswer.configText !== draft.baseText)) {
    baseFailure = "the base changes could not be reproduced";
  }
  context.comparison?.(draft, baseFailure);
  const status = draftStatus(state);
  const models = Array.from(state.modelEdits?.values() || []);
  const baseChanged = status.base || baseFailure || state.baseEdits?.size ||
    models.some((edit) => edit.owner === "base");
  let unresolved = null;
  if (status.blocked) unresolved = "Resolve pending or invalid edits first.";
  if (state.needsReload) unresolved = "Review the conflict before reloading.";
  if (baseFailure) unresolved = baseFailure;
  if (unresolved) section.appendChild(notice(unresolved));
  for (const issue of status.issues) {
    if (issue.code !== "comparison") section.appendChild(notice(issue.message));
  }
  const invalid = state.settingEdits?.size > 0;
  if (!status.myCi && (invalid || models.some((edit) => edit.owner === "my-ci")) &&
      context.resetGroup && !state.readOnly) {
    section.appendChild(button(
      "reset.host", "Reset settings and reviewers", () => context.resetGroup("my-ci"), null, false,
    ));
  }
  if (invalid) {
    const back = element("button", "small", "Review unresolved my-ci settings", "review.invalid");
    back.type = "button";
    back.addEventListener("click", () => {
      state.focusInvalidSetting = true;
      context.select("my-ci");
      if (context.backToEditor) context.backToEditor();
      else window.location.hash = context.pipelineHref || "#/pipeline";
    });
    section.appendChild(back);
  }
  const blockedReason = unresolved || (refused.length
    ? refused.map((entry) => entry.reason).join("; ")
    : routeError);

  if (status.myCi) {
    const myCi = group("Changes to my-ci");
    if (state.revision) myCi.appendChild(element("p", "muted", "my-ci settings revision: " + state.revision));
    const list = element("ul", "changes");
    for (const line of describeMyCiChanges(state, true)) {
      list.appendChild(element("li", null, line));
    }
    myCi.appendChild(list);
    myCi.appendChild(element("p", "muted", MY_CI_EFFECT));
    const save = button(
      "save.host", "Save in my-ci",
      () => context.saveMyCi(summary, draft),
      blockedReason,
      state.readOnly,
    );
    if (save) {
      myCi.appendChild(save);
      if (context.resetGroup) myCi.appendChild(button(
        "reset.host", "Reset settings and reviewers", () => context.resetGroup("my-ci"), null, false,
      ));
    }
    section.appendChild(myCi);
  }

  if (baseChanged) {
    const base = group("Base configuration pull request");
    if (state.base?.commit) base.appendChild(element("p", "muted", "Base commit: " + state.base.commit));
    let baseIssue = null;
    if (baseAnswer && !baseFailure) {
      const issues = Array.isArray(baseAnswer.issues) ? baseAnswer.issues : [];
      baseIssue = issues.find((issue) => issue.severity === "error") || null;
      const diff = element("div", "base-diff");
      renderDiff(diff, { diff: baseAnswer.diff || "" });
      base.appendChild(diff);
      for (const warning of baseAnswer.commentWarnings || []) {
        base.appendChild(element("p", "warning-line", warning.message));
      }
    }
    for (const line of describeBaseChanges(baseOps, true)) {
      base.appendChild(element("p", "muted", line));
    }
    base.appendChild(element("p", "muted", BASE_EFFECT));
    const reason = blockedReason || baseIssue?.message;
    if (reason) {
      base.appendChild(notice(reason));
    }
    const save = button(
      "save.base", "Open a pull request",
      () => context.saveBase(describeBaseChanges(baseOps), draft),
      reason,
      state.readOnly,
    );
    if (save) {
      base.appendChild(save);
      if (context.resetGroup) base.appendChild(button(
        "reset.base", "Reset base edits", () => context.resetGroup("base"), null, false,
      ));
    }
    section.appendChild(base);
  }

  if (!status.dirty && !blockedReason) {
    section.appendChild(notice("Nothing has changed yet."));
  }
  const preview = previewPanel(state, context, status, missing);
  if (preview) {
    section.appendChild(preview);
  }
  return section;
}
