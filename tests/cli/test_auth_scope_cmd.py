"""RED contracts for ``mergecraft auth <provider> --scope`` (issue #221 / D11).

Wave plan: ``.ignorelocal/waves/open-issues-sweep-2026-08-19-wave-plan.md``
Batch F / W23 — test-creator. Issue #221: every ``mergecraft auth <provider>``
command except ``logfire`` persists the captured credential **only** through
``gh secret set``, so a contributor who authenticates cannot then run the CLI
locally — the credential exists in GitHub Actions secrets and nowhere else.

D11 (plan line 183) scopes the fix to the provider commands that capture a credential
the local runtime reads out of ``os.environ``: ``codex``, ``claude``,
``gemini``, ``cursor``, ``tokenhub``, ``minimax`` (``nous`` was removed with
the built-in Nous provider).
``logfire`` is excluded — it is the reference implementation this suite copies
(``cli/auth_cmd.py:583-733``) and its default is ``both``, not ``github``.

What is pinned here:

- ``--scope local`` writes the credential into ``.env`` and **succeeds without
  a working ``gh``**: neither ``_get_gh_token`` nor ``_parse_git_remote`` nor
  the secret setter may be reached, and the command still exits 0.
- The local write is asserted by **reading the value back** with
  ``dotenv_values`` under the key the runtime resolves (``CODEX_AUTH_JSON``,
  ``NOUS_API_KEY``, …). A write that lands an empty or unparseable value fails.
- **default (no flag) and ``--scope github``** are today's behaviour exactly —
  one ``gh secret set``, no ``.env`` touched. The no-flag arms are **green
  today** and must stay green: they are the #221 compatibility guard.
- ``--scope both`` does both, and a failed ``gh secret set`` with a successful
  local write is **partial success** (exit 0 + warning) — the contract
  ``auth logfire`` already implements at ``cli/auth_cmd.py:717-734``.
- ``auth codex`` captures its credential inside an isolated ``CODEX_HOME``
  tempdir that is then deleted (``cli/auth_cmd.py:123-138``). The local write
  must carry the captured bytes, not the empty string a post-cleanup re-read
  would produce — pinned by exact round-trip equality against the payload the
  faked ``codex login`` wrote.
- An invalid ``--scope`` value is rejected by ``_normalise_scope``'s existing
  contract: ``typer.Exit(1)`` plus a message naming the three valid values.

No test in this file touches a real ``.env``, a real credential, ``gh``,
``git``, ``codex``, or the network. ``MERGECRAFT_ENV`` pins every ``.env``
write to ``tmp_path``; every provider validator is stubbed.
"""

from __future__ import annotations

import getpass
import inspect
import json
import subprocess
from typing import TYPE_CHECKING, Any

import pytest
from dotenv import dotenv_values
from typer.testing import CliRunner

from mergecraft.cli.app import app
from mergecraft.cli.exits import CLI_CONFIGURATION_EXIT_CODE, CLI_USAGE_EXIT_CODE

if TYPE_CHECKING:
    from pathlib import Path

    from _pytest.monkeypatch import MonkeyPatch

runner = CliRunner()

_REAL_SUBPROCESS_RUN = subprocess.run

# D11's provider set → the env key the local runtime reads for that provider.
PROVIDERS: list[tuple[str, str]] = [
    ("codex", "CODEX_AUTH_JSON"),
    ("claude", "CLAUDE_CODE_OAUTH_TOKEN"),
    ("gemini", "GEMINI_API_KEY"),
    ("cursor", "CURSOR_API_KEY"),
    ("tokenhub", "TOKENHUB_API_KEY"),
    ("minimax", "MERGECRAFT_CUSTOM_PROVIDER_API_KEY"),
]

# Single-line JSON, so the round-trip arms above assert the value verbatim and
# ``_single_line_credential`` is a no-op for them. The multi-line shape a real
# ``codex login`` writes is pinned separately by ``PRETTY_CODEX_PAYLOAD``.
CODEX_AUTH_PAYLOAD = (
    '{"tokens": {"access_token": "codex-red-access", "refresh_token": "codex-red-refresh"}, '
    '"last_refresh": "2026-08-19T00:00:00Z"}'
)
# What ``codex login`` actually leaves in ``~/.codex/auth.json``: pretty-printed
# across several lines. A ``.env`` entry is one line, so this is the payload
# ``_single_line_credential`` exists for.
PRETTY_CODEX_PAYLOAD = json.dumps(json.loads(CODEX_AUTH_PAYLOAD), indent=2)
# ``sk-ant-oat`` prefix so ``auth claude`` takes the no-warning branch.
CLAUDE_TOKEN = "sk-ant-oat-scope-red-token"

