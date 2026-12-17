"""Self-review Action pin drift guard (#450).

``.github/workflows/mergecraft.yml`` runs on ``pull_request_target``, so GitHub
resolves its ``uses:`` pin from the default branch. When that pin lags, the
reviewer executes old code while the branch under review holds the fix — the
skew that made PR #443 time out on an already-fixed 600s ceiling.

Covers the guards in ``scripts/check_action_pin_freshness.py``: pins inside one
workflow file must agree, every rung must match ``env.MERGECRAFT_ACTION_SHA``,
the default branch's pin must stay within ``MAX_DRIFT`` commits of this
branch's, and the pin must not lag the default branch's own tip by more than
``MAX_PRODUCT_LAG`` commits touching ``src/mergecraft/``.

The last of those is scoped out of the PR gate — see ``_rules_for_scope`` and
the scope tests at the foot of this module.
"""

from __future__ import annotations

import importlib.util
import subprocess
from types import ModuleType
from typing import TYPE_CHECKING, Any, cast

from tests.ci.workflow_support import REPO_ROOT, job, load_workflow

if TYPE_CHECKING:
    from pathlib import Path

    import pytest

_SHA_OLD = "0592d72828797005fdc5af1da9e413b0a98bd8a0"
_SHA_NEW = "cfa36704cf6c58a6abe895e539a377c4599fa4bd"
_WORKFLOW = ".github/workflows/mergecraft.yml"


