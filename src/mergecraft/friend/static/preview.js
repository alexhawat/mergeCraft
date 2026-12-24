/**
 * The run preview's pure logic: the rows a plan draws, my-ci's skip sentence and
 * the free-tier warning. It touches no DOM and makes no request; the save page
 * draws what these functions return and the host answers `preview` and `plan`.
 */

function rowText(row, view) {
  const parts = [row.agent, row.firstModel || "no model", row.credential, row.runs];
  const agent = view?.agents?.find((item) => item.name === row.agent && item.origin === row.origin);
  const chain = agent?.modelChain || [];
  if (chain.length > 1 && row.firstModel && chain[0].slug === row.firstModel) {
    parts.push("Fallbacks: " + chain.slice(1).map((slot) => slot.slug).join(" → "));
  }
  return parts.join(" · ");
}

/**
 * Return the flattened plan rows, the verifier's line and my-ci's skip sentence.
 *
 * The verifier is not a row of a level: it reads what every level found.
 *
 * `skip` is the `preview` reply's own words, shown above the rows; a plan never
 * carries one, because my-ci decides the skip and this page does not.
 */
export function previewRows(plan, skip, view) {
  const levels = (plan && plan.levels) || [];
  const rows = [];
  levels.forEach((level, index) => {
    for (const row of level || []) {
      if (row.agent === plan.verifier?.agent) continue;
      rows.push({
        agent: row.agent,
        level: index,
        text: rowText(row, view),
      });
    }
  });
  let sentence = null;
  if (skip?.message) {
    sentence = skip.code === "skip-paths-undetermined"
      ? "Path decision pending. " + skip.message
      : `my-ci would not start this review: ${skip.code || "skip"}: ${skip.message}`;
  }
  const verifier = plan && plan.verifier ? rowText(plan.verifier, view) : null;
  return { skip: sentence, rows, verifier };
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
