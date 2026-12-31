"""``mergecraft init`` — scaffold local ``.mergecraft/config.yaml`` + example workflow."""

from __future__ import annotations

import subprocess
from pathlib import Path

import typer
from loguru import logger

from mergecraft.cli.consoles import err_console as console
from mergecraft.cli.errors import cli_bail
from mergecraft.cli.local_env import local_env_path_for_cwd
from mergecraft.cli.provider_cmd import seed_builtin_providers
from mergecraft.cli.startup_env import implicit_env_is_tracked
from mergecraft.cli.target_dir import implicit_repo_root
from mergecraft.config.io import load_config_dict, patch_config_dict
from mergecraft.example_workflows import render_minimal_workflow
from mergecraft.history.location import HISTORY_GITIGNORE_LINE
from mergecraft.review.completed import COMPLETED_REVIEWS_GITIGNORE_LINE
from mergecraft.utils.git_hardening import git_argv
from mergecraft.utils.learnings import LEARNINGS_SCAFFOLD

DEFAULT_CONFIG: dict[str, object] = {
    "models": ["anthropic/claude-sonnet"],
    "push": "restricted",
    "shell": "restricted",
    "prApproveEnabled": False,
}

_DEFAULT_MODELS = DEFAULT_CONFIG["models"]
assert isinstance(_DEFAULT_MODELS, list)
assert _DEFAULT_MODELS
_DEFAULT_MODEL = str(_DEFAULT_MODELS[0])

#: Legacy audit-log path, kept only so old repositories stay ignored on ``init``.
DEFAULT_AUDIT_REL: Path = Path(".mergecraft") / "audit.jsonl"


def config_template(*, agent_sandbox: str = "dispatch") -> str:
    """Return scaffolded ``.mergecraft/config.yaml`` with trust tier comments."""
    return f"""\
models:
- {_DEFAULT_MODEL}
push: restricted
shell: restricted
prApproveEnabled: false
trust:
  # trust.agentSandbox decides whether MERGECRAFT_CODEX_SANDBOX=danger-full-access
  # is honoured. Tiers (tightest first): never | merged-only | dispatch | same-repo.
  # Fork heads always refuse — no tier lifts that floor.
  # merged-only gives no working shell during open PR review (head not on default yet).
  # "On the default branch" only implies reviewed where merging requires review.
  # same-repo widens override to any non-fork head (including pull_request_target).
  # Residual risks: a fork PR checked out locally, or adding a collaborator.
  agentSandbox: '{agent_sandbox}'
  selfReview: 'off'
"""


def workflow_template() -> str:
    """Render the init scaffold from the same template as ``examples/workflows/mergecraft.yml``."""
    return render_minimal_workflow()


def _audit_jsonl_gitignore_line() -> str:
    return DEFAULT_AUDIT_REL.as_posix()


def _reviews_gitignore_line() -> str:
    return COMPLETED_REVIEWS_GITIGNORE_LINE


def _history_gitignore_line() -> str:
    return HISTORY_GITIGNORE_LINE


def _analyzer_cache_gitignore_line() -> str:
    return ".mergecraft/analyzer-cache/"


def _analyzers_lock_gitignore_line() -> str:
    return ".mergecraft/analyzers.lock"


def _local_env_gitignore_line() -> str:
    return ".env"


def _local_config_gitignore_line() -> str:
    return ".mergecraft/config.local.yaml"


def ensure_gitignore_lines(root: Path, *required: str) -> None:
    """Append each missing ignore rule in a single write."""
    path = root / ".gitignore"
    existing = path.read_text(encoding="utf-8") if path.is_file() else ""
    entries = {line.strip() for line in existing.splitlines()}
    missing = [line for line in required if line not in entries]
    if missing:
        suffix = "\n" if existing and not existing.endswith("\n") else ""
        path.write_text(existing + suffix + "\n".join(missing) + "\n", encoding="utf-8")
        console.print("wrote [green].gitignore[/green]")


