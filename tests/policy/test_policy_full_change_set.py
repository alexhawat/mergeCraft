"""Policy rules judge every path the pull request changes, not only the review diff.

The review diff is filtered twice before the reviewer sees it: the default ignore
globs drop lockfiles and minified bundles, and the diff-line budget drops whole
files from a large change. ``_evaluate_run_policy`` read its change set from that
filtered file, so a rule scoped to a lockfile or a bundle could never fire.

These tests drive the production path: a real repository, ``checkout_pr_tool``
with the default ignore matcher active, then ``ensure_policy_evaluated``. They
are red until the run path records and evaluates the checkout's complete
pre-filter change set.
"""

from __future__ import annotations

import subprocess
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from mergecraft.config.settings import ReviewSettings
from mergecraft.mcp.tool_state import init_tool_state, primary_repo_state
from mergecraft.review_policy.ignore_paths import build_review_ignore
from tests.mcp.test_checkout_degraded_diff import (
    _checkout,
    _ctx_for,
    _git,
    _StubGitHub,
)
from tests.support.policy_fixtures import rule, write_policy

if TYPE_CHECKING:
    from _pytest.monkeypatch import MonkeyPatch

_LOCK_RULE_ID = "deps-need-security-review"
_BUNDLE_RULE_ID = "static-bundle"

_RULES = [
    rule(
        _LOCK_RULE_ID,
        scope={"path": "**/*.lock"},
        evidence_required=["security-review"],
    ),
    rule(_BUNDLE_RULE_ID, scope={"path": "web/static/**"}),
]


def _write_files(root: Path, files: dict[str, str]) -> None:
    for relative, content in files.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")


def _pr_repo(
    tmp_path: Path,
    *,
    base_files: dict[str, str],
    head_files: dict[str, str],
    rules: list[dict[str, Any]] | None = _RULES,
    rename: tuple[str, str] | None = None,
) -> Path:
    """A real repository whose pull request is ``feature`` against ``base``."""
    origin = tmp_path / "origin.git"
    work = tmp_path / "work"
    work.mkdir()
    _git(work, "init")
    _git(work, "config", "user.email", "test@example.com")
    _git(work, "config", "user.name", "Test")
    _git(work, "config", "commit.gpgsign", "false")
    _write_files(work, base_files)
    if rules is not None:
        write_policy(work, rules=rules)
    _git(work, "add", ".")
    _git(work, "commit", "-m", "base")
    _git(work, "branch", "-M", "base")
    _git(work, "checkout", "-b", "feature")
    if rename is not None:
        _git(work, "mv", rename[0], rename[1])
    _write_files(work, head_files)
    _git(work, "add", ".")
    _git(work, "commit", "-m", "feature")
    _git(work, "clone", "--bare", str(work), str(origin))
    _git(work, "push", str(origin), "feature:refs/pull/1/head")
    clone = tmp_path / "clone"
    _git(tmp_path, "clone", str(origin), str(clone))
    return clone


def _ctx_with_default_ignore(repo: Path, tmp_path: Path, github: Any = None) -> Any:
    """The context an Action run gets: the default ignore matcher is active."""
    ctx = _ctx_for(repo, github or _StubGitHub(), tmp_path)
    ctx.tool_state.review_ignore = build_review_ignore(
        input_value=None, review=ReviewSettings(), source="test"
    )
    return ctx


def _git_diff(repo: Path) -> str:
    return subprocess.run(
        ["git", "diff", "--merge-base", "origin/base", "HEAD"],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    ).stdout


def _diff_text(path: str) -> str:
    """Read a materialized diff without blocking an async test's event loop."""
    return Path(path).read_text(encoding="utf-8")


def _rule_ids(rows: list[Any]) -> list[str]:
    return [str(getattr(row, "rule_id", "")) for row in rows]


def _lockfile_pr(tmp_path: Path) -> Path:
    return _pr_repo(
        tmp_path,
        base_files={
            "README.md": "base\n",
            "src/app.py": "VALUE = 1\n",
            "poetry.lock": "# lock v1\n",
            "web/static/app.min.js": "var a=1;\n",
        },
        head_files={
            "src/app.py": "VALUE = 2\n",
            "poetry.lock": "# lock v2\n",
            "web/static/app.min.js": "var a=2;\n",
        },
    )


@pytest.mark.asyncio
async def test_rule_on_ignored_lockfile_fires(tmp_path: Path) -> None:
    """A rule scoped to ``**/*.lock`` fires although the lockfile left the review diff."""
    from mergecraft.policy.review import ensure_policy_evaluated

    repo = _lockfile_pr(tmp_path)
    ctx = _ctx_with_default_ignore(repo, tmp_path)

    is_error, payload = await _checkout(ctx)
    assert is_error is False
    assert isinstance(payload, dict)
    assert "poetry.lock" not in _diff_text(payload["diffPath"])

    rows = ensure_policy_evaluated(ctx)

    assert _LOCK_RULE_ID in _rule_ids(rows)


