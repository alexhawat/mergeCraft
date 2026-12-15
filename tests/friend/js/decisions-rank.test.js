import test from "node:test";
import assert from "node:assert/strict";

const {
  decisionPriorityScore,
  rankDecisionItems,
  rankExplanation,
  formatAgeSeconds,
  severityRank,
} = await import("../../../src/mergecraft/friend/static/decisions-rank.js");

test("severityRank orders known severities", () => {
  assert.ok(severityRank("Critical") > severityRank("Major"));
  assert.ok(severityRank("Major") > severityRank("Minor"));
  assert.ok(severityRank("unknown") === 0);
});

test("merge blocked outranks severity alone", () => {
  const blocked = { mergeBlocked: true, highestSeverity: "Minor", ageSeconds: 0 };
  const open = { mergeBlocked: false, highestSeverity: "Critical", ageSeconds: 0 };
  assert.ok(decisionPriorityScore(blocked) > decisionPriorityScore(open));
});

test("higher severity outranks age among blocked pulls", () => {
  const olderMajor = {
    mergeBlocked: true,
    highestSeverity: "Major",
    ageSeconds: 999_999,
  };
  const newerCritical = {
    mergeBlocked: true,
    highestSeverity: "Critical",
    ageSeconds: 1,
  };
  assert.ok(decisionPriorityScore(newerCritical) > decisionPriorityScore(olderMajor));
});

test("rankDecisionItems sorts the fixture queue as expected", () => {
  const items = [
    {
      repo: "o/r",
      number: 51,
      mergeBlocked: false,
      highestSeverity: "Minor",
      ageSeconds: 7200,
      kind: "inconclusive-run",
    },
    {
      repo: "alexhawat/mergeCraft",
      number: 1701,
      mergeBlocked: true,
      highestSeverity: "Critical",
      ageSeconds: 172800,
      kind: "blocking-findings",
    },
    {
      repo: "alexhawat/mergeCraft",
      number: 1688,
      mergeBlocked: true,
      highestSeverity: "Major",
      ageSeconds: 432000,
      kind: "stale-review",
    },
  ];
  const ranked = rankDecisionItems(items);
  assert.deepEqual(
    ranked.map((row) => `${row.repo}#${row.number}`),
    ["alexhawat/mergeCraft#1701", "alexhawat/mergeCraft#1688", "o/r#51"],
  );
});

test("rankExplanation mentions merge blockage and kind", () => {
  const line = rankExplanation({
    mergeBlocked: true,
    kind: "stale-review",
    highestSeverity: "Major",
  });
  assert.match(line, /Merge blocked/);
  assert.match(line, /Stale/);
  assert.match(line, /Major severity/);
});

test("formatAgeSeconds uses stable buckets", () => {
  assert.equal(formatAgeSeconds(30), "just now");
  assert.equal(formatAgeSeconds(120), "2 minutes ago");
  assert.equal(formatAgeSeconds(7200), "2 hours ago");
  assert.equal(formatAgeSeconds(172800), "2 days ago");
});