/**
 * The run preview's pure logic: the rows a plan draws, my-ci's skip sentence and
 * the free-tier warning. It touches no DOM and makes no request; the save page
 * draws what these functions return and the host answers `preview` and `plan`.
 */

import { slotLabel } from "./widgets.js";

function matchingChain(row, view) {
  const agent = view?.agents?.find((item) => item.name === row.agent && item.origin === row.origin);
  const chain = agent?.modelChain || [];
  return row.firstModel && chain[0]?.slug === row.firstModel ? chain : [];
}

function missingSlot(row, view) {
  if (row.credential === "missing") return 0;
  return matchingChain(row, view).findIndex((slot) => slot.credential === "missing");
}

function rowText(row, view, stopped) {
  const chain = matchingChain(row, view);
  const parts = [row.agent, row.firstModel ? "Primary " + row.firstModel : "Primary model unknown"];
  const missing = missingSlot(row, view);
  if (missing === 0) parts.push("key missing");
  else if (row.credential === "stored") parts.push("key stored");
  else if (row.credential === "not-applicable") parts.push("no my-ci key check");
  else parts.push("key status unknown");
  chain.slice(1).forEach((slot, index) => {
    parts.push(slotLabel(index + 1) + " " + slot.slug + (slot.credential === "missing" ? " · key missing" : ""));
  });
  if (row.runs === "decided-at-run-time") parts.push("Conditional on matching changes");
  else if (row.runs !== "yes" || !row.firstModel) parts.push("Unknown");
  else if (!stopped) parts.push("Planned");
  return parts.join(" · ");
}

/** A plan describes order. The host and effective slot states decide blockers. */
export function previewRows(plan, skip, view, missing = [], blockers = []) {
  const levels = plan?.levels || [];
  const agents = levels.flat();
  if (plan?.verifier) agents.push(plan.verifier);
  const affected = agents.find((row) => missingSlot(row, view) >= 0);
  const pending = skip?.code === "skip-paths-undetermined";
  let blocker = null;
  if (skip?.code === "no-review-credential") {
    blocker = skip.message || "A review credential is required.";
  } else if (missing.length) {
    blocker = "Key missing: " + missing.join(", ") + ". Set the key in my-ci before retrying.";
  } else if (affected) {
    blocker = "Key missing for " + affected.agent + " · " + slotLabel(missingSlot(affected, view)) + ".";
  } else if (blockers.length) {
    blocker = blockers[0].message || "Resolve the host's review blocker.";
  }
  let sentence = null;
  if (pending) sentence = "Path decision pending. " + skip.message;
  else if (skip && skip.code !== "no-review-credential") sentence = "Skipped · " + skip.message;

  const stopped = Boolean(blocker || (skip && !pending));
  const rows = [];
  levels.forEach((level, index) => {
    for (const row of level) {
      if (row.agent === plan.verifier?.agent) continue;
      rows.push({ agent: row.agent, level: index, text: rowText(row, view, stopped) });
    }
  });
  const verifier = plan?.verifier ? rowText(plan.verifier, view, stopped) : null;
  return { skip: sentence, rows, verifier, ...(blocker ? { blocker } : {}) };
}

/**
 * Return whether the draft starts with a model the catalog marks free tier.
 *
 * Only a first-level reviewer's first slot counts: that is the model the diff
 * reaches first. Without a catalog, and for a slug the catalog does not list,
 * the answer is false — the fact comes from the catalog and nowhere else.
 */
export function freeTierWarning(draft, catalog) {
  const models = (catalog && catalog.models) || [];
  if (!models.length) {
    return false;
  }
  const free = new Set(models.filter((model) => model.freeTier).map((model) => model.slug));
  if (!free.size) {
    return false;
  }
  const pipeline = (draft && draft.pipeline) || [];
  return pipeline.some((item, index) => {
    const reviewer = Array.isArray(item)
      ? {
          after: index === 0 ? null : "previous",
          chain: item,
        }
      : item;
    const chain = reviewer.chain || [];
    return reviewer.after === null && Boolean(chain[0]) && free.has(chain[0].model);
  });
}
