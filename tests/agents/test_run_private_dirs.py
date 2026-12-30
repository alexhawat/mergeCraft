"""One list of private run directories, enforced by every driver's file rules.

A harness chain shares one run temp dir, so each driver's read rules must cover
every harness's directory, not only its own. ``RUN_PRIVATE_CHILDREN`` in
``agents.shared`` is the single definition. The structural test launches each
registered driver's real setup path (only the process, cloud client or model
call is replaced) and requires every file it writes to sit inside a listed
directory, to be owner-only, and to hold no per-run bearer.
"""

from __future__ import annotations

import contextlib
import fnmatch
import json
import os
import shutil
import stat
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from mergecraft.agents import agents as registered_agents
from mergecraft.agents import claude, cli_runner, codex, cursor, gemini, shared
from mergecraft.agents import opencode as oc
from mergecraft.agents.shared import (
    RUN_PRIVATE_CHILDREN,
    AgentResult,
    AgentRunContext,
    ResolvedInstructions,
    run_private_dir,
    run_private_dirs,
    run_private_path_forms,
)
from mergecraft.mcp.tool_state import init_tool_state
from mergecraft.security.opencode_auth import build_opencode_zen_auth_json
from mergecraft.utils.git_setup import ASKPASS_CREDENTIALS_DIRNAME, register_run_owned_directory

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Iterator

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX file modes")

_MCP_TOKEN = "mcp-token-placeholder-3e5f"
_CODEX_LOGIN = json.dumps({"tokens": {"access_token": "codex-placeholder-not-a-credential"}})
# The drivers that run a local CLI and so write run config; the others write nothing.
_LOCAL_HARNESSES = frozenset({"claude", "codex", "gemini", "opencode"})


@pytest.fixture(autouse=True)
def _open_umask() -> Iterator[None]:
    """A permissive umask, so a file mode comes from the code and not the environment."""
    previous = os.umask(0)
    yield
    os.umask(previous)


def _ctx(tmp_path: Path, *, tmpdir: Path | None = None, run_owned: bool = True) -> AgentRunContext:
    """A run whose temp dir is ``tmp_path/run`` (or *tmpdir*) beside its checkout."""
    run_dir = tmpdir or tmp_path / "run"
    checkout = tmp_path / "checkout"
    checkout.mkdir(exist_ok=True)
    run_dir.mkdir(parents=True, exist_ok=True)
    if run_owned:
        register_run_owned_directory(str(run_dir))
    return AgentRunContext(
        payload={"shell": "restricted", "push": "restricted"},
        mcp_server_url="http://127.0.0.1:0/mcp",
        tmpdir=str(run_dir),
        subagent_denied_tools=(),
        instructions=ResolvedInstructions(system="system prompt", user="review this diff"),
        tool_state=init_tool_state(owner="acme", name="demo", dir=str(checkout)),
        mcp_auth_token=_MCP_TOKEN,
    )


# ── launching each driver's real setup path ──────────────────────────────────


class _EmptyProcess:
    def __init__(self) -> None:
        self.stdout = iter(())
        self.stderr = type("_R", (), {"read": staticmethod(lambda: "")})()
        self.pid = 4242

    def wait(self, timeout: float | None = None) -> int:
        return 0

    def poll(self) -> int:
        return 0


