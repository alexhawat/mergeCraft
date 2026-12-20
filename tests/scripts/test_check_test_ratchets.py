"""Unit tests for ``scripts/check_test_ratchets.py`` (ratchets that only fall)."""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

if TYPE_CHECKING:
    from _pytest.capture import CaptureFixture
    from _pytest.monkeypatch import MonkeyPatch

_ROOT = Path(__file__).resolve().parents[2]
_SCRIPT = _ROOT / "scripts" / "check_test_ratchets.py"

_HONESTY = "scripts/test_honesty_baseline.json"
_TEXT_ONLY = "scripts/text_only_tests_baseline.json"
_PYRIGHT = "scripts/pyright_tests_baseline.json"
_BASE_ENV = "MERGECRAFT_TEST_TYPE_BASE"
_ALLOW_TEXT = "# honesty: " + "allow"


def _load_ratchets() -> Any:
    assert _SCRIPT.is_file(), "scripts/check_test_ratchets.py is missing"
    spec = importlib.util.spec_from_file_location("check_test_ratchets", _SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["check_test_ratchets"] = module
    spec.loader.exec_module(module)
    return module


def _git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", *args], cwd=str(repo), capture_output=True, text=True, check=True
    )
    return result.stdout.strip()


def _write(repo: Path, rel: str, text: str) -> None:
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _commit(repo: Path, message: str = "commit") -> str:
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", message)
    return _git(repo, "rev-parse", "HEAD")


