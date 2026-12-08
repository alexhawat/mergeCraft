"""Import-free root command catalog for help, completion and the reference.

This module is the single source of truth for how a root command is
advertised: its tier decides whether default help lists it, whether
``--help-all`` shows it, and which generated table ``docs/cli.md`` puts it in.
Only command selection imports an implementation; keep each summary aligned
with the command's own help because the CLI contract tests compare the two.

Exports:
    CommandEntry: Import target and discovery text for one root command.
    COMMAND_TIERS: The class of every root command, ``version`` included.
    COMMANDS: Root command names mapped to their implementations.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Literal

Tier = Literal["core", "experimental", "internal"]

# Six core commands, four internal (never advertised), everything else
# experimental. Keep this map in step with ``COMMANDS`` plus ``version``.
COMMAND_TIERS: dict[str, Tier] = {
    "agent": "experimental",
    "agent-local": "experimental",
    "agents": "experimental",
    "analyzers": "experimental",
    "ask": "experimental",
    "audit": "experimental",
    "auth": "core",
    "cache": "experimental",
    "capabilities": "experimental",
    "config": "experimental",
    "context": "experimental",
    "describe": "experimental",
    "diff-review": "internal",
    "doctor": "core",
    "eval": "internal",
    "evidence": "experimental",
    "explain": "experimental",
    "findings": "experimental",
    "friend": "experimental",
    "gha": "internal",
    "health": "experimental",
    "init": "core",
    "jev": "experimental",
    "learnings": "experimental",
    "lens": "experimental",
    "mcp": "experimental",
    "memory": "experimental",
    "model": "experimental",
    "models": "experimental",
    "opencode": "experimental",
    "plan": "experimental",
    "policy": "experimental",
    "profile": "experimental",
    "provider": "core",
    "replay": "experimental",
    "report": "experimental",
    "requirements": "experimental",
    "review": "core",
    "run": "experimental",
    "support-bundle": "experimental",
    "tracing": "experimental",
    "traces": "experimental",
    "trust": "experimental",
    "update": "experimental",
    "verify-behavior": "experimental",
    "version": "internal",
    "watch": "experimental",
    "workflow": "core",
    "xrepo": "experimental",
}

_EXPERIMENTAL_PREFIX = "Experimental: "
_CLI_ONLY_PREFIX = "Experimental, CLI-only: "
_CLI_ONLY_COMMANDS = frozenset({"audit", "support-bundle"})


@dataclass(frozen=True)
class CommandEntry:
    """A command implementation and its import-free discovery metadata."""

    module: str
    attribute: str
    group: bool
    help: str
    hidden: bool = False


def _display_help(name: str, summary: str) -> str:
    """Return the summary a command's own help starts with."""
    return experimental_help_prefix(name) + summary


def experimental_help_prefix(name: str) -> str:
    """Return the leading label for an experimental command's help, else ``""``."""
    if COMMAND_TIERS.get(name) != "experimental":
        return ""
    return _CLI_ONLY_PREFIX if name in _CLI_ONLY_COMMANDS else _EXPERIMENTAL_PREFIX


