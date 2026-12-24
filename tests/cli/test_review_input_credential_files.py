"""No byte of a new credential file reaches ``mergecraft review``'s input.

A credential file is withheld from the review input when it is new relative to the
comparison base: untracked, staged and not yet committed, or committed on the branch
under review. Every local review mode is driven through the real CLI; the diff the
review would read is captured as the run builds it. A credential-named file that is
already tracked at the base is ordinary input: it is already in history.
"""

from __future__ import annotations

import errno
import os
import subprocess
from pathlib import Path
from typing import Any

import pytest
from tests.support.cli_text import compact_cli_text
from typer.testing import CliRunner

import mergecraft.offline_review as offline_review
from mergecraft.cli.app import app

runner = CliRunner()
_ENV = {"NO_COLOR": "1", "TERM": "dumb"}

# Stands for the secret; a placeholder, never a credential.
SENTINEL = "SENTINEL-placeholder-not-a-secret"

UNTRACKED_NAMES = [".netrc", ".npmrc", "id_rsa", "key.pem", "credentials.json", ".ssh/id_ed25519"]

WORKING_TREE_MODES = {
    "default": ["--base", "main"],
    "unstaged": ["--unstaged"],
    "uncommitted": ["--staged", "--unstaged"],
}
STAGED_MODES = {**WORKING_TREE_MODES, "staged": ["--staged"]}
BRANCH_MODES = {
    "default": ["--base", "main"],
    "head": ["--base", "main", "--head", "feature"],
    "range": ["--range", "main..feature"],
}


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True
    ).stdout


def _repo(tmp_path: Path, *, tracked: dict[str, str] | None = None) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "test@example.invalid")
    _git(repo, "config", "user.name", "Test")
    _git(repo, "config", "commit.gpgsign", "false")
    (repo / "a.py").write_text("value = 1\n", encoding="utf-8")
    for rel, text in (tracked or {}).items():
        _write(repo, rel, text)
    _git(repo, "add", "-A", "-f")
    _git(repo, "commit", "-q", "-m", "base")
    return repo


def _write(repo: Path, rel: str, text: str) -> None:
    target = repo / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")


class _Captured:
    def __init__(self) -> None:
        self.text = ""
        self.limitations: tuple[str, ...] = ()


@pytest.fixture
def captured(monkeypatch: pytest.MonkeyPatch) -> _Captured:
    """Record the diff text the review run materialized, before the run removes it."""
    seen = _Captured()
    real = offline_review.materialize_resolved_diff

    def spy(*args: Any, **kwargs: Any) -> Any:
        built = real(*args, **kwargs)
        seen.text = built.path.read_text(encoding="utf-8")
        seen.limitations = tuple(built.coverage_limitations)
        return built

    monkeypatch.setattr(offline_review, "materialize_resolved_diff", spy)
    return seen


def _review(repo: Path, mode: list[str]) -> str:
    result = runner.invoke(app, ["review", "--dry-run", "--cwd", str(repo), *mode], env=_ENV)
    output = compact_cli_text(result.stdout + result.stderr)
    assert result.exit_code in (0, 20), output
    return output


@pytest.mark.parametrize("mode", list(WORKING_TREE_MODES))
@pytest.mark.parametrize("rel", UNTRACKED_NAMES)
def test_untracked_credential_file_is_withheld(
    tmp_path: Path, captured: _Captured, rel: str, mode: str
) -> None:
    repo = _repo(tmp_path)
    _write(repo, "a.py", "value = 2\n")
    _write(repo, rel, f"{SENTINEL}\n")

    output = _review(repo, WORKING_TREE_MODES[mode])

    assert SENTINEL not in captured.text
    assert f"credential file not reviewed: {rel}" in captured.limitations
    assert f"- {rel}" not in output


@pytest.mark.xfail(reason="green after W4", strict=True)
def test_downloaded_credentials_are_withheld_and_named(tmp_path: Path, captured: _Captured) -> None:
    names = [
        ".claude/.credentials.json",
        ".config/rclone/rclone.conf",
        ".mylogin.cnf",
        "credentials.csv",
        "secret.yaml",
        "serviceAccountKey.json",
        "service_account.json",
    ]
    repo = _repo(tmp_path)
    _write(repo, "a.py", "value = 2\n")
    for name in names:
        _write(repo, name, f"{SENTINEL}\n")

    _review(repo, ["--unstaged"])

    assert SENTINEL not in captured.text
    assert sorted(captured.limitations) == [
        f"credential file not reviewed: {name}" for name in sorted(names)
    ]


@pytest.mark.parametrize("mode", list(STAGED_MODES))
@pytest.mark.parametrize("rel", [".env", ".npmrc", "deploy/id_rsa"])
def test_staged_credential_file_is_withheld(
    tmp_path: Path, captured: _Captured, rel: str, mode: str
) -> None:
    repo = _repo(tmp_path)
    _write(repo, "a.py", "value = 2\n")
    _write(repo, rel, f"{SENTINEL}\n")
    _git(repo, "add", "-f", "--", rel)
    # An edit after staging puts the file in the unstaged diff too.
    _write(repo, rel, f"{SENTINEL}\n{SENTINEL}-second\n")

    _review(repo, STAGED_MODES[mode])

    assert SENTINEL not in captured.text
    assert f"credential file not reviewed: {rel}" in captured.limitations


