/**
 * Pure ranking for the Needs a decision view. Higher score sorts earlier.
 */

const SEVERITY_RANK = {
  Critical: 4,
  Major: 3,
  Minor: 2,
  Trivial: 1,
};

const KIND_LABEL = {
  "blocking-findings": "Unresolved blocking findings",
  "past-fix-retry-cap": "Past fix retry cap",
  "stale-review": "Stale CHANGES_REQUESTED review",
  "inconclusive-run": "Inconclusive run",
};

/** Numeric rank for a severity label; unknown sorts below Trivial. */
export function severityRank(severity) {
  if (severity === null || severity === undefined || severity === "") {
    return 0;
  }
  return SEVERITY_RANK[severity] || 0;
}

/**
 * Priority score from merge blocked, highest severity, and age (seconds).
 * Larger means the operator should look sooner.
 */
export function decisionPriorityScore(item) {
  const blocked = item && item.mergeBlocked ? 1_000_000_000 : 0;
  const severity = severityRank(item && item.highestSeverity) * 1_000_000;
  const age = Math.min(Math.max(0, Number(item && item.ageSeconds) || 0), 999_999);
  return blocked + severity + age;
}

/** Return a shallow copy of *items* sorted by :func:`decisionPriorityScore`. */
export function rankDecisionItems(items) {
  const list = Array.isArray(items) ? items.slice() : [];
  list.sort((left, right) => {
    const delta = decisionPriorityScore(right) - decisionPriorityScore(left);
    if (delta !== 0) {
      return delta;
    }
    const repoCmp = String(left.repo || "").localeCompare(String(right.repo || ""));
    if (repoCmp !== 0) {
      return repoCmp;
    }
    return (Number(left.number) || 0) - (Number(right.number) || 0);
  });
  return list;
}

/** Plain-language explanation of why the row ranks where it does. */
export function rankExplanation(item) {
  const parts = [];
  if (item && item.mergeBlocked) {
    parts.push("Merge blocked");
  }
  const kind = item && item.kind;
  if (kind && KIND_LABEL[kind]) {
    parts.push(KIND_LABEL[kind]);
  } else if (item && item.summary) {
    parts.push(String(item.summary));
  }
  const severity = item && item.highestSeverity;
  if (severity) {
    parts.push(`${severity} severity`);
  }
  return parts.length ? parts.join(" · ") : "Waiting on a decision";
}

/** Short relative age for display (English, fixed units). */
export function formatAgeSeconds(seconds) {
  const value = Math.max(0, Math.floor(Number(seconds) || 0));
  if (value < 60) {
    return "just now";
  }
  if (value < 3600) {
    const minutes = Math.floor(value / 60);
    return `${minutes} minute${minutes === 1 ? "" : "s"} ago`;
  }
  if (value < 86400) {
    const hours = Math.floor(value / 3600);
    return `${hours} hour${hours === 1 ? "" : "s"} ago`;
  }
  const days = Math.floor(value / 86400);
  return `${days} day${days === 1 ? "" : "s"} ago`;
}