"""``mergecraft auth`` — Codex device auth / Claude token → ``gh secret set``."""

from __future__ import annotations

import getpass
import json
import os
import re
import shutil
import stat
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Literal

import httpx
import typer
from dotenv import set_key as _dotenv_set_key
from loguru import logger

from mergecraft.cli.consoles import err_console as console
from mergecraft.cli.errors import cli_bail
from mergecraft.cli.exits import (
    CLI_SUCCESS_EXIT_CODE,
    CLI_USAGE_EXIT_CODE,
)
from mergecraft.cli.local_env import local_env_path_for_process_cwd
from mergecraft.cli.typer_group import mergecraft_typer
from mergecraft.utils.git_hardening import git_argv
from mergecraft.utils.git_ignore import (
    NotIgnoredError,
    UnsafeIgnoreFileError,
    ensure_git_ignored,
)

if TYPE_CHECKING:
    from collections.abc import Mapping

_LEGACY_AUTH_WARNED = False

app = mergecraft_typer(
    help="Manage provider credentials for the current repository.", no_args_is_help=True
)

CODEX_AUTH_SECRET = "CODEX_AUTH_JSON"
OPENCODE_AUTH_SECRET = "OPENCODE_AUTH_JSON"
CLAUDE_OAUTH_SECRET = "CLAUDE_CODE_OAUTH_TOKEN"
GEMINI_API_SECRET = "GEMINI_API_KEY"
CURSOR_API_SECRET = "CURSOR_API_KEY"
TOKENHUB_API_SECRET = "TOKENHUB_API_KEY"
MINIMAX_API_SECRET = "MERGECRAFT_CUSTOM_PROVIDER_API_KEY"
MINIMAX_BASE_URL = "https://api.minimax.io/v1"
CLAUDE_OAUTH_TOKEN_PREFIX = "sk-ant-oat"
DEFAULT_TOKENHUB = "https://tokenhub-intl.tencentcloudmaas.com/v1"
# Logfire setup (issue #56 / D5). ``LOGFIRE_TOKEN`` is the Action secret the
# ``logfire-token`` input maps to; ``MERGECRAFT_LOGFIRE_TOKEN`` is the
# runtime-only env var the sink factory resolves as a fallback; the project
# label is informational only — Logfire routes spans by token, not a header.
LOGFIRE_TOKEN_SECRET = "LOGFIRE_TOKEN"
LOGFIRE_RUNTIME_TOKEN_ENV = "MERGECRAFT_LOGFIRE_TOKEN"
LOGFIRE_PROJECT_ENV = "MERGECRAFT_TRACING_PROJECT"
# ``logfire.pydantic.dev`` is the marketing front page; the management REST API
# lives at ``api-{us,eu}.pydantic.dev`` (write tokens resolve to the regional
# ``logfire-{us,eu}.pydantic.dev`` host instead). The validator picks the
# right probe by token prefix so both API keys and write tokens validate.
LOGFIRE_API_PROBE_URL = "https://api.pydantic.dev/api/v1/projects"
# Region prefix → base URL for the regional ``/v1/info`` probe (write tokens).
_LOGFIRE_REGION_PROBE_URLS: dict[str, str] = {
    "us": "https://logfire-us.pydantic.dev/v1/info",
    "eu": "https://logfire-eu.pydantic.dev/v1/info",
}
# ``pylf_v{N}_<region>_`` — write-token prefix the Logfire SDK accepts. The
# trailing underscore separates region from the base64 payload; region is
# always exactly two letters.
_LOGFIRE_WRITE_TOKEN_RE = re.compile(r"^pylf_v\d+_(?P<region>[a-z]{2})_")
# A value matching this needs no quoting to survive ``source .env`` — provider
# API keys, Logfire write tokens and project labels all do. Anything else
# (``CODEX_AUTH_JSON`` is raw JSON) gets quoted.
_ENV_WORD_SAFE = re.compile(r"^[A-Za-z0-9_./:@=+-]*$")
CredentialScope = Literal["local", "github", "both"]
# Shared by every ``mergecraft auth <provider>`` command (#221 / D11). The
# default stays ``github`` so a CI-only setup keeps today's behaviour and does
# not start writing ``.env``; ``auth logfire`` keeps its own ``both`` default.
_SCOPE_OPTION: str = typer.Option(
    "github",
    "--scope",
    "-s",
    help=(
        "Where to persist the credential: 'local' (.env only), 'github' "
        "(gh secret set, the default), or 'both'. Use 'local' or 'both' to be "
        "able to run the CLI locally after authenticating."
    ),
)


def _get_gh_token() -> str:
    try:
        token = subprocess.check_output(["gh", "auth", "token"], text=True).strip()
    except (subprocess.CalledProcessError, FileNotFoundError, OSError):  # fmt: skip
        cli_bail(
            "gh cli not found or not authenticated.\n"
            "  install: https://cli.github.com\n"
            "  then:    gh auth login"
        )
    if not token:
        cli_bail("gh cli returned an empty token. try: gh auth login")
    return token


def _parse_git_remote(cwd: Path | None = None) -> tuple[str, str]:
    try:
        url = subprocess.check_output(
            git_argv(["remote", "get-url", "origin"]),
            text=True,
            stderr=subprocess.DEVNULL,
            cwd=cwd,
            timeout=30,
        ).strip()
    except (subprocess.SubprocessError, FileNotFoundError, OSError):  # fmt: skip
        cli_bail("not a git repository or no 'origin' remote found.")
    match = re.search(r"github\.com(?::\d+)?[:/]+([^/]+)/(.+?)(?:\.git)?(?:/)?$", url)
    if not match:
        cli_bail(f"could not parse github owner/repo from remote: {url}")
    return match.group(1), match.group(2)