@pytest.mark.parametrize("mode", list(BRANCH_MODES))
def test_credential_file_committed_on_the_branch_is_withheld(
    tmp_path: Path, captured: _Captured, mode: str
) -> None:
    repo = _repo(tmp_path)
    _git(repo, "checkout", "-q", "-b", "feature")
    _write(repo, "a.py", "value = 2\n")
    _write(repo, "config/.npmrc", f"{SENTINEL}\n")
    _git(repo, "add", "-A", "-f")
    _git(repo, "commit", "-q", "-m", "feature")

    _review(repo, BRANCH_MODES[mode])

    assert "+++ b/a.py" in captured.text
    assert SENTINEL not in captured.text
    assert "credential file not reviewed: config/.npmrc" in captured.limitations


@pytest.mark.parametrize("mode", list(STAGED_MODES))
def test_credential_file_tracked_at_the_base_is_still_reviewed(
    tmp_path: Path, captured: _Captured, mode: str
) -> None:
    """A tracked ``.npmrc`` (a fixture, say) is already in history: its edit is input."""
    repo = _repo(tmp_path, tracked={".npmrc": "registry=https://registry.example.invalid/\n"})
    _write(repo, ".npmrc", f"registry=https://registry.example.invalid/\n# {SENTINEL}\n")
    _git(repo, "add", "--", ".npmrc")
    _write(repo, ".npmrc", f"registry=https://registry.example.invalid/\n# {SENTINEL}\n# more\n")

    _review(repo, STAGED_MODES[mode])

    assert SENTINEL in captured.text
    assert not any(".npmrc" in item for item in captured.limitations)


@pytest.mark.parametrize("mode", list(BRANCH_MODES))
def test_branch_edit_of_a_base_tracked_credential_name_is_still_reviewed(
    tmp_path: Path, captured: _Captured, mode: str
) -> None:
    repo = _repo(tmp_path, tracked={"tests/fixtures/server.pem": "fixture\n"})
    _git(repo, "checkout", "-q", "-b", "feature")
    _write(repo, "tests/fixtures/server.pem", f"fixture\n{SENTINEL}\n")
    _git(repo, "commit", "-q", "-am", "feature")

    _review(repo, BRANCH_MODES[mode])

    assert SENTINEL in captured.text


@pytest.mark.parametrize("mode", list(STAGED_MODES))
def test_ordinary_staged_file_is_still_reviewed(
    tmp_path: Path, captured: _Captured, mode: str
) -> None:
    repo = _repo(tmp_path)
    _write(repo, "new_module.py", f"VALUE = '{SENTINEL}'\n")
    _git(repo, "add", "--", "new_module.py")
    _write(repo, "new_module.py", f"VALUE = '{SENTINEL}'\nOTHER = 1\n")

    _review(repo, STAGED_MODES[mode])

    assert SENTINEL in captured.text
    assert captured.limitations == ()


# File names git cannot decode as UTF-8: one credential-named, one not. Their
# diff headers carry C-quoted bytes, so the name table cannot be applied.
UNDECODABLE_NAMES = [b"caf\xe9.pem", b".npmr\xe9"]


def _undecodable_notice(raw: bytes) -> str:
    return f"undecodable path not reviewed: {raw.decode('utf-8', 'backslashreplace')}"


def _write_bytes_name(repo: Path, raw: bytes, text: str = f"{SENTINEL}\n") -> None:
    """Create a file whose name is not UTF-8, or skip where that cannot exist.

    Some filesystems (APFS on macOS) refuse such a name with ``EILSEQ``, so the
    situation these tests cover cannot arise on a checkout there. Any other
    error is a real failure and is raised.
    """
    try:
        (repo / os.fsdecode(raw)).write_bytes(text.encode())
    except OSError as exc:
        if exc.errno != errno.EILSEQ:
            raise
        pytest.skip("this filesystem refuses file names that are not UTF-8")


@pytest.mark.parametrize("mode", list(WORKING_TREE_MODES))
@pytest.mark.parametrize("raw", UNDECODABLE_NAMES)
def test_untracked_file_with_undecodable_name_is_withheld(
    tmp_path: Path, captured: _Captured, raw: bytes, mode: str
) -> None:
    repo = _repo(tmp_path)
    _write(repo, "a.py", "value = 2\n")
    _write_bytes_name(repo, raw)

    _review(repo, WORKING_TREE_MODES[mode])

    assert SENTINEL not in captured.text
    assert _undecodable_notice(raw) in captured.limitations