@pytest.mark.asyncio
async def test_rule_on_minified_bundle_fires(tmp_path: Path) -> None:
    """A rule scoped to ``web/static/**`` fires although the bundle left the review diff."""
    from mergecraft.policy.review import ensure_policy_evaluated

    repo = _lockfile_pr(tmp_path)
    ctx = _ctx_with_default_ignore(repo, tmp_path)

    is_error, payload = await _checkout(ctx)
    assert is_error is False
    assert isinstance(payload, dict)
    assert "app.min.js" not in _diff_text(payload["diffPath"])

    rows = ensure_policy_evaluated(ctx)

    assert _BUNDLE_RULE_ID in _rule_ids(rows)


@pytest.mark.asyncio
async def test_budget_dropped_file_is_evaluated(tmp_path: Path) -> None:
    """A file the diff-line budget drops from ``diffPath`` still triggers its rule."""
    from mergecraft.policy.review import ensure_policy_evaluated
    from mergecraft.utils.run_bounds import BudgetTracker, resolve_run_bounds

    repo = _pr_repo(
        tmp_path,
        base_files={
            "README.md": "base\n",
            "src/app.py": "VALUE = 1\n",
            "src/big.py": "OLD = 0\n",
        },
        head_files={
            "src/app.py": "VALUE = 2\n",
            "src/big.py": "".join(f"BIG_{index} = {index}\n" for index in range(60)),
        },
        rules=[rule("big-file-owner", scope={"path": "src/big.py"})],
    )
    ctx = _ctx_with_default_ignore(repo, tmp_path)
    ctx.budget_tracker = BudgetTracker(bounds=replace(resolve_run_bounds(), max_diff_lines=20))

    is_error, payload = await _checkout(ctx)
    assert is_error is False
    assert isinstance(payload, dict)
    delivered = _diff_text(payload["diffPath"])
    assert "src/big.py" not in delivered, delivered
    assert "src/app.py" in delivered

    rows = ensure_policy_evaluated(ctx)

    assert "big-file-owner" in _rule_ids(rows)


@pytest.mark.asyncio
async def test_rename_source_is_evaluated(tmp_path: Path) -> None:
    """A lockfile rename dropped from the review diff still triggers a rule on its source."""
    from mergecraft.policy.review import ensure_policy_evaluated

    repo = _pr_repo(
        tmp_path,
        base_files={
            "README.md": "base\n",
            "src/app.py": "VALUE = 1\n",
            "infra/uv.lock": "# lock v1\n",
        },
        head_files={"src/app.py": "VALUE = 2\n"},
        rules=[rule("lockfile-owner", scope={"path": "infra/uv.lock"})],
        rename=("infra/uv.lock", "infra/poetry.lock"),
    )
    ctx = _ctx_with_default_ignore(repo, tmp_path)

    is_error, payload = await _checkout(ctx)
    assert is_error is False
    assert isinstance(payload, dict)
    delivered = _diff_text(payload["diffPath"])
    assert "infra/uv.lock" not in delivered
    assert "infra/poetry.lock" not in delivered
    assert payload["ignoredPaths"] == ["infra/poetry.lock"]

    rows = ensure_policy_evaluated(ctx)

    assert "lockfile-owner" in _rule_ids(rows)