CREDENTIALS: dict[str, str] = {
    "codex": CODEX_AUTH_PAYLOAD,
    "claude": CLAUDE_TOKEN,
    "gemini": "gemini-scope-red-key",
    "cursor": "cursor-scope-red-key",
    "tokenhub": "tokenhub-scope-red-key",
    "minimax": "minimax-scope-red-key",
}

PRESERVED_KEY = "MERGECRAFT_SCOPE_RED_PRESERVED"
PRESERVED_VALUE = "keep-me"


def _load_auth_cmd() -> Any:
    """Lazy import so a missing symbol fails with a clear message, not at collection."""
    try:
        from mergecraft.cli import auth_cmd

        return auth_cmd
    except ImportError as exc:
        pytest.fail(f"mergecraft.cli.auth_cmd not importable: {exc}")


# Every credential validator this suite must neutralise. Named explicitly so a
# rename cannot turn the discovery loop below into a silent no-op that lets the
# whole suite start making real HTTP calls (T2).
EXPECTED_VALIDATORS = frozenset(
    {
        "_validate_gemini_api_key",
        "_validate_cursor_api_key",
        "_validate_openai_compatible_key",
        "_validate_minimax_api_key",
        "_validate_logfire_token",
    }
)


def _stub_validators(module: Any, monkeypatch: MonkeyPatch) -> None:
    """Make every ``_validate_*`` helper accept, so no test reaches the network."""
    stubbed = {name for name in dir(module) if name.startswith("_validate_")}
    missing = EXPECTED_VALIDATORS - stubbed
    assert not missing, (
        f"{sorted(missing)} no longer exist on mergecraft.cli.auth_cmd — this helper would "
        "stop stubbing them and the suite would make real network calls. Update "
        "EXPECTED_VALIDATORS deliberately."
    )
    for name in stubbed:
        monkeypatch.setattr(module, name, lambda *_a, **_kw: True)


class GhRecorder:
    """Records the gh-facing helper calls a subcommand makes."""

    def __init__(self) -> None:
        self.token_calls = 0
        self.remote_calls = 0
        self.permission_calls = 0
        self.secrets: list[dict[str, str]] = []
        self.secret_result = True

    def install(self, module: Any, monkeypatch: MonkeyPatch) -> None:
        """Replace ``_get_gh_token`` / ``_parse_git_remote`` / the secret setter."""

        def _token() -> str:
            self.token_calls += 1
            return "gh-token"

        def _remote() -> tuple[str, str]:
            self.remote_calls += 1
            return "acme", "widgets"

        def _secret(*, name: str, value: str, repo_slug: str) -> bool:
            self.secrets.append({"name": name, "value": value, "repo_slug": repo_slug})
            return self.secret_result

        def _permission(*_args: object, **_kwargs: object) -> None:
            self.permission_calls += 1

        monkeypatch.setattr(module, "_verify_github_secret_access", _permission)
        monkeypatch.setattr(module, "_get_gh_token", _token)
        monkeypatch.setattr(module, "_parse_git_remote", _remote)
        from tests.support.credential_names import name

        monkeypatch.setattr(module, name(module, "set_gh_secret"), _secret)

    @property
    def touched_gh(self) -> bool:
        """True when any gh-facing helper ran."""
        return bool(self.token_calls or self.remote_calls or self.permission_calls or self.secrets)


