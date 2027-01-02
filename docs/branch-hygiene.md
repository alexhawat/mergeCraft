# Review remote branches

Inventory branches in `alexhawat/mergeCraft` before deciding which to retire.

**Audience:** contributor

## Inspect without changing refs

From the repository root, use Python 3.11 or newer and an authenticated GitHub
CLI with read access to repository contents and pull requests.

```bash
python3 scripts/branch_hygiene_report.py
python3 scripts/branch_hygiene_report.py --json --stale-days 30 > branches.json
```

Both commands make only GET requests to GitHub. Each row gives the prefix before
the first slash, the tip SHA, whole days since the tip's committer timestamp,
and commits ahead of and behind both `main` and `test`. Rows appear in the
following order, oldest first within each group, then by name.

| Category | First matching condition |
| --- | --- |
| `protected` | Server protection, `main`, `test`, `dep_test`, `HEAD`, or a reserved prefix |
| `open-pr-head` | An open pull request uses this head name, even in a fork |
| `merged` | Tip is identical to or behind either base |
| `measure` | Remaining `measure/` branches |
| `stale-unmerged` | Ahead of both bases and strictly older than the threshold (default 30 days) |
| `active-unmerged` | Remaining branches |

Reserved prefixes are `release/`, `pre-`, `chore/release-merge-back-`,
`chore/sync-`, `sync/`, `sync-` and `archive/`. There is no force override.
A squash merge may leave a branch ahead of both bases. Check its history
before treating it as abandoned.

## Delete a reviewed batch

Only a human maintainer with repository contents write permission may run
`--apply`. Agents must never run it on the live repository. Save the report
and confirm the candidates with their owners. Avoid concurrent pushes and PR
creation during cleanup. GitHub's REST delete operation cannot atomically
compare the expected SHA, so a change after the final check can still race it.

```bash
python3 scripts/branch_hygiene_report.py --apply --confirm-repo alexhawat/mergeCraft --limit 50 > receipt.json
```

The command takes a fresh inventory and attempts up to 50 eligible refs in
report order. By default it selects only merged branches outside `measure/`.
Adding `--include-measure` includes **all** measurement branches, even unmerged
ones. Adding `--include-stale-unmerged` also permits deleting stale branches
with unique commits. Neither flag allows protected or open-PR heads.

Review the JSON receipt before repeating. The tool rechecks merged ancestry,
open PRs, protection and tip before deletion. A changed tip, new protection,
new PR or HTTP 409/422 refusal goes into `skipped`. Other API errors stop the
batch with a nonzero exit. Check `failed` refs on GitHub before retrying,
especially after a timeout. If the inventory fails, no deletes are attempted.
