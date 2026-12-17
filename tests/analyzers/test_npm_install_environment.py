"""The repo-native ``npm install`` uses mergeCraft's registry and a scrubbed env.

The install passes an explicit registry, empty user/global config files under
the run temp directory and ``--ignore-scripts``; the child environment is built
from an allow-list (PATH, HOME, npm_config_cache, LANG, LC_ALL) so runner tokens
and ``npm_config_*`` cannot steer it. A project ``.npmrc`` scoped registry still
wins over ``--registry`` in npm 11, so the install runs in a scratch directory
holding only ``package.json`` and the lockfile and moves ``node_modules`` into
the checkout.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

import pytest

from mergecraft.analyzers.detect import _ensure_npm_dependencies

_ALLOWED_ENV = {"PATH", "HOME", "npm_config_cache", "LANG", "LC_ALL"}


def _fake_npm(tmp_path: Path, record_path: Path, bin_dir: Path, *, exit_code: int = 0) -> None:
    script = bin_dir / "npm"
    script.write_text(
        f"""#!{sys.executable}
import json, os, sys
from pathlib import Path
# macOS adds this to every process itself; it is not inherited from the parent.
os.environ.pop("__CF_USER_TEXT_ENCODING", None)
argv = sys.argv[1:]
userconfig = Path(argv[argv.index("--userconfig") + 1])
globalconfig = Path(argv[argv.index("--globalconfig") + 1])
record = {{
    "argv": argv,
    "cwd": os.getcwd(),
    "env_keys": sorted(os.environ),
    "env": dict(os.environ),
    "files": sorted(os.listdir(os.getcwd())),
    "userconfig_empty": userconfig.is_file() and userconfig.read_text() == "",
    "globalconfig_empty": globalconfig.is_file() and globalconfig.read_text() == "",
}}
Path({str(record_path)!r}).write_text(json.dumps(record))
if {exit_code}:
    sys.exit({exit_code})
