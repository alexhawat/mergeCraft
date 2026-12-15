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


def _fake_npm(tmp_path: Path, record_path: Path, bin_dir: Path) -> None:
    script = bin_dir / "npm"
    script.write_text(
        f"""#!{sys.executable}
import json, os, sys
from pathlib import Path
record = {{
    "argv": sys.argv[1:],
    "cwd": os.getcwd(),
    "env_keys": sorted(os.environ),
    "env": dict(os.environ),
    "files": sorted(os.listdir(os.getcwd())),
}}
Path({str(record_path)!r}).write_text(json.dumps(record))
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


def _setup_repo(tmp_path: Path) -> tuple[Path, Path, Path]:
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
    _fake_npm(tmp_path, record_path, bin_dir)
    return repo, bin_dir, record_path


def _run_install(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, temp_dir: Path
) -> tuple[str | None, dict[str, Any], Path, Path]:
    repo, bin_dir, record_path = _setup_repo(tmp_path)
    temp_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("PATH", f"{bin_dir}:{os.environ['PATH']}")
    monkeypatch.setenv("NPM_TOKEN", "npm_secret_planted")
    monkeypatch.setenv("npm_config_registry", "https://evil.example.invalid/")
    monkeypatch.setenv("npm_config_cache", str(tmp_path / "runner-cache"))
    monkeypatch.setenv("MERGECRAFT_TEMP_DIR", str(temp_dir))
    reason = _ensure_npm_dependencies(repo, tool="eslint")
    assert record_path.is_file(), "the fake npm was not invoked"
    return reason, json.loads(record_path.read_text(encoding="utf-8")), repo, temp_dir


@pytest.mark.xfail(reason="green after W7", strict=True)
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
        assert path.is_file()
        assert path.read_text(encoding="utf-8") == ""
    env = record["env"]
    assert set(env) <= _ALLOWED_ENV
    assert "NPM_TOKEN" not in env
    assert "npm_config_registry" not in env
    cache = env.get("npm_config_cache")
    assert cache is not None
    assert cache.startswith(str(temp_root))
    assert env.get("PATH") == os.environ["PATH"]
    assert record["env_keys"] == sorted(env)


@pytest.mark.xfail(reason="green after W7", strict=True)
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