class CodexLoginStub:
    """Fakes ``codex login --device-auth`` writing ``auth.json`` into ``CODEX_HOME``."""

    def __init__(self, payload: str) -> None:
        self.payload = payload
        self.homes: list[Path] = []

    def install(self, module: Any, monkeypatch: MonkeyPatch) -> None:
        """Stub the PATH probe and the ``subprocess.run`` that mints the credential."""
        from pathlib import Path as _Path

        monkeypatch.setattr(module.shutil, "which", lambda _name: "/usr/bin/codex")

        def _run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[Any]:
            # ``subprocess`` is one shared module, so this patch also sees the
            # ``.env`` writer's ``git`` tracking probe; only the codex login is faked.
            env = kwargs.get("env") or {}
            if "CODEX_HOME" not in env:
                return _REAL_SUBPROCESS_RUN(cmd, **kwargs)
            home = _Path(env["CODEX_HOME"])
            self.homes.append(home)
            (home / "auth.json").write_text(self.payload, encoding="utf-8")
            return subprocess.CompletedProcess(cmd, 0)

        monkeypatch.setattr(module.subprocess, "run", _run)


def _arrange_provider(
    provider: str, module: Any, monkeypatch: MonkeyPatch
) -> tuple[str, CodexLoginStub | None]:
    """Wire the credential-capture side of one provider; return its value."""
    value = CREDENTIALS[provider]
    _stub_validators(module, monkeypatch)
    if provider == "codex":
        stub = CodexLoginStub(value)
        stub.install(module, monkeypatch)
        return value, stub
    monkeypatch.setattr(getpass, "getpass", lambda _prompt: value)
    return value, None


def _pin_env_path(tmp_path: Path, monkeypatch: MonkeyPatch, *, precreate: bool) -> Path:
    """Point ``_local_env_path`` at a temp file so no real ``.env`` is touched."""
    env_path = tmp_path / ".env"
    monkeypatch.setenv("MERGECRAFT_ENV", str(env_path))
    if precreate:
        env_path.write_text(f"{PRESERVED_KEY}={PRESERVED_VALUE}\n", encoding="utf-8")
    return env_path


def _read_back(env_path: Path, key: str) -> str | None:
    """Return the value a local run would resolve for ``key`` from ``env_path``."""
    return dotenv_values(str(env_path)).get(key)


def _flat(result: Any) -> str:
    """Collapse CLI output to a single whitespace-normalised lower-case line."""
    return " ".join((result.stdout + result.stderr).split()).lower()


# ── --scope local: writes .env, needs no working gh ──────────────────────────


