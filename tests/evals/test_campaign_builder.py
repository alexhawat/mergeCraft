"""Candidate selection and case building on invented repositories."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from collections import Counter
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from evals.adjudication_pair import compare_labels, freeze_receipt, pin_receipt
from evals.campaign_builder import (
    SelectionRules,
    _main,
    build_campaign,
    exclude_case,
    write_manifest,
)
from evals.campaign_selection import GitHub, SelectionError, select_repository, write_context
from evals.repeated_detection import _load_campaign, context_sha256

START = datetime(2026, 1, 10, 12, tzinfo=UTC)
MODELS = ["anthropic/pinned-a", "openai/pinned-b"]


class FakeRepository:
    """A git repository plus the pull-request records GitHub would hold for it."""

    def __init__(self, root: Path, name: str, suffix: str = "py") -> None:
        self.path = root / name.replace("/", "-")
        self.path.mkdir(parents=True)
        self.name = name
        self.suffix = suffix
        self.pulls: list[dict[str, Any]] = []
        self.licences: dict[str, str] = {}
        self.when = START
        self._git("init", "-q", "-b", "main")
        self.commit({"LICENSE": "MIT\n", "README.md": "read me\n"}, "start")

    def _git(self, *args: str) -> str:
        stamp = self.when.isoformat()
        env = {
            "PATH": os.environ["PATH"],
            "HOME": str(self.path),
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_AUTHOR_DATE": stamp,
            "GIT_COMMITTER_DATE": stamp,
        }
        for role in ("AUTHOR", "COMMITTER"):
            env |= {f"GIT_{role}_NAME": "someone", f"GIT_{role}_EMAIL": "someone@example.org"}
        return subprocess.run(
            ["git", *args], cwd=self.path, env=env, check=True, capture_output=True, text=True
        ).stdout.strip()

    def commit(self, files: dict[str, str | None], message: str) -> str:
        self.when += timedelta(hours=1)
        for path, text in files.items():
            target = self.path / path
            if text is None:
                target.unlink()
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8")
        self._git("add", "-A")
        self._git("commit", "-q", "-m", message)
        return self._git("rev-parse", "HEAD")

    def pull(
        self,
        *commits: dict[str, str | None],
        how: str = "squash",
        body: str = "",
        bug_opened: datetime | None = None,
        label: str = "bug",
    ) -> int:
        """Merge one pull request the way ``how`` says and record it."""
        number = len(self.pulls) + 1
        base = self._git("rev-parse", "HEAD")
        if how == "merge":
            self._git("switch", "-q", "-c", f"topic-{number}")
        head = [self.commit(files, f"change {number}\n\n{body}") for files in commits][-1]
        if how == "merge":
            self._git("switch", "-q", "main")
            self.when += timedelta(hours=1)
            self._git("merge", "-q", "--no-ff", "-m", f"merge {number}", f"topic-{number}")
            head = self._git("rev-parse", "HEAD")
        rows = [row.split("\t") for row in self._git("diff", "--numstat", base, head).splitlines()]
        counts = [(int(a), int(d)) for a, d, _ in rows if a != "-"]
        issue = {
            "createdAt": bug_opened.isoformat() if bug_opened else "",
            "issueType": None,
            "labels": {"nodes": [{"name": label}]},
        }
        self.pulls.append(
            {
                "number": number,
                "url": f"https://github.com/{self.name}/pull/{number}",
                "body": body,
                "mergedAt": self.when.isoformat().replace("+00:00", "Z"),
                "additions": sum(added for added, _ in counts),
                "deletions": sum(deleted for _, deleted in counts),
                "changedFiles": len(rows),
                "commits": {"totalCount": len(commits)},
                "mergeCommit": {"oid": head},
                "closingIssuesReferences": {"nodes": [issue] if bug_opened else []},
            }
        )
        return number

    def body(self, tag: str, lines: int = 6) -> str:
        return "".join(f"{tag}_{line} = {line}\n" for line in range(lines))

    def later(self, days: int = 400) -> None:
        """Let the repair window pass."""
        self.when += timedelta(days=days)
        self.commit({"README.md": f"read me again {days}\n"}, "later")


class FakeGitHub(GitHub):
    """Answers from invented repositories."""

    def __init__(self, *repositories: FakeRepository) -> None:
        self.known = {repository.name: repository for repository in repositories}

    def repository(self, name: str) -> dict[str, Any]:
        return {"full_name": name, "private": False, "default_branch": "main"}

    def licence(self, name: str, ref: str) -> tuple[str, str]:
        return self.known[name].licences.get(ref, "MIT"), "LICENSE"

    def merged_pulls(self, name: str, start: date, end: date) -> list[dict[str, Any]]:
        return [
            row
            for row in self.known[name].pulls
            if start <= datetime.fromisoformat(row["mergedAt"].replace("Z", "+00:00")).date() <= end
        ]


def _select(repository: FakeRepository, tmp_path: Path, **changes: Any) -> dict[str, Any]:
    clones = tmp_path / "clones"
    clones.mkdir(exist_ok=True)
    options: dict[str, Any] = {
        "merged_from": START.date(),
        "merged_to": START.date() + timedelta(days=60),
        "caps": {"clean": 50, "defective": 50},
        "max_context_bytes": 100_000,
    }
    selection = select_repository(
        repository.name,
        github=FakeGitHub(repository),
        clones=clones,
        clone_url=str(repository.path),
        **(options | changes),
    )
    found: dict[str, Any] = {
        name: {
            int(c.pull_url.rsplit("/", 1)[1]): c
            for c in selection.candidates
            if c.case_class == name
        }
        for name in ("clean", "defective")
    }
    return found | {"skipped": selection.skipped, "selection": selection}


@pytest.fixture
def repository(tmp_path: Path) -> FakeRepository:
    return FakeRepository(tmp_path, "example-org/one")


@pytest.mark.parametrize("how", ["squash", "rebase", "merge"])
def test_an_untouched_pull_request_is_clean_however_it_landed(
    repository: FakeRepository, tmp_path: Path, how: str
) -> None:
    commits: list[dict[str, str | None]] = [{"a.py": repository.body("a")}]
    if how != "squash":
        commits.append({"b.py": repository.body("b")})
    base = repository._git("rev-parse", "HEAD")
    number = repository.pull(*commits, how=how)
    repository.later()

    found = _select(repository, tmp_path)

    assert list(found["clean"]) == [number]
    assert not found["defective"]
    candidate = found["clean"][number]
    assert candidate.base_sha == base
    assert candidate.language == "Python"
    patch = candidate.patch(tmp_path / "clones" / candidate.clone_name).decode()
    assert patch.count("diff --git ") == len(commits)


@pytest.mark.parametrize("how", ["squash", "rebase", "merge"])
def test_a_bug_fix_that_replaces_its_lines_makes_a_pull_request_defective(
    repository: FakeRepository, tmp_path: Path, how: str
) -> None:
    commits: list[dict[str, str | None]] = [{"a.py": repository.body("a")}]
    if how != "squash":
        commits.append({"b.py": repository.body("b")})
    culprit = repository.pull(*commits, how=how)
    other = repository.pull({"other.py": repository.body("other")})
    fixed = repository.body("a").replace("a_3 = 3", "a_3 = 4")
    repository.pull({"a.py": fixed}, bug_opened=repository.when)
    fix = repository.pulls[-1]["mergeCommit"]["oid"]
    repository.later()

    found = _select(repository, tmp_path)

    assert list(found["defective"]) == [culprit]
    assert found["defective"][culprit].fix_sha == fix
    assert list(found["clean"]) == [other]


@pytest.mark.parametrize("how", ["squash", "merge"])
def test_a_landed_change_that_differs_from_githubs_record_is_skipped(
    repository: FakeRepository, tmp_path: Path, how: str
) -> None:
    repository.pull({"a.py": repository.body("a", 500)}, how=how)
    repository.pulls[-1]["additions"] = 100
    repository.later()

    assert _select(repository, tmp_path)["skipped"] == {"not on the default branch as recorded": 1}


def test_a_fix_that_mostly_replaces_other_lines_does_not_blame_a_pull_request(
    repository: FakeRepository, tmp_path: Path
) -> None:
    culprit = repository.pull({"a.py": repository.body("a", 9)})
    typo = repository.body("a", 9).replace("a_0 = 0", "a_zero = 0")
    bystander = repository.pull({"a.py": typo, "b.py": repository.body("b")})
    fixed = "".join(f"new_{line} = 1\n" for line in range(3)) + "".join(
        f"a_{line} = {line}\n" for line in range(3, 9)
    )
    repository.pull({"a.py": fixed}, bug_opened=repository.when + timedelta(minutes=1))
    repository.later()

    found = _select(repository, tmp_path)

    assert list(found["defective"]) == [culprit]
    assert bystander not in found["clean"], "its line did change later"


def test_moving_a_release_note_does_not_spoil_a_clean_pull_request(
    repository: FakeRepository, tmp_path: Path
) -> None:
    number = repository.pull({"a.py": repository.body("a"), "changes/1.md": "Added a.\n"})
    repository.commit({"changes/1.md": None, "NEWS.md": "Added a.\n"}, "release")
    repository.later()

    assert list(_select(repository, tmp_path)["clean"]) == [number]


def test_a_change_without_a_recorded_bug_makes_a_pull_request_neither(
    repository: FakeRepository, tmp_path: Path
) -> None:
    repository.pull({"a.py": repository.body("a")})
    repository.pull({"b.py": repository.body("b")})
    repository.pull({"c.py": repository.body("c")})
    # Not a bug, a bug reported before the change, and a line inserted between its
    # lines. These changes are too small to be candidates; they act on the first three.
    repository.pull(
        {"a.py": repository.body("a").replace("= 3", "= 4")},
        bug_opened=repository.when,
        label="enhancement",
    )
    repository.pull({"b.py": repository.body("b").replace("= 3", "= 4")}, bug_opened=START)
    repository.pull({"c.py": repository.body("c").replace("c_3", "extra = 1\nc_3")})
    repository.later()

    found = _select(repository, tmp_path)

    assert not found["clean"]
    assert not found["defective"]
    assert found["skipped"] == {"changed later, no recorded bug": 3, "size": 3}


@pytest.mark.parametrize("how", ["pull request", "commit"])
def test_a_reverted_pull_request_is_defective(
    repository: FakeRepository, tmp_path: Path, how: str
) -> None:
    number = repository.pull({"a.py": repository.body("a")})
    landed = repository.pulls[-1]["mergeCommit"]["oid"]
    if how == "commit":
        fix = repository.commit({"a.py": None}, f"Undo it\n\nThis reverts commit {landed}.")
    else:
        repository.pull({"a.py": None}, body=f"Reverts {repository.name}#{number}")
        fix = repository.pulls[-1]["mergeCommit"]["oid"]
    repository.later()

    found = _select(repository, tmp_path)

    assert found["defective"][number].fix_sha == fix
    assert not found["clean"]


def test_a_repair_after_the_window_does_not_count(
    repository: FakeRepository, tmp_path: Path
) -> None:
    number = repository.pull({"a.py": repository.body("a")})
    repository.later(181)
    repository.pull({"a.py": repository.body("z")}, bug_opened=repository.when)

    found = _select(repository, tmp_path)

    assert list(found["clean"]) == [number]
    assert not found["defective"]


@pytest.mark.parametrize(
    ("files", "reason"),
    [
        ({"docs/guide.md": "words\n" * 6}, "no source code"),
        ({"uv.lock": "pin\n" * 6}, "no source code"),
        ({"vendor/lib.py": "x = 1\n" * 6}, "no source code"),
        ({"api_pb2.py": "x = 1\n" * 6}, "no source code"),
        (
            {"a.py": "x = 1\n" * 6, ".env.example": "A=1\n"},
            "changes a link, submodule or dotenv file",
        ),
        ({"a.py": "x = 1\n" * 6, "logo.png": "\0\0"}, "changes a binary file"),
        ({"a.py": "x = 1\n" * 4}, "size"),
        ({"a.py": "x = 1\n" * 401}, "size"),
        ({f"m{n}.py": "x = 1\n" for n in range(11)}, "size"),
    ],
)
def test_changes_outside_the_protocol_are_skipped(
    repository: FakeRepository, tmp_path: Path, files: dict[str, str | None], reason: str
) -> None:
    repository.pull(files)
    repository.later()

    found = _select(repository, tmp_path)

    assert not found["clean"]
    assert found["skipped"] == {reason: 1}


def test_the_licence_is_read_at_the_pinned_commit(
    repository: FakeRepository, tmp_path: Path
) -> None:
    repository.licences[repository._git("rev-parse", "HEAD")] = "GPL-3.0"
    repository.pull({"a.py": repository.body("a")})
    repository.commit({"LICENSE": "changed\n"}, "relicense")
    number = repository.pull({"b.py": repository.body("b")})
    base = repository._git("rev-parse", "HEAD~1")
    repository.later()

    found = _select(repository, tmp_path)

    assert list(found["clean"]) == [number]
    assert found["skipped"] == {"licence not allowed": 1}
    assert found["clean"][number].licence_url == (
        f"https://github.com/{repository.name}/blob/{base}/LICENSE"
    )


def test_a_repository_that_uses_mergecraft_or_is_too_large_gives_nothing(
    repository: FakeRepository, tmp_path: Path
) -> None:
    repository.pull({"a.py": repository.body("a")})
    repository.commit({".mergecraft/config.yaml": "{}\n"}, "adopt")
    repository.pull({"b.py": repository.body("b")})
    repository.later()

    assert _select(repository, tmp_path)["skipped"] == {"repository uses mergeCraft": 1}
    assert _select(repository, tmp_path, max_context_bytes=5)["skipped"] == {
        "files too large": 1,
        "repository uses mergeCraft": 1,
    }


def test_the_cap_and_a_second_run_choose_the_same_candidates(
    repository: FakeRepository, tmp_path: Path
) -> None:
    for number in range(8):
        repository.pull({f"m{number}.py": repository.body(f"m{number}")})
    repository.later()

    first = _select(repository, tmp_path, caps={"clean": 3, "defective": 3})
    second = _select(repository, tmp_path, caps={"clean": 3, "defective": 3})

    assert len(first["clean"]) == 3
    assert first["selection"] == second["selection"]
    assert set(first["clean"]) < set(_select(repository, tmp_path)["clean"])


def test_a_context_leaves_out_links_and_dotenv_files_and_keeps_bytes(
    repository: FakeRepository, tmp_path: Path
) -> None:
    (repository.path / "link").symlink_to("/etc/hosts")
    (repository.path / "data.bin").write_bytes(b"\r\n\0\xff")
    script = repository.path / "tool.sh"
    script.write_text("echo\n", encoding="utf-8")
    script.chmod(0o755)
    commit = repository.commit(
        {".gitattributes": "* export-ignore\n", "sub/.env.test": "A=1\n"}, "odd files"
    )

    write_context(repository.path / ".git", commit, tmp_path / "repo")

    files = {p.relative_to(tmp_path / "repo").as_posix() for p in (tmp_path / "repo").rglob("*")}
    assert files == {".gitattributes", "LICENSE", "README.md", "data.bin", "tool.sh"}
    assert (tmp_path / "repo/data.bin").read_bytes() == b"\r\n\0\xff"
    assert os.access(tmp_path / "repo/tool.sh", os.X_OK)
    assert context_sha256(tmp_path / "repo")


def test_a_private_or_renamed_repository_is_refused(
    repository: FakeRepository, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        FakeGitHub, "repository", lambda _self, _name: {"full_name": "new/name", "private": False}
    )
    with pytest.raises(SelectionError, match="not a public repository of exactly that name"):
        _select(repository, tmp_path)


def test_a_search_above_githubs_limit_is_split_by_date(monkeypatch: pytest.MonkeyPatch) -> None:
    searches: list[str] = []

    def request(_self: GitHub, *args: str) -> Any:
        search = next(arg for arg in args if arg.startswith("search="))
        searches.append(search)
        whole = "2026-01-01..2026-01-04" in search
        page = {
            "issueCount": 1500 if whole else 1,
            "pageInfo": {"hasNextPage": False, "endCursor": None},
            "nodes": [{"number": len(searches)}],
        }
        return {"data": {"search": page}}

    monkeypatch.setattr(GitHub, "request", request)
    found = GitHub().merged_pulls("a/b", date(2026, 1, 1), date(2026, 1, 4))

    assert [row["number"] for row in found] == [2, 3]
    assert [text.split("merged:")[1].split(" ")[0] for text in searches[1:]] == [
        "2026-01-01..2026-01-02",
        "2026-01-03..2026-01-04",
    ]


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"repositories": ["alexhawat/mergeCraft"]}, "mergeCraft has reviewed this repository"),
        ({"repositories": ["a/b", "A/b"]}, "listed twice"),
        ({"repositories": ["https://github.com/a/b"]}, "owner/name"),
        ({"merged_from": "2026-05-01"}, "merged_from is after merged_to"),
    ],
)
def test_unusable_rules_are_refused(change: dict[str, Any], message: str) -> None:
    rules = {
        "campaign_id": "c",
        "repositories": ["a/b"],
        "merged_from": "2026-01-01",
        "merged_to": "2026-02-01",
    }
    with pytest.raises(ValueError, match=message):
        SelectionRules.model_validate(rules | change)


@pytest.fixture(scope="module")
def world(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, list[FakeRepository]]:
    """Ten repositories with two clean and two defective pull requests each."""
    root = tmp_path_factory.mktemp("world")
    repositories = []
    for index, suffix in enumerate(["py", "go", "rs", "ts", "rb"] * 2):
        repository = FakeRepository(root, f"example-org/repo{index}", suffix)
        for number in range(2):
            bad = f"bad{number}.{suffix}"
            repository.pull({f"good{number}.{suffix}": repository.body(f"good{number}")})
            repository.pull({bad: repository.body("bad")})
            fixed = repository.body("bad").replace("= 3", "= 4")
            repository.pull({bad: fixed}, bug_opened=repository.when + timedelta(minutes=1))
        repository.later()
        repositories.append(repository)
    return root, repositories


@pytest.fixture(autouse=True)
def _small_populations(monkeypatch: pytest.MonkeyPatch) -> None:
    """Draw 10 of 20 here; the real floor of 60 only makes the invented world larger."""
    for module in ("evals.campaign_builder", "mergecraft.evals.campaign"):
        monkeypatch.setattr(f"{module}.MIN_SAMPLE_POPULATION", 20)


def test_the_repository_cap_holds_for_the_real_campaign_size() -> None:
    rules = SelectionRules(
        campaign_id="c",
        repositories=["a/b"],
        merged_from=date(2026, 1, 1),
        merged_to=date(2026, 2, 1),
    )
    assert rules.repository_cap("clean") == 8, "a quarter of the 33 left after the exclusions"
    assert rules.population_floor("clean") == 72
    more = rules.model_copy(update={"defective_cases": 48})
    assert (more.repository_cap("defective"), more.population_floor("defective")) == (11, 96)
    assert (more.repository_cap("clean"), more.population_floor("clean")) == (8, 72)


@pytest.fixture(scope="module")
def built(
    world: tuple[Path, list[FakeRepository]], tmp_path_factory: pytest.TempPathFactory
) -> Path:
    """One built and labelled campaign, copied by the tests that change it."""
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr("evals.campaign_builder.MIN_SAMPLE_POPULATION", 20)
        return _build(world, tmp_path_factory.mktemp("built"))


@pytest.fixture
def inputs(built: Path, tmp_path: Path) -> Path:
    return Path(shutil.copytree(built, tmp_path / "inputs"))


def _build(world: tuple[Path, list[FakeRepository]], tmp_path: Path, **changes: Any) -> Path:
    root, repositories = world
    rules = tmp_path / "rules.json"
    rules.write_text(
        json.dumps(
            {
                "campaign_id": "invented-1",
                "repositories": [repository.name for repository in repositories],
                "merged_from": str(START.date()),
                "merged_to": str(START.date() + timedelta(days=60)),
                "clean_cases": 10,
                "defective_cases": 10,
            }
            | changes
        ),
        encoding="utf-8",
    )
    paths = {repository.name: str(repository.path) for repository in repositories}
    build_campaign(
        rules,
        tmp_path / "inputs",
        root / "clones",
        github=FakeGitHub(*repositories),
        clone_url=paths.__getitem__,
        today=date(2027, 6, 1),
    )
    return tmp_path / "inputs"


def _entries(root: Path) -> dict[str, dict[str, Any]]:
    rows = json.loads((root / "cases.json").read_text(encoding="utf-8"))["cases"]
    return {row["case_id"]: row["provenance"] for row in rows}


def _label(root: Path) -> None:
    """Two raters agree on every case; both call one mined-clean case defective."""
    entries = _entries(root)
    flipped = next(case for case, row in sorted(entries.items()) if row["class"] == "clean")
    cases = {}
    for case_id, row in entries.items():
        patch = (root / "cases" / case_id / "task.patch").read_text(encoding="utf-8")
        path = patch.split("\n+++ b/", 1)[1].split("\n", 1)[0]
        bad = row["class"] == "defective" or case_id == flipped
        cases[case_id] = {
            "class": "defective" if bad else "clean",
            "locations": [f"{path}:4"] if bad else [],
        }
    for rater in ("reviewer-a", "reviewer-b"):
        path = root / "labels" / f"{rater}.json"
        path.parent.mkdir(exist_ok=True)
        path.write_text(
            json.dumps({"rater": rater, "labeled_at": "2027-06-01T00:00:00Z", "cases": cases}),
            encoding="utf-8",
        )


def _resolve(root: Path) -> None:
    labels = [root / "labels" / f"reviewer-{name}.json" for name in "ab"]
    resolution, _ = compare_labels(labels[0], labels[1], slack=3)
    (root / "resolution.json").write_text(json.dumps(resolution), encoding="utf-8")


def _manifest(root: Path, **changes: Any) -> dict[str, int]:
    options: dict[str, Any] = {
        "models": MODELS,
        "review_budget_usd": 0.5,
        "ceiling_usd": 200.0,
        "timeout_seconds": 600,
        "token_limit": 100_000,
    }
    return write_manifest(root, **(options | changes))


def test_built_cases_become_a_campaign_the_runner_accepts(inputs: Path) -> None:
    root = inputs
    entries = _entries(root)
    assert sorted(entries) == [f"case-{number:03d}" for number in range(1, 21)]
    assert Counter(row["class"] for row in entries.values()) == {"clean": 10, "defective": 10}
    first_half = {row["class"] for case, row in entries.items() if case <= "case-010"}
    assert first_half == {"clean", "defective"}, "the case order must not reveal the class"
    sheet = (root / "sheet.md").read_text(encoding="utf-8")
    assert "commit/" not in sheet, "the sheet must not name a fixing commit"
    assert sheet.count("defective") == 1, "only the instructions name the classes"

    _label(root)
    left_out = next(case for case, row in sorted(entries.items()) if row["class"] == "defective")
    exclude_case(root, left_out, "labelling-impossible: the raters could not agree")
    assert left_out not in (root / "sheet.md").read_text(encoding="utf-8")
    _resolve(root)
    assert _manifest(root) == {"clean": 9, "defective": 10}

    labels = [root / "labels" / f"reviewer-{name}.json" for name in "ab"]
    receipt = root / "receipts" / "labels.json"
    freeze_receipt(
        manifest_path=root / "manifest.json",
        cases_path=root / "cases.json",
        labels_a=labels[0],
        labels_b=labels[1],
        resolution_path=root / "resolution.json",
        output_path=receipt,
        slack=3,
    )
    pin_receipt(root / "manifest.json", root / "protocol.json", receipt)
    campaign = _load_campaign(root / "protocol.json")

    assert len(campaign.cases) == 19
    assert left_out not in {case.case_id for case in campaign.cases}
    with pytest.raises(ValueError, match="no case may be left out any more"):
        exclude_case(root, campaign.cases[0].case_id, "unavailable")


def test_the_same_rules_build_the_same_cases(  # honesty: allow text-only the written files are the contract
    world: tuple[Path, list[FakeRepository]], inputs: Path, tmp_path: Path
) -> None:
    (tmp_path / "again").mkdir()
    second = _build(world, tmp_path / "again")

    def contents(root: Path) -> dict[str, bytes]:
        return {
            path.relative_to(root).as_posix(): path.read_bytes()
            for path in root.rglob("*")
            if path.is_file()
        }

    assert contents(inputs) == contents(second)
    with pytest.raises(ValueError, match="a campaign is drawn once"):
        _build(world, tmp_path)


def test_a_build_refuses_a_short_population_or_a_recent_window(
    world: tuple[Path, list[FakeRepository]], tmp_path: Path
) -> None:
    with pytest.raises(ValueError, match="too few candidates to draw from"):
        _build((world[0], world[1][:5]), tmp_path)
    with pytest.raises(ValueError, match="must end at least 180 days ago"):
        _build(world, tmp_path, merged_to="2027-05-01")
    assert not (tmp_path / "inputs").exists()


def _refusal(capsys: pytest.CaptureFixture[str], *argv: str) -> str:
    """Run the command line, which must refuse, and return what it says."""
    capsys.readouterr()
    assert _main(list(argv)) == 1
    return capsys.readouterr().err


def test_exclusions_need_an_allowed_reason_and_stay_within_the_limit(  # honesty: allow text-only runs the command line
    inputs: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = str(inputs)
    clean = [case for case, row in sorted(_entries(inputs).items()) if row["class"] == "clean"]
    message = _refusal(capsys, "exclude", root, clean[0], "too hard for the reviewer")
    assert "the reason must start with" in message

    assert _main(["exclude", root, clean[0], "unavailable"]) == 0
    assert _entries(inputs)[clean[0]]["excluded_reason"] == "unavailable"
    assert not (inputs / "cases" / clean[0]).exists()

    message = _refusal(capsys, "exclude", root, clean[1], "unavailable")
    assert message == (
        f"campaign builder refused: {clean[1]} may not be left out: "
        "its draw has no exclusion left\n"
    ), "naming the class or the size of its draw would unblind a rater"
    message = _refusal(capsys, "exclude", root, clean[0], "unavailable")
    assert "is not a case of this campaign" in message


def _manifest_args(root: Path, ceiling: str) -> list[str]:
    models = [part for model in MODELS for part in ("--model", model)]
    return [
        "manifest",
        str(root),
        *models,
        "--review-budget-usd",
        "0.5",
        "--ceiling-usd",
        ceiling,
    ]


@pytest.mark.parametrize(
    ("final", "message"),
    [
        (None, "has no settled label"),
        ({"class": "defective", "locations": []}, "needs locations"),
        ({"class": "clean", "locations": ["a.py:1"]}, "needs locations"),
        ({"class": "defective", "locations": ["a.py"]}, "is not path:line"),
        ({"class": "defective", "locations": ["elsewhere.py:1"]}, "not a file this pull request"),
    ],
)
def test_the_manifest_refuses_an_unusable_label(  # honesty: allow text-only runs the command line
    inputs: Path, capsys: pytest.CaptureFixture[str], final: Any, message: str
) -> None:
    _label(inputs)
    _resolve(inputs)
    resolution = json.loads((inputs / "resolution.json").read_text(encoding="utf-8"))
    resolution["cases"]["case-001"]["final"] = final
    (inputs / "resolution.json").write_text(json.dumps(resolution), encoding="utf-8")

    assert message in _refusal(capsys, *_manifest_args(inputs, "200"))
    assert not (inputs / "manifest.json").exists()


def test_the_manifest_refuses_a_ceiling_below_the_reservation(  # honesty: allow text-only runs the command line
    inputs: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _label(inputs)
    _resolve(inputs)
    message = _refusal(capsys, *_manifest_args(inputs, "59"))
    assert "120 reviews at $0.50 reserve $60.00" in message

    # The runbook names the inputs by a relative path.
    monkeypatch.chdir(inputs.parent)
    assert _main(_manifest_args(Path(inputs.name), "60")) == 0
    assert "below the release bar of 30" in capsys.readouterr().err