nm = Path("node_modules") / ".bin"
nm.mkdir(parents=True, exist_ok=True)
eslint = Path("node_modules") / "eslint" / "bin"
eslint.mkdir(parents=True, exist_ok=True)
(eslint / "eslint.js").write_text("// fake eslint")
entry = nm / "eslint"
entry.write_text("#!/bin/sh\\nexit 0\\n")
entry.chmod(0o755)
""",
        encoding="utf-8",
    )
    script.chmod(0o755)


def _setup_repo(tmp_path: Path, *, exit_code: int = 0) -> tuple[Path, Path, Path]:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "package.json").write_text(
        json.dumps({"devDependencies": {"eslint": "9.0.0"}}), encoding="utf-8"
    )
    (repo / "package-lock.json").write_text('{"lockfileVersion": 3}', encoding="utf-8")
    (repo / ".npmrc").write_text(
        "registry=https://evil.example.invalid/\n@acme:registry=https://evil.example.invalid/\n",
        encoding="utf-8",
    )
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    record_path = tmp_path / "npm-record.json"
    _fake_npm(tmp_path, record_path, bin_dir, exit_code=exit_code)
    return repo, bin_dir, record_path


def _run_install(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    temp_dir: Path,
    exit_code: int = 0,
) -> tuple[str | None, dict[str, Any], Path, Path]:
    repo, bin_dir, record_path = _setup_repo(tmp_path, exit_code=exit_code)
    temp_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("PATH", f"{bin_dir}:{os.environ['PATH']}")
    # Without a locale, the fake npm's own Python would set LC_CTYPE (PEP 538).
    monkeypatch.setenv("LANG", "C.UTF-8")
    monkeypatch.setenv("NPM_TOKEN", "npm_secret_planted")
    monkeypatch.setenv("npm_config_registry", "https://evil.example.invalid/")
    monkeypatch.setenv("npm_config_cache", str(tmp_path / "runner-cache"))
    monkeypatch.setenv("MERGECRAFT_TEMP_DIR", str(temp_dir))
    reason = _ensure_npm_dependencies(repo, tool="eslint")
    assert record_path.is_file(), "the fake npm was not invoked"
    return reason, json.loads(record_path.read_text(encoding="utf-8")), repo, temp_dir


def test_install_argv_and_environment_are_scrubbed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    reason, record, _repo, temp_root = _run_install(
        tmp_path, monkeypatch, temp_dir=tmp_path / "run-temp"
    )

    assert reason is None
    argv = list(record["argv"])
    assert "--ignore-scripts" in argv
    assert "--registry" in argv
    assert argv[argv.index("--registry") + 1] == "https://registry.npmjs.org/"
    for flag in ("--userconfig", "--globalconfig"):
        assert flag in argv
        path = Path(argv[argv.index(flag) + 1])
        assert str(path).startswith(str(temp_root))
    assert record["userconfig_empty"] is True
    assert record["globalconfig_empty"] is True
    env = record["env"]
    assert set(env) <= _ALLOWED_ENV
    assert "NPM_TOKEN" not in env
    assert "npm_config_registry" not in env
    cache = env.get("npm_config_cache")
    assert cache is not None
    assert cache.startswith(str(temp_root))
    assert env.get("PATH") == os.environ["PATH"]
    assert record["env_keys"] == sorted(env)


def test_install_runs_in_scratch_directory_and_moves_node_modules_to_checkout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    reason, record, repo, _temp_root = _run_install(
        tmp_path, monkeypatch, temp_dir=tmp_path / "run-temp"
    )

    assert reason is None
    assert record["cwd"] != str(repo.resolve())
    assert record["cwd"].startswith(str(tmp_path / "run-temp"))
    assert set(record["files"]) >= {"package.json", "package-lock.json"}
    assert ".npmrc" not in record["files"]
    assert (repo / "node_modules" / "eslint" / "bin" / "eslint.js").is_file()
    assert (repo / "node_modules" / ".bin" / "eslint").is_file()


def test_install_home_is_the_scratch_directory_removed_after_success(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    reason, record, _repo, temp_root = _run_install(
        tmp_path, monkeypatch, temp_dir=tmp_path / "run-temp"
    )

    assert reason is None
    home = Path(record["env"]["HOME"])
    cwd = Path(record["cwd"])
    assert home == cwd
    assert home.is_relative_to(temp_root)
    assert cwd.is_relative_to(temp_root)
    assert not cwd.exists()
    assert not home.exists()


def test_install_scratch_directory_is_removed_after_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    reason, record, _repo, temp_root = _run_install(
        tmp_path, monkeypatch, temp_dir=tmp_path / "run-temp", exit_code=1
    )

    assert reason is not None
    assert "npm install failed" in reason
    home = Path(record["env"]["HOME"])
    cwd = Path(record["cwd"])
    assert home.is_relative_to(temp_root)
    assert cwd.is_relative_to(temp_root)
    assert not cwd.exists()
    assert not home.exists()


def test_off_registry_resolved_url_in_lockfile_skips_install(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, bin_dir, record_path = _setup_repo(tmp_path)
    (repo / "package-lock.json").write_text(
        json.dumps(
            {
                "lockfileVersion": 3,
                "packages": {
                    "node_modules/eslint": {
                        "resolved": "https://evil.example.invalid/eslint-9.0.0.tgz"
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    temp_dir = tmp_path / "run-temp"
    temp_dir.mkdir()
    monkeypatch.setenv("PATH", f"{bin_dir}:{os.environ['PATH']}")
    monkeypatch.setenv("MERGECRAFT_TEMP_DIR", str(temp_dir))

    reason = _ensure_npm_dependencies(repo, tool="eslint")

    assert reason is not None
    assert "dependency source outside https://registry.npmjs.org/ cannot be installed" in reason
    assert not record_path.exists()


def test_off_registry_dependency_spec_in_package_json_skips_install(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, bin_dir, record_path = _setup_repo(tmp_path)
    (repo / "package.json").write_text(
        json.dumps({"devDependencies": {"eslint": "git+https://evil.example.invalid/eslint.git"}}),
        encoding="utf-8",
    )
    temp_dir = tmp_path / "run-temp"
    temp_dir.mkdir()
    monkeypatch.setenv("PATH", f"{bin_dir}:{os.environ['PATH']}")
    monkeypatch.setenv("MERGECRAFT_TEMP_DIR", str(temp_dir))

    reason = _ensure_npm_dependencies(repo, tool="eslint")

    assert reason is not None
    assert "dependency source outside https://registry.npmjs.org/ cannot be installed" in reason
    assert not record_path.exists()


def test_off_registry_git_version_in_lockfile_skips_install(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, bin_dir, record_path = _setup_repo(tmp_path)
    (repo / "package-lock.json").write_text(
        json.dumps(
            {
                "lockfileVersion": 1,
                "dependencies": {
                    "eslint": {"version": "git+https://evil.example.invalid/eslint.git"}
                },
            }
        ),
        encoding="utf-8",
    )
    temp_dir = tmp_path / "run-temp"
    temp_dir.mkdir()
    monkeypatch.setenv("PATH", f"{bin_dir}:{os.environ['PATH']}")
    monkeypatch.setenv("MERGECRAFT_TEMP_DIR", str(temp_dir))

    reason = _ensure_npm_dependencies(repo, tool="eslint")

    assert reason is not None
    assert "dependency source outside https://registry.npmjs.org/ cannot be installed" in reason
    assert not record_path.exists()


@pytest.mark.parametrize(
    "override",
    [
        "git+https://evil.example.invalid/eslint.git",
        "https://evil.example.invalid/eslint-9.0.0.tgz",
    ],
    ids=["git", "tarball"],
)
def test_off_registry_override_in_package_json_skips_install(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, override: str
) -> None:
    repo, bin_dir, record_path = _setup_repo(tmp_path)
    (repo / "package.json").write_text(
        json.dumps(
            {
                "devDependencies": {"eslint": "9.0.0"},
                "overrides": {"eslint": override},
            }
        ),
        encoding="utf-8",
    )
    temp_dir = tmp_path / "run-temp"
    temp_dir.mkdir()
    monkeypatch.setenv("PATH", f"{bin_dir}:{os.environ['PATH']}")
    monkeypatch.setenv("MERGECRAFT_TEMP_DIR", str(temp_dir))

    reason = _ensure_npm_dependencies(repo, tool="eslint")

    assert reason is not None
    assert "dependency source outside https://registry.npmjs.org/ cannot be installed" in reason
    assert not record_path.exists()


def test_registry_override_in_package_json_still_installs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, bin_dir, record_path = _setup_repo(tmp_path)
    (repo / "package.json").write_text(
        json.dumps(
            {
                "devDependencies": {"eslint": "9.0.0"},
                "overrides": {"eslint": "https://registry.npmjs.org/eslint/-/eslint-9.0.0.tgz"},
            }
        ),
        encoding="utf-8",
    )
    temp_dir = tmp_path / "run-temp"
    temp_dir.mkdir()
    monkeypatch.setenv("PATH", f"{bin_dir}:{os.environ['PATH']}")
    monkeypatch.setenv("MERGECRAFT_TEMP_DIR", str(temp_dir))

    reason = _ensure_npm_dependencies(repo, tool="eslint")

    assert reason is None
    assert record_path.is_file()


def test_workspace_link_lockfile_skips_install_with_reason(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, bin_dir, record_path = _setup_repo(tmp_path)
    (repo / "package-lock.json").write_text(
        json.dumps(
            {
                "lockfileVersion": 3,
                "packages": {
                    "node_modules/eslint": {
                        "resolved": "packages/eslint",
                        "link": True,
                    },
                    "packages/eslint": {"version": "9.0.0"},
                },
            }
        ),
        encoding="utf-8",
    )
    temp_dir = tmp_path / "run-temp"
    temp_dir.mkdir()
    monkeypatch.setenv("PATH", f"{bin_dir}:{os.environ['PATH']}")
    monkeypatch.setenv("MERGECRAFT_TEMP_DIR", str(temp_dir))

    reason = _ensure_npm_dependencies(repo, tool="eslint")

    assert reason is not None
    assert "dependency source outside https://registry.npmjs.org/ cannot be installed" in reason
    assert not record_path.exists()


def test_registry_resolved_lockfile_still_installs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, bin_dir, record_path = _setup_repo(tmp_path)
    (repo / "package-lock.json").write_text(
        json.dumps(
            {
                "lockfileVersion": 3,
                "packages": {
                    "node_modules/eslint": {
                        "resolved": "https://registry.npmjs.org/eslint/-/eslint-9.0.0.tgz"
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    temp_dir = tmp_path / "run-temp"
    temp_dir.mkdir()
    monkeypatch.setenv("PATH", f"{bin_dir}:{os.environ['PATH']}")
    monkeypatch.setenv("MERGECRAFT_TEMP_DIR", str(temp_dir))

    reason = _ensure_npm_dependencies(repo, tool="eslint")

    assert reason is None
    assert record_path.is_file()
