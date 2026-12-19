"""Promotion credit: which changed files a promotion's own reviews vouch for.

Each case is a real git history: a release branch ``main``, an integration branch
``test``, and pull requests merged into it. Only a clean two-parent merge of a head with
a trusted, passing approval stamped for ``test`` vouches. Everything else either
withholds the paths it touched or yields no credit at all.
"""

from __future__ import annotations

import subprocess
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, cast

import pytest

from mergecraft.classify.reapproval import ReviewStamp
from mergecraft.config.settings import PromotionCreditSettings, RepoSettings
from mergecraft.review import promotion_credit
from mergecraft.review.promotion_credit import PromotionCredit, evaluate_promotion_credit

if TYPE_CHECKING:
    from pathlib import Path

    from mergecraft.scm.protocol import ScmProvider

APP = "mergecraft-reviewer"
SHARED = "".join(f"line {n}\n" for n in range(40))


@dataclass
class _Listing:
    items: list[dict[str, Any]]
    incomplete: bool = False


@dataclass
class _Checks:
    """Answers only the check-run read the evaluation makes."""

    rows: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    incomplete: bool = False
    error: Exception | None = None

    async def list_check_runs_for_ref(self, owner: str, repo: str, ref: str, **_: Any) -> _Listing:
        if self.error is not None:
            raise self.error
        return _Listing(self.rows.get(ref, []), self.incomplete)

    def approve(
        self,
        sha: str,
        pull: int,
        *,
        branch: str = "test",
        conclusion: str = "success",
        app: str = APP,
        stamped: bool = True,
    ) -> None:
        stamp = ReviewStamp(pull_number=pull, base_ref=branch, policy_digest="a" * 64)
        rows = self.rows.setdefault(sha, [])
        rows.append(
            {
                "id": len(rows) + 1,
                "name": "mergecraft-approval",
                "head_sha": sha,
                "status": "completed",
                "conclusion": conclusion,
                "app": {"slug": app},
                "details_url": f"https://example.test/runs/{pull}",
                "output": {"summary": "\n".join(stamp.lines()) if stamped else "approved"},
            }
        )


def _credit(
    pulls: tuple[int, ...], credited: set[str], withheld: frozenset[str] | set[str] = frozenset()
) -> Any:
    return PromotionCredit(
        pulls=pulls, credited_paths=frozenset(credited), withheld_paths=frozenset(withheld)
    )


