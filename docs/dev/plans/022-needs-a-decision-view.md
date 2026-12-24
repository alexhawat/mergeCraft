# Plan 022 — Needs a decision view

## Goal

Give operators a ranked **Needs a decision** screen in `mergecraft friend`: pull
requests and findings waiting on a human, ordered by priority—not an unranked
dump of every workflow run.

## Surface choice

| Candidate | Lists PRs / findings? | Verdict |
| --- | --- | --- |
| Pipeline / dry-run | Single local run stream only | No |
| Hosted save preview | Open PR picker + dispatch plan | No operational queue |
| Repositories (`pages/repos.js`) | Repos; first my-ci blocker string only | Wrong grain (repo, not PR) |
| **my-ci decisions API via friend** | PR-level rows with finding/run metadata | **Yes** |

The laptop editor already aggregates my-ci for repositories (`GET /api/repos`
+ `myCi.blockers`). my-ci’s agent editor is the system that owns review runs and
findings; a new read-only `GET …/editor/decisions` answer is proxied at
`GET /api/my-ci/decisions`. The page module is `pages/decisions.js` with nav
entry **Needs a decision** (shown when the `my-ci` feature is mounted).

## What counts as “needs a decision”

Each row is one open pull request my-ci flags with at least one of:

1. **blocking-findings** — unresolved blocking findings on the head run
2. **past-fix-retry-cap** — blocking findings carried past the configured fix /
   review-round retry cap
3. **stale-review** — merge blocked by a `CHANGES_REQUESTED` review on an older
   commit than the PR head
4. **inconclusive-run** — latest trusted run ended `inconclusive`

## Ranking

One pure function in `static/decisions-rank.js`:

`decisionPriorityScore(item)` — higher sorts first:

- `mergeBlocked` → large constant bucket
- `highestSeverity` → ordered Critical > Major > Minor > Trivial > unknown
- `ageSeconds` → tie-breaker (older waits longer)

`rankDecisionItems(items)` sorts descending; `rankExplanation(item)` is the
“why it ranks” column (plain text).

Unit tests: `tests/friend/js/decisions-rank.test.js` (node `--test`).

## API (read-only)

- my-ci: `GET /api/agent/v1/editor/decisions` → `{ "items": [ … ] }` (**requires a
  parallel my-ci release**; older installs answer 404/405)
- friend: `GET /api/my-ci/decisions` → `{ "status": "ok", "items": [ … ] }` or
  `{ "status": "unsupported", "items": [] }` when the route is absent

No review/runtime, model, or Jev changes.

## UI

- Route `#/decisions` → `pages/decisions.js`
- Table: rank #, repository/PR, why it ranks, age, link (external `rel`
  `noopener`, `textContent` only)
- Reuse `table.repos` styles; no edits to `app.css`, `graph.js`, `motion.js`, or
  pages touched by PR #1726

## Verification

```bash
python3 -m pytest tests/friend/test_decisions_routes.py tests/friend/test_my_ci_client.py -q
node --test tests/friend/js/decisions-rank.test.js
python3 -m pytest tests/friend/test_js_modules.py::test_decisions_rank_under_node -q
```

Manual: start friend with my-ci stub/fixture; open **Needs a decision**; confirm
order matches fixture severities and ages.