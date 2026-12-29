"""Private campaign preflight on invented changes and local histories."""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from evals.campaign_builder import exclude_case
from evals.campaign_preflight import validate_patch
from evals.campaign_selection import (
    CLASSES,
    REPAIR_DAYS,
    Candidate,
    GitHub,
    RepositorySelection,
    SelectionError,
)
from tests.evals.test_campaign_builder import START, FakeRepository, _select

from evals import campaign_preflight as cp


def change(old: str, new: str) -> str:
    return f"diff --git a/{old} b/{new}\n--- a/{old}\n+++ b/{new}\n@@ -1 +1 @@\n-x\n+y\n"


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("x.rb", "x.rb"),
        ("old.kt", "new.java"),
        ("test.c", "test.c"),
        ("x.sh", "x.sh"),
        ("x.js", "x.xyz"),
        ("x.ts", "x.rb"),
    ],
)
def test_any_outside_code_disqualifies_the_whole_patch(old: str, new: str) -> None:
    with pytest.raises(ValueError, match=r"outside|uncertain"):
        validate_patch(change("test.py", "test.py") + change(old, new))


def test_both_sides_count_and_ties_are_alphabetical() -> None:
    assert validate_patch(change("x.js", "x.ts") + change("README.md", "README.md")) == "JavaScript"
    assert validate_patch(change("x.rs", "x.rs") + change("x.go", "x.go")) == "Go"
    with pytest.raises(ValueError, match="source"):
        validate_patch(change("README.md", "README.md"))
    with pytest.raises(ValueError, match="outside"):
        validate_patch(
            change("x.java", "x.java")
            + "diff --git a/old.kt b/old.kt\n--- a/old.kt\n+++ /dev/null\n@@ -1 +0,0 @@\n-x\n"
        )


def test_pagination_must_finish(monkeypatch: pytest.MonkeyPatch) -> None:
    page = {"issueCount": 2, "nodes": [{"number": 1}], "pageInfo": {"hasNextPage": False}}
    monkeypatch.setattr(GitHub, "request", lambda *args: {"data": {"search": page}})
    with pytest.raises(SelectionError, match="incomplete"):
        GitHub().merged_pulls("org/repo", START.date(), START.date())


def test_caps_count_only_eligible_changes(tmp_path: Path) -> None:
    repo = FakeRepository(tmp_path, "org/repo")
    for number in range(5):
        repo.pull({f"{number}.py": repo.body("x"), f"{number}.rb": "bad\n"})
    good = repo.pull({"ok.py": repo.body("ok")})
    reverted = repo.pull({"a.py": repo.body("a")})
    repo.pull({"a.py": None}, body=f"Reverts #{reverted}")
    fixed = repo.pull({"b.py": repo.body("before")})
    repo.pull({"b.py": repo.body("after")}, bug_opened=repo.when + timedelta(minutes=1))
    repo.later()
    result = _select(
        repo,
        tmp_path,
        caps={"clean": 1, "defective": 2},
        language_policy=validate_patch,
        merged_to=START.date(),
    )
    assert set(result["defective"]) == {reverted, fixed}
    assert set(result["clean"]) == {good}


class Projects(GitHub):
    def repository(self, name: str) -> dict[str, Any]:
        return {
            "full_name": name,
            "private": False,
            "archived": False,
            "disabled": False,
            "default_branch": "main",
        }

    def request(self, *args: str) -> Any:
        return {"sha": "a" * 40}

    def licence(self, name: str, ref: str) -> tuple[str, str]:
        return ("GPL" if name.endswith("/copyleft") else "MIT", "LICENSE")


def _config(root: Path, names: list[str]) -> None:
    (root / "preflight.json").write_text(
        json.dumps(
            {
                "campaign_id": "synthetic",
                "repositories": [*names, "org/copyleft", "org/prior", "org/unknown"],
                "merged_from": "2020-01-01",
                "merged_to": "2020-02-01",
                "clear": [*names, "org/prior", "org/copyleft"],
                "reviewed": ["ORG/prior"],
                "excluded": [],
            }
        )
    )