def _load() -> ModuleType:
    """Import the guard script by path — ``scripts/`` is not a package."""
    path = REPO_ROOT / "scripts" / "check_action_pin_freshness.py"
    spec = importlib.util.spec_from_file_location("check_action_pin_freshness", path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _workflow_text(*shas: str) -> str:
    lines = ["name: mergecraft", "jobs:"]
    lines.extend(f"        uses: alexhawat/mergeCraft@{sha} # pin" for sha in shas)
    return "\n".join(lines) + "\n"


def test_pins_are_extracted_with_line_numbers() -> None:
    module = _load()
    pins = module._pins_in(_workflow_text(_SHA_NEW, _SHA_NEW))
    assert [sha for _, sha in pins] == [_SHA_NEW, _SHA_NEW]
    assert [line for line, _ in pins] == [3, 4]


def test_a_one_sided_bump_is_an_error() -> None:
    """The workflow header calls a one-sided bump a footgun; make it fail."""
    module = _load()
    pins = module._pins_in(_workflow_text(_SHA_NEW, _SHA_OLD))
    failures = module._check_self_consistency(_WORKFLOW, pins)
    assert len(failures) == 1
    assert "2 different Action pins" in failures[0]


def test_matching_pins_pass_self_consistency() -> None:
    module = _load()
    pins = module._pins_in(_workflow_text(_SHA_NEW, _SHA_NEW))
    assert module._check_self_consistency(_WORKFLOW, pins) == []


def _freshness_with(
    module: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    *,
    base_sha: str,
    drift: str | None,
    is_ancestor: str | None = "",
    base_known: str | None = "",
    head_on_default: str | None = "",
    default_ref: str | None = "origin/main",
) -> list[str]:
    """Drive ``_check_freshness`` with git responses stubbed.

    ``head_on_default`` is the second ``merge-base --is-ancestor`` answer (the
    branch's pin against the default branch's tip); ``""`` means it is on the
    default branch and ``None`` means it is not.
    """
    monkeypatch.setattr(
        module,
        "_default_branch_workflow",
        lambda _: _workflow_text(base_sha),
    )

    def fake_git(*args: str) -> Any:
        if args[0] == "cat-file":
            return base_known
        if args[0] == "rev-parse":
            return None if default_ref is None else ""
        if args[0] == "merge-base":
            # base-vs-head first, then head-vs-default-branch-tip.
            return is_ancestor if args[3] == _SHA_NEW and args[2] != _SHA_NEW else head_on_default
        if args[0] == "rev-list":
            return drift
        return ""

    monkeypatch.setattr(module, "_git", fake_git)
    return cast("list[str]", module._check_freshness(_WORKFLOW, _SHA_NEW))


def test_identical_pins_are_fresh(monkeypatch: pytest.MonkeyPatch) -> None:
    module = _load()
    assert _freshness_with(module, monkeypatch, base_sha=_SHA_NEW, drift="0") == []


def test_drift_within_the_bound_passes(monkeypatch: pytest.MonkeyPatch) -> None:
    module = _load()
    monkeypatch.setattr(module, "MAX_DRIFT", 100)
    assert _freshness_with(module, monkeypatch, base_sha=_SHA_OLD, drift="12") == []


def test_excessive_drift_fails_and_names_the_cause(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The real #450 shape: hundreds of commits behind, silently.

    The branch's pin is not on the default branch here, which is the case the
    bound exists for: it names code the default branch never reviewed.
    """
    module = _load()
    monkeypatch.setattr(module, "MAX_DRIFT", 100)
    failures = _freshness_with(
        module, monkeypatch, base_sha=_SHA_OLD, drift="687", head_on_default=None
    )
    assert len(failures) == 1
    assert "687 commits behind" in failures[0]
    assert "pull_request_target" in failures[0]


def test_a_forward_bump_to_a_commit_on_the_default_branch_is_exempt(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The pin bump that clears a backlog must not be blocked by that backlog.

    Both branches' pins are on the default branch, so the distance measures the
    repository's own debt. Blocking here is the trap rule 4 was moved off the PR
    gate for (#669): the only change that can clear the debt is the one the
    check refuses.
    """
    module = _load()
    monkeypatch.setattr(module, "MAX_DRIFT", 100)
    failures = _freshness_with(
        module, monkeypatch, base_sha=_SHA_OLD, drift="404", head_on_default=""
    )
    assert failures == []
    assert "clears them" in capsys.readouterr().out


def test_a_forward_bump_fails_when_the_default_branch_is_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Without the default branch ref the exemption cannot be proven, so it fails."""
    module = _load()
    monkeypatch.setattr(module, "MAX_DRIFT", 100)
    failures = _freshness_with(
        module, monkeypatch, base_sha=_SHA_OLD, drift="404", head_on_default="", default_ref=None
    )
    assert len(failures) == 1
    assert "404 commits behind" in failures[0]


_ACTION_YML = """name: mergeCraft
runs:
  using: docker
  image: "docker://ghcr.io/alexhawat/mergecraft@sha256:{digest}"
  entrypoint: "/entrypoint.sh"
"""
_DIGEST_OLD = "a" * 64
_DIGEST_NEW = "b" * 64


def _repo_git(repo: Path, *args: str) -> str:
    """Run git in a scratch repository with a fixed identity."""
    completed = subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
        cwd=repo,
        capture_output=True,
        text=True,
        check=True,
    )
    return completed.stdout.strip()


def _repo_commit(repo: Path, files: dict[str, str], message: str) -> str:
    """Write *files*, commit them, and return the new commit's SHA."""
    for rel_path, text in files.items():
        target = repo / rel_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    _repo_git(repo, "add", "-A")
    _repo_git(repo, "commit", "--no-verify", "-m", message)
    return _repo_git(repo, "rev-parse", "HEAD")


def _backlogged_repo(repo: Path) -> None:
    """Build a ``main`` whose own pin is more than one commit behind its tip.

    Leaves the checkout on a ``test`` branch cut from ``main``'s tip.
    """
    repo.mkdir()
    _repo_git(repo, "init", "-b", "main")
    old_pin = _repo_commit(repo, {"action.yml": _ACTION_YML.format(digest=_DIGEST_OLD)}, "c0")
    _repo_commit(repo, {_WORKFLOW: _workflow_text(old_pin)}, "c1")
    _repo_commit(repo, {"src/mergecraft/a.py": "A = 1\n"}, "c2")
    _repo_commit(repo, {"src/mergecraft/a.py": "A = 2\n"}, "c3")
    _repo_git(repo, "switch", "-c", "test")


def _freshness_in(
    module: ModuleType, monkeypatch: pytest.MonkeyPatch, repo: Path, pin: str
) -> list[str]:
    """Run the freshness rule in *repo* with a bound its backlog exceeds."""
    monkeypatch.setattr(module, "REPO", repo)
    monkeypatch.setattr(module, "DEFAULT_BRANCH", "main")
    monkeypatch.setattr(module, "MAX_DRIFT", 1)
    return cast("list[str]", module._check_freshness(_WORKFLOW, pin))


def test_a_manifest_commit_cut_from_the_default_branch_is_exempt(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    """Manifest and pin reach the default branch in one promotion.

    The manifest commit is not on the default branch yet, but the image it names
    was built from a commit that is, so the distance is still that branch's debt.
    """
    module = _load()
    repo = tmp_path / "repo"
    _backlogged_repo(repo)
    manifest = _repo_commit(
        repo, {"action.yml": _ACTION_YML.format(digest=_DIGEST_NEW)}, "manifest"
    )

    assert _freshness_in(module, monkeypatch, repo, manifest) == []
    out = capsys.readouterr().out
    assert "changes only the image digest" in out
    assert "clears them" in out


def test_a_manifest_commit_that_changes_product_code_is_not_exempt(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    module = _load()
    repo = tmp_path / "repo"
    _backlogged_repo(repo)
    pin = _repo_commit(
        repo,
        {
            "action.yml": _ACTION_YML.format(digest=_DIGEST_NEW),
            "src/mergecraft/a.py": "A = 3\n",
        },
        "manifest plus code",
    )

    failures = _freshness_in(module, monkeypatch, repo, pin)
    assert len(failures) == 1
    assert "commits behind" in failures[0]


def test_a_manifest_commit_that_changes_more_than_the_digest_is_not_exempt(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """``action.yml`` also holds the entrypoint and inputs; only the digest may move."""
    module = _load()
    repo = tmp_path / "repo"
    _backlogged_repo(repo)
    text = _ACTION_YML.format(digest=_DIGEST_NEW).replace("/entrypoint.sh", "/other.sh")
    pin = _repo_commit(repo, {"action.yml": text}, "manifest plus entrypoint")

    failures = _freshness_in(module, monkeypatch, repo, pin)
    assert len(failures) == 1
    assert "commits behind" in failures[0]


def test_a_manifest_commit_that_points_at_another_image_is_not_exempt(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    module = _load()
    repo = tmp_path / "repo"
    _backlogged_repo(repo)
    text = _ACTION_YML.format(digest=_DIGEST_NEW).replace("alexhawat/mergecraft", "other/image")
    pin = _repo_commit(repo, {"action.yml": text}, "another image")

    failures = _freshness_in(module, monkeypatch, repo, pin)
    assert len(failures) == 1
    assert "commits behind" in failures[0]


def test_a_manifest_commit_cut_from_unpromoted_code_is_not_exempt(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Its image would hold code the default branch has not merged."""
    module = _load()
    repo = tmp_path / "repo"
    _backlogged_repo(repo)
    _repo_commit(repo, {"src/mergecraft/a.py": "A = 3\n"}, "not promoted")
    pin = _repo_commit(repo, {"action.yml": _ACTION_YML.format(digest=_DIGEST_NEW)}, "manifest")

    failures = _freshness_in(module, monkeypatch, repo, pin)
    assert len(failures) == 1
    assert "commits behind" in failures[0]


def test_a_merge_commit_is_not_taken_for_a_manifest_commit(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A merge carries whatever its other side held, so it proves nothing by itself."""
    module = _load()
    repo = tmp_path / "repo"
    _backlogged_repo(repo)
    _repo_git(repo, "switch", "-c", "manifest")
    _repo_commit(repo, {"action.yml": _ACTION_YML.format(digest=_DIGEST_NEW)}, "manifest")
    _repo_git(repo, "switch", "test")
    _repo_git(repo, "merge", "--no-ff", "-m", "merge manifest", "manifest")
    pin = _repo_git(repo, "rev-parse", "HEAD")

    failures = _freshness_in(module, monkeypatch, repo, pin)
    assert len(failures) == 1
    assert "commits behind" in failures[0]


def test_a_diverged_default_branch_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    module = _load()
    failures = _freshness_with(
        module,
        monkeypatch,
        base_sha=_SHA_OLD,
        drift="5",
        is_ancestor=None,
    )
    assert len(failures) == 1
    assert "not an ancestor" in failures[0]


def test_an_unfetched_default_branch_skips_rather_than_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A shallow or offline checkout must not fail the guard."""
    module = _load()
    monkeypatch.setattr(module, "_default_branch_workflow", lambda _: None)
    assert module._check_freshness(_WORKFLOW, _SHA_NEW) == []


def test_an_unknown_base_pin_skips_rather_than_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The base pin's commit may be absent from a partial clone."""
    module = _load()
    failures = _freshness_with(
        module,
        monkeypatch,
        base_sha=_SHA_OLD,
        drift="687",
        base_known=None,
    )
    assert failures == []


def test_the_live_workflow_pins_are_self_consistent() -> None:
    """Guards the checked-in workflow itself, offline and without git."""
    module = _load()
    text = (REPO_ROOT / _WORKFLOW).read_text(encoding="utf-8")
    pins = module._pins_in(text)
    assert pins, "expected mergecraft.yml to pin the action by SHA"
    assert module._check_self_consistency(_WORKFLOW, pins) == []


def test_the_pin_check_ci_step_does_not_shallow_fetch_the_default_branch() -> None:
    """The PR gate still needs ``origin/main`` present, or freshness skips.

    ``_check_freshness`` reads the base workflow with ``git show
    origin/main:<path>``; without the ref it prints a skip notice and returns
    clean, so the rung-bump guard silently stops guarding. Staleness moved to
    ``action-pin-staleness.yml`` (#669), which is where a shallow fetch would
    now under-report the lag — asserted separately over there. The
    ``static-checks`` job checks out ``fetch-depth: 0``, so a full fetch costs
    nothing here.
    """
    static_checks = job(load_workflow("ci.yml"), "static-checks")
    steps = [s for s in static_checks["steps"] if "pin freshness" in str(s.get("name", "")).lower()]
    assert len(steps) == 1, f"expected one pin-freshness step, got {len(steps)}"
    run = steps[0]["run"]

    fetches = [line.strip() for line in run.splitlines() if line.strip().startswith("git fetch")]
    assert fetches, f"pin-freshness step no longer fetches the default branch:\n{run}"
    for line in fetches:
        assert "--depth" not in line, f"depth-limited fetch defeats the staleness guard: {line}"
        assert "--shallow-since" not in line, f"shallow fetch defeats the staleness guard: {line}"


def _staleness_with(
    module: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    *,
    product_lag: str | None,
    is_ancestor: str | None = "",
    pin_known: str | None = "",
    ref_exists: str | None = "",
) -> list[str]:
    """Drive ``_check_staleness`` with git responses stubbed."""

    def fake_git(*args: str) -> Any:
        if args[0] == "rev-parse":
            return ref_exists
        if args[0] == "cat-file":
            return pin_known
        if args[0] == "merge-base":
            return is_ancestor
        if args[0] == "rev-list":
            return product_lag
        return ""

    monkeypatch.setattr(module, "_git", fake_git)
    return cast("list[str]", module._check_staleness(_WORKFLOW, _SHA_OLD))


def test_a_pin_far_behind_the_default_tip_is_stale(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = _load()
    monkeypatch.setattr(module, "MAX_PRODUCT_LAG", 5)
    failures = _staleness_with(module, monkeypatch, product_lag="8")
    assert len(failures) == 1
    assert "lags main by 8 commits" in failures[0]


def test_a_pin_within_the_product_lag_bound_passes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = _load()
    monkeypatch.setattr(module, "MAX_PRODUCT_LAG", 5)
    assert _staleness_with(module, monkeypatch, product_lag="2") == []


def test_docs_and_test_commits_do_not_count_as_lag(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """rev-list is scoped to the product tree, so a docs-only gap is zero.

    Counting every commit would make this fire for changes that cannot alter
    what the reviewer does, which an operator has no way to act on.
    """
    module = _load()
    monkeypatch.setattr(module, "MAX_PRODUCT_LAG", 0)
    assert _staleness_with(module, monkeypatch, product_lag="0") == []


def test_a_pin_ahead_of_the_default_branch_is_not_stale(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Bumped here but not yet promoted is the healthy state, not a failure."""
    module = _load()
    assert _staleness_with(module, monkeypatch, product_lag="9", is_ancestor=None) == []


def test_staleness_skips_when_the_default_ref_is_absent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = _load()
    assert _staleness_with(module, monkeypatch, product_lag="9", ref_exists=None) == []


def test_matching_pins_that_both_lag_the_tip_are_still_caught(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Regression for the gap this check exists to close.

    After PR #457 merged, main and pre-0.0.1 pinned the same SHA, so the
    pin-to-pin freshness check reported OK while the reviewer ran none of the
    fixes that had just landed. Equal pins must not imply a current reviewer.
    """
    module = _load()
    monkeypatch.setattr(module, "MAX_DRIFT", 100)
    monkeypatch.setattr(module, "MAX_PRODUCT_LAG", 5)

    # Freshness sees both branches on the same pin and is satisfied.
    monkeypatch.setattr(module, "_default_branch_workflow", lambda _: _workflow_text(_SHA_OLD))
    monkeypatch.setattr(module, "_git", lambda *_a: "")
    assert module._check_freshness(_WORKFLOW, _SHA_OLD) == []

    # Staleness measures against the branch tip and catches it.
    failures = _staleness_with(module, monkeypatch, product_lag="8")
    assert len(failures) == 1


def test_the_pr_scope_omits_the_rule_no_pull_request_can_fix(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Staleness compares main's pin to main's tip and never reads the diff.

    Left on the required PR check it failed every open PR at once over one
    commit of debt on main, while the change that would clear it could not
    merge through the same red check (#669).
    """
    module = _load()
    monkeypatch.setattr(module, "_check_self_consistency", lambda *_a: [])
    monkeypatch.setattr(module, "_check_env_parity", lambda *_a: [])
    monkeypatch.setattr(module, "_check_freshness", lambda *_a: [])
    monkeypatch.setattr(module, "_check_staleness", lambda *_a: ["stale pin"])

    text = _workflow_text(_SHA_NEW)
    pins = module._pins_in(text)

    assert module._rules_for_scope(_WORKFLOW, text, pins, module.PR_SCOPE) == []
    assert module._rules_for_scope(_WORKFLOW, text, pins, module.ALL_SCOPE) == ["stale pin"]


def test_the_pr_scope_still_fails_a_defect_the_branch_owns(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Narrowing the scope must not disarm the rules that are about the diff."""
    module = _load()
    monkeypatch.setattr(module, "_check_freshness", lambda *_a: [])

    text = _workflow_text(_SHA_NEW, _SHA_OLD)
    pins = module._pins_in(text)

    failures = module._rules_for_scope(_WORKFLOW, text, pins, module.PR_SCOPE)
    assert len(failures) == 1
    assert "different Action pins" in failures[0]


def test_the_default_scope_keeps_every_rule() -> None:
    """`make lint` and the cron both want the whole picture; only CI narrows it."""
    module = _load()
    assert module._parse_args([]).scope == module.ALL_SCOPE
    assert module._parse_args(["--scope", "pr"]).scope == module.PR_SCOPE
    assert module._parse_args(["--scope", "all"]).scope == module.ALL_SCOPE


def test_a_green_pr_scope_run_says_where_staleness_is_enforced(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A narrowed gate that does not say what it dropped invites the old bug back."""
    module = _load()
    monkeypatch.setattr(module, "_check_freshness", lambda *_a: [])
    monkeypatch.setattr(module, "_check_staleness", lambda *_a: ["stale pin"])

    assert module.main(["--scope", "pr"]) == 0
    out = capsys.readouterr().out
    assert module.STALENESS_WORKFLOW in out
    assert (REPO_ROOT / module.STALENESS_WORKFLOW).is_file()


def _lag_with(
    module: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    *,
    plain: str,
    merges: str,
    combined: dict[str, str],
) -> int:
    """Drive ``_product_lag`` with canned git output."""
    seen: list[tuple[str, ...]] = []

    def fake_git(*args: str) -> Any:
        seen.append(args)
        if args[0] == "rev-list" and "--count" in args:
            return plain
        if args[0] == "rev-list" and "--merges" in args:
            return merges
        if args[0] == "diff-tree":
            sha = next(
                (a for a in args if len(a) == 40 and all(c in "0123456789abcdef" for c in a)), ""
            )
            return combined.get(sha, "")
        return ""

    monkeypatch.setattr(module, "_git", fake_git)
    lag = cast("int", module._product_lag(_SHA_OLD, "origin/main"))
    counted = [args for args in seen if args and args[0] == "rev-list" and "--count" in args]
    assert counted, "lag never counted commits"
    assert "--no-merges" in counted[0], f"lag still counts plain merges: {counted[0]}"
    return lag


def test_staleness_counts_changes_not_landings(monkeypatch: pytest.MonkeyPatch) -> None:
    """Plain merges must not count toward the lag budget.

    Without ``--no-merges`` a PR touching ``src/mergecraft/`` scored twice — its
    own commit plus the merge that landed it — so the documented budget of 5 was
    really a budget of about 2. Measured on this repo when the ceiling was hit:
    5 raw commits, 3 of them merges, 2 actual changes.
    """
    module = _load()
    merge = "a" * 40
    lag = _lag_with(
        module,
        monkeypatch,
        plain="2",
        merges=merge,
        # Combined diff lists only the commit id: the merge took every file
        # verbatim from one parent, so it resolved nothing.
        combined={merge: merge},
    )
    assert lag == 2


def test_a_merge_that_resolves_product_code_still_counts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Skipping every merge would hide conflict-resolution edits entirely.

    A merge that edits product code while resolving conflicts introduces changes
    present in *neither* parent, so ``--no-merges`` alone would leave the pin
    able to miss them while this gate reported zero lag — the reviewer's finding
    on #690. This repo has a real instance: the #606 resolution adapted the
    orphan sweeper inside the merge commit.
    """
    module = _load()
    merge = "b" * 40
    lag = _lag_with(
        module,
        monkeypatch,
        plain="1",
        merges=merge,
        combined={merge: f"{merge}\nsrc/mergecraft/analyzers/egress.py\n"},
    )
    assert lag == 2, "a conflict-resolution merge was not counted"


def test_several_merges_count_only_the_resolving_ones(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = _load()
    plain_merge, evil_merge = "c" * 40, "d" * 40
    lag = _lag_with(
        module,
        monkeypatch,
        plain="0",
        merges=f"{plain_merge}\n{evil_merge}",
        combined={
            plain_merge: plain_merge,
            evil_merge: f"{evil_merge}\nsrc/mergecraft/main.py\n",
        },
    )
    assert lag == 1


def test_the_combined_diff_command_recurses_and_scopes_to_the_product_tree(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Pin the exact `diff-tree` invocation, per the #690 review.

    `--cc` already reports nested paths — verified directly against this repo's
    own conflict-resolution merge, where `src/mergecraft/analyzers/egress.py`
    (two levels below the pathspec) is listed with and without `-r`. `-r` is
    passed anyway so the recursion is explicit rather than implied, and this
    test fails if either that flag or the pathspec is dropped.
    """
    module = _load()
    merge = "e" * 40
    seen: list[tuple[str, ...]] = []

    def fake_git(*args: str) -> Any:
        seen.append(args)
        return f"{merge}\nsrc/mergecraft/analyzers/egress.py\n"

    monkeypatch.setattr(module, "_git", fake_git)
    assert module._merge_resolves_product_code(merge) is True

    call = next(args for args in seen if args[0] == "diff-tree")
    assert "-r" in call, f"combined diff no longer recurses explicitly: {call}"
    assert "--cc" in call, f"not a combined diff: {call}"
    assert "--name-only" in call, f"expected name-only output: {call}"
    assert call[-1] == module.PRODUCT_PATH, f"pathspec lost: {call}"
    assert merge in call, f"commit not passed: {call}"


def test_a_nested_resolved_path_is_detected(monkeypatch: pytest.MonkeyPatch) -> None:
    """The resolved file sits two levels under the pathspec, as in the real case."""
    module = _load()
    merge = "f" * 40
    monkeypatch.setattr(
        module,
        "_git",
        lambda *_a: f"{merge}\nsrc/mergecraft/analyzers/egress.py\n",
    )
    assert module._merge_resolves_product_code(merge) is True