@pytest.mark.parametrize(("provider", "env_key"), PROVIDERS)
def test_auth_scope_local_writes_env_without_gh(
    provider: str, env_key: str, tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    """``--scope local`` lands a readable credential in ``.env`` and never touches gh.

    This is the whole of #221: a contributor with no ``gh`` auth and no network
    must still end up with a credential the local CLI can read. The assertion
    is a *round trip* — ``dotenv_values`` resolves the key to the captured
    value — so an attempted-but-empty write cannot pass.
    """
    module = _load_auth_cmd()
    value, _ = _arrange_provider(provider, module, monkeypatch)
    gh = GhRecorder()
    gh.secret_result = False  # a machine with no gh auth
    gh.install(module, monkeypatch)
    env_path = _pin_env_path(tmp_path, monkeypatch, precreate=True)

    result = runner.invoke(app, ["auth", provider, "--scope", "local"])

    assert result.exit_code == 0, _flat(result)
    assert not gh.touched_gh, (
        f"--scope local must not reach gh; token={gh.token_calls} "
        f"remote={gh.remote_calls} secrets={gh.secrets}"
    )
    assert _read_back(env_path, env_key) == value
    assert _read_back(env_path, PRESERVED_KEY) == PRESERVED_VALUE


# ── --scope github: today's behaviour, .env untouched ───────────────────────


@pytest.mark.parametrize(("provider", "env_key"), PROVIDERS)
def test_auth_scope_github_writes_secret_only(
    provider: str, env_key: str, tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    """Explicit ``--scope github`` sets the Actions secret and writes no ``.env``."""
    module = _load_auth_cmd()
    value, _ = _arrange_provider(provider, module, monkeypatch)
    gh = GhRecorder()
    gh.install(module, monkeypatch)
    env_path = _pin_env_path(tmp_path, monkeypatch, precreate=False)

    result = runner.invoke(app, ["auth", provider, "--scope", "github"])

    assert result.exit_code == 0, _flat(result)
    assert [record["name"] for record in gh.secrets] == [env_key]
    assert gh.secrets[0]["value"] == value
    assert gh.secrets[0]["repo_slug"] == "acme/widgets"
    assert not env_path.exists(), f"--scope github must not create {env_path}"


# ── --scope both: both layers ───────────────────────────────────────────────


@pytest.mark.parametrize(("provider", "env_key"), PROVIDERS)
def test_auth_scope_both_writes_env_and_secret(
    provider: str, env_key: str, tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    """``--scope both`` writes the local ``.env`` **and** sets the Actions secret."""
    module = _load_auth_cmd()
    value, _ = _arrange_provider(provider, module, monkeypatch)
    gh = GhRecorder()
    gh.install(module, monkeypatch)
    env_path = _pin_env_path(tmp_path, monkeypatch, precreate=True)

    result = runner.invoke(app, ["auth", provider, "--scope", "both"])

    assert result.exit_code == 0, _flat(result)
    assert [record["name"] for record in gh.secrets] == [env_key]
    assert gh.secrets[0]["value"] == value
    assert _read_back(env_path, env_key) == value


# ── compatibility guard: no flag == today's github-only behaviour (green) ────


@pytest.mark.parametrize(("provider", "env_key"), PROVIDERS)
def test_auth_default_scope_is_github_only(
    provider: str, env_key: str, tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    """No ``--scope`` flag → exactly today's behaviour: one secret, no ``.env``.

    Green **before and after** W24 by construction (D11 keeps ``github`` the
    default). This is the #221 compatibility guard: if W24 flips the default to
    ``local`` or ``both``, every existing operator's flow changes silently and
    these seven arms are what says so.
    """
    module = _load_auth_cmd()
    value, _ = _arrange_provider(provider, module, monkeypatch)
    gh = GhRecorder()
    gh.install(module, monkeypatch)
    env_path = _pin_env_path(tmp_path, monkeypatch, precreate=False)

    result = runner.invoke(app, ["auth", provider])

    assert result.exit_code == 0, _flat(result)
    assert [record["name"] for record in gh.secrets] == [env_key]
    assert gh.secrets[0]["value"] == value
    assert not env_path.exists(), (
        f"the default scope must stay github-only; {env_path} was written with "
        f"{env_path.read_text(encoding='utf-8') if env_path.exists() else '<absent>'}"
    )


# ── invalid --scope: _normalise_scope's existing contract ───────────────────


@pytest.mark.parametrize(("provider", "env_key"), PROVIDERS)
def test_auth_rejects_unknown_scope(
    provider: str, env_key: str, tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    """An unknown ``--scope`` exits with ``CLI_USAGE_EXIT_CODE`` naming valid values.

    After Batch AD (#341), invalid ``--scope`` is a usage error (exit 2), with
    a message listing ``local``, ``github`` and ``both``. Nothing is captured or
    written first.
    """
    module = _load_auth_cmd()
    _arrange_provider(provider, module, monkeypatch)
    monkeypatch.setattr(getpass, "getpass", lambda _prompt: "must-not-prompt")
    gh = GhRecorder()
    gh.install(module, monkeypatch)
    env_path = _pin_env_path(tmp_path, monkeypatch, precreate=False)

    result = runner.invoke(app, ["auth", provider, "--scope", "everywhere"])

    assert result.exit_code == CLI_USAGE_EXIT_CODE, (
        f"expected usage exit {CLI_USAGE_EXIT_CODE}, got {result.exit_code}: {_flat(result)}"
    )
    output = _flat(result)
    assert "expected one of" in output, output
    for valid in ("local", "github", "both"):
        assert valid in output, output
    assert gh.secrets == []
    assert not env_path.exists()


# ── the tempdir-ordering half of #221 (auth codex only) ─────────────────────


def test_auth_codex_scope_local_persists_the_captured_auth_json(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    """The local write carries the ``auth.json`` bytes, not a post-cleanup empty read.

    ``auth codex`` mints its credential inside a ``tempfile.TemporaryDirectory``
    used as ``CODEX_HOME`` and lets it be deleted on block exit
    (``cli/auth_cmd.py:123-138``). A local-scope write bolted on *after* that
    teardown would re-read a path that no longer exists and persist nothing —
    and a test that only asserts "``_dotenv_set_key`` was called" would pass.

    So the assertion is on the **content**: the value handed to
    ``_dotenv_set_key`` is the exact payload the faked login wrote, it is
    non-empty, it parses back as the same JSON object, and it survives a
    ``dotenv_values`` round trip. Ordering itself is deliberately *not*
    asserted — an implementation that keeps the value in scope and writes after
    teardown is correct, and pinning call order would reject it.
    """
    module = _load_auth_cmd()
    value, codex = _arrange_provider("codex", module, monkeypatch)
    assert codex is not None
    gh = GhRecorder()
    gh.install(module, monkeypatch)
    env_path = _pin_env_path(tmp_path, monkeypatch, precreate=False)

    real_set_key = module._dotenv_set_key
    written: list[tuple[str, str]] = []

    def _spy(path: str, key: str, val: str, **kwargs: Any) -> Any:
        written.append((key, val))
        return real_set_key(path, key, val, **kwargs)

    monkeypatch.setattr(module, "_dotenv_set_key", _spy)

    result = runner.invoke(app, ["auth", "codex", "--scope", "local"])

    assert result.exit_code == 0, _flat(result)
    assert codex.homes, "the faked codex login never ran"
    assert not codex.homes[0].exists(), "the isolated CODEX_HOME must still be cleaned up"

    codex_writes = [val for key, val in written if key == "CODEX_AUTH_JSON"]
    assert codex_writes, f"CODEX_AUTH_JSON was never written; saw {[k for k, _ in written]}"
    assert codex_writes[-1] == value, (
        "the persisted CODEX_AUTH_JSON must be the captured auth.json verbatim; "
        f"got {codex_writes[-1]!r}"
    )
    assert json.loads(codex_writes[-1])["tokens"]["access_token"] == "codex-red-access"
    assert _read_back(env_path, "CODEX_AUTH_JSON") == value


# ── partial success under --scope both (the logfire contract) ───────────────


def test_auth_codex_scope_both_survives_a_failed_gh_secret_set(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    """A failed ``gh secret set`` with a good local write is partial success.

    Pinned to match ``auth logfire`` (``cli/auth_cmd.py:717-734``): the gh half
    failing prints a warning pointing at the repo settings page and the command
    still exits 0, because the operator did get a usable local credential.
    """
    module = _load_auth_cmd()
    value, _ = _arrange_provider("codex", module, monkeypatch)
    gh = GhRecorder()
    gh.secret_result = False
    gh.install(module, monkeypatch)
    env_path = _pin_env_path(tmp_path, monkeypatch, precreate=False)

    result = runner.invoke(app, ["auth", "codex", "--scope", "both"])

    assert result.exit_code == 0, _flat(result)
    assert [record["name"] for record in gh.secrets] == ["CODEX_AUTH_JSON"]
    assert _read_back(env_path, "CODEX_AUTH_JSON") == value
    output = _flat(result)
    assert "warning" in output or "manually" in output, output


def test_auth_codex_scope_both_bails_when_neither_half_lands(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    """Both halves failing is a hard failure, not a silent success.

    The other side of the partial-success contract
    (``cli/auth_cmd.py:730-734``): when the local write *and* the secret write
    both fail, the operator must be told nothing was saved.
    """
    module = _load_auth_cmd()
    _arrange_provider("codex", module, monkeypatch)
    gh = GhRecorder()
    gh.secret_result = False
    gh.install(module, monkeypatch)
    _pin_env_path(tmp_path, monkeypatch, precreate=False)
    from tests.support.credential_names import name

    monkeypatch.setattr(module, name(module, "write_env_value"), lambda *_a, **_kw: False)

    result = runner.invoke(app, ["auth", "codex", "--scope", "both"])

    assert result.exit_code != 0, _flat(result)
    assert "nothing was written" in _flat(result), _flat(result)


# ── multi-line credential compaction (W25 pin) ──────────────────────────────


def _arrange_pretty_codex(module: Any, monkeypatch: MonkeyPatch) -> CodexLoginStub:
    """Wire ``auth codex`` so the faked login writes a pretty-printed ``auth.json``."""
    _stub_validators(module, monkeypatch)
    stub = CodexLoginStub(PRETTY_CODEX_PAYLOAD)
    stub.install(module, monkeypatch)
    return stub


def _env_lines(env_path: Path) -> list[str]:
    """Return the non-empty lines of ``env_path`` as written on disk."""
    return [line for line in env_path.read_text(encoding="utf-8").splitlines() if line.strip()]


def test_multiline_credential_is_compacted_to_one_env_line(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    """A pretty-printed ``auth.json`` lands as a single, equivalent ``.env`` line.

    ``codex login`` really does pretty-print (``~/.codex/auth.json`` is ten
    lines), and a ``.env`` entry is one line — so this is the normal case for
    ``CODEX_AUTH_JSON``, not a corner one. The assertion is deliberately
    three-part: **one** line on disk (a raw multi-line write would leave the
    tail as junk keys), the value round-trips out through ``dotenv_values``,
    and it re-parses to the *same object* as the original — semantic equality,
    not byte equality, because compaction legitimately changes the bytes.
    """
    module = _load_auth_cmd()
    _arrange_pretty_codex(module, monkeypatch)
    gh = GhRecorder()
    gh.install(module, monkeypatch)
    env_path = _pin_env_path(tmp_path, monkeypatch, precreate=False)

    result = runner.invoke(app, ["auth", "codex", "--scope", "local"])

    assert result.exit_code == 0, _flat(result)
    assert len(_env_lines(env_path)) == 1, _env_lines(env_path)
    stored = _read_back(env_path, "CODEX_AUTH_JSON")
    assert stored is not None
    assert "\n" not in stored
    assert json.loads(stored) == json.loads(PRETTY_CODEX_PAYLOAD)


def test_multiline_non_json_credential_bails_instead_of_writing(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    """A multi-line value that is not JSON must fail loudly, not write a broken entry.

    Compaction is JSON-shaped re-serialisation, so a multi-line credential
    that is not JSON has no safe flattening. The contract is a configuration
    error (exit 30) naming the key, and — the half that actually matters — **no**
    ``.env`` written at all, rather than a first line plus orphaned junk.
    """
    module = _load_auth_cmd()
    _stub_validators(module, monkeypatch)
    monkeypatch.setattr(getpass, "getpass", lambda _prompt: "-----BEGIN KEY-----\nabc\n")
    gh = GhRecorder()
    gh.install(module, monkeypatch)
    env_path = _pin_env_path(tmp_path, monkeypatch, precreate=False)

    result = runner.invoke(app, ["auth", "tokenhub", "--scope", "local"])

    assert result.exit_code == CLI_CONFIGURATION_EXIT_CODE, _flat(result)
    output = _flat(result)
    assert "tokenhub_api_key" in output, output
    assert not env_path.exists(), env_path.read_text(encoding="utf-8")


def test_gh_secret_receives_the_uncompacted_payload(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    """W0 landing strip — both local and ``gh secret set`` paths are compacted.

    Plan 13 W0 applies ``_single_line_credential()`` to the Actions secret write
    so multi-line JSON does not mask every ``{`` in job logs. The local ``.env``
    write and the GitHub secret must both receive the single-line JSON form.
    """
    module = _load_auth_cmd()
    _arrange_pretty_codex(module, monkeypatch)
    gh = GhRecorder()
    gh.install(module, monkeypatch)
    env_path = _pin_env_path(tmp_path, monkeypatch, precreate=False)
    compact = json.dumps(json.loads(PRETTY_CODEX_PAYLOAD))

    result = runner.invoke(app, ["auth", "codex", "--scope", "both"])

    assert result.exit_code == 0, _flat(result)
    assert [record["name"] for record in gh.secrets] == ["CODEX_AUTH_JSON"]
    assert gh.secrets[0]["value"] == compact
    assert "\n" not in gh.secrets[0]["value"]
    stored = _read_back(env_path, "CODEX_AUTH_JSON")
    assert stored is not None
    assert stored == compact
    assert "\n" not in stored


# ── shell-sourceability under quote_mode="always" (W25 pin) ─────────────────


def test_local_env_line_survives_shell_sourcing(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    """The written ``CODEX_AUTH_JSON`` line survives ``source .env`` in a POSIX shell.

    This is the property a ``dotenv``-only assertion cannot see.
    ``dotenv_values`` parses ``KEY=value`` and ``KEY='value'`` identically, so
    every Python-level test in this file stays green under **both** quote
    modes — a future edit dropping ``quote_mode="always"`` from the provider
    path would break ``source .env`` for contributors with the whole suite
    still passing. Under ``never``, a raw-JSON line makes the shell try to run
    ``{access_token::`` as a command and leaves the variable empty.

    So the assertion runs a real ``/bin/sh``: source the file, echo the
    variable, and require a clean exit, empty stderr, and the exact stored
    value back. The on-disk quoting is asserted alongside it so a failure says
    *why*. (The payload deliberately contains no single quote: ``python-dotenv``
    escapes those as ``\\'`` inside single quotes, which POSIX ``sh`` does not
    honour — out of scope here, and not a shape ``codex login`` produces.)
    """
    module = _load_auth_cmd()
    _arrange_pretty_codex(module, monkeypatch)
    gh = GhRecorder()
    gh.install(module, monkeypatch)
    env_path = _pin_env_path(tmp_path, monkeypatch, precreate=False)

    result = runner.invoke(app, ["auth", "codex", "--scope", "local"])
    assert result.exit_code == 0, _flat(result)

    line = _env_lines(env_path)[0]
    assert line.startswith("CODEX_AUTH_JSON='"), line
    assert line.endswith("'"), line

    # ``CodexLoginStub`` patches ``subprocess.run`` on the shared module object,
    # so use the reference captured at import time to reach the real shell.
    sourced = _REAL_SUBPROCESS_RUN(
        ["/bin/sh", "-c", 'set -e; . "$1"; printf %s "$CODEX_AUTH_JSON"', "sh", str(env_path)],
        capture_output=True,
        text=True,
        check=False,
    )

    assert sourced.returncode == 0, sourced.stderr
    assert sourced.stderr == "", sourced.stderr
    assert sourced.stdout == _read_back(env_path, "CODEX_AUTH_JSON")
    assert json.loads(sourced.stdout) == json.loads(PRETTY_CODEX_PAYLOAD)


def test_env_writer_derives_quoting_from_the_value(tmp_path: Path) -> None:
    """Quoting follows the value's word-safety; it is not a caller's choice.

    Before, ``quote_mode`` was a parameter defaulting to ``"never"``, so
    persisting a value with spaces or braces was correct only if the caller
    remembered to pass ``"always"`` — a per-call decision that the value itself
    already determines. Pinned both ways: a shell-word-safe value stays
    unquoted (the byte-identical shape ``auth logfire``'s writes have always
    had), and a value that would not survive ``source .env`` is quoted.
    """
    module = _load_auth_cmd()
    from tests.support.credential_names import resolve

    assert "quote_mode" not in inspect.signature(resolve(module, "write_env_value")).parameters

    env_path = tmp_path / ".env"
    assert (
        resolve(module, "write_env_value")(env_path, "MERGECRAFT_QUOTE_DEFAULT", "plain-token")
        is True
    )
    assert _env_lines(env_path) == ["MERGECRAFT_QUOTE_DEFAULT=plain-token"]

    json_path = tmp_path / "json.env"
    payload = '{"tokens": {"access_token": "x"}}'
    assert resolve(module, "write_env_value")(json_path, "MERGECRAFT_QUOTE_JSON", payload) is True
    assert _env_lines(json_path) == [f"MERGECRAFT_QUOTE_JSON='{payload}'"]


# ── M7: credential files are not world-readable ─────────────────────────────


def _mode(path: Path) -> int:
    return path.stat().st_mode & 0o777


@pytest.mark.parametrize(("provider", "env_key"), PROVIDERS)
def test_local_write_restricts_env_permissions(
    provider: str, env_key: str, tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    """A ``.env`` holding a credential must not be group/world readable.

    ``dotenv.set_key`` creates a *new* file at 0600, so a fresh install is
    already safe — but ``_local_env_path``'s own documented starting point is
    ``cp .env.example .env``, and ``cp`` yields 0644 under the usual umask,
    which ``set_key`` preserves when it rewrites in place. This is the first
    path that writes OAuth JSON and provider API keys to disk outside a
    tmpdir, so the mode is asserted rather than inherited.
    """
    module = _load_auth_cmd()
    _arrange_provider(provider, module, monkeypatch)
    gh = GhRecorder()
    gh.install(module, monkeypatch)
    env_path = _pin_env_path(tmp_path, monkeypatch, precreate=True)
    env_path.chmod(0o644)

    result = runner.invoke(app, ["auth", provider, "--scope", "local"])

    assert result.exit_code == 0, _flat(result)
    assert _read_back(env_path, env_key) is not None
    assert _mode(env_path) == 0o600, oct(_mode(env_path))


def test_env_writer_restricts_permissions_on_a_preexisting_file(tmp_path: Path) -> None:
    """The helper itself tightens the mode, so every caller inherits the fix."""
    module = _load_auth_cmd()
    from tests.support.credential_names import resolve

    env_path = tmp_path / ".env"
    env_path.write_text("EXISTING=1\n", encoding="utf-8")
    env_path.chmod(0o644)

    assert resolve(module, "write_env_value")(env_path, "MERGECRAFT_MODE_PIN", "value") is True
    assert _mode(env_path) == 0o600, oct(_mode(env_path))


def test_env_writer_narrows_the_mode_before_the_secret_lands(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R3: chmod must precede the write, not follow it.

    Tightening afterwards still publishes the credential at 0644 for the
    duration of the write — the exact window the mode fix exists to close. The
    observed mode is captured from inside ``set_key`` itself.
    """
    module = _load_auth_cmd()
    from tests.support.credential_names import resolve

    env_path = tmp_path / ".env"
    env_path.write_text("EXISTING=1\n", encoding="utf-8")
    env_path.chmod(0o644)

    observed: list[int] = []
    real_set_key = module._dotenv_set_key

    def _recording_set_key(path: str, key: str, value: str, **kwargs: object) -> object:
        observed.append(_mode(env_path))
        return real_set_key(path, key, value, **kwargs)

    monkeypatch.setattr(module, "_dotenv_set_key", _recording_set_key)

    assert resolve(module, "write_env_value")(env_path, "MERGECRAFT_MODE_WINDOW", "s3cret") is True
    assert observed == [0o600], [oct(mode) for mode in observed]
    assert _mode(env_path) == 0o600, oct(_mode(env_path))


# ── L9: the .env fallback resolves the repo root, or fails loudly ────────────


def _git_repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    (root / "src" / "deep").mkdir(parents=True)
    _REAL_SUBPROCESS_RUN(
        ["git", "init", "--quiet", str(root)], check=True, capture_output=True, text=True
    )
    return root


def test_local_env_path_resolves_the_repo_root_from_a_subdirectory(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    """Running ``auth`` from a subdirectory must not write a stray nested ``.env``.

    ``Path.cwd() / ".env"`` silently produced ``src/deep/.env``, which nothing
    reads — the operator sees a success message and the credential is
    unreachable. W24 widened this to seven more credentials.
    """
    module = _load_auth_cmd()
    root = _git_repo(tmp_path)
    monkeypatch.delenv("MERGECRAFT_ENV", raising=False)
    monkeypatch.chdir(root / "src" / "deep")

    assert module._local_env_path() == (root / ".env").resolve()


def test_local_env_path_bails_outside_a_git_repository(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    """With no repo root to anchor to, fail loudly instead of guessing ``cwd``."""
    module = _load_auth_cmd()
    outside = tmp_path / "not-a-repo"
    outside.mkdir()
    monkeypatch.delenv("MERGECRAFT_ENV", raising=False)
    monkeypatch.chdir(outside)

    with pytest.raises(module.typer.Exit):
        module._local_env_path()


def test_configured_env_path_still_wins(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    """``MERGECRAFT_ENV`` overrides the repo-root resolution, as before."""
    module = _load_auth_cmd()
    pinned = tmp_path / "pinned.env"
    monkeypatch.setenv("MERGECRAFT_ENV", str(pinned))

    assert module._local_env_path() == pinned.resolve()


# ── structural / collection smoke (green today) ─────────────────────────────


def test_d11_provider_subcommands_are_all_registered() -> None:
    """Every D11 provider command exists on ``mergecraft auth`` today.

    Collection-only guard: W23 pins ``--scope`` onto an existing surface, so if
    a provider name here does not match a real subcommand the reds above would
    be failing for the wrong reason.
    """
    result = runner.invoke(app, ["auth", "--help"])

    assert result.exit_code == 0
    output = result.stdout.lower()
    missing = [provider for provider, _ in PROVIDERS if provider not in output]
    assert not missing, f"auth --help is missing {missing}; got: {result.stdout!r}"