_ENTRIES: dict[str, CommandEntry] = {
    "agent": CommandEntry(
        "agent_cmd",
        "app",
        True,
        "Author the committed agent roster and model priority chains.",
    ),
    "agent-local": CommandEntry(
        "agent_local_cmd",
        "app",
        True,
        "Author local-only agent roster overrides (gitignored, not read in CI).",
    ),
    "agents": CommandEntry(
        "agents_cmd", "app", True, "Inspect and override the mergeCraft agent registry.", False
    ),
    "lens": CommandEntry("lens_cmd", "app", True, "Inspect and test bundled review lenses."),
    "mcp": CommandEntry(
        "mcp_cmd", "app", True, "Serve mergeCraft MCP tools to external clients.", False
    ),
    "cache": CommandEntry(
        "cache_cmd", "app", True, "Inspect and maintain the mergeCraft run cache.", False
    ),
    "context": CommandEntry(
        "context_cmd", "app", True, "Inspect repository context retrieval for a scope.", False
    ),
    "auth": CommandEntry(
        "auth_cmd", "app", True, "Manage provider credentials for the current repository.", False
    ),
    "provider": CommandEntry(
        "provider_cmd",
        "app",
        True,
        "Add, list, edit, and delete LLM providers in the operator registry.",
    ),
    "trust": CommandEntry(
        "trust_cmd",
        "app",
        True,
        "Inspect and configure mergeCraft trust policy for this repository.",
    ),
    "jev": CommandEntry(
        "jev_cmd", "app", True, "Enable and configure the Jev advisory screening gate.", False
    ),
    "model": CommandEntry(
        "model_cmd", "app", True, "Add, list, and delete models on registered LLM providers.", False
    ),
    "workflow": CommandEntry(
        "workflow_cmd",
        "app",
        True,
        "Author provider and model wiring in the consumer GitHub Actions workflow.",
    ),
    "models": CommandEntry(
        "models_cmd", "app", True, "Inspect and configure ordered model preferences.", False
    ),
    "opencode": CommandEntry(
        "opencode_cmd",
        "app",
        True,
        "Install and diagnose the mergeCraft OpenCode integration.",
    ),
    "analyzers": CommandEntry(
        "analyzers_cmd", "app", True, "Inspect and run the mergeCraft analyzer catalog.", False
    ),
    "init": CommandEntry(
        "init_cmd",
        "run",
        False,
        "Scaffold ``.mergecraft/config.yaml`` and an example workflow (local, no API).",
    ),
    "friend": CommandEntry(
        "friend_cmd",
        "run",
        False,
        "Open the local visual editor for review pipelines.",
    ),
    "report": CommandEntry(
        "report_cmd", "run", False, "Write review metrics from stored evidence packets."
    ),
    "watch": CommandEntry(
        "watch_cmd",
        "run",
        False,
        "Stream a PR/issue timeline as one JSON line per new event.",
    ),
    "doctor": CommandEntry(
        "doctor_cmd",
        "run",
        False,
        "Diagnose git, providers, analyzers, auth, config, workflow auth, and MCP wiring.",
    ),
    "update": CommandEntry(
        "update_cmd",
        "run",
        False,
        "Reinstall mergecraft at the latest release, keeping installed extras.",
    ),
    "verify-behavior": CommandEntry(
        "verify_behavior_cmd",
        "run",
        False,
        "Reproduce a bug or verify acceptance criteria in a running app.",
    ),
    "capabilities": CommandEntry(
        "capabilities_cmd", "run", False, "Print the review-only capability manifest.", False
    ),
    "describe": CommandEntry(
        "describe_cmd",
        "run",
        False,
        "Print a PR title, summary, walkthrough, risk areas, and testing notes.",
    ),
    "explain": CommandEntry(
        "explain_cmd",
        "run",
        False,
        "Explain a stored finding or the current working-tree change.",
    ),
    "ask": CommandEntry(
        "ask_cmd",
        "run",
        False,
        "Show a file-line excerpt or canned text; does not call a model.",
    ),
    "replay": CommandEntry(
        "replay_cmd",
        "run",
        False,
        "Replay a stored review run from local traces (read-only).",
    ),
    "plan": CommandEntry(
        "plan_cmd",
        "run",
        False,
        "Preview model chain, toolset, analyzers, and token estimate without provider calls.",
    ),
    "review": CommandEntry(
        "diff_review_cmd",
        "run",
        False,
        "Review a local git diff offline (no GitHub Action / PR posting).",
    ),
    "diff-review": CommandEntry(
        "diff_review_cmd",
        "run",
        False,
        "Review a local git diff offline (no GitHub Action / PR posting).",
    ),
    "gha": CommandEntry("gha_cmd", "app", True, "Run the GitHub Action runtime flow."),
    "learnings": CommandEntry(
        "learnings_cmd",
        "app",
        True,
        "Inspect the provenance-gated learnings file for a repository.",
    ),
    "memory": CommandEntry(
        "memory_cmd",
        "app",
        True,
        "Manage repo-scoped review memory (active learnings, feedback, negative rules).",
    ),
    "policy": CommandEntry(
        "policy_cmd",
        "app",
        True,
        "Lint, test, explain, and simulate versioned policy-as-code rules.",
    ),
    "profile": CommandEntry(
        "profile_cmd", "app", True, "Recommend a review profile from change risk.", False
    ),
    "requirements": CommandEntry(
        "requirements_cmd",
        "app",
        True,
        "Inspect and explain requirements mapped from tickets and local specs.",
    ),
    "xrepo": CommandEntry(
        "xrepo_cmd",
        "app",
        True,
        "Explain cross-repo contract findings from SHA-pinned linked repositories.",
    ),
    "evidence": CommandEntry(
        "evidence_cmd", "app", True, "Show and verify evidence packets for a finding.", False
    ),
    "findings": CommandEntry(
        "findings_cmd",
        "app",
        True,
        "Inspect and carry forward review findings a merge would otherwise bury.",
    ),
    "eval": CommandEntry(
        "eval_cmd",
        "app",
        True,
        "Manage the file-backed Failure Memory and Eval Bank. Cases live under evals/cases/ by default.",
    ),
    "run": CommandEntry(
        "run_cmd",
        "app",
        True,
        "Inspect and compare stored review runs (not analyzer execution).",
    ),
    "config": CommandEntry(
        "tracing_cmd", "config_app", True, "Inspect resolved mergeCraft settings.", False
    ),
    "traces": CommandEntry(
        "tracing_cmd",
        "app",
        True,
        "Read back local JSONL traces: mergecraft traces show RUN_ID (mergecraft traces RUN_ID is a synonym).",
    ),
    "health": CommandEntry(
        "health_cmd",
        "app",
        True,
        "Liveness + telemetry mode — not a readiness probe (emits JSON).",
    ),
    "audit": CommandEntry("audit_cmd", "app", True, "Audit-log and usage/cost export."),
    "support-bundle": CommandEntry(
        "support_bundle_cmd",
        "app",
        True,
        "Write a gzipped support bundle with secret redaction.",
    ),
    "tracing": CommandEntry(
        "tracing_logfire_cmd", "app", True, "Trace export configuration (Logfire)."
    ),
}

COMMANDS: dict[str, CommandEntry] = {
    name: replace(
        entry,
        help=_display_help(name, entry.help),
        hidden=COMMAND_TIERS[name] != "core",
    )
    for name, entry in _ENTRIES.items()
}
