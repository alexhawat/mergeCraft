/**
 * The run preview's pure logic: the rows a plan draws, my-ci's skip sentence and
 * the free-tier warning. It touches no DOM and makes no request; the save page
 * draws what these functions return and the host answers `preview` and `plan`.
 */

function rowText(row) {
  return [row.agent, row.firstModel || "no model", row.credential, row.runs].join(" · ");
}

/**
 * Return the flattened plan rows, the verifier's line and my-ci's skip sentence.
 *
 * The verifier is not a row of a level: it reads what every level found.
 *
 * `skip` is the `preview` reply's own words, shown above the rows; a plan never
 * carries one, because my-ci decides the skip and this page does not.
 */
export function previewRows(plan, skip) {
  const levels = (plan && plan.levels) || [];
  const rows = [];
  levels.forEach((level, index) => {
    for (const row of level || []) {
      rows.push({
        agent: row.agent,
        level: index,
        text: rowText(row),
      });
    }
  });
  const sentence =
    skip && skip.message
      ? `my-ci would not start this review: ${skip.code || "skip"}: ${skip.message}`
      : null;
  const verifier = plan && plan.verifier ? rowText(plan.verifier) : null;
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