def set_gh_secret(*, name: str, value: str, repo_slug: str | None = None) -> bool:
    if "\n" in value:
        logger.warning(
            "refusing to set Actions secret {} — multi-line values break GitHub "
            "log masking and redact every subsequent `{{` in job output",
            name,
        )
        return False
    cmd = ["gh", "secret", "set", name]
    if repo_slug:
        cmd.extend(["--repo", repo_slug])
    try:
        subprocess.run(
            cmd,
            input=value,
            text=True,
            check=True,
            capture_output=True,
        )
        return True
    except (subprocess.CalledProcessError, FileNotFoundError, OSError) as exc:  # fmt: skip
        logger.warning("gh secret set failed: {}", exc)
        return False


@dataclass(frozen=True, slots=True)
class GitHubSecretTarget:
    """The resolved ``gh`` half of a scope that writes an Actions secret.

    ``repo_slug`` is non-optional by construction, so "a scope that writes a
    secret has a resolved slug" is carried by the type rather than re-asserted
    at each point of use.
    """

    repo_slug: str


@dataclass(frozen=True, slots=True)
class AuthTarget:
    """Where one ``mergecraft auth`` invocation persists its credential.

    ``local`` and ``github`` are independent: ``--scope both`` sets both,
    ``--scope local`` only the former, ``--scope github`` only the latter.
    """

    local: bool
    github: GitHubSecretTarget | None
    env_path: Path | None = None


def _resolve_auth_target(scope: str, *, cwd: Path | None = None) -> AuthTarget:
    """Resolve the destination before collecting credentials.

    Local scope never invokes GitHub. Every GitHub-writing command, including
    legacy aliases, must pass the same preflight before collecting credentials.
    """
    from mergecraft.cli.provider_cmd import _env_path

    normalised = _normalise_scope(scope)
    env_path = _env_path(cwd) if normalised != "github" else None
    if normalised == "local":
        console.print(f"credential destination: local file [cyan]{env_path}[/cyan]")
        return AuthTarget(local=True, github=None, env_path=env_path)
    _get_gh_token()
    owner, repo = _parse_git_remote(cwd=cwd) if cwd is not None else _parse_git_remote()
    repo_slug = f"{owner}/{repo}"
    console.print(f"credential destination: GitHub Actions secrets in [cyan]{repo_slug}[/cyan]")
    console.print("For local evaluation, use --scope local; no GitHub secrets will be changed.")
    _verify_github_secret_access(repo_slug, cwd=cwd)
    if env_path is not None:
        console.print(f"credential destination: local file [cyan]{env_path}[/cyan]")
    return AuthTarget(
        local=normalised == "both",
        github=GitHubSecretTarget(repo_slug=repo_slug),
        env_path=env_path,
    )


def _verify_github_secret_access(repo_slug: str, *, cwd: Path | None = None) -> None:
    """Require verified administration and secret-key access before collection.

    Args:
        repo_slug (str): Exact destination repository selected by the operator.
        cwd (Path | None): Working directory for GitHub CLI context.
    """
    try:
        repository = subprocess.run(
            ["gh", "api", f"repos/{repo_slug}"],
            cwd=cwd,
            text=True,
            capture_output=True,
            check=True,
            timeout=30,
        )
        repository_data = json.loads(repository.stdout)
        permissions = (
            repository_data.get("permissions") if isinstance(repository_data, dict) else None
        )
        if not isinstance(permissions, dict) or permissions.get("admin") is not True:
            raise ValueError("repository administration permission is required")
        response = subprocess.run(
            ["gh", "api", f"repos/{repo_slug}/actions/secrets/public-key"],
            cwd=cwd,
            text=True,
            capture_output=True,
            check=True,
            timeout=30,
        )
        public_key = json.loads(response.stdout)
        if (
            not isinstance(public_key, dict)
            or not public_key.get("key_id")
            or not public_key.get("key")
        ):
            raise ValueError("missing repository public key")
    except (subprocess.SubprocessError, OSError, ValueError):
        cli_bail(
            f"cannot verify access to Actions secrets for {repo_slug}; no credentials "
            "were collected or written. Check repository secret-management permissions "
            "or use --scope local."
        )


def _single_line_credential(*, name: str, value: str) -> str:
    """Return ``value`` collapsed onto the single line a ``.env`` entry can hold.

    A ``.env`` entry is one line, so a multi-line credential cannot be stored
    verbatim. ``codex login`` writes a pretty-printed ``auth.json``, so this is
    the normal case for ``CODEX_AUTH_JSON``, not a corner one: the payload is
    re-serialised as compact JSON, which is byte-identical for a credential
    that was already single-line. A multi-line value that is *not* JSON has no
    safe flattening, so it bails rather than writing a broken ``.env``.
    """
    if "\n" not in value:
        return value
    try:
        parsed = json.loads(value)
    except ValueError:
        cli_bail(
            f"{name} spans multiple lines and is not JSON — refusing to write a "
            f"broken .env entry. Set {name} manually, or use --scope github."
        )
    return json.dumps(parsed)