def _init_repo(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    _git(path, "init", "-q", "-b", "main")
    _git(path, "config", "user.name", "Test")
    _git(path, "config", "user.email", "test@example.com")
    return path


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    return _init_repo(tmp_path / "repo")


def _write_baselines(
    repo: Path,
    *,
    honesty_fps: list[str] | None = None,
    text_fps: list[str] | None = None,
    pyright_files: dict[str, int] | None = None,
    pyright_total: int | None = None,
) -> None:
    honesty = list(honesty_fps or [])
    text = list(text_fps or [])
    files = dict(pyright_files or {})
    total = sum(files.values()) if pyright_total is None else pyright_total
    _write(
        repo,
        _HONESTY,
        json.dumps({"violation_count": len(honesty), "fingerprints": honesty}),
    )
    _write(repo, _TEXT_ONLY, json.dumps({"total": len(text), "fingerprints": text}))
    _write(repo, _PYRIGHT, json.dumps({"total": total, "files": files}))


def _base_repo(
    repo: Path,
    *,
    honesty_fps: list[str] | None = None,
    text_fps: list[str] | None = None,
    pyright_files: dict[str, int] | None = None,
    pyright_total: int | None = None,
    tests_text: str = "def test_a() -> None:\n    assert True\n",
) -> str:
    _write(repo, "tests/test_a.py", tests_text)
    _write_baselines(
        repo,
        honesty_fps=honesty_fps,
        text_fps=text_fps,
        pyright_files=pyright_files,
        pyright_total=pyright_total,
    )
    return _commit(repo, "base")


def test_baseline_grown_by_one_entry_fails(
    repo: Path, monkeypatch: MonkeyPatch, capsys: CaptureFixture[str]
) -> None:
    module = _load_ratchets()
    monkeypatch.setattr(module, "REPO", repo)
    base = _base_repo(repo, honesty_fps=["a", "b"])
    monkeypatch.setenv(_BASE_ENV, base)
    _write_baselines(repo, honesty_fps=["a", "b", "c"])
    assert module.main([]) == 1
    err = capsys.readouterr().err
    assert "test_honesty_baseline.json" in err
    assert "c" in err


def test_new_fingerprint_swapped_for_old_one_fails(
    repo: Path, monkeypatch: MonkeyPatch, capsys: CaptureFixture[str]
) -> None:
    module = _load_ratchets()
    monkeypatch.setattr(module, "REPO", repo)
    base = _base_repo(repo, honesty_fps=["a", "b"])
    monkeypatch.setenv(_BASE_ENV, base)
    _write_baselines(repo, honesty_fps=["a", "c"])
    assert module.main([]) == 1
    err = capsys.readouterr().err
    assert "test_honesty_baseline.json" in err
    assert "c" in err


def test_allow_count_above_base_fails(
    repo: Path, monkeypatch: MonkeyPatch, capsys: CaptureFixture[str]
) -> None:
    module = _load_ratchets()
    monkeypatch.setattr(module, "REPO", repo)
    base = _base_repo(
        repo,
        tests_text=f"VALUE = 1  {_ALLOW_TEXT} first reason\n",
    )
    monkeypatch.setenv(_BASE_ENV, base)
    _write(
        repo,
        "tests/test_a.py",
        f"VALUE = 1  {_ALLOW_TEXT} first reason\nOTHER = 2  {_ALLOW_TEXT} second reason\n",
    )
    assert module.main([]) == 1
    err = capsys.readouterr().err
    assert "honesty: allow" in err


def test_an_unchanged_allow_comment_in_capitals_passes(
    repo: Path, monkeypatch: MonkeyPatch
) -> None:
    module = _load_ratchets()
    monkeypatch.setattr(module, "REPO", repo)
    base = _base_repo(repo, tests_text=f"VALUE = 1  {_ALLOW_TEXT.upper()} reason\n")
    monkeypatch.setenv(_BASE_ENV, base)
    assert module.main([]) == 0


def test_a_text_only_allow_does_not_raise_the_allow_count(
    repo: Path, monkeypatch: MonkeyPatch
) -> None:
    module = _load_ratchets()
    monkeypatch.setattr(module, "REPO", repo)
    monkeypatch.setenv(_BASE_ENV, _base_repo(repo))
    reads = '    _ = Path("src/x.py").read_text()\n'
    head = "from pathlib import Path\n\n\ndef test_reads() -> None:"
    _write(repo, "tests/test_reads.py", f"{head}\n{reads}")
    assert module.main([]) == 1
    _write(repo, "tests/test_reads.py", f"{head}  {_ALLOW_TEXT} text-only fixture\n{reads}")
    assert module.main([]) == 0


def test_pyright_file_entry_raised_fails(
    repo: Path, monkeypatch: MonkeyPatch, capsys: CaptureFixture[str]
) -> None:
    module = _load_ratchets()
    monkeypatch.setattr(module, "REPO", repo)
    base = _base_repo(
        repo,
        pyright_files={"tests/a.py": 1, "tests/b.py": 1},
    )
    monkeypatch.setenv(_BASE_ENV, base)
    _write_baselines(
        repo,
        pyright_files={"tests/a.py": 2, "tests/b.py": 0},
        pyright_total=2,
    )
    assert module.main([]) == 1
    err = capsys.readouterr().err
    assert "tests/a.py" in err


def test_equal_or_smaller_set_passes(repo: Path, monkeypatch: MonkeyPatch) -> None:
    module = _load_ratchets()
    monkeypatch.setattr(module, "REPO", repo)
    _write(
        repo,
        "tests/test_old.py",
        'from pathlib import Path\n\n\ndef test_old() -> None:\n    _ = Path("src/old.py").read_text()\n',
    )
    base = _base_repo(
        repo,
        honesty_fps=["a", "b"],
        text_fps=["tests/test_old.py::test_old"],
        pyright_files={"tests/a.py": 1, "tests/b.py": 1},
    )
    monkeypatch.setenv(_BASE_ENV, base)
    assert module.main([]) == 0

    _write(repo, "tests/test_old.py", "def test_old() -> None:\n    assert True\n")
    _write_baselines(
        repo,
        honesty_fps=["a"],
        text_fps=[],
        pyright_files={"tests/a.py": 1},
    )
    assert module.main([]) == 0


def test_unreachable_base_runs_in_tree_and_prints_notice(
    repo: Path, monkeypatch: MonkeyPatch, capsys: CaptureFixture[str]
) -> None:
    module = _load_ratchets()
    monkeypatch.setattr(module, "REPO", repo)
    _write(repo, "tests/test_a.py", "def test_a() -> None:\n    assert True\n")
    _commit(repo)
    monkeypatch.setenv(_BASE_ENV, "refs/heads/does-not-exist")
    _write_baselines(repo)
    assert module.main([]) == 0
    captured = capsys.readouterr()
    assert "in-tree" in (captured.out + captured.err).lower()


def test_in_tree_stale_text_only_baseline_fails_with_prune_hint(
    repo: Path, monkeypatch: MonkeyPatch, capsys: CaptureFixture[str]
) -> None:
    module = _load_ratchets()
    monkeypatch.setattr(module, "REPO", repo)
    _write(repo, "tests/test_a.py", "def test_a() -> None:\n    assert True\n")
    _commit(repo)
    monkeypatch.setenv(_BASE_ENV, "refs/heads/does-not-exist")
    _write_baselines(repo, text_fps=["tests/test_gone.py::test_gone"])
    assert module.main([]) == 1
    captured = capsys.readouterr()
    assert "make test-honesty-prune" in (captured.out + captured.err)


def test_in_tree_new_text_only_test_fails_without_allow_and_passes_with_it(
    repo: Path, monkeypatch: MonkeyPatch, capsys: CaptureFixture[str]
) -> None:
    module = _load_ratchets()
    monkeypatch.setattr(module, "REPO", repo)
    _write(
        repo,
        "tests/test_reads.py",
        'from pathlib import Path\n\n\ndef test_reads() -> None:\n    _ = Path("src/x.py").read_text()\n',
    )
    _commit(repo)
    monkeypatch.setenv(_BASE_ENV, "refs/heads/does-not-exist")
    _write_baselines(repo)
    assert module.main([]) == 1
    assert "test_reads" in capsys.readouterr().err

    _write(
        repo,
        "tests/test_reads.py",
        "from pathlib import Path\n\n\ndef test_reads() -> None:  "
        f"{_ALLOW_TEXT} text-only fixture\n"
        '    _ = Path("src/x.py").read_text()\n',
    )
    assert module.main([]) == 0


def _install_fake_pyright(
    tmp_path: Path, monkeypatch: MonkeyPatch, current_files: list[str]
) -> None:
    json_path = tmp_path / "pyright.json"
    json_path.write_text(
        json.dumps(
            {
                "generalDiagnostics": [
                    {"file": path, "severity": "error", "message": "type error"}
                    for path in current_files
                ]
            }
        ),
        encoding="utf-8",
    )
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    stub = bin_dir / "pyright"
    stub.write_text('#!/bin/sh\ncat "$STUB_PYRIGHT_JSON"\n', encoding="utf-8")
    stub.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("STUB_PYRIGHT_JSON", str(json_path))


@pytest.mark.parametrize(
    ("baseline_files", "current_files", "expected"),
    [
        ({"tests/a.py": 2}, ["tests/a.py"] * 3, 1),
        ({"tests/a.py": 2}, ["tests/a.py", "tests/b.py"], 1),
        ({"tests/a.py": 1, "tests/b.py": 1}, ["tests/a.py", "tests/b.py"], 0),
        ({"tests/a.py": 2, "tests/b.py": 1}, ["tests/a.py"], 0),
    ],
)
def test_pyright_ratchet_fails_when_a_file_rises_or_a_new_file_has_errors(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
    baseline_files: dict[str, int],
    current_files: list[str],
    expected: int,
) -> None:
    module = _load_ratchets()
    repo = _init_repo(tmp_path / "repo")
    monkeypatch.setattr(module, "REPO", repo)
    _write_baselines(repo, pyright_files=baseline_files)
    _install_fake_pyright(tmp_path, monkeypatch, current_files)
    assert module.main(["--pyright"]) == expected


def test_pyright_ratchet_prune_lowers_entries(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    module = _load_ratchets()
    repo = _init_repo(tmp_path / "repo")
    monkeypatch.setattr(module, "REPO", repo)
    _write_baselines(repo, pyright_files={"tests/a.py": 1, "tests/b.py": 1})
    _install_fake_pyright(tmp_path, monkeypatch, ["tests/b.py"])
    assert module.main(["--pyright", "--prune"]) == 0
    payload = json.loads((repo / _PYRIGHT).read_text(encoding="utf-8"))
    assert payload == {"total": 1, "files": {"tests/b.py": 1}}


def test_pyright_ratchet_prune_never_raises_an_entry(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    module = _load_ratchets()
    repo = _init_repo(tmp_path / "repo")
    monkeypatch.setattr(module, "REPO", repo)
    _write_baselines(repo, pyright_files={"tests/a.py": 1})
    _install_fake_pyright(tmp_path, monkeypatch, ["tests/a.py", "tests/a.py"])
    assert module.main(["--pyright", "--prune"]) == 1
    payload = json.loads((repo / _PYRIGHT).read_text(encoding="utf-8"))
    assert payload == {"total": 1, "files": {"tests/a.py": 1}}


def test_make_lint_runs_the_ratchet_check_and_defines_prune_targets() -> None:
    assert _load_ratchets() is not None
    makefile = (_ROOT / "Makefile").read_text(encoding="utf-8")
    assert "scripts/check_test_ratchets.py" in makefile
    assert "\ntest-honesty-prune:" in makefile
    assert "\npyright-tests-ratchet:" in makefile


def _workflow_step_block(workflow: str, name: str) -> str:
    marker = f"      - name: {name}\n"
    assert marker in workflow
    return workflow.split(marker, 1)[1].split("\n      - ", 1)[0]


def test_ci_uses_the_pyright_ratchet_and_drops_the_advisory_word() -> None:
    assert _load_ratchets() is not None
    workflow = (_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    step = _workflow_step_block(workflow, "Type-check test code")
    assert "run: make pyright-tests-ratchet" in step
    assert "continue-on-error" not in step
    assert "MERGECRAFT_TEST_TYPE_BASE" in step
    assert "Type-check test code (advisory)" not in workflow

    test_tier = (_ROOT / ".github" / "workflows" / "ci-test.yml").read_text(encoding="utf-8")
    test_step = _workflow_step_block(test_tier, "Type-check test code")
    assert "run: make pyright-tests-ratchet" in test_step
    assert "continue-on-error" not in test_step
    assert "MERGECRAFT_TEST_TYPE_BASE" in test_step