def _population(name: str, **options: Any) -> RepositorySelection:
    index = int(name.split("/")[-1])
    candidates = []
    for kind in CLASSES:
        for i in range(options["caps"][kind]):
            number = i + 1 + (0 if kind == "clean" else 10)
            candidates.append(
                Candidate(
                    name,
                    f"https://github.com/{name}/pull/{number}",
                    kind,
                    f"{number:040x}",
                    f"{number + 50:040x}",
                    f"{number + 100:040x}" if kind == "defective" else None,
                    "MIT",
                    f"https://github.com/{name}/blob/main/LICENSE",
                    "Rust"
                    if index in (9, 10) and number == 3
                    else cp.LANGUAGES[min(2, index // 3)],
                )
            )
    return RepositorySelection(
        name, "main", "a" * 40, options["merged_from"], options["merged_to"], {}, candidates
    )


def _patch(candidate: Candidate, clone: Path) -> bytes:
    suffix = ["py", "js", "ts", "rs"][cp.LANGUAGES.index(candidate.language)]
    return change("f." + suffix, "f." + suffix).encode()


def _context(clone: Path, base: str, out: Path) -> None:
    out.mkdir(parents=True)
    (out / "LICENSE").write_text("MIT")


def test_probe_shortfalls_and_incomplete_search_block_approval(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    names = [f"org/{n}" for n in range(8)]
    _config(tmp_path, names)
    monkeypatch.setattr(cp, "select_repository", _population)
    proposal = cp.probe(tmp_path, github=Projects())
    assert "missing 8 clean" in proposal["shortages"]
    assert "fewer than four languages" in proposal["shortages"]
    assert proposal["skipped"]["org/unknown"] == "unknown prior exposure"
    assert proposal["skipped"]["org/copyleft"] == "unknown or ineligible licence"
    assert proposal["skipped"]["org/prior"] == "excluded or previously reviewed"
    with pytest.raises(ValueError, match="incomplete"):
        cp.draw(tmp_path, proposal["digest"])
    _config(tmp_path, [*names, "org/8", "org/9", "org/10"])

    def incomplete(name: str, **options: Any) -> RepositorySelection:
        if name == "org/10":
            raise SelectionError("incomplete GitHub pagination")
        return _population(name, **options)

    monkeypatch.setattr(cp, "select_repository", incomplete)
    proposal = cp.probe(tmp_path, github=Projects())
    assert proposal["shortages"] == ["incomplete probes"]
    assert not (tmp_path / "inputs").exists()


def test_single_draw_recovers_after_rename_and_checks_replay(  # honesty: allow text-only runs draw and verifies its on-disk recovery receipt
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _config(tmp_path, [f"org/{n}" for n in range(12)])
    monkeypatch.setattr(cp, "select_repository", _population)
    monkeypatch.setattr(Candidate, "patch", _patch)
    monkeypatch.setattr("evals.campaign_builder.write_context", _context)
    proposal = cp.probe(tmp_path, github=Projects())
    assert proposal["ready"]
    assert len(proposal["rules"]["repositories"]) == 10
    digest = proposal["digest"]
    monkeypatch.setattr(cp, "select_repository", lambda *a, **kw: pytest.fail("repeated probe"))
    assert cp.probe(tmp_path, github=Projects())["digest"] == digest
    with pytest.raises(ValueError, match="G1"):
        cp.draw(tmp_path, "")
    original = Path.rename

    def crash(path: Path, target: Path) -> Path:
        result = original(path, target)
        if path.name == "staged":
            raise InterruptedError
        return result

    with monkeypatch.context() as patch:
        patch.setattr(Path, "rename", crash)
        with pytest.raises(InterruptedError):
            cp.draw(tmp_path, digest)
    monkeypatch.setattr(cp, "write_draw", lambda *a: pytest.fail("redrew"))
    with ThreadPoolExecutor(max_workers=2) as threads:
        first, second = threads.map(lambda _: cp.draw(tmp_path, digest), range(2))
    assert first == second == cp.verify_draw(tmp_path)
    capsys.readouterr()
    assert cp._main([str(tmp_path), "--draw", digest]) == 0
    assert json.loads(capsys.readouterr().out) == {"sheet_sha256": first}
    assert cp._main([str(tmp_path), "--verify"]) == 0
    assert json.loads(capsys.readouterr().out) == {"sheet_sha256": first}
    assert cp._main([str(tmp_path), "--draw", "wrong"]) == 2
    with monkeypatch.context() as patch:
        patch.setitem(cp.POLICY, "version", "changed")
        with pytest.raises(ValueError, match="G1"):
            cp.verify_draw(tmp_path)
    exclude_case(tmp_path / "inputs", "case-001", "unavailable")
    assert cp.verify_draw(tmp_path) == first
    coverage = json.loads((tmp_path / "preflight/coverage.json").read_text())
    assert sum(sum(row.values()) for row in coverage["retained"].values()) == 83
    assert coverage["drawn"]["defective"]["Java"] == 0
    assert coverage["eligible"]["clean"]["Rust"] == 1
    assert coverage["drawn"]["clean"]["Rust"] == 0
    (tmp_path / "inputs/cases/case-002/task.patch").write_text(change("x.rb", "x.rb"))
    with pytest.raises(ValueError, match="outside"):
        cp.verify_draw(tmp_path)


def test_discovery_does_not_infer_clearance_from_repo_language(  # honesty: allow text-only exercises the probe with a simulated GitHub client
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _config(tmp_path, ["org/0"])
    path = tmp_path / "preflight.json"
    path.write_text(json.dumps(json.loads(path.read_text()) | {"discover": True}))

    class Search(Projects):
        def request(self, *args: str) -> Any:
            if args[0] == "search/repositories":
                return {"incomplete_results": False, "items": [{"full_name": "org/other"}]}
            return super().request(*args)

    monkeypatch.setattr(cp, "select_repository", _population)
    proposal = cp.probe(tmp_path, github=Search())
    assert proposal["skipped"]["org/other"] == "unknown prior exposure"
    assert len(proposal["probes"]) == 1


def test_incomplete_last_day_never_probed(  # honesty: allow text-only runs preflight and verifies no proposal was written
    tmp_path: Path,
) -> None:
    _config(tmp_path, ["org/0"])
    config = tmp_path / "preflight.json"
    today = datetime.now(UTC).date()
    config.write_text(
        json.dumps(
            json.loads(config.read_bytes())
            | {"merged_to": str(today - timedelta(days=REPAIR_DAYS))}
        )
    )
    with pytest.raises(ValueError, match="incomplete repair window"):
        cp.probe(tmp_path, github=Projects())
    assert not (tmp_path / "preflight/proposal.json").exists()


def test_root_must_be_private_and_separate(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="separate"):
        cp.probe(Path(cp.__file__).resolve().parents[1], github=Projects())
    tmp_path.chmod(0o755)
    with pytest.raises(ValueError, match="private"):
        cp.probe(tmp_path, github=Projects())
    assert not (tmp_path / "preflight").exists()


@pytest.mark.parametrize("sealed", [True, False])
def test_interrupted_staging_cannot_substitute_context(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sealed: bool
) -> None:
    _config(tmp_path, [f"org/{n}" for n in range(12)])
    monkeypatch.setattr(cp, "select_repository", _population)
    monkeypatch.setattr(Candidate, "patch", _patch)
    monkeypatch.setattr("evals.campaign_builder.write_context", _context)
    digest = cp.probe(tmp_path, github=Projects())["digest"]
    rename = Path.rename
    staged = tmp_path / "preflight/staged"

    def interrupt(path: Path, target: Path) -> Path:
        if sealed and path == staged:
            raise InterruptedError
        result = rename(path, target)
        if not sealed and target == staged:
            raise InterruptedError
        return result

    with monkeypatch.context() as patch:
        patch.setattr(Path, "rename", interrupt)
        with pytest.raises(InterruptedError):
            cp.draw(tmp_path, digest)
    monkeypatch.setattr(cp, "write_draw", lambda *a: pytest.fail("redrew"))
    licence = staged / "cases/case-001/repo/LICENSE"
    licence.write_text("changed")
    with pytest.raises(ValueError, match="staged"):
        cp.draw(tmp_path, digest)
    assert not (tmp_path / "inputs").exists()
    licence.write_text("MIT")
    extra = staged / "cases/case-001/unexpected.txt"
    extra.write_text("unexpected")
    with pytest.raises(ValueError, match="staged"):
        cp.draw(tmp_path, digest)
    assert not (tmp_path / "inputs").exists()
    extra.unlink()
    assert cp.draw(tmp_path, digest) == cp.verify_draw(tmp_path)
    (tmp_path / "inputs/cases/case-001/unexpected.json").write_text("{}")
    with pytest.raises(ValueError, match="staged"):
        cp.verify_draw(tmp_path)


def test_missing_license_does_not_block_eligible_repositories(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Client(Projects):
        def licence(self, name: str, ref: str) -> tuple[str, str]:
            return GitHub.licence(self, name, ref)

        def request(self, *args: str) -> Any:
            if "/license?" in args[0]:
                if "org/copyleft/" in args[0]:
                    raise SelectionError("GitHub refused: Not Found (HTTP 404)")
                if "org/denied/" in args[0]:
                    raise SelectionError("GitHub refused: forbidden (HTTP 403)")
                return {"license": {"spdx_id": "MIT"}, "path": "LICENSE"}
            return super().request(*args)

    _config(tmp_path, [f"org/{n}" for n in range(12)])
    monkeypatch.setattr(cp, "select_repository", _population)
    proposal = cp.probe(tmp_path, github=Client())
    assert proposal["ready"]
    assert proposal["skipped"]["org/copyleft"] == "unknown or ineligible licence"
    with pytest.raises(SelectionError, match="403"):
        Client().licence("org/denied", "a" * 40)


def test_missing_historical_license_excludes_only_that_candidate(tmp_path: Path) -> None:
    repo = FakeRepository(tmp_path, "org/repo")
    repo.licences[repo._git("rev-parse", "HEAD")] = ""
    repo.pull({"a.py": repo.body("a")})
    repo.commit({"LICENSE": "changed\n"}, "relicense")
    good = repo.pull({"b.py": repo.body("b")})
    repo.later()
    result = _select(repo, tmp_path, language_policy=validate_patch)
    assert list(result["clean"]) == [good]
    assert result["skipped"] == {"licence not allowed": 1}


def test_reverts_and_clean_changes_need_no_linked_issue(tmp_path: Path) -> None:
    repo = FakeRepository(tmp_path, "org/repo")
    good = repo.pull({"good.py": repo.body("good")})
    reverted = repo.pull({"bad.py": repo.body("bad")})
    repo.pull({"bad.py": None}, body=f"Reverts #{reverted}")
    repo.later()
    result = _select(repo, tmp_path, language_policy=validate_patch)
    assert set(result["clean"]) == {good}
    assert set(result["defective"]) == {reverted}