def _persist_credential(
    *,
    target: AuthTarget,
    name: str,
    value: str,
    local_entries: Mapping[str, str] | None = None,
) -> None:
    """Persist one provider credential under ``target`` (#221 / D11).

    ``name``/``value`` are the Actions-secret pair. ``local_entries`` names what
    goes into ``.env`` when that differs from the secret: ``auth logfire``
    writes a runtime-only token env var plus a project label behind a single
    ``LOGFIRE_TOKEN`` secret. Both the local write and the ``gh secret set``
    path compact multi-line JSON credentials onto one line so job logs do not
    redact every ``{`` in the stored secret (ledger B2).

    ``github`` (the default) keeps the pre-``--scope`` contract exactly: one
    ``gh secret set``, no ``.env``, and a hard bail when the secret write
    fails. ``both`` is more forgiving — a failed secret write with a good local
    write is a warning and exit 0, because the operator did get a usable local
    credential — and only bails when neither half lands.
    """
    entries = dict(local_entries) if local_entries is not None else {name: value}
    any_local_written = False
    if target.local:
        env_path = target.env_path or _local_env_path()
        # Not short-circuited: every entry is attempted so a partial failure
        # still leaves the entries that could be written (#437).
        succeeded_keys: list[str] = []
        failed_keys: list[str] = []
        for key, entry in entries.items():
            if write_env_value(env_path, key, _single_line_credential(name=key, value=entry)):
                succeeded_keys.append(key)
            else:
                failed_keys.append(key)
        if succeeded_keys:
            landed = " and ".join(succeeded_keys)
            console.print(f"[green]wrote {landed}[/green] to {env_path}")
        if failed_keys:
            # Bandit's B608 fires on the interpolated `env_path`; this is a
            # console warning, not a SQL statement (no DB engine involved).
            if succeeded_keys:
                console.print(
                    f"[yellow]warning:[/yellow] could not update {env_path} "  # nosec B608
                    "— check file permissions and set any missing entries manually."
                )
            else:
                failed = " and ".join(failed_keys)
                console.print(
                    f"[yellow]warning:[/yellow] could not write {failed} to {env_path} "  # nosec B608
                    f"— set {failed} manually or check file permissions."
                )
        any_local_written = bool(succeeded_keys)

    if target.github is None:
        if not any_local_written:
            local_label = " and ".join(entries)
            cli_bail(f"nothing was written — could not save {local_label} locally.")
        return

    console.print(f"saving [cyan]{name}[/cyan] via gh secret set...")
    secret_value = _single_line_credential(name=name, value=value)
    wrote_github = set_gh_secret(name=name, value=secret_value, repo_slug=target.github.repo_slug)
    secrets_url = f"https://github.com/{target.github.repo_slug}/settings/secrets/actions"
    if wrote_github:
        console.print(f"[green]saved {name}[/green] to GitHub Actions secrets")
    elif not target.local:
        cli_bail(f"could not set secret — set it manually at:\n  {secrets_url}")
    else:
        console.print(
            f"[yellow]warning:[/yellow] gh secret set failed — set it manually at:\n  {secrets_url}"
        )

    if not any_local_written and not wrote_github:
        cli_bail(
            "nothing was written — both local and github scopes failed. "
            "retry with --scope local or --scope github to isolate the failure."
        )


@app.command("codex")
def auth_codex(scope: str = _SCOPE_OPTION) -> None:
    """Mint a Codex subscription credential and save it as CODEX_AUTH_JSON."""
    _legacy_auth_hint("codex")
    target = _resolve_auth_target(scope)

    if not shutil.which("codex"):
        cli_bail(
            "codex CLI not found on PATH.\n"
            "  install: npm i -g @openai/codex\n"
            "  then:    mergecraft auth codex"
        )

    with tempfile.TemporaryDirectory(prefix="mergecraft-codex-") as tmp:
        env = {**os.environ, "CODEX_HOME": tmp}
        console.print("running [cyan]codex login --device-auth[/cyan] (isolated CODEX_HOME)...")
        try:
            subprocess.run(
                ["codex", "login", "--device-auth"],
                env=env,
                check=True,
            )
        except subprocess.CalledProcessError as exc:
            cli_bail(f"codex login failed (exit {exc.returncode})")

        auth_path = Path(tmp) / "auth.json"
        if not auth_path.is_file():
            cli_bail("no auth.json was written — enable device-code auth and retry")
        # Read inside the block: ``tmp`` is deleted on exit, so the captured
        # bytes must be in scope before teardown for the local write to have
        # anything to persist (#221).
        value = auth_path.read_text(encoding="utf-8")

    if _legacy_auth_shim("codex", scope, {"API_KEY": value}, target=target):
        return

    _persist_credential(target=target, name=CODEX_AUTH_SECRET, value=value)


@app.command("opencode")
def auth_opencode(scope: str = _SCOPE_OPTION) -> None:
    """Save OpenCode Zen credentials as OPENCODE_AUTH_JSON."""
    from mergecraft.security.opencode_auth import build_opencode_zen_auth_json

    _legacy_auth_hint("opencode")
    target = _resolve_auth_target(scope)
    console.print(
        "create an API key at [cyan]https://opencode.ai/auth[/cyan], then paste it below."
    )
    try:
        api_key = getpass.getpass("OpenCode Zen API key (Enter to cancel): ").strip()
    except (EOFError, KeyboardInterrupt):  # fmt: skip
        console.print("canceled.")
        raise typer.Exit(CLI_SUCCESS_EXIT_CODE) from None
    if not api_key:
        console.print("canceled.")
        raise typer.Exit(CLI_SUCCESS_EXIT_CODE)

    value = build_opencode_zen_auth_json(api_key)
    if _legacy_auth_shim("opencode", scope, {"OPENCODE_AUTH_JSON": value}, target=target):
        return

    _persist_credential(target=target, name=OPENCODE_AUTH_SECRET, value=value)