def _stub_cli_spawn(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    """Replace the CLI process with one that prints nothing; return the argv log."""
    spawned: list[list[str]] = []

    def _spawn(cmd: list[str], **_kwargs: Any) -> _EmptyProcess:
        spawned.append(list(cmd))
        return _EmptyProcess()

    monkeypatch.setattr(cli_runner, "spawn_agent_cli", _spawn)
    monkeypatch.setattr(
        cli_runner, "track_process_group", lambda *_a, **_k: contextlib.nullcontext()
    )
    monkeypatch.setattr(cli_runner, "wait_or_kill_process_group", lambda proc, timeout: proc.wait())
    return spawned


async def _launch_claude(ctx: AgentRunContext, monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    spawned = _stub_cli_spawn(monkeypatch)
    claude._run_claude_once(
        cli="/usr/bin/claude",
        prompt="review this diff",
        ctx=ctx,
        mcp_config=claude.write_mcp_config(ctx),
    )
    return spawned


async def _launch_codex(ctx: AgentRunContext, monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    monkeypatch.setenv(codex.CODEX_AUTH_ENV, _CODEX_LOGIN)
    spawned = _stub_cli_spawn(monkeypatch)
    codex._run_codex_once(
        cli="/usr/bin/codex",
        prompt="review this diff",
        ctx=ctx,
        mcp_config=codex.write_mcp_config(ctx),
    )
    return spawned


async def _launch_gemini(ctx: AgentRunContext, monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    spawned = _stub_cli_spawn(monkeypatch)
    gemini._run_gemini_once(
        cli="/usr/bin/gemini",
        prompt="review this diff",
        ctx=ctx,
        mcp_config=gemini.write_mcp_config(ctx),
    )
    return spawned


async def _launch_opencode(
    ctx: AgentRunContext, monkeypatch: pytest.MonkeyPatch
) -> list[list[str]]:
    monkeypatch.setenv(oc.OPENCODE_AUTH_ENV, build_opencode_zen_auth_json("zen-placeholder"))
    spawned: list[list[str]] = []

    async def _install(_token: str | None = None) -> str:
        return "/usr/bin/opencode"

    async def _run_v2(*, cli: str, **_kwargs: Any) -> AgentResult:
        spawned.append([cli])
        return AgentResult(success=True, output="ok")

    monkeypatch.setattr(oc, "_install", _install)
    monkeypatch.setattr(oc, "_opencode_major_version", lambda _cli: 2)
    monkeypatch.setattr(oc, "_run_v2", _run_v2)
    await oc._run(ctx)
    return spawned


async def _launch_cursor(ctx: AgentRunContext, monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    monkeypatch.setenv("CURSOR_API_KEY", "cursor-placeholder-key")
    launched: list[list[str]] = []

    class _CloudClient:
        def __init__(self, *, api_key: str) -> None:
            del api_key

        async def create_cloud_agent(self, **_payload: object) -> dict[str, str]:
            launched.append(["cursor-cloud"])
            return {"id": "run-1"}

        async def get_run(self, run_id: str) -> dict[str, object]:
            return {"id": run_id, "status": "completed", "result": "done"}

        async def list_artifacts(self, _run_id: str) -> list[dict[str, str]]:
            return []

    monkeypatch.setattr(cursor, "CursorCloudClient", _CloudClient)
    # A URL the cloud can reach, so the request carries the MCP server entry.
    ctx.mcp_server_url = "https://mcp.example.test/mcp"
    await cursor._run_cursor_once(ctx=ctx)
    return launched


async def _launch_agents_sdk(
    ctx: AgentRunContext, monkeypatch: pytest.MonkeyPatch
) -> list[list[str]]:
    pytest.importorskip("agents")
    from mergecraft.agents_sdk import driver

    launched: list[list[str]] = []

    class _McpServer:
        def __init__(self, **_kwargs: Any) -> None:
            self.name = "mergecraft"

        async def __aenter__(self) -> _McpServer:
            return self

        async def __aexit__(self, *_exc: object) -> None:
            return None

    class _ModelRun:
        final_output = "done"

        def to_input_list(self) -> list[Any]:
            return []

    class _Runner:
        @staticmethod
        async def run(*_args: Any, **_kwargs: Any) -> _ModelRun:
            launched.append(["agents-sdk"])
            return _ModelRun()

    monkeypatch.setenv("OPENAI_API_KEY", "openai-placeholder-key")
    monkeypatch.setattr(driver, "MCPServerStreamableHttp", _McpServer)
    monkeypatch.setattr(driver, "Runner", _Runner)
    await driver.run(ctx)
    return launched


# Each entry runs one driver's setup and returns what it launched (argv per spawn).
_LAUNCHERS: dict[
    str, Callable[[AgentRunContext, pytest.MonkeyPatch], Awaitable[list[list[str]]]]
] = {
    "agents-sdk": _launch_agents_sdk,
    "claude": _launch_claude,
    "codex": _launch_codex,
    "cursor": _launch_cursor,
    "gemini": _launch_gemini,
    "opencode": _launch_opencode,
}


def _files(roots: tuple[Path, ...]) -> set[Path]:
    return {
        path
        for root in roots
        for path in root.rglob("*")
        if path.is_file() and not path.is_symlink()
    }


def test_every_registered_driver_has_a_launch_entry() -> None:
    """A driver added to the registry must be added to the structural test too."""
    assert sorted(_LAUNCHERS) == sorted(registered_agents)


@pytest.mark.parametrize("agent_id", sorted(_LAUNCHERS))
async def test_a_driver_writes_only_private_owner_only_files_without_the_bearer(
    agent_id: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx = _ctx(tmp_path)
    # The test's own tree and the per-test HOME, where a relocated home would land.
    roots = (tmp_path, Path(os.environ["HOME"]))
    before = _files(roots)

    launched = await _LAUNCHERS[agent_id](ctx, monkeypatch)

    written = sorted(_files(roots) - before)
    private = [directory.resolve() for directory in run_private_dirs(ctx)]
    outside = [
        str(path)
        for path in written
        if not any(path.resolve().is_relative_to(directory) for directory in private)
    ]
    wider_mode = [
        (str(path), oct(stat.S_IMODE(path.stat().st_mode)))
        for path in written
        if stat.S_IMODE(path.stat().st_mode) != 0o600
    ]
    holding_token = [
        str(path)
        for path in written
        if _MCP_TOKEN in path.read_text(encoding="utf-8", errors="replace")
    ]
    assert launched, "the driver never reached its launch step"
    assert bool(written) == (agent_id in _LOCAL_HARNESSES)
    assert outside == []
    assert wider_mode == []
    assert holding_token == []


# ── the list itself ──────────────────────────────────────────────────────────


def test_the_git_credential_helper_directory_is_listed() -> None:
    assert ASKPASS_CREDENTIALS_DIRNAME in RUN_PRIVATE_CHILDREN


def test_an_unlisted_child_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="not a private run directory"):
        run_private_dir(tmp_path, "scratch")


def test_a_driver_cannot_write_into_a_directory_taken_off_the_list(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    remaining = tuple(child for child in RUN_PRIVATE_CHILDREN if child != ".gemini")
    monkeypatch.setattr(shared, "RUN_PRIVATE_CHILDREN", remaining)

    with pytest.raises(ValueError, match="not a private run directory"):
        gemini.write_mcp_config(_ctx(tmp_path))


def test_every_listed_child_of_the_temp_dir_is_private(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path)

    listed = {Path(ctx.tmpdir) / child for child in RUN_PRIVATE_CHILDREN}

    assert listed <= set(run_private_dirs(ctx))


def test_a_relocated_codex_home_root_is_private(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A temp dir Codex cannot use moves its home elsewhere; that place is private too."""
    monkeypatch.setattr(codex, "_FORBIDDEN_TEMP_ROOTS", (str(tmp_path),))
    ctx = _ctx(tmp_path)

    root = codex.codex_home_root(ctx)

    assert not root.is_relative_to(ctx.tmpdir)
    assert codex._codex_home(ctx).parent == root
    assert root in run_private_dirs(ctx)
    assert root.as_posix() in run_private_path_forms(ctx)


# ── OpenCode: ``external_directory`` and ``read`` ────────────────────────────


def _last_match(rules: dict[str, str], requested: str) -> str | None:
    """Resolve ``requested`` the way OpenCode does: the last matching rule wins."""
    verdict = None
    for pattern, action in rules.items():
        if fnmatch.fnmatchcase(requested, pattern.replace("**", "*")):
            verdict = action
    return verdict


def _opencode_permission(ctx: AgentRunContext) -> dict[str, Any]:
    config = json.loads(oc.build_security_config(ctx, "anthropic/claude-sonnet"))
    return config["permission"]


def _not_denied(rules: dict[str, str], forms: list[str]) -> list[str]:
    """The private directories, or files under them, that *rules* do not deny."""
    probes = [probe for form in forms for probe in (form, f"{form}/nested/file.json")]
    return [probe for probe in probes if _last_match(rules, probe) != "deny"]


def test_opencode_denies_every_private_directory(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path)
    forms = run_private_path_forms(ctx)

    permission = _opencode_permission(ctx)

    assert len(forms) >= len(RUN_PRIVATE_CHILDREN)
    assert _not_denied(permission["external_directory"], forms) == []
    assert _not_denied(permission["read"], forms) == []


def test_opencode_denies_private_directories_of_a_temp_dir_inside_the_checkout(
    tmp_path: Path,
) -> None:
    """The checkout grant does not open a temp dir placed inside it, run-owned or not."""
    ctx = _ctx(tmp_path, tmpdir=tmp_path / "checkout" / "run-temp", run_owned=False)
    forms = run_private_path_forms(ctx)

    permission = _opencode_permission(ctx)

    assert len(forms) >= len(RUN_PRIVATE_CHILDREN)
    assert _not_denied(permission["external_directory"], forms) == []
    assert _not_denied(permission["read"], forms) == []


def test_opencode_spilled_tool_output_stays_readable(tmp_path: Path) -> None:
    """The re-allow covers the tool-output directory only, in both rule maps."""
    ctx = _ctx(tmp_path)
    data_home = (Path(ctx.tmpdir) / "opencode-xdg-data" / "opencode").resolve().as_posix()

    permission = _opencode_permission(ctx)

    verdicts = {
        (name, probe): _last_match(permission[name], f"{data_home}/{probe}")
        for name in ("external_directory", "read")
        for probe in ("tool-output/part.txt", "auth.json")
    }
    assert verdicts == {
        ("external_directory", "tool-output/part.txt"): "allow",
        ("external_directory", "auth.json"): "deny",
        ("read", "tool-output/part.txt"): "allow",
        ("read", "auth.json"): "deny",
    }


# ── Claude: ``Read`` / ``Edit`` ──────────────────────────────────────────────


async def test_claude_denies_read_and_edit_of_every_private_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx = _ctx(tmp_path)
    forms = run_private_path_forms(ctx)

    argv = (await _launch_claude(ctx, monkeypatch))[0]

    rules = set(argv[argv.index("--disallowedTools") + 1].split(","))
    expected = {
        f"{verb}(//{form.lstrip('/')}{suffix})"
        for form in forms
        for verb in ("Read", "Edit")
        for suffix in ("", "/**")
    }
    assert len(forms) >= len(RUN_PRIVATE_CHILDREN)
    assert expected - rules == set()


# ── Codex: the review profile's ``filesystem`` table ─────────────────────────


def _codex_filesystem_table(ctx: AgentRunContext) -> dict[str, str]:
    config = tomllib.loads(Path(codex.write_mcp_config(ctx)).read_text(encoding="utf-8"))
    return config["permissions"][codex.CODEX_REVIEW_PERMISSION_PROFILE]["filesystem"]


def _expected_codex_table(ctx: AgentRunContext) -> dict[str, str]:
    """``none`` for each private directory; under the Codex home root, the logins only."""
    root = codex.codex_home_root(ctx)
    directories = [directory for directory in run_private_dirs(ctx) if directory != root]
    table = {
        form: "none"
        for directory in directories
        for form in (directory.as_posix(), directory.resolve().as_posix())
    }
    for form in (root.as_posix(), root.resolve().as_posix()):
        table[f"{form}/*/auth.json"] = "none"
    return table


@pytest.mark.parametrize("relocated", [False, True], ids=["home-in-temp-dir", "home-relocated"])
def test_codex_review_profile_denies_every_private_directory(
    relocated: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(codex, "_FORBIDDEN_TEMP_ROOTS", (str(tmp_path),) if relocated else ())
    ctx = _ctx(tmp_path)

    table = _codex_filesystem_table(ctx)

    assert codex.codex_home_root(ctx).is_relative_to(ctx.tmpdir) is not relocated
    assert len(table) >= len(RUN_PRIVATE_CHILDREN)
    assert table == _expected_codex_table(ctx)


@pytest.mark.integration
@pytest.mark.skipif(shutil.which("codex") is None, reason="codex CLI not installed")
def test_the_real_codex_sandbox_refuses_every_private_directory(tmp_path: Path) -> None:
    """``codex sandbox`` under the driver-written config cannot read a private file.

    Skips when the CLI is absent or its platform sandbox cannot start here (a
    container that is already namespaced). Nothing reaches the network.
    """
    cli = shutil.which("codex")
    assert cli is not None
    ctx = _ctx(tmp_path)
    home = codex._codex_home(ctx)
    config_path = Path(codex.write_mcp_config(ctx))
    readable = Path(ctx.tmpdir) / "review.diff"
    readable.write_text("readable-marker", encoding="utf-8")
    sibling_home = home.parent / "another-run"
    private_files = [directory / "probe.txt" for directory in run_private_dirs(ctx)]
    private_files = [path for path in private_files if path.parent != home.parent]
    private_files += [home / "auth.json", sibling_home / "auth.json"]
    for path in private_files:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("private-marker", encoding="utf-8")

    def _cat(path: Path) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [cli, "sandbox", "--", "cat", str(path)],
            cwd=tmp_path / "checkout",
            env={
                "PATH": os.environ.get("PATH", ""),
                "HOME": os.environ["HOME"],
                "CODEX_HOME": str(home),
            },
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )

    control = _cat(readable)
    if control.returncode != 0 and codex.is_user_namespace_failure(
        f"{control.stdout}\n{control.stderr}"
    ):
        pytest.skip("the Codex platform sandbox cannot start in this environment")
    results = {str(path): _cat(path) for path in private_files}

    shown = [path for path, done in results.items() if "private-marker" in done.stdout]
    not_refused = [path for path, done in results.items() if done.returncode == 0]
    assert config_path.parent == home
    assert control.stdout == "readable-marker"
    assert len(results) >= len(RUN_PRIVATE_CHILDREN)
    assert shown == []
    assert not_refused == []


# ── Gemini: no rule surface, so nothing may widen its workspace ──────────────


async def test_gemini_adds_no_directory_to_its_workspace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The CLI's file tools stay inside the checkout; the run adds no other directory."""
    ctx = _ctx(tmp_path)

    argv = (await _launch_gemini(ctx, monkeypatch))[0]

    settings = json.loads(
        (Path(ctx.tmpdir) / ".gemini" / "settings.json").read_text(encoding="utf-8")
    )
    assert "--include-directories" not in argv
    assert "includeDirectories" not in settings.get("context", {})