@pytest.mark.parametrize("mode", list(STAGED_MODES))
@pytest.mark.parametrize("raw", UNDECODABLE_NAMES)
def test_staged_file_with_undecodable_name_is_withheld(
    tmp_path: Path, captured: _Captured, raw: bytes, mode: str
) -> None:
    repo = _repo(tmp_path)
    _write(repo, "a.py", "value = 2\n")
    _write_bytes_name(repo, raw)
    _git(repo, "add", "-A", "-f")
    # An edit after staging puts the file in the unstaged diff too.
    _write_bytes_name(repo, raw, f"{SENTINEL}\n{SENTINEL}-second\n")

    _review(repo, STAGED_MODES[mode])

    assert SENTINEL not in captured.text
    assert _undecodable_notice(raw) in captured.limitations


@pytest.mark.parametrize("mode", list(BRANCH_MODES))
@pytest.mark.parametrize("raw", UNDECODABLE_NAMES)
def test_committed_file_with_undecodable_name_is_withheld(
    tmp_path: Path, captured: _Captured, raw: bytes, mode: str
) -> None:
    repo = _repo(tmp_path)
    _git(repo, "checkout", "-q", "-b", "feature")
    _write(repo, "a.py", "value = 2\n")
    _write_bytes_name(repo, raw)
    _git(repo, "add", "-A", "-f")
    _git(repo, "commit", "-q", "-m", "feature")

    _review(repo, BRANCH_MODES[mode])

    assert "+++ b/a.py" in captured.text
    assert SENTINEL not in captured.text
    assert _undecodable_notice(raw) in captured.limitations


@pytest.mark.parametrize("mode", list(BRANCH_MODES))
def test_deleted_file_is_still_listed_as_a_deletion(
    tmp_path: Path, captured: _Captured, mode: str
) -> None:
    """A deletion has no post-image path; it is not an undecodable path."""
    repo = _repo(tmp_path, tracked={"old.py": f"OLD = '{SENTINEL}'\n"})
    _git(repo, "checkout", "-q", "-b", "feature")
    _git(repo, "rm", "-q", "--", "old.py")
    _git(repo, "commit", "-q", "-m", "feature")

    _review(repo, BRANCH_MODES[mode])

    assert "--- a/old.py" in captured.text
    assert not any("undecodable" in item for item in captured.limitations)


# --- Terraform and Packer variable and state files (D5, D6) ----------------

TERRAFORM_NAMES = [
    "terraform.tfvars",
    "terraform.tfvars.json",
    "terraform.tfstate",
    "terraform.tfstate.backup",
    "dev.tfvars",
    "prod.tfvars.json",
    "staging.auto.tfvars",
    "staging.auto.tfvars.json",
    "state.tfstate",
    "state.tfstate.backup",
    "release.pkrvars.hcl",
    "PROD.TFVARS",
]


def _terraform_paths() -> list[str]:
    return [path for name in TERRAFORM_NAMES for path in (name, f"env/prod/{name}")]


@pytest.mark.parametrize("rel", _terraform_paths(), ids=_terraform_paths())
def test_untracked_terraform_variable_or_state_file_is_withheld(
    tmp_path: Path, captured: _Captured, rel: str
) -> None:
    """An untracked variable or state file is withheld and its path is named."""
    repo = _repo(tmp_path)
    _write(repo, "a.py", "value = 2\n")
    _write(repo, rel, f'db_password = "{SENTINEL}"\n')

    _review(repo, WORKING_TREE_MODES["default"])

    assert SENTINEL not in captured.text
    assert f"credential file not reviewed: {rel}" in captured.limitations


@pytest.mark.parametrize("rel", _terraform_paths(), ids=_terraform_paths())
def test_staged_terraform_variable_or_state_file_is_withheld(
    tmp_path: Path, captured: _Captured, rel: str
) -> None:
    """A staged variable or state file is withheld from the staged review input."""
    repo = _repo(tmp_path)
    _write(repo, "a.py", "value = 2\n")
    _write(repo, rel, f'db_password = "{SENTINEL}"\n')
    _git(repo, "add", "-f", "--", rel)

    _review(repo, STAGED_MODES["staged"])

    assert SENTINEL not in captured.text
    assert f"credential file not reviewed: {rel}" in captured.limitations


@pytest.mark.parametrize(
    "rel",
    ["terraform.tfvars.example", "prod.tfvars.sample", "env/release.auto.tfvars.example"],
)
def test_tfvars_example_and_sample_files_are_reviewed(
    tmp_path: Path, captured: _Captured, rel: str
) -> None:
    """Characterisation: example and sample variable files are ordinary review input."""
    repo = _repo(tmp_path)
    _write(repo, "a.py", "value = 2\n")
    _write(repo, rel, f'sample = "{SENTINEL}"\n')

    _review(repo, WORKING_TREE_MODES["default"])

    assert SENTINEL in captured.text
    assert not any(rel in item for item in captured.limitations)


def test_tfvars_file_present_at_the_base_is_still_reviewed(
    tmp_path: Path, captured: _Captured
) -> None:
    """Characterisation: a variable file already in history is judged by the analyzers."""
    repo = _repo(tmp_path, tracked={"terraform.tfvars": 'db_password = "base"\n'})
    _write(repo, "terraform.tfvars", f'db_password = "{SENTINEL}"\n')

    _review(repo, WORKING_TREE_MODES["default"])

    assert SENTINEL in captured.text
    assert not any("terraform.tfvars" in item for item in captured.limitations)