@app.command("claude")
def auth_claude(scope: str = _SCOPE_OPTION) -> None:
    """Save a Claude Code OAuth token as CLAUDE_CODE_OAUTH_TOKEN."""
    _legacy_auth_hint("claude")
    target = _resolve_auth_target(scope)
    console.print(
        "mint a token with [cyan]claude setup-token[/cyan], then paste it below "
        f"(expected prefix [cyan]{CLAUDE_OAUTH_TOKEN_PREFIX}…[/cyan])."
    )
    try:
        oauth_token = getpass.getpass("Claude Code OAuth token (Enter to cancel): ").strip()
    except (EOFError, KeyboardInterrupt):  # fmt: skip
        console.print("canceled.")
        raise typer.Exit(CLI_SUCCESS_EXIT_CODE) from None
    if not oauth_token:
        console.print("canceled.")
        raise typer.Exit(CLI_SUCCESS_EXIT_CODE)
    if not oauth_token.startswith(CLAUDE_OAUTH_TOKEN_PREFIX):
        console.print(
            f"[yellow]warning:[/yellow] that doesn't look like a claude setup-token "
            f"(expected {CLAUDE_OAUTH_TOKEN_PREFIX}…). saving it anyway."
        )

    if _legacy_auth_shim("claude", scope, {"API_KEY": oauth_token}, target=target):
        return

    _persist_credential(target=target, name=CLAUDE_OAUTH_SECRET, value=oauth_token)


def _validate_gemini_api_key(api_key: str) -> bool:
    try:
        with httpx.Client(timeout=15.0) as client:
            response = client.get(
                "https://generativelanguage.googleapis.com/v1beta/models",
                params={"key": api_key, "pageSize": 1},
            )
        if response.status_code == 200:
            return True
        if response.status_code in {401, 403}:
            return False
        logger.warning(
            "gemini key validation returned HTTP {} — saving anyway", response.status_code
        )
        return True
    except httpx.HTTPError as exc:
        logger.warning("gemini key validation skipped (network): {}", exc)
        return True


@app.command("gemini")
def auth_gemini(scope: str = _SCOPE_OPTION) -> None:
    """Save a Gemini API key as GEMINI_API_KEY."""
    _legacy_auth_hint("gemini")
    target = _resolve_auth_target(scope)
    console.print(
        "create an API key at [cyan]https://aistudio.google.com/apikey[/cyan], then paste it below."
    )
    try:
        api_key = getpass.getpass("Gemini API key (Enter to cancel): ").strip()
    except (EOFError, KeyboardInterrupt):  # fmt: skip
        console.print("canceled.")
        raise typer.Exit(CLI_SUCCESS_EXIT_CODE) from None
    if not api_key:
        console.print("canceled.")
        raise typer.Exit(CLI_SUCCESS_EXIT_CODE)
    if not _validate_gemini_api_key(api_key):
        cli_bail("Gemini API key validation failed (401/403). Check the key and retry.")

    if _legacy_auth_shim("gemini", scope, {"API_KEY": api_key}, target=target):
        return

    _persist_credential(target=target, name=GEMINI_API_SECRET, value=api_key)


def _validate_cursor_api_key(api_key: str) -> bool:
    try:
        import base64

        token = base64.b64encode(f"{api_key}:".encode()).decode("ascii")
        with httpx.Client(timeout=15.0) as client:
            response = client.get(
                "https://api.cursor.com/v1/agents",
                params={"limit": 1},
                headers={
                    "Authorization": f"Basic {token}",
                    "Accept": "application/json",
                },
            )
        if response.status_code == 200:
            return True
        if response.status_code in {401, 403}:
            return False
        logger.warning(
            "cursor key validation returned HTTP {} — saving anyway", response.status_code
        )
        return True
    except httpx.HTTPError as exc:
        logger.warning("cursor key validation skipped (network): {}", exc)
        return True


@app.command("cursor")
def auth_cursor(scope: str = _SCOPE_OPTION) -> None:
    """Save a Cursor API key as CURSOR_API_KEY."""
    _legacy_auth_hint("cursor")
    target = _resolve_auth_target(scope)
    console.print(
        "create an API key in the Cursor dashboard, then paste it below "
        "(Cloud Agent API — Phase A; local Cursor CLI is not wired yet)."
    )
    try:
        api_key = getpass.getpass("Cursor API key (Enter to cancel): ").strip()
    except (EOFError, KeyboardInterrupt):  # fmt: skip
        console.print("canceled.")
        raise typer.Exit(CLI_SUCCESS_EXIT_CODE) from None
    if not api_key:
        console.print("canceled.")
        raise typer.Exit(CLI_SUCCESS_EXIT_CODE)
    if not _validate_cursor_api_key(api_key):
        cli_bail("Cursor API key validation failed (401/403). Check the key and retry.")

    if _legacy_auth_shim("cursor", scope, {"API_KEY": api_key}, target=target):
        return

    _persist_credential(target=target, name=CURSOR_API_SECRET, value=api_key)


def _validate_openai_compatible_key(*, api_key: str, base_url: str, label: str) -> bool:
    """GET ``{base}/models`` with a Bearer token; treat 401/403 as invalid."""
    url = base_url.rstrip("/") + "/models"
    try:
        with httpx.Client(timeout=15.0) as client:
            response = client.get(
                url,
                headers={"Authorization": f"Bearer {api_key}", "Accept": "application/json"},
                params={"limit": 1},
            )
        if response.status_code == 200:
            return True
        if response.status_code in {401, 403}:
            return False
        logger.warning(
            "{} key validation returned HTTP {} — saving anyway",
            label,
            response.status_code,
        )
        return True
    except httpx.HTTPError as exc:
        logger.warning("{} key validation skipped (network): {}", label, exc)
        return True