class Promotion:
    """A ``main``/``test`` repository plus the approvals on its pull request heads."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.checks = _Checks()
        self.git("init", "-b", "main")
        self.git("config", "user.email", "test@example.com")
        self.git("config", "user.name", "Test")
        self.git("config", "commit.gpgsign", "false")
        self.commit({"shared.py": SHARED})
        self.git("checkout", "-b", "test")

    def git(self, *args: str) -> str:
        done = subprocess.run(
            ["git", *args], cwd=self.root, check=True, capture_output=True, text=True
        )
        return done.stdout.strip()

    def commit(self, files: dict[str, str]) -> str:
        for name, text in files.items():
            (self.root / name).write_text(text, encoding="utf-8")
        self.git("add", "-A")
        self.git("commit", "-m", "change")
        return self.git("rev-parse", "HEAD")

    def branch(self, name: str, files: dict[str, str], *, start: str = "test") -> str:
        self.git("checkout", "-b", name, start)
        sha = self.commit(files)
        self.git("checkout", "test")
        return sha

    def merge(self, name: str) -> None:
        self.git("merge", "--no-ff", "-m", f"merge {name}", name)

    def start_conflicting_merge(self, name: str) -> None:
        done = subprocess.run(
            ["git", "merge", "--no-ff", name], cwd=self.root, check=False, capture_output=True
        )
        assert done.returncode == 1, "the merge was expected to conflict"

    def reviewed(self, pull: int, files: dict[str, str]) -> str:
        sha = self.branch(f"pr-{pull}", files)
        self.checks.approve(sha, pull)
        self.merge(f"pr-{pull}")
        return sha

    async def credit(self, **overrides: Any) -> PromotionCredit | None:
        config = {
            "enabled": True,
            "headBranches": ["test"],
            "trustedCheckApps": [APP],
            **overrides.pop("config", {}),
        }
        options: dict[str, Any] = {
            "cwd": str(self.root),
            "base": "main",
            "head": self.git("rev-parse", "test"),
            "head_ref": "test",
            "same_repo": True,
            "operator_owned": True,
            **overrides,
        }
        return await evaluate_promotion_credit(
            cast("ScmProvider", self.checks),
            "acme",
            "demo",
            config=PromotionCreditSettings.model_validate(config),
            **options,
        )


@pytest.fixture
def promotion(tmp_path: Path) -> Promotion:
    return Promotion(tmp_path)


async def test_clean_merges_of_approved_heads_are_credited(promotion: Promotion) -> None:
    promotion.reviewed(1, {"one.py": "a = 1\n"})
    promotion.reviewed(2, {"two.py": "b = 2\n"})

    credit = await promotion.credit()

    assert credit is not None
    assert credit == _credit((1, 2), {"one.py", "two.py"})
    assert credit.covers("one.py")


async def test_merging_the_release_branch_back_needs_no_approval(promotion: Promotion) -> None:
    promotion.reviewed(1, {"one.py": "a = 1\n"})
    promotion.git("checkout", "main")
    promotion.commit({"release.py": "v = 1\n"})
    promotion.git("checkout", "test")
    promotion.merge("main")

    credit = await promotion.credit()

    assert credit == _credit((1,), {"one.py", "release.py"})


async def test_a_direct_push_withholds_the_paths_it_touched(promotion: Promotion) -> None:
    promotion.reviewed(1, {"one.py": "a = 1\n", "both.py": "x = 1\n"})
    promotion.commit({"pushed.py": "p = 1\n", "both.py": "x = 2\n"})

    credit = await promotion.credit()

    assert credit is not None
    assert credit.withheld_paths == {"pushed.py", "both.py"}
    assert credit.covers("one.py")


async def test_an_edit_hidden_in_a_merge_commit_is_withheld(promotion: Promotion) -> None:
    promotion.reviewed(1, {"one.py": "a = 1\n"})
    sha = promotion.branch("pr-2", {"two.py": "b = 2\n"})
    promotion.checks.approve(sha, 2)
    promotion.git("merge", "--no-ff", "--no-commit", "pr-2")
    promotion.commit({"two.py": "b = 'not what was reviewed'\n"})

    credit = await promotion.credit()

    assert credit == _credit((1,), {"one.py"}, {"two.py"})


async def test_a_hand_resolved_conflict_is_withheld(promotion: Promotion) -> None:
    sha = promotion.branch("pr-2", {"shared.py": SHARED.replace("line 5\n", "theirs\n")})
    promotion.checks.approve(sha, 2)
    promotion.reviewed(1, {"shared.py": SHARED.replace("line 5\n", "ours\n")})
    promotion.start_conflicting_merge("pr-2")
    promotion.commit({"shared.py": SHARED.replace("line 5\n", "resolved\n")})

    credit = await promotion.credit()

    assert credit == _credit((1,), set(), {"shared.py"})


@pytest.mark.parametrize(
    "check",
    [
        {"conclusion": "failure"},
        {"conclusion": "neutral"},
        {"app": "github-actions"},
        {"app": "someone-else"},
        {"branch": "dep_test"},
        {"stamped": False},
        None,
    ],
)
async def test_a_head_without_a_trusted_pass_for_this_branch_is_withheld(
    promotion: Promotion, check: dict[str, Any] | None
) -> None:
    promotion.reviewed(1, {"one.py": "a = 1\n"})
    sha = promotion.branch("pr-2", {"two.py": "b = 2\n"})
    if check is not None:
        promotion.checks.approve(sha, 2, **check)
    promotion.merge("pr-2")

    credit = await promotion.credit()

    assert credit == _credit((1,), {"one.py"}, {"two.py"})


async def test_the_newest_approval_check_decides(promotion: Promotion) -> None:
    promotion.reviewed(1, {"one.py": "a = 1\n"})
    sha = promotion.reviewed(2, {"two.py": "b = 2\n"})
    promotion.checks.approve(sha, 2, conclusion="failure")

    credit = await promotion.credit()

    assert credit == _credit((1,), {"one.py"}, {"two.py"})


async def test_commits_added_after_the_approved_head_are_withheld(promotion: Promotion) -> None:
    promotion.reviewed(1, {"one.py": "a = 1\n"})
    promotion.checks.approve(promotion.branch("pr-2", {"two.py": "b = 2\n"}), 2)
    promotion.git("checkout", "pr-2")
    promotion.commit({"late.py": "c = 3\n"})
    promotion.git("checkout", "test")
    promotion.merge("pr-2")

    credit = await promotion.credit()

    assert credit is not None
    assert credit.withheld_paths == {"two.py", "late.py"}


async def test_unreviewed_content_moved_by_a_reviewed_rename_earns_nothing(
    promotion: Promotion,
) -> None:
    promotion.git("checkout", "-b", "pr-1", "test")
    promotion.git("mv", "shared.py", "renamed.py")
    promotion.checks.approve(promotion.commit({}), 1)
    promotion.git("checkout", "test")
    promotion.commit({"shared.py": SHARED.replace("line 5\n", "unreviewed\n")})
    promotion.merge("pr-1")

    assert "unreviewed" in promotion.git("show", "test:renamed.py")
    assert await promotion.credit() is None


@pytest.mark.parametrize(
    "overrides",
    [
        {"config": {"enabled": False}},
        {"config": {"headBranches": []}},
        {"config": {"trustedCheckApps": []}},
        {"config": {"trustedCheckApps": ["github-actions"]}},
        {"head_ref": "feature"},
        {"same_repo": False},
        {"operator_owned": False},
        {"base": "no-such-ref"},
        {"base": "test"},
    ],
)
async def test_outside_its_scope_nothing_is_credited(
    promotion: Promotion, overrides: dict[str, Any]
) -> None:
    promotion.reviewed(1, {"one.py": "a = 1\n"})

    assert await promotion.credit() is not None
    assert await promotion.credit(**overrides) is None


async def test_unreadable_approvals_earn_nothing(promotion: Promotion) -> None:
    promotion.reviewed(1, {"one.py": "a = 1\n"})

    promotion.checks.incomplete = True
    assert await promotion.credit() is None

    promotion.checks.incomplete = False
    promotion.checks.error = RuntimeError("API down")
    assert await promotion.credit() is None


async def test_a_shallow_clone_earns_nothing(promotion: Promotion, tmp_path: Path) -> None:
    promotion.reviewed(1, {"one.py": "a = 1\n"})
    clone = tmp_path / "shallow"
    promotion.git(
        "clone", "--depth=1", "--no-single-branch", f"file://{promotion.root}", str(clone)
    )

    assert await promotion.credit(cwd=str(clone), base="origin/main") is None


async def test_more_merges_than_the_cap_earn_nothing(
    promotion: Promotion, monkeypatch: pytest.MonkeyPatch
) -> None:
    promotion.reviewed(1, {"one.py": "a = 1\n"})
    promotion.reviewed(2, {"two.py": "b = 2\n"})
    monkeypatch.setattr(promotion_credit, "_MAX_STEPS", 1)

    assert await promotion.credit() is None


def test_the_setting_is_off_by_default() -> None:
    config = RepoSettings().review.promotion_credit

    assert config.enabled is False
    assert config.head_branches == []
    assert config.trusted_check_apps == []
