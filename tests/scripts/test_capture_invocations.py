"""The capture script invokes each CLI exactly as the product does (D5).

For every harness the test runs the real driver against a fake CLI that records
its argv, runs the capture script against the same fake, and compares both flag
sets with ``CAPTURE_INVOCATIONS``. Drift in the product's argv or in the table
fails here instead of in the corpus.
"""

from __future__ import annotations

import asyncio
import importlib
import importlib.util
import json
import os
import stat
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple

import pytest
from tests.agents.conftest import make_agent_run_context

from mergecraft.agents import cli_runner, shared

if TYPE_CHECKING:
    from collections.abc import Callable
    from types import ModuleType

    from _pytest.monkeypatch import MonkeyPatch

_SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"

_STREAMS = {
    "claude-code": (
        '{"type": "result", "result": "ok", "usage": {"input_tokens": 1, "output_tokens": 1}}\n'
    ),
    "codex": (
        '{"type": "thread.started", "thread_id": "thread-1"}\n'
        '{"type": "turn.completed", "usage": {"input_tokens": 1, "output_tokens": 1}}\n'
    ),
    "gemini-cli": (
        '{"type": "result", "response": "ok", "usage": {"input_tokens": 1, "output_tokens": 1}}\n'
    ),
    "opencode": (
        '{"type": "step_finish", "part": {"tokens": {"input": 1, "output": 1}, "cost": 0}}\n'
    ),
}

_FAKE = r"""
import json, os, sys

with open(os.environ["CAPTURE_ARGV_LOG"], "a", encoding="utf-8") as handle:
    handle.write(json.dumps(sys.argv[1:]) + "\n")
if "--version" in sys.argv[1:]:
    sys.stdout.write(VERSION + "\n")
    sys.stdout.flush()
    raise SystemExit(0)
sys.stdout.write(STREAM)
sys.stdout.flush()
raise SystemExit(0)
"""


def _flags(argv: list[str]) -> tuple[str, ...]:
    return tuple(sorted({arg for arg in argv if arg.startswith("-") and arg != "-"}))


