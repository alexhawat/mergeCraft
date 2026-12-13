/**
 * Pure logic for screen S4 (the pipeline library). No DOM: every function takes
 * and returns plain data, so it runs under `node --test` (K-UI 3).
 */

const NAME_PATTERN = /^[a-z0-9][a-z0-9-]{0,62}$/;

/** Return whether `name` is a legal library entry name. */
export function validName(name) {
  return typeof name === "string" && NAME_PATTERN.test(name);
}

/** Return the first free copy name for `name` given the `existing` names. */
export function nextCopyName(name, existing) {
  const taken = new Set(existing || []);
  const base = `${name}-copy`;
  if (!taken.has(base)) {
    return base;
  }
  let index = 2;
  while (taken.has(`${base}-${index}`)) {
    index += 1;
  }
  return `${base}-${index}`;
}

/** Summarise a view as "2 reviewers · 1 lens · verifier". */
export function shapeLabel(view) {
  const agents = (view && view.agents) || [];
  const reviewers = agents.filter(
    (agent) => agent.role === "reviewer" && !agent.lens,
  ).length;
  const lenses = agents.filter((agent) => Boolean(agent.lens)).length;
  const verifiers = agents.filter((agent) => agent.role === "verifier").length;
  const parts = [];
  if (reviewers) {
    parts.push(`${reviewers} reviewer${reviewers === 1 ? "" : "s"}`);
  }
  if (lenses) {
    parts.push(`${lenses} lens`);
  }
  if (verifiers) {
    parts.push("verifier");
  }
  return parts.join(" · ") || "empty pipeline";
}
