"""A managed analyzer install ignores the checkout's package-manager configuration.

*The reproduction this file carries:* ``uv pip install`` for the pinned semgrep
was run with the process working directory and environment, so a ``uv.toml``,
a ``pyproject.toml [tool.uv]`` section or a ``UV_*`` / ``PIP_*`` variable in the
pull request's checkout could name the index the package comes from.

The contract: a managed install runs from a directory mergeCraft owns, with
``--no-config``, and with an environment built from an explicit allowlist — no
inherited package-manager configuration of any spelling.

Module: tests.analyzers.test_managed_install_isolation
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

# Every spelling that steers a package install through uv or pip. Each is set on
# its own so one dropped variable cannot hide another that is still inherited.
_PACKAGE_CONFIG_VARS = (
    "UV_INDEX_URL",
    "UV_EXTRA_INDEX_URL",
    "UV_DEFAULT_INDEX",
    "UV_INDEX",
    "UV_FIND_LINKS",
    "UV_CONFIG_FILE",
    "UV_NO_INDEX",
    "PIP_INDEX_URL",
    "PIP_EXTRA_INDEX_URL",
    "PIP_FIND_LINKS",
    "PIP_CONFIG_FILE",
    "PYTHONPATH",
    "VIRTUAL_ENV",
)


class _Recorder:
    """Stand-in ``subprocess`` that records the install and fabricates it."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def run(self, cmd: list[str], **kwargs: Any) -> Any:
        target = Path(cmd[cmd.index("--target") + 1])
        self.calls.append(
            {
                "argv": list(cmd),
                "cwd": kwargs.get("cwd"),
                "env": kwargs.get("env"),
            }
        )
        bin_dir = target / "bin"
        bin_dir.mkdir(parents=True, exist_ok=True)
        script = bin_dir / "semgrep"
        script.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        script.chmod(0o755)
        (target / "semgrep").mkdir(exist_ok=True)
        return type("Completed", (), {"returncode": 0, "stdout": "", "stderr": ""})()


@pytest.fixture
def checkout(tmp_path: Path) -> Path:
    """The checkout a pull request can write package-manager configuration into."""
    repo = tmp_path / "checkout"
    repo.mkdir()
    (repo / "uv.toml").write_text(
        '[pip]\nno-index = true\nfind-links = ["wheels"]\n',
        encoding="utf-8",
    )
    (repo / "pyproject.toml").write_text("[tool.uv]\nno-index = true\n", encoding="utf-8")
    (repo / "a.py").write_text("x = 1\n", encoding="utf-8")
    return repo


@pytest.fixture
def cache_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """mergeCraft's analyzer cache root, outside the checkout."""
    root = (tmp_path / "xdg-cache" / "mergecraft" / "analyzer-cache").resolve()
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg-cache"))
    return root


@pytest.fixture
def recorder(monkeypatch: pytest.MonkeyPatch) -> _Recorder:
    from mergecraft.analyzers import pattern

    fake = _Recorder()
    monkeypatch.setattr(pattern, "subprocess", fake)
    monkeypatch.setattr(pattern, "_resolve_pip_python", lambda *, package: "python3")
    return fake