def _ensure_gitignore(root: Path) -> None:
    ensure_gitignore_lines(
        root,
        _audit_jsonl_gitignore_line(),
        _reviews_gitignore_line(),
        _history_gitignore_line(),
        _analyzer_cache_gitignore_line(),
        _analyzers_lock_gitignore_line(),
        _local_env_gitignore_line(),
        _local_config_gitignore_line(),
    )
    env_path = root / ".env"
    if implicit_env_is_tracked(env_path):
        console.print(
            "[yellow]warning:[/yellow] .env is tracked by Git (or its tracking status "
            "could not be verified); the new ignore rule does not untrack it. Run "
            "[cyan]git rm --cached .env[/cyan] and rotate any credential it held."
        )


def _parse_git_remote() -> tuple[str, str] | None:
    try:
        url = subprocess.check_output(
            git_argv(["remote", "get-url", "origin"]),
            text=True,
            stderr=subprocess.DEVNULL,
        ).strip()
    except (subprocess.CalledProcessError, OSError, FileNotFoundError):  # fmt: skip
        return None
    import re

    match = re.search(r"github\.com(?::\d+)?[:/]+([^/]+)/(.+?)(?:\.git)?(?:/)?$", url)
    if not match:
        return None
    return match.group(1), match.group(2)


def run(
    force: bool = typer.Option(False, "--force", "-f", help="Overwrite existing files."),
    agent_sandbox: str | None = typer.Option(
        None,
        "--agent-sandbox",
        help="trust.agentSandbox tier for the scaffolded config (default: dispatch).",
    ),
) -> None:
    """Scaffold ``.mergecraft/config.yaml`` and an example workflow (local, no API)."""
    sandbox_tier = (agent_sandbox or "dispatch").strip().lower()
    if sandbox_tier not in {"never", "merged-only", "dispatch", "same-repo"}:
        cli_bail(
            f"invalid --agent-sandbox {agent_sandbox!r} — "
            "expected never, merged-only, dispatch, or same-repo"
        )
    # Scaffold at the repository root: a workflow under a subdirectory's
    # ``.github/`` is one GitHub never runs.
    root = implicit_repo_root()
    config_dir = root / ".mergecraft"
    config_path = config_dir / "config.yaml"
    workflow_dir = root / ".github" / "workflows"
    workflow_path = workflow_dir / "mergecraft.yml"

    remote = _parse_git_remote()
    if remote:
        console.print(f"detected repo [cyan]{remote[0]}/{remote[1]}[/cyan]")
    else:
        console.print("[dim]no git remote detected — scaffolding locally[/dim]")

    config_dir.mkdir(parents=True, exist_ok=True)
    preserved_agents: object | None = None
    if force and config_path.is_file():
        preserved_agents = load_config_dict(config_path).get("agents")
    if config_path.exists() and not force:
        console.print(
            "[yellow].mergecraft/config.yaml already exists[/yellow] — pass --force to overwrite"
        )
    else:
        config_path.write_text(
            config_template(agent_sandbox=sandbox_tier),
            encoding="utf-8",
        )
        console.print(f"wrote [green]{config_path.relative_to(root)}[/green]")
        if preserved_agents is not None:
            patch_config_dict(config_path, {"agents": preserved_agents})

    workflow_dir.mkdir(parents=True, exist_ok=True)
    if workflow_path.exists() and not force:
        console.print(f"[yellow]{workflow_path.relative_to(root)} already exists[/yellow]")
    else:
        workflow_path.write_text(workflow_template(), encoding="utf-8")
        console.print(f"wrote [green]{workflow_path.relative_to(root)}[/green]")

    learnings = config_dir / "learnings.md"
    if not learnings.exists():
        learnings.write_text(LEARNINGS_SCAFFOLD, encoding="utf-8")
        console.print(f"wrote [green]{learnings.relative_to(root)}[/green]")

    _ensure_gitignore(root)

    if config_path.is_file():
        seed_builtin_providers(config_path, env_path=local_env_path_for_cwd(root))

    console.print("\n[bold]next steps[/bold]")
    console.print(
        "  1. authenticate a provider: [cyan]mergecraft provider auth <label>[/cyan] "
        "(stores the secret, wires it into the workflow, seeds reviewer p0)"
    )
    console.print(
        "  2. check CI can authenticate: [cyan]mergecraft doctor[/cyan] "
        "(the workflow auth row must be ok)"
    )
    console.print("  3. commit and push the workflow + config")
    console.print("  4. open a PR or run workflow_dispatch")
    logger.debug("init complete at {}", root)