@pytest.mark.asyncio
async def test_files_api_branch_records_full_list(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    """When the fetch fails and the files API supplies the diff, policy still sees every file."""
    from mergecraft.mcp import checkout as checkout_module
    from mergecraft.policy.review import ensure_policy_evaluated

    repo = _lockfile_pr(tmp_path)
    pages = {
        1: [
            {
                "filename": "src/app.py",
                "additions": 1,
                "deletions": 1,
                "patch": "@@ -1 +1 @@\n-VALUE = 1\n+VALUE = 2\n",
            },
            {
                "filename": "poetry.lock",
                "additions": 1,
                "deletions": 1,
                "patch": "@@ -1 +1 @@\n-# lock v1\n+# lock v2\n",
            },
            {
                "filename": "web/static/app.min.js",
                "additions": 1,
                "deletions": 1,
                "patch": "@@ -1 +1 @@\n-var a=1;\n+var a=2;\n",
            },
        ]
    }
    monkeypatch.setattr(
        checkout_module,
        "_fetch_head_with_retry",
        lambda **_kwargs: (False, "fatal: could not read from remote repository"),
    )
    ctx = _ctx_with_default_ignore(repo, tmp_path, _StubGitHub(pages=pages))

    is_error, payload = await _checkout(ctx)
    assert is_error is False
    assert isinstance(payload, dict)
    assert payload["ignoredPaths"] == ["poetry.lock", "web/static/app.min.js"]

    rows = ensure_policy_evaluated(ctx)

    ids = _rule_ids(rows)
    assert _LOCK_RULE_ID in ids
    assert _BUNDLE_RULE_ID in ids


def test_offline_fallback_unions_ignored_and_unreviewable(tmp_path: Path) -> None:
    """Without a recorded list, the run unions the review diff, ignored and unreviewable paths."""
    from mergecraft.policy.review import ensure_policy_evaluated
    from tests.support.tool_context import make_tool_context

    repo = _pr_repo(
        tmp_path,
        base_files={"README.md": "base\n", "src/app.py": "VALUE = 1\n"},
        head_files={"src/app.py": "VALUE = 2\n"},
    )
    diff_path = tmp_path / "pr-1.diff"
    diff_path.write_text(_git_diff(repo), encoding="utf-8")
    state = init_tool_state(owner="acme", name="demo", dir=str(repo))
    primary = primary_repo_state(state)
    primary.diff_path = str(diff_path)
    state.ignored_review_paths = ["poetry.lock"]
    state.coverage.unreviewable_paths = ["web/static/app.min.js"]
    ctx = make_tool_context(repo, trust_tier="trusted", tool_state=state)
    ctx.tool_state.diff_coverage_nudge_sent = True

    rows = ensure_policy_evaluated(ctx)

    ids = _rule_ids(rows)
    assert _LOCK_RULE_ID in ids
    assert _BUNDLE_RULE_ID in ids


@pytest.mark.asyncio
async def test_review_diff_unchanged(tmp_path: Path) -> None:
    """The review diff and the ignored list keep exactly the bytes they had before."""
    repo = _lockfile_pr(tmp_path)
    ctx = _ctx_with_default_ignore(repo, tmp_path)

    is_error, payload = await _checkout(ctx)
    assert is_error is False
    assert isinstance(payload, dict)

    full = _git_diff(repo)
    preamble, *sections = full.split("diff --git ")
    kept = [section for section in sections if section.split("\n", 1)[0].endswith(" b/src/app.py")]
    expected = preamble + "".join(f"diff --git {section}" for section in kept)
    assert _diff_text(payload["diffPath"]) == expected
    assert payload["ignoredPaths"] == ["poetry.lock", "web/static/app.min.js"]
    assert ctx.tool_state.ignored_review_paths == ["poetry.lock", "web/static/app.min.js"]


def test_an_unreadable_policy_with_an_unreadable_diff_still_reports(tmp_path: Path) -> None:
    """A policy tree that exists but cannot be loaded fails closed even with no readable diff."""
    from mergecraft.policy.review import ensure_policy_evaluated
    from tests.policy.test_review_run_path import _pad_rules_beyond_the_read_cap
    from tests.support.tool_context import make_tool_context

    repo = _pr_repo(
        tmp_path,
        base_files={"README.md": "base\n", "src/app.py": "VALUE = 1\n"},
        head_files={"src/app.py": "VALUE = 2\n"},
        rules=[rule("app-owner", scope={"path": "src/app.py"})],
    )
    _pad_rules_beyond_the_read_cap(repo)
    state = init_tool_state(owner="acme", name="demo", dir=str(repo))
    primary_repo_state(state).diff_path = str(tmp_path / "missing.diff")
    ctx = make_tool_context(repo, trust_tier="trusted", tool_state=state)
    ctx.tool_state.diff_coverage_nudge_sent = True

    rows = ensure_policy_evaluated(ctx)

    assert [str(row.rule_id) for row in rows] == ["policy.unevaluated"]
    assert rows[0].severity == "Major"


@pytest.mark.asyncio
async def test_no_policy_tree_no_rows(tmp_path: Path) -> None:
    """A repository without a policy tree records no policy row, whatever it changes."""
    from mergecraft.policy.review import ensure_policy_evaluated

    repo = _pr_repo(
        tmp_path,
        base_files={
            "README.md": "base\n",
            "src/app.py": "VALUE = 1\n",
            "poetry.lock": "# lock v1\n",
        },
        head_files={"src/app.py": "VALUE = 2\n", "poetry.lock": "# lock v2\n"},
        rules=None,
    )
    ctx = _ctx_with_default_ignore(repo, tmp_path)

    is_error, _payload = await _checkout(ctx)
    assert is_error is False

    assert ensure_policy_evaluated(ctx) == []