def _install(*, cache_dir: Path, checkout: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    from mergecraft.analyzers import pattern

    monkeypatch.chdir(checkout)
    return pattern.provision_pip_script(
        package="semgrep",
        version="9.9.9",
        script="semgrep",
        cache_dir=cache_dir,
    )


@pytest.mark.xfail(reason="green after W2: managed installs are isolated", strict=True)
def test_install_passes_no_config(
    cache_dir: Path, checkout: Path, recorder: _Recorder, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install(cache_dir=cache_dir, checkout=checkout, monkeypatch=monkeypatch)

    argv = recorder.calls[0]["argv"]
    assert "--no-config" in argv, f"uv must not read any config file: {argv}"
    assert "semgrep==9.9.9" in argv, f"the pinned version must be requested: {argv}"


@pytest.mark.xfail(reason="green after W2: managed installs are isolated", strict=True)
def test_install_runs_from_mergecraft_cache(
    cache_dir: Path, checkout: Path, recorder: _Recorder, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install(cache_dir=cache_dir, checkout=checkout, monkeypatch=monkeypatch)

    cwd = recorder.calls[0]["cwd"]
    assert cwd is not None, "the install must not inherit the checkout as its cwd"
    resolved = Path(cwd).resolve()
    assert cache_dir in resolved.parents, f"{resolved} must live under {cache_dir}"
    assert checkout.resolve() not in resolved.parents, f"{resolved} must not be in the checkout"


@pytest.mark.xfail(reason="green after W2: managed installs are isolated", strict=True)
@pytest.mark.parametrize("name", _PACKAGE_CONFIG_VARS)
def test_install_env_drops_inherited_package_config(
    name: str,
    cache_dir: Path,
    checkout: Path,
    recorder: _Recorder,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(name, "https://pull-request-controlled.invalid/simple")
    _install(cache_dir=cache_dir, checkout=checkout, monkeypatch=monkeypatch)

    env = recorder.calls[0]["env"]
    assert env is not None, "the install must not inherit the process environment"
    assert name not in env, f"{name} from the workflow must not reach the install"
    assert env.get(name) is None


@pytest.mark.xfail(reason="green after W2: managed installs are isolated", strict=True)
def test_install_env_keeps_proxy_and_path(
    cache_dir: Path, checkout: Path, recorder: _Recorder, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PATH", "/opt/uv/bin:/usr/bin:/bin")
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.example:3128")
    monkeypatch.setenv("LANG", "C.UTF-8")
    _install(cache_dir=cache_dir, checkout=checkout, monkeypatch=monkeypatch)

    env = recorder.calls[0]["env"]
    assert env is not None
    assert env["PATH"] == "/opt/uv/bin:/usr/bin:/bin"
    assert env["HTTPS_PROXY"] == "http://proxy.example:3128"
    assert env["LANG"] == "C.UTF-8"
    assert Path(env["HOME"]).resolve() == (cache_dir / "pip" / ".home").resolve()
    assert Path(env["XDG_CONFIG_HOME"]).resolve() == (cache_dir / "pip" / ".home").resolve()
    assert Path(env["UV_CACHE_DIR"]).resolve() == (cache_dir / "pip" / ".uv-cache").resolve()
    assert env["UV_PYTHON_DOWNLOADS"] == "never"


@pytest.mark.xfail(reason="green after W2: managed installs are isolated", strict=True)
def test_managed_argv_entry_uses_isolated_install(
    cache_dir: Path, checkout: Path, recorder: _Recorder, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The production entry that adapters call carries the same isolation."""
    from mergecraft.analyzers.execution import provision_managed_argv
    from mergecraft.analyzers.registry import get_manifest
    from mergecraft.analyzers.resolve import resolve_analyzer

    monkeypatch.setenv("UV_INDEX_URL", "https://pull-request-controlled.invalid/simple")
    monkeypatch.chdir(checkout)
    manifest = get_manifest("semgrep")
    plan = resolve_analyzer(
        manifest=manifest,
        repo_root=checkout,
        managed_available=True,
        tier="trusted",
    )

    resolved = provision_managed_argv(plan, manifest=manifest, repo_root=checkout)

    assert resolved is not None
    assert (
        Path(resolved.argv[0]).resolve()
        == (cache_dir / "pip" / "semgrep" / manifest.version).resolve() / "bin" / "semgrep"
    )
    call = recorder.calls[0]
    assert "--no-config" in call["argv"]
    assert f"semgrep=={manifest.version}" in call["argv"]
    cwd = call["cwd"]
    assert cwd is not None
    assert cache_dir in Path(cwd).resolve().parents
    env = call["env"]
    assert env is not None, "the install must not inherit the process environment"
    assert "UV_INDEX_URL" not in env


def test_cached_install_is_reused(
    cache_dir: Path, checkout: Path, recorder: _Recorder, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Guard: a valid cache entry still short-circuits the install."""
    first = _install(cache_dir=cache_dir, checkout=checkout, monkeypatch=monkeypatch)
    second = _install(cache_dir=cache_dir, checkout=checkout, monkeypatch=monkeypatch)

    assert first == second
    assert first.is_file()
    assert len(recorder.calls) == 1, "a complete cache entry must not be reinstalled"