@app.command("tokenhub")
def auth_tokenhub(scope: str = _SCOPE_OPTION) -> None:
    """Save a Tencent TokenHub API key as TOKENHUB_API_KEY."""
    _legacy_auth_hint("tokenhub")
    target = _resolve_auth_target(scope)
    console.print(
        "create an API key in the TokenHub console, then paste it below "
        f"(OpenAI-compatible endpoint [cyan]{DEFAULT_TOKENHUB}[/cyan]; models include "
        "[cyan]hy3[/cyan], DeepSeek, GLM, Kimi)."
    )
    try:
        api_key = getpass.getpass("TokenHub API key (Enter to cancel): ").strip()
    except (EOFError, KeyboardInterrupt):  # fmt: skip
        console.print("canceled.")
        raise typer.Exit(CLI_SUCCESS_EXIT_CODE) from None
    if not api_key:
        console.print("canceled.")
        raise typer.Exit(CLI_SUCCESS_EXIT_CODE)
    if not _validate_openai_compatible_key(
        api_key=api_key, base_url=DEFAULT_TOKENHUB, label="tokenhub"
    ):
        cli_bail("TokenHub API key validation failed (401/403). Check the key and retry.")

    if _legacy_auth_shim("tokenhub", scope, {"API_KEY": api_key}, target=target):
        return

    _persist_credential(target=target, name=TOKENHUB_API_SECRET, value=api_key)
    console.print(
        "use model [cyan]tokenhub/hy3[/cyan] (or any TokenHub model id as "
        "[cyan]tokenhub/<id>[/cyan]; opencode harness)."
    )


# ---------------------------------------------------------------------------
# ``mergecraft auth logfire`` — Logfire token + project for remote tracing.
# Issue #56 / D5 / D15. The sink type lives behind the optional ``[tracing]``
# extra; this command does not auto-install the extra (BYOK / convention 5).
# ---------------------------------------------------------------------------


def _resolve_logfire_probe(token: str) -> tuple[str, str]:
    """Return ``(probe_url, probe_label)`` for the token format.

    Logfire distinguishes two credentials (per pydantic/logfire auth docs):

    - **API key** — bearer-authenticated against the management REST API
      (``/api/v1/projects``). Created under *Settings → API keys* on the
      org/project page; these are not what an app uses to send telemetry.
    - **Write token** — used by the Logfire SDK to send spans/logs over OTLP.
      Format: ``pylf_v{N}_{us|eu}_<payload>``. These are region-routed, and
      they validate against ``/v1/info`` on the regional ``logfire-{us,eu}``
      host — the management endpoint redirects (302) because write tokens
      cannot read projects.

    ``probe_label`` is one of ``"api-key"`` / ``"write-token"`` /
    ``"unknown"``; the validator surfaces it in log messages so the operator
    knows what was probed when validation fails.
    """
    match = _LOGFIRE_WRITE_TOKEN_RE.match(token)
    if match:
        region = match.group("region")
        url = _LOGFIRE_REGION_PROBE_URLS.get(region)
        if url is not None:
            return url, "write-token"
    # Default: probe the management API as an API key. A token that does not
    # match the write-token format is most likely an API key (the only
    # documented alternative).
    return LOGFIRE_API_PROBE_URL, "api-key"


def _validate_logfire_token(api_key: str) -> bool:
    """Return whether ``api_key`` authenticates against Logfire.

    Logfire has two credential types (per pydantic/logfire auth docs):

    - **API key** — bearer against the management REST API
      (``https://api.pydantic.dev/api/v1/projects``). Created under
      *Settings → API keys* in the dashboard.
    - **Write token** — used by the Logfire SDK to send spans over OTLP.
      Format: ``pylf_v{N}_{us|eu}_<payload>``. Validates against
      ``/v1/info`` on the regional ``logfire-{us,eu}.pydantic.dev`` host.

    The validator picks the right probe by prefix. Mirrors the other
    validators' contract:

    - ``200`` → accept (True).
    - ``401`` / ``403`` → reject (False).
    - ``3xx`` (redirect — Logfire uses a 302 to the auth flow when the bearer
      is missing/expired) → reject (False). Treating 302 as "saving anyway"
      leaves a token saved that never produces a span silently.
    - any other status, ``httpx.HTTPError``, network/DNS/5xx → warn and accept
      (True) so an offline operator can still save the secret locally and
      retry later.

    OTLP/HTTP returns 200 even for invalid tokens (it accepts and discards),
    so the ``/api/v1/projects`` and ``/v1/info`` endpoints are the only paths
    that actually enforce the credential with a real 401/403.
    """
    probe_url, probe_label = _resolve_logfire_probe(api_key)
    try:
        with httpx.Client(timeout=15.0, follow_redirects=False) as client:
            response = client.get(
                probe_url,
                headers={"Authorization": f"Bearer {api_key}"},
            )
    except httpx.HTTPError as exc:
        logger.warning(
            "logfire key validation skipped (network, probe={}): {}",
            probe_label,
            exc,
        )
        return True
    if response.status_code == 200:
        return True
    if response.status_code in {401, 403}:
        logger.warning(
            "logfire key validation rejected (probe={}, HTTP {})",
            probe_label,
            response.status_code,
        )
        return False
    if 300 <= response.status_code < 400:
        # Logfire returns 302 to a sign-in URL when the bearer is missing or
        # expired. A saved token that 302s will never ingest — refuse it now.
        logger.warning(
            "logfire key validation returned HTTP {} (redirect to auth, probe={}) — token rejected",
            response.status_code,
            probe_label,
        )
        return False
    logger.warning(
        "logfire key validation returned HTTP {} (probe={}) — saving anyway",
        response.status_code,
        probe_label,
    )
    return True


