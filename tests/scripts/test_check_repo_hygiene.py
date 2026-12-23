"""``scripts/check_repo_hygiene.py`` enforces the repository-hygiene rules.

The check is the repository-wide guard for orphan documents, duplicate tracked
``SKILL.md`` files, process artefacts that must stay untracked, and unexpectedly
large tracked files. Each case is exercised on a synthetic git tree, and the
real checkout must pass once the cleanup waves have landed.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import pytest
from tests.ci.workflow_support import REPO_ROOT, job, load_workflow
from tests.docs.support import load_script_module

_SCRIPT = REPO_ROOT / "scripts" / "check_repo_hygiene.py"


def _module() -> Any:
    return load_script_module(_SCRIPT)


def _git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", *args],
        cwd=repo,
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout.strip()


def _write(repo: Path, relative: str, content: str | bytes) -> None:
    path = repo / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(content, bytes):
        path.write_bytes(content)
    else:
        path.write_text(content, encoding="utf-8")


def _repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.name", "Test")
    _git(repo, "config", "user.email", "test@example.com")
    # The default glob exemptions name these loaders; they must exist even in a
    # synthetic tree so exemption validation itself is not what fails the case.
    _write(repo, "src/mergecraft/evals/store.py", "# eval bank loader\n")
    _write(repo, "src/mergecraft/cli/opencode_cmd.py", "# opencode installer\n")
    return repo


def _commit(repo: Path, message: str = "commit") -> None:
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", message)


def _run(module: Any, repo: Path, capsys: pytest.CaptureFixture[str]) -> tuple[int, str]:
    code = module.main(["--root", str(repo)])
    captured = capsys.readouterr()
    return code, captured.out + captured.err


def test_hygiene_check_runs_for_docs_only_prs() -> None:
    steps = job(load_workflow("ci.yml"), "static-checks")["steps"]
    docs_only = [
        step
        for step in steps
        if step.get("run") == "make hygiene-check"
        and "needs.changes.outputs.code != 'true'" in str(step.get("if", ""))
        and "needs.changes.outputs.image_only != 'true'" in str(step.get("if", ""))
    ]
    assert docs_only, "the docs-only static path must run make hygiene-check"


def test_repository_passes_hygiene_check() -> None:
    module = _module()
    assert module.main([]) == 0


def test_an_unreferenced_markdown_file_is_an_orphan(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = _repo(tmp_path)
    _write(repo, "README.md", "# Synthetic\n")
    _write(repo, "notes/orphan.md", "# Nobody mentions this file\n")
    _commit(repo)

    code, output = _run(_module(), repo, capsys)

    assert code != 0
    assert "notes/orphan.md" in output
    assert "orphan" in output.lower()


def test_a_markdown_file_referenced_by_another_tracked_file_is_not_an_orphan(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = _repo(tmp_path)
    _write(repo, "README.md", "See notes/guide.md for the guide.\n")
    _write(repo, "notes/guide.md", "# Guide\n")
    _commit(repo)

    code, output = _run(_module(), repo, capsys)

    assert code == 0, output


def test_location_exempt_file_without_a_reason_fails(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = _module()
    repo = _repo(tmp_path)
    _write(repo, "README.md", "# Synthetic\n")
    _write(repo, ".github/ISSUE_TEMPLATE/bug.md", "# Bug\n")
    _commit(repo)

    code, output = _run(module, repo, capsys)
    assert code == 0, output

    monkeypatch.setattr(
        module,
        "EXEMPTIONS",
        (module.Exemption(pattern=".github/ISSUE_TEMPLATE/*", reason="", loader=None),),
    )
    code, output = _run(module, repo, capsys)
    assert code != 0
    assert "reason" in output.lower()


def test_exemption_with_a_missing_loader_fails(tmp_path: Path) -> None:
    module = _module()
    repo = _repo(tmp_path)
    errors = module.validate_exemptions(
        [
            module.Exemption(
                pattern="data/**/*.md",
                reason="loaded by a script that is not present",
                loader="src/mergecraft/does_not_exist.py",
            )
        ],
        repo,
    )
    assert errors
    assert any("loader" in error.lower() for error in errors)


def test_exemption_with_a_reason_and_existing_loader_passes(tmp_path: Path) -> None:
    module = _module()
    repo = _repo(tmp_path)
    assert (
        module.validate_exemptions(
            [
                module.Exemption(
                    pattern="evals/cases/**/*.md",
                    reason="eval bank store loads cases by glob",
                    loader="src/mergecraft/evals/store.py",
                )
            ],
            repo,
        )
        == []
    )


def test_two_byte_identical_skill_files_fail(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = _repo(tmp_path)
    body = "---\nname: mergecraft\n---\n\nsame skill\n"
    _write(repo, "skills/a/mergecraft/SKILL.md", body)
    _write(repo, "skills/b/mergecraft/SKILL.md", body)
    _write(
        repo,
        "README.md",
        "skills/a/mergecraft/SKILL.md and skills/b/mergecraft/SKILL.md\n",
    )
    _commit(repo)

    code, output = _run(_module(), repo, capsys)

    assert code != 0
    assert "identical" in output.lower() or "duplicate" in output.lower()
    assert "skills/a/mergecraft/SKILL.md" in output
    assert "skills/b/mergecraft/SKILL.md" in output


def test_distinct_skill_files_pass(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    repo = _repo(tmp_path)
    _write(repo, "skills/a/mergecraft/SKILL.md", "---\nname: a\n---\none\n")
    _write(repo, "skills/b/mergecraft/SKILL.md", "---\nname: b\n---\ntwo\n")
    _write(
        repo,
        "README.md",
        "skills/a/mergecraft/SKILL.md and skills/b/mergecraft/SKILL.md\n",
    )
    _commit(repo)

    code, output = _run(_module(), repo, capsys)

    assert code == 0, output


@pytest.mark.parametrize(
    "forbidden",
    [".test_durations", "llms-full.txt", "docs/dev/x.md", "docs/plans/y.md"],
)
def test_forbidden_tracked_paths_fail(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], forbidden: str
) -> None:
    repo = _repo(tmp_path)
    _write(repo, "README.md", f"Tracked forbidden path: {forbidden}\n")
    _write(repo, forbidden, "payload\n")
    _commit(repo)

    code, output = _run(_module(), repo, capsys)

    assert code != 0
    assert forbidden in output


def test_tracked_file_over_256_kb_fails(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    repo = _repo(tmp_path)
    _write(repo, "README.md", "# Synthetic\n")
    _write(repo, "data/large.txt", "x" * (300 * 1024))
    _commit(repo)

    code, output = _run(_module(), repo, capsys)

    assert code != 0
    assert "data/large.txt" in output
    assert "256" in output or "large" in output.lower()


def test_reasoned_large_file_allowlist_passes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = _repo(tmp_path)
    _write(repo, "CHANGELOG.md", "x" * (300 * 1024))
    _commit(repo)

    code, output = _run(_module(), repo, capsys)

    assert code == 0, output
