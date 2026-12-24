/**
 * The hosted review-and-save screen: the changes saved in my-ci, the changes
 * handed to the host as a pull request, and the missing keys. It sends the two
 * host saves and nothing else; the diff it draws never leaves the page, and no
 * message carries a key value.
 */

import { humanise } from "../forms.js";
import { missingKeys, ownerOf } from "../hosted-model.js";
import { element, notice, renderDiff } from "../widgets.js";

const MY_CI_EFFECT =
  "takes effect at the next run or retry; queued runs keep their settings";
const BASE_EFFECT =
  "takes effect after the pull request merges, because my-ci reads the base branch";
const SUMMARY_MAX = 50;

function show(value) {
  if (value === null || value === undefined) {
    return "null";
  }
  if (typeof value === "string") {
    return value;
  }
  return JSON.stringify(value);
}

function capped(lines) {
  return lines.slice(0, SUMMARY_MAX).map((line) => String(line).slice(0, 200));
}

/** Describe the my-ci-side changes of the draft in words, never a key value. */
export function describeMyCiChanges(state) {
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
  const chains = Math.max(before.length, after.length);
  for (let index = 0; index < chains; index += 1) {
    const was = before[index];
    const now = after[index];
    if (!was) {
      lines.push(`Reviewer ${index + 1} added: ${(now || []).map((slot) => slot.model).join(", ")}`);
      continue;
    }
    if (!now) {
      lines.push(`Reviewer ${index + 1} removed: ${was.map((slot) => slot.model).join(", ")}`);
      continue;
    }
    const slots = Math.max(was.length, now.length);
    for (let slot = 0; slot < slots; slot += 1) {
      const old = was[slot];
      const current = now[slot];
      if (!old) {
        lines.push(`Reviewer ${index + 1}, model ${slot + 1} added: ${current.model}`);
      } else if (!current) {
        lines.push(`Reviewer ${index + 1}, model ${slot + 1} removed: ${old.model}`);
      } else if (old.model !== current.model) {
        lines.push(
          `Reviewer ${index + 1}, ${current.label || old.label || `model ${slot + 1}`}: ${old.model} changes to ${current.model}`,
        );
      } else if (old.label !== current.label) {
        lines.push(
          `Reviewer ${index + 1}, model ${slot + 1}: label ${old.label} changes to ${current.label}`,
        );
      } else if (old.credential !== current.credential) {
        lines.push(
          `Reviewer ${index + 1}, ${current.label}: key ${old.credential} changes to ${current.credential}`,
        );
      }
    }
  }
  return capped(lines);
}

/** Describe the base-side operations of the log in words. */
export function describeBaseChanges(operations) {
  return capped(
    (operations || []).map((operation) => {
      const kind = operation.kind || "change";
      if (kind === "skipPaths.set") {
        return `Skip paths: ${(operation.value || []).join(", ")}`;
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

function button(label, onClick, reason, readOnly) {
  if (readOnly) {
    return null;
  }
  const node = element("button", "save-button", label);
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
  const origins = state.effective.origins;
  const log = draft.log || [];
  const baseOps = log.filter((operation) => ownerOf(operation, origins) === "base");
  const summary = describeMyCiChanges(state);

  const section = element("section", "hosted-save");
  section.appendChild(element("h1", null, "Review and save"));

  let refused = [];
  let routeError = null;
  try {
    const route = await context.route(log, origins);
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
        const setKey = element("button", "small", "Set key");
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

  const blocked = refused.length > 0 || routeError !== null;
  const blockedReason = refused.length
    ? refused.map((entry) => entry.reason).join("; ")
    : routeError;

  if (summary.length) {
    const myCi = group("Saved in my-ci");
    const list = element("ul", "changes");
    for (const line of summary) {
      list.appendChild(element("li", null, line));
    }
    myCi.appendChild(list);
    myCi.appendChild(element("p", "muted", MY_CI_EFFECT));
    const save = button(
      "Save in my-ci",
      () => context.saveMyCi(summary),
      blocked ? blockedReason : null,
      state.readOnly,
    );
    if (save) {
      myCi.appendChild(save);
    }
    section.appendChild(myCi);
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
  const baseChanged =
    baseOps.length > 0 &&
    (baseAnswer === null ||
      baseAnswer.configText !== state.loadBaseText ||
      (baseAnswer.diff || "").trim() !== "");

  if (baseChanged) {
    const base = group("Pull request to the host");
    let reproducible = true;
    let baseIssue = null;
    if (baseAnswer) {
      reproducible = baseAnswer.configText === draft.baseText;
      const issues = Array.isArray(baseAnswer.issues) ? baseAnswer.issues : [];
      baseIssue = issues.find((issue) => issue.severity === "error") || null;
      const diff = element("div", "base-diff");
      renderDiff(diff, { diff: baseAnswer.diff || "" });
      base.appendChild(diff);
      for (const warning of baseAnswer.commentWarnings || []) {
        base.appendChild(element("p", "warning-line", warning.message));
      }
    }
    for (const line of describeBaseChanges(baseOps)) {
      base.appendChild(element("p", "muted", line));
    }
    base.appendChild(element("p", "muted", BASE_EFFECT));
    let reason = blocked ? blockedReason : null;
    if (!reason && baseFailure) {
      reason = baseFailure;
    }
    if (!reason && !reproducible) {
      reason = "the base changes could not be reproduced";
    }
    if (!reason && baseIssue) {
      reason = baseIssue.message;
    }
    if (reason) {
      base.appendChild(notice(reason));
    }
    const save = button(
      "Open a pull request",
      () => context.saveBase(describeBaseChanges(baseOps)),
      reason,
      state.readOnly,
    );
    if (save) {
      base.appendChild(save);
    }
    section.appendChild(base);
  }

  if (!summary.length && !baseChanged) {
    section.appendChild(notice("Nothing has changed yet."));
  }
  return section;
}