def _logfire_extra_installed() -> bool:
    """True when the optional ``[tracing]`` extra (``logfire`` package) is present.

    Mirrors ``shutil.which("codex")`` for ``auth_codex``: the auth command
    never auto-installs, but tells the operator what's missing before saving
    a token that will silently no-op until the extra lands.
    """
    try:
        import logfire  # noqa: F401 — import probe only

        return True
    except ImportError:
        return False


def _restrict_env_permissions(env_path: Path) -> None:
    """Make a credential-bearing ``.env`` owner-only.

    ``set_key`` creates a *new* file at 0600, but the documented starting point
    is ``cp .env.example .env``, which yields 0644 under the usual umask and is
    preserved when ``set_key`` rewrites in place. A failed ``chmod`` is a
    warning, not a write failure: nothing has been written yet, and refusing to
    save a credential because its container could not be narrowed is worse than
    saving it at the mode the operator already chose for the file.
    """
    try:
        env_path.chmod(0o600)
    except OSError as exc:
        logger.warning("could not restrict permissions on {}: {}", env_path, exc)


def _refuse_tracked_env(env_path: Path, key: str) -> None:
    """Bail before writing ``key`` into a ``.env`` that Git tracks.

    A committed ``.env`` is published with the next push, and an ignore rule
    no longer protects it. The startup loader already skips such a file
    (``cli/app.py``), so a write there would also never be read back. The check
    reuses the loader's probe, which also refuses when a repository is found
    but its index cannot be read. Probe absent paths too: deleting a tracked
    file from the worktree does not remove its index entry.
    """
    from mergecraft.cli.startup_env import implicit_env_is_tracked

    if implicit_env_is_tracked(env_path):
        cli_bail(
            f"refusing to write {key} to {env_path}: the file is tracked by Git "
            "(or its tracking status could not be verified), so the credential "
            "would be committed. Run `git rm --cached .env`, add `.env` to "
            ".gitignore (`mergecraft init` does this), and rotate any credential "
            "the file already held — or point MERGECRAFT_ENV at an untracked file."
        )


def _operator_named_env(env_path: Path) -> bool:
    """Whether ``env_path`` is the file ``MERGECRAFT_ENV`` names.

    The operator chose that file, links included (``cli/local_env.py``). The
    comparison is on the path as given, never on where a link leads, so a
    repository link that happens to reach the operator's file is not exempt.
    """
    from mergecraft.config.env import LocalDotEnv, from_env

    configured = from_env(LocalDotEnv, os.environ).MERGECRAFT_ENV
    if not configured:
        return False
    given = os.path.abspath(env_path)
    return given in {os.path.abspath(configured), str(Path(configured).resolve())}


def _env_display_name(env_path: Path) -> str:
    """Name ``env_path`` relative to its repository, never by an absolute path."""
    from mergecraft.utils.workspace import git_repo_root

    root = git_repo_root(str(env_path.parent))
    if root is not None:
        try:
            parent = env_path.parent.resolve().relative_to(Path(root).resolve())
        except (OSError, ValueError):
            return env_path.name
        return (parent / env_path.name).as_posix()
    return env_path.name


def _refuse_unsafe_env(env_path: Path, key: str) -> None:
    """Bail when ``env_path`` is a symbolic link or exists as a non-regular file.

    The writer replaces the file it is given, so a link would either be swapped
    for a regular file the ignore rules may not cover or, with a different
    writer, followed to wherever the cloned repository points it. The path is
    checked with ``lstat`` and never followed. A ``MERGECRAFT_ENV`` file the
    operator named is exempt.
    """
    if _operator_named_env(env_path):
        return
    try:
        info = os.lstat(env_path)
    except FileNotFoundError:
        return
    except OSError as exc:
        cli_bail(
            f"refusing to write {key}: cannot inspect {_env_display_name(env_path)} "
            f"({type(exc).__name__}); nothing was written."
        )
    if stat.S_ISREG(info.st_mode):
        return
    kind = "a symbolic link" if stat.S_ISLNK(info.st_mode) else "not a regular file"
    cli_bail(
        f"refusing to write {key}: {_env_display_name(env_path)} is {kind}; nothing was "
        "written. Replace it with a regular file, or point MERGECRAFT_ENV at the file "
        "you want written."
    )