def _script() -> ModuleType:
    path = _SCRIPTS / "capture_external_shapes.py"
    assert path.is_file(), "scripts/capture_external_shapes.py is missing"
    spec = importlib.util.spec_from_file_location("capture_external_shapes", path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _pinned_version(module: ModuleType, source: str) -> str:
    """The version the script requires for *source*, read through its own ``_pins()``.

    The pin lives in ``docker/agent-clis/package.json``, which Dependabot moves;
    a literal here would fail every agent-CLI bump until hand-edited.
    """
    pins: dict[str, str] = module._pins()
    return pins[module.PACKAGE_BY_SOURCE[source]]


def _write_fake(bin_dir: Path, name: str, source: str, *, version: str) -> Path:
    bin_dir.mkdir(parents=True, exist_ok=True)
    script = (
        "#!"
        + sys.executable
        + "\n"
        + _FAKE.replace("STREAM", repr(_STREAMS[source])).replace("VERSION", repr(version))
    )
    path = bin_dir / name
    path.write_text(script, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


class _Driver(NamedTuple):
    source: str
    binary: str
    module_name: str
    invoke: Callable[[Any, Any, Path], Any]


def _claude(module: Any, ctx: Any, tmp_path: Path) -> Any:
    return module._run_claude_once(
        cli="claude", prompt="review this diff", ctx=ctx, mcp_config=str(tmp_path / "mcp.json")
    )


def _codex(module: Any, ctx: Any, _tmp_path: Path) -> Any:
    return module._run_codex_once(cli="codex", prompt="review this diff", ctx=ctx, mcp_config="")


def _gemini(module: Any, ctx: Any, _tmp_path: Path) -> Any:
    return module._run_gemini_once(cli="gemini", prompt="review this diff", ctx=ctx, mcp_config="")


def _opencode(module: Any, ctx: Any, _tmp_path: Path) -> Any:
    return asyncio.run(module._run_v2(cli="opencode", ctx=ctx, env={}, model=None))


_DRIVERS = (
    _Driver("claude-code", "claude", "mergecraft.agents.claude", _claude),
    _Driver("codex", "codex", "mergecraft.agents.codex", _codex),
    _Driver("gemini-cli", "gemini", "mergecraft.agents.gemini", _gemini),
    _Driver("opencode", "opencode", "mergecraft.agents.opencode", _opencode),
)


@pytest.mark.parametrize("driver", _DRIVERS, ids=[driver.source for driver in _DRIVERS])
def test_the_capture_invocation_matches_the_product(
    driver: _Driver, tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    module = _script()
    bin_dir = tmp_path / "bin"
    _write_fake(
        bin_dir, driver.binary, driver.source, version=_pinned_version(module, driver.source)
    )
    log = tmp_path / "argv.log"
    # The operator runs the capture by hand, never inside CI, so the table is the
    # non-CI argv. Pin CI off: claude otherwise adds --dangerously-skip-permissions
    # and gemini adds -y, and the assertion would depend on the runner's environment.
    monkeypatch.delenv("CI", raising=False)
    assert "-y" not in module.CAPTURE_INVOCATIONS[driver.source]
    assert "--dangerously-skip-permissions" not in module.CAPTURE_INVOCATIONS[driver.source]
    monkeypatch.setenv("CAPTURE_ARGV_LOG", str(log))
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")

    product = importlib.import_module(driver.module_name)
    stream = _STREAMS[driver.source]
    real_spawn = shared.spawn_agent_cli

    def _spawn(cmd: list[str], **kwargs: Any) -> Any:
        env = dict(kwargs.get("env") or os.environ)
        env["CAPTURE_ARGV_LOG"] = str(log)
        kwargs["env"] = env
        fake = [sys.executable, "-c", _FAKE.replace("STREAM", repr(stream)), *cmd[1:]]
        return real_spawn(fake, **kwargs)

    monkeypatch.setattr(cli_runner, "spawn_agent_cli", _spawn)
    for attribute in ("_build_env",):
        if hasattr(product, attribute):
            monkeypatch.setattr(product, attribute, lambda _ctx: {})
    if hasattr(product, "_evidence_dir"):
        monkeypatch.setattr(product, "_evidence_dir", lambda _ctx: tmp_path / "evidence")
    ctx = make_agent_run_context(tmp_path, resolved_model=None)

    driver.invoke(product, ctx, tmp_path)

    product_argv = json.loads(log.read_text(encoding="utf-8").splitlines()[0])
    log.write_text("", encoding="utf-8")
    code = module.main(
        [
            "--providers",
            driver.source,
            "--scenarios",
            "ok",
            "--out",
            str(tmp_path / "recorded"),
        ]
    )
    script_argv = json.loads(log.read_text(encoding="utf-8").splitlines()[-1])

    # A capture-only flag is one the product does not pass (none today; Gemini's
    # ``--skip-trust`` was one); once the product passes it too, it belongs in
    # CAPTURE_INVOCATIONS.
    extra = list(module.CAPTURE_ONLY_FLAGS.get(driver.source, ()))
    assert not set(extra) & set(product_argv), (
        f"the product now passes {extra}; move it into CAPTURE_INVOCATIONS"
    )
    assert code == 0
    assert (
        _flags([*product_argv, *extra])
        == _flags(script_argv)
        == _flags([*module.CAPTURE_INVOCATIONS[driver.source], *extra])
    ), (driver.source, product_argv, script_argv, module.CAPTURE_INVOCATIONS[driver.source])


def _home_overrides(env: dict[str, str]) -> set[str]:
    """Names of home-like variables ``env`` points somewhere other than this process does."""
    return {
        name
        for name, value in env.items()
        if (name == "HOME" or name.endswith(("_HOME", "CONFIG_DIR")))
        and value != os.environ.get(name)
    }


@pytest.mark.parametrize(
    "driver",
    [driver for driver in _DRIVERS if driver.source != "opencode"],
    ids=[driver.source for driver in _DRIVERS if driver.source != "opencode"],
)
def test_the_capture_isolates_the_home_the_product_isolates(
    driver: _Driver, tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    """``ISOLATED_HOME_ENV`` names exactly the home variable the product's env overrides."""
    module = _script()
    for name in ("RUNNER_TEMP", "GITHUB_WORKSPACE", "MERGECRAFT_CODEX_HOME_PARENT", "CI"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    product = importlib.import_module(driver.module_name)
    ctx = make_agent_run_context(tmp_path, resolved_model=None)

    env = product._build_env(ctx)

    home = module.ISOLATED_HOME_ENV.get(driver.source)
    expected = {home} if home else set()
    assert _home_overrides(env) == expected, (driver.source, _home_overrides(env))