def write_env_value(env_path: Path, key: str, value: str) -> bool:
    """Write ``key=value`` into ``env_path`` idempotently via ``python-dotenv``.

    Returns ``True`` when the write landed, ``False`` when ``python-dotenv``
    failed to update the file (rare — a permissions error on ``.env``). The
    helper is the only code path that writes ``.env``; ``python-dotenv`` is
    already a base dep (``pyproject.toml``) so this adds zero new surface.

    ``set_key`` preserves comments and other keys, creates the file when
    absent, and returns the new value verbatim. We do not return the value to
    the caller — it is already in scope — only success/failure.

    Quoting is derived from the value rather than chosen by the caller: a
    shell-word-safe value is written bare (Logfire write tokens and project
    labels are, and quoting them made downstream grep / ``diff`` noisy), while
    anything else — ``CODEX_AUTH_JSON`` is raw JSON, with spaces, braces and
    double quotes — is quoted so the line survives ``source .env``.

    Before any byte is written, the file must be one git does not track *and*
    one git ignores: a missing rule is added to the work-tree root's
    ``.gitignore``. When it cannot be made ignored, the write is refused rather
    than leaving a credential in a path ``git add -A`` would publish. Neither the
    ``.env`` path nor the ``.gitignore`` the rule goes to may be a symbolic link
    or a non-regular file: both are refused with nothing written (the
    ``MERGECRAFT_ENV`` file the operator named is exempt for the ``.env`` path).
    """
    _refuse_tracked_env(env_path, key)
    _refuse_unsafe_env(env_path, key)
    try:
        ensure_git_ignored(env_path)
    except UnsafeIgnoreFileError as exc:
        cli_bail(f"refusing to write {key}: {exc}.")
    except NotIgnoredError as exc:
        cli_bail(
            f"refusing to write {key} to {env_path}: {exc}. "
            "Add it to `.gitignore` or point MERGECRAFT_ENV at a file outside the repository."
        )
    quote_mode = "never" if _ENV_WORD_SAFE.match(value) else "always"
    if env_path.exists():
        # Narrow first: tightening afterwards still publishes the credential at
        # whatever mode `cp .env.example .env` left behind for the whole write.
        _restrict_env_permissions(env_path)
    try:
        _dotenv_set_key(str(env_path), key, value, quote_mode=quote_mode)
    except OSError as exc:
        logger.warning("dotenv set_key failed for {}: {}", env_path, exc)
        return False
    _restrict_env_permissions(env_path)
    return True


def _local_env_path() -> Path:
    """Alias for :func:`local_env_path_for_process_cwd`.

    ``auth`` takes no ``--cwd``, so the process working directory is the only
    anchor it has; the shared helper walks up to the git root from there.
    """
    return local_env_path_for_process_cwd()


def _normalise_scope(value: str) -> CredentialScope:
    """Coerce a CLI string into one of ``local`` / ``github`` / ``both``.

    Accepts ``both`` and ``all`` as synonyms (the latter for parity with how
    some operators verbalise it). Anything else bails with a hint that points
    back at ``--help``.
    """
    lowered = value.strip().lower()
    if lowered in {"local"}:
        return "local"
    if lowered in {"github", "gh", "action"}:
        return "github"
    if lowered in {"both", "all"}:
        return "both"
    msg = f"unknown --scope value {value!r}; expected one of: local, github, both"
    cli_bail(msg, code=CLI_USAGE_EXIT_CODE)
    raise AssertionError("unreachable")


def _warn_legacy_auth_once(message: str) -> None:
    """Emit the yellow-box deprecation line (shim calls this once per process)."""
    console.print(f"[yellow]warning:[/yellow] {message}")


def _legacy_deprecation_message(label: str) -> str:
    return (
        f"mergecraft auth {label} is deprecated — use "
        f"mergecraft provider auth {label} (unified provider auth)."
    )


def _legacy_auth_hint(label: str) -> None:
    """Print deprecation guidance; yellow warning box only once per process (D7)."""
    global _LEGACY_AUTH_WARNED
    message = _legacy_deprecation_message(label)
    if not _LEGACY_AUTH_WARNED:
        _warn_legacy_auth_once(message)
        _LEGACY_AUTH_WARNED = True
    else:
        console.print(message, markup=False)


def _legacy_auth_shim(
    label: str, scope: str, credential_map: Mapping[str, str], *, target: AuthTarget
) -> bool:
    """Try indexed provider auth; return whether delegation succeeded."""
    from mergecraft.cli.provider_cmd import persist_legacy_indexed_auth

    return persist_legacy_indexed_auth(label, scope, credential_map, target=target)


@app.command("logfire")
def auth_logfire(
    scope: str = typer.Option(
        "both",
        "--scope",
        "-s",
        help=(
            "Where to persist the credentials: 'local' (.env), 'github' "
            "(gh secret set), or 'both' (default). 'both' writes the local "
            ".env AND sets the GitHub Actions secret on the origin repo."
        ),
    ),
) -> None:
    r"""Save a Logfire write token + project for the ``logfire`` tracing sink.

    Writes ``MERGECRAFT_LOGFIRE_TOKEN`` and ``MERGECRAFT_TRACING_PROJECT``
    into the local ``.env`` and/or the ``LOGFIRE_TOKEN`` Actions secret on the
    ``origin`` GitHub repo. After this runs, ``mergecraft diff-review
    --tracing --tracing-to logfire`` ships spans to Logfire; ``mergecraft
    config tracing`` shows the project and a redacted token.

    The ``\[tracing]`` extra must be installed for spans to actually leave
    the runner — install with ``uv tool install 'mergecraft-action[tracing]'``
    (or ``uv sync --extra tracing`` in a checkout) when the warning fires.

    NOTE: the ``\[tracing]`` above is literal text, not a Rich markup tag.
    """
    # Probe the gh half up front so the operator does not half-save a broken
    # token: a failed ``gh auth`` bails before any state changes. ``gh`` is
    # only required when the scope actually writes a secret — local-only
    # operators on a machine without ``gh`` should not be blocked.
    target = _resolve_auth_target(scope)

    console.print(
        "create a write token at [cyan]https://logfire.pydantic.dev/[/cyan] "
        "(Settings → Write tokens), then paste it below. The token grants "
        "trace ingest for the project you name — keep it out of chat and "
        "logs."
    )
    try:
        token = getpass.getpass("Logfire write token (Enter to cancel): ").strip()
    except (EOFError, KeyboardInterrupt):  # fmt: skip
        console.print("canceled.")
        raise typer.Exit(CLI_SUCCESS_EXIT_CODE) from None
    if not token:
        console.print("canceled.")
        raise typer.Exit(CLI_SUCCESS_EXIT_CODE)
    if not _validate_logfire_token(token):
        cli_bail(
            "Logfire token validation failed (HTTP 401/403 or auth redirect). "
            "Check the token and retry."
        )

    project = typer.prompt(
        "Logfire project label (Enter to cancel)",
        default="",
        show_default=False,
    ).strip()
    if not project:
        console.print("canceled.")
        raise typer.Exit(CLI_SUCCESS_EXIT_CODE)
    # Same surface as the validator: reject whitespace inside the project label
    # so a stray newline does not silently change the stored value.
    if any(ch.isspace() for ch in project):
        cli_bail("Logfire project label must not contain whitespace.")

    # Optional-but-loud check: the [tracing] extra must be installed for
    # spans to actually leave the runner. Don't fail closed — the operator
    # may want to set the secret first and install later — but print a clear
    # one-liner so the failure mode is not "nothing happens".
    if not _logfire_extra_installed():
        # The literal `[tracing]` would be parsed as Rich markup, so the text
        # is printed with markup off and the colour applied as a style.
        console.print(
            "warning: the [tracing] extra is not installed.", markup=False, style="yellow"
        )
        console.print(
            "Spans will not leave the runner until you run "
            "`uv tool install 'mergecraft-action[tracing]'`.",
            markup=False,
        )
        console.print(
            "The token and project were saved regardless — re-running this "
            "command after install is not required.",
            markup=False,
        )

    # Two local env vars behind one Actions secret: the runtime resolves the
    # token from ``MERGECRAFT_LOGFIRE_TOKEN`` locally but from ``LOGFIRE_TOKEN``
    # in the Action, and the project label is local-only.
    _persist_credential(
        target=target,
        name=LOGFIRE_TOKEN_SECRET,
        value=token,
        local_entries={
            LOGFIRE_RUNTIME_TOKEN_ENV: token,
            LOGFIRE_PROJECT_ENV: project,
        },
    )

    next_steps = (
        "\n[bold]next steps[/bold]\n"
        "  - verify wiring: [cyan]mergecraft config tracing[/cyan] "
        "(token is redacted)\n"
        "  - run with traces: [cyan]mergecraft diff-review --tracing --tracing-to logfire[/cyan]\n"
    )
    if target.github is not None:
        next_steps += (
            f"  - in the GitHub Action, the workflow can pass "
            f"[cyan]tracing-to: logfire[/cyan] + [cyan]logfire-token: ${{{{ secrets.{LOGFIRE_TOKEN_SECRET} }}}}[/cyan]\n"
        )
    console.print(next_steps)


def _validate_minimax_api_key(api_key: str) -> bool:
    """Probe the MiniMax OpenAI-compatible endpoint with ``api_key``.

    POSTs a minimal body to ``{MINIMAX_BASE_URL}/chat/completions`` with a
    ``Bearer`` auth header, because the unauthenticated catalog endpoint would return 200 for a
    fake bearer token. Returns:

    - ``True`` on HTTP 200
    - ``False`` on HTTP 401/403 (the operator's key is wrong)
    - ``True`` with a ``logger.warning`` on any other status or on
      ``httpx.HTTPError`` (network/DNS/5xx) so an offline operator can
      still save the secret locally and retry later.
    """
    try:
        with httpx.Client(timeout=10.0) as client:
            response = client.post(
                f"{MINIMAX_BASE_URL}/chat/completions",
                headers={"Authorization": f"Bearer {api_key}"},
                json={"model": "MiniMax-M3", "messages": []},
            )
        if response.status_code == 200:
            return True
        if response.status_code in {401, 403}:
            return False
        logger.warning(
            "minimax key validation returned HTTP {} — saving anyway", response.status_code
        )
        return True
    except httpx.HTTPError as exc:
        logger.warning("minimax key validation skipped (network): {}", exc)
        return True


@app.command("minimax")
def auth_minimax(scope: str = _SCOPE_OPTION) -> None:
    """Save a MiniMax API key as MERGECRAFT_CUSTOM_PROVIDER_API_KEY.

    MiniMax is reachable through the existing custom-provider helper
    — no first-party ``mmx-cli`` install is required.
    The key is stored under the singleton secret name so it pairs with
    the singleton ``MERGECRAFT_CUSTOM_PROVIDER_BASE_URL`` (which the
    operator may override, or rely on the preset's default
    ``https://api.minimax.io/v1``).
    """
    _legacy_auth_hint("minimax")
    target = _resolve_auth_target(scope)
    console.print(
        "create an API key on the MiniMax platform "
        f"([cyan]{MINIMAX_BASE_URL}[/cyan]), then paste it below."
    )
    try:
        api_key = getpass.getpass("MiniMax API key (Enter to cancel): ").strip()
    except (EOFError, KeyboardInterrupt):  # fmt: skip
        console.print("canceled.")
        raise typer.Exit(CLI_SUCCESS_EXIT_CODE) from None
    if not api_key:
        console.print("canceled.")
        raise typer.Exit(CLI_SUCCESS_EXIT_CODE) from None
    if not _validate_minimax_api_key(api_key):
        cli_bail("MiniMax API key validation failed (401/403). Check the key and retry.")

    if _legacy_auth_shim("minimax", scope, {"API_KEY": api_key}, target=target):
        return

    _persist_credential(target=target, name=MINIMAX_API_SECRET, value=api_key)
    console.print(
        "use model [cyan]minimax/MiniMax-M3[/cyan] (opencode harness; no "
        "MERGECRAFT_CUSTOM_PROVIDER_BASE_URL required if you accept the "
        f"default endpoint [cyan]{MINIMAX_BASE_URL}[/cyan])."
    )
