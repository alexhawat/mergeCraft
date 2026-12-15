"""``mergecraft diff-review`` — offline local git/patch review (no GitHub PR posting)."""

from __future__ import annotations

import asyncio
import contextlib
import os
import subprocess
import tempfile
import uuid
from collections.abc import Sequence
from pathlib import Path
from typing import Any, NoReturn

import typer
from loguru import logger

from mergecraft.analyzers.finding import Finding, finding_short_id
from mergecraft.cli.agent_protocol import AgentProtocolStream, notify_findings
from mergecraft.cli.consoles import err_console as console
from mergecraft.cli.errors import cli_bail, credential_option
from mergecraft.cli.exits import CLI_USAGE_EXIT_CODE, RunOutcome, cli_exit_code_for_review
from mergecraft.cli.global_surface import get_cli_globals
from mergecraft.cli.review_output import (
    HunkFileFindings,
    OutputFormat,
    dispatch_review_output,
)
from mergecraft.config.settings import parse_cli_trust_override
from mergecraft.errors import ConfigurationError
from mergecraft.offline_review import (
    OfflineReviewResult,
    parse_offline_review_findings,
    run_offline_diff_review,
)
from mergecraft.review.completed import (
    persist_offline_review,
)
from mergecraft.review.engine import ReviewEngine
from mergecraft.review.finding_lookup import is_safe_path_stem
from mergecraft.review.output import finding_json_records
from mergecraft.review.snapshot import ReviewSnapshot, ReviewStageName, canonical_review_snapshot
from mergecraft.types import ShellPermission  # noqa: TC001
from mergecraft.utils.log import configure_logging
from mergecraft.utils.offline_diff import (
    refuse_non_diff_text,
    refuse_option_like_revision,
    run_offline_git,
)
from mergecraft.utils.source_resolve import SourceResolverSpec, _is_remote_source

_PANEL_SOURCE = "Source"
_PANEL_DIFF = "Diff selection"
_PANEL_OUTPUT = "Output"
_PANEL_AGENT = "Agent"
_PANEL_TRACING = "Tracing"
_PANEL_TRUST = "Trust"

# Click treats a leading ``\b`` (backspace) as "do not rewrap this paragraph",
# so example commands stay copy-pasteable in ``mergecraft review --help``.
_REVIEW_COMMAND_HELP = """Review a local git diff offline (no GitHub Action / PR posting).

No flags are required. On a TTY, `mergecraft review` opens an interactive
session (source, diff selection, dry-run, output). In scripts, CI, or when any
flag is passed, it reviews the current git checkout immediately:

\b
  mergecraft review

That reviews uncommitted edits plus commits since the detected base (upstream,
else origin/main or origin/master). You need:

* a git repository here, or --cwd PATH, or --repo, or --diff FILE
* a provider credential (`mergecraft auth …`) unless you pass --dry-run

This command never posts GitHub review comments. To review a GitHub PR, pass its
diff (--head pull/N/head, `gh pr diff`, or a local checkout of the PR branch).

Required vs optional:

* flags — none; `mergecraft review` is enough inside a git checkout
* source — cwd git repo (default), else one of --cwd / --repo / --diff
* credentials — required for a live review; skip with --dry-run
* --base / --head / --range / --staged / --unstaged — optional diff selectors
* --token — only for private --repo clones (else GH_TOKEN, GITHUB_TOKEN, or `gh auth token`)
* --shell — optional opt-in that lets analyzers run repo-provided tooling (unsafe
  for untrusted code); default disabled

Examples — local checkout / worktree vs a GitHub branch:

\b
  mergecraft review
  mergecraft review --dry-run
  mergecraft review --staged
  mergecraft review --unstaged
  mergecraft review --base origin/main
  mergecraft review --cwd ../feature-wt --base origin/main
  mergecraft review --head HEAD --base origin/pre-0.0.1
  mergecraft review --range HEAD~3..HEAD
  mergecraft review --range origin/main..HEAD
  mergecraft review --diff changes.patch --dry-run

Examples — present or past GitHub PR (diff only; no comments posted):

\b
  mergecraft review --repo owner/repo --head feature --base main
  mergecraft review --repo owner/repo --head pull/42/head --base main
  mergecraft review --repo owner/repo --head pull/42/head  # reads GH_TOKEN
  gh pr checkout 42
  mergecraft review --base origin/main
  gh pr diff 42 > /tmp/pr-42.diff
  mergecraft review --diff /tmp/pr-42.diff
  gh pr diff 42 --repo owner/repo > /tmp/pr-42.diff
  mergecraft review --diff /tmp/pr-42.diff --dry-run

Examples — output:

\b
  mergecraft review --json findings.json
  mergecraft review --output-format sarif --output report.sarif.json
  mergecraft review --output-format jsonl --output stream.jsonl
  mergecraft review --output-format hunk
  mergecraft review --agent
  mergecraft review 2> review.md              # human text lives on stderr

Human-readable review text (default ``--output-format text``) is written to stderr
so stdout stays free for ``--agent`` JSONL. Shell redirects like ``> review.md``
capture nothing useful — use ``2> review.md`` instead.
"""


def _exit_with_message(msg: str, exit_code: int) -> NoReturn:
    console.print(f"[red]{msg}[/red]", soft_wrap=True)
    raise typer.Exit(exit_code)


_FLAG_CONFLICTS: tuple[tuple[str, str], ...] = (
    ("--range", "--staged"),
    ("--range", "--unstaged"),
    ("--range", "--base"),
    ("--range", "--head"),
    ("--diff", "--range"),
    ("--diff", "--staged"),
    ("--diff", "--unstaged"),
    ("--diff", "--base"),
    ("--diff", "--head"),
    ("--diff", "--repo"),
)


def _validate_flag_conflicts(
    *,
    diff: Path | None,
    repo: str | None,
    base: str | None,
    head: str | None,
    commit_range: str | None,
    staged: bool,
    unstaged: bool,
) -> None:
    """Refuse flag pairs that select two different review inputs."""
    active = {
        "--diff": diff is not None,
        "--repo": repo is not None,
        "--range": commit_range is not None,
        "--base": base is not None,
        "--head": head is not None,
        "--staged": staged,
        "--unstaged": unstaged,
    }
    for first, second in _FLAG_CONFLICTS:
        if active[first] and active[second]:
            msg = f"{first} and {second} cannot be used together"
            raise ValueError(msg)


def _resolve_review_root(path: Path) -> Path:
    """Resolve a review --cwd inside a repository to its git work-tree root."""
    if not path.is_dir():
        return path
    try:
        completed = run_offline_git(["rev-parse", "--show-toplevel"], cwd=path)
    except ConfigurationError:
        raise
    except (OSError, subprocess.SubprocessError):  # fmt: skip
        return path
    top = completed.stdout.strip()
    if completed.returncode != 0 or not top:
        return path
    try:
        return Path(top).resolve()
    except OSError:
        return path


def _display_diff_path(diff_path: str, *, invocation_root: Path) -> str:
    """Return the diff path relative to the invocation directory or home."""
    path = Path(diff_path)
    try:
        resolved = path.resolve()
    except OSError:
        resolved = path
    try:
        return resolved.relative_to(invocation_root.resolve()).as_posix()
    except ValueError:
        pass
    try:
        home = Path.home().resolve()
        return f"~/{resolved.relative_to(home).as_posix()}"
    except (ValueError, OSError, RuntimeError):
        return str(resolved)


def _resolve_review_output_format(
    ctx: typer.Context,
    *,
    output_format: OutputFormat | None,
) -> OutputFormat:
    """Resolve review payload format: explicit flag wins, else inherit root ``--format json``."""
    if output_format is not None:
        return output_format
    if get_cli_globals(ctx).format == "json":
        return "json"
    return "text"


def _resolve_outcome(result: OfflineReviewResult) -> RunOutcome:
    if result.outcome is not None:
        return result.outcome
    return RunOutcome.passed if result.success else RunOutcome.failed


def _safe_review_id_for_persist(review_id: str) -> str:
    """Return a path-safe review id for durable storage."""
    if is_safe_path_stem(review_id):
        return review_id
    logger.warning(
        "ignoring unsafe {} for durable review storage; using generated id",
        review_id,
    )
    return uuid.uuid4().hex


def _agent_finding_record(finding: dict[str, Any]) -> dict[str, Any]:
    """Normalize a streamed finding with a provisional short id when possible."""
    fingerprint = finding.get("fingerprint")
    if fingerprint:
        record = dict(finding)
        if "short_id" not in record:
            with contextlib.suppress(ValueError, TypeError):
                record["short_id"] = finding_short_id(str(fingerprint))
        return record
    try:
        model = Finding.model_validate(finding)
    except ValueError:
        return finding
    return model.model_dump(mode="json")


def _persist_completed_cli_review(
    *,
    review_id: str,
    trace_session_id: str,
    snapshot: ReviewSnapshot,
    cwd: Path,
    model: str | None,
    prompt: str | None,
    findings: Sequence[Finding],
    evidence_packet_path: str | None = None,
    trace_dir: Path | None = None,
    source_root: Path | None = None,
) -> None:
    try:
        persist_offline_review(
            review_id=review_id,
            trace_session_id=trace_session_id,
            snapshot=snapshot,
            repo_root=cwd,
            model=model or "(unresolved)",
            prompt=prompt,
            findings=findings,
            evidence_packet_path=evidence_packet_path,
            trace_dir=trace_dir,
            source_root=source_root,
        )
    except (OSError, ValueError) as exc:
        logger.warning("skipped durable review persistence: {}", exc)


def _allocate_findings_sink() -> Path:
    """Create the temp JSON sink for a run and return its path, keeping no fd open."""
    fd, sink_name = tempfile.mkstemp(prefix="mergecraft-review-findings-", suffix=".json")
    os.close(fd)
    return Path(sink_name)


def cleanup_review_subprocesses() -> None:
    """Kill agent and analyzer process groups after a cancelled review (#378)."""
    from mergecraft.reliability.recovery import cleanup_on_failure

    cleanup_on_failure("cancellation")


def _start_agent_protocol() -> AgentProtocolStream:
    from mergecraft.cli.agent_protocol import (
        ProtocolNegotiationError,
        accepted_protocol_versions,
        negotiate_protocol,
        protocol_budget_payload,
    )

    try:
        selected = negotiate_protocol(accepted=accepted_protocol_versions())
    except ProtocolNegotiationError as exc:
        _exit_with_message(
            str(exc),
            cli_exit_code_for_review(RunOutcome.configuration_error),
        )
    stream = AgentProtocolStream()
    stream.run_started(negotiated=selected, **protocol_budget_payload())
    return stream


def _finish_agent_protocol(
    stream: AgentProtocolStream,
    *,
    outcome: RunOutcome,
    exit_code: int,
    findings: Sequence[Finding],
    seen: set[str],
    streamed_short_ids: dict[str, str],
) -> None:
    notify_findings(
        stream.finding,
        finding_json_records(findings),
        seen=seen,
        streamed_short_ids=streamed_short_ids,
        refresh=True,
    )
    stream.verdict(outcome.value, exit_code)
    stream.run_finished(exit_code)


_DIFF_REVIEW_DEPRECATION = (
    "warning: `mergecraft diff-review` is deprecated; use `mergecraft review` instead."
)


def run(
    ctx: typer.Context,
    base: str | None = typer.Option(
        None,
        "--base",
        "-b",
        help=(
            "Git base ref for the diff (branch, origin/name, or SHA). "
            "Optional; default is upstream or origin/main|master."
        ),
        rich_help_panel=_PANEL_DIFF,
    ),
    repo: str | None = typer.Option(
        None,
        "--repo",
        help=(
            "Optional review source: local path, owner/repo, or "
            "https://github.com/owner/repo URL. Omit to use --cwd / the current checkout."
        ),
        rich_help_panel=_PANEL_SOURCE,
    ),
    head: str | None = typer.Option(
        None,
        "--head",
        help=(
            "Head ref to review (branch, SHA, or GitHub pull ref like pull/42/head). "
            "Optional; default is current HEAD or the cloned --repo ref."
        ),
        rich_help_panel=_PANEL_DIFF,
    ),
    staged: bool = typer.Option(
        False,
        "--staged",
        help=(
            "Review staged changes (`git diff --cached`). With --unstaged, review "
            "every uncommitted change. Optional."
        ),
        rich_help_panel=_PANEL_DIFF,
    ),
    unstaged: bool = typer.Option(
        False,
        "--unstaged",
        help=(
            "Review unstaged working-tree changes, including untracked files. "
            "With --staged, review every uncommitted change. Optional."
        ),
        rich_help_panel=_PANEL_DIFF,
    ),
    commit_range: str | None = typer.Option(
        None,
        "--range",
        help="Optional explicit commit range (e.g. HEAD~3..HEAD or origin/main..HEAD).",
        rich_help_panel=_PANEL_DIFF,
    ),
    token: str | None = typer.Option(
        None,
        "--token",
        help=(
            "Use GH_TOKEN or pipe a GitHub token into --token - (wins over GH_TOKEN/GITHUB_TOKEN "
            "and `gh auth token`). Not needed for a local checkout."
        ),
        rich_help_panel=_PANEL_SOURCE,
    ),
    diff: Path | None = typer.Option(
        None,
        "--diff",
        "-d",
        exists=True,
        dir_okay=False,
        readable=True,
        help=(
            "Use an existing unified diff/patch file instead of computing one. "
            "Optional alternative to a git checkout (e.g. `gh pr diff 42 > pr.diff`)."
        ),
        rich_help_panel=_PANEL_SOURCE,
    ),
    cwd: Path = typer.Option(
        Path("."),
        "--cwd",
        help=(
            "Repository or linked-worktree path (default: current directory). "
            "Optional; the minimum `mergecraft review` uses `.`."
        ),
        rich_help_panel=_PANEL_SOURCE,
    ),
    model: str | None = typer.Option(
        None,
        "--model",
        "-m",
        help=(
            "Model slug override — wins over MERGECRAFT_MODEL, which wins over "
            ".mergecraft/config.yaml."
        ),
        rich_help_panel=_PANEL_AGENT,
    ),
    output: Path | None = typer.Option(
        None,
        "--output",
        "-o",
        help="Write review markdown or structured output (depends on --output-format) to this file.",
        rich_help_panel=_PANEL_OUTPUT,
    ),
    json_output: Path | None = typer.Option(
        None,
        "--json",
        help="Write structured findings JSON to this file.",
        rich_help_panel=_PANEL_OUTPUT,
    ),
    output_format: OutputFormat | None = typer.Option(
        None,
        "--output-format",
        help=(
            "Review payload format: text (default), json, jsonl, sarif, or hunk. "
            "Root --format json selects json when this flag is omitted; "
            "explicit --output-format text always renders human markdown on stderr. "
            "Default text mode writes human-readable review text to stderr; "
            "redirect with 2> to capture it. "
            "hunk writes Hunk comment JSON to stdout (stdout-only; no --output)."
        ),
        rich_help_panel=_PANEL_OUTPUT,
    ),
    hunk_file_findings: HunkFileFindings = typer.Option(
        "drop",
        "--hunk-file-findings",
        help=(
            "For --output-format hunk: drop file-level findings (default) or "
            "anchor them on the first changed line per file (first-changed-line)."
        ),
        rich_help_panel=_PANEL_OUTPUT,
    ),
    agent_mode: bool = typer.Option(
        False,
        "--agent",
        help="Stream the agent JSONL protocol on stdout (orchestrator mode).",
        rich_help_panel=_PANEL_OUTPUT,
    ),
    evidence_packet: Path | None = typer.Option(
        None,
        "--evidence-packet",
        help=(
            "Write the Merge Evidence Packet JSON to this file. "
            "Defaults to the run's temp directory (the path is logged either way)."
        ),
        rich_help_panel=_PANEL_OUTPUT,
    ),
    prompt: str | None = typer.Option(
        None,
        "--prompt",
        "-p",
        help="Extra instructions appended to the offline Review prompt.",
        rich_help_panel=_PANEL_AGENT,
    ),
    capture_verdicts: bool = typer.Option(
        False,
        "--capture-verdicts",
        help=(
            "Capture every saved verifier verdict — confirm, downgrade and drop — to "
            "<evidence-dir>/judge-verdicts.jsonl for offline judge calibration "
            "(kept when the review's temp dir is cleaned up). "
            "Off by default; ordinary reviews write nothing new."
        ),
        rich_help_panel=_PANEL_AGENT,
    ),
    verification_report: Path | None = typer.Option(
        None,
        "--verification-report",
        exists=True,
        dir_okay=False,
        readable=True,
        help=(
            "Path to a behaviour-verification report JSON. Fenced before it "
            "reaches the review prompt. Rendered in its own section, not as a "
            "code finding. A blocked report is shown; omitting this flag leaves "
            "the review unchanged."
        ),
        rich_help_panel=_PANEL_AGENT,
    ),
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="Materialize the diff and print the Review prompt without invoking an agent.",
        rich_help_panel=_PANEL_AGENT,
    ),
    tracing: bool | None = typer.Option(
        None,
        "--tracing/--no-tracing",
        help=(
            "Override tracing enablement for this invocation. "
            "Wins over MERGECRAFT_TRACING and .mergecraft/config.yaml."
        ),
        rich_help_panel=_PANEL_TRACING,
    ),
    tracing_to: str | None = typer.Option(
        None,
        "--tracing-to",
        help=(
            "Override the tracing shorthand: local_files, logfire, or otel. "
            "Wins over MERGECRAFT_TRACING_TO and the config block."
        ),
        rich_help_panel=_PANEL_TRACING,
    ),
    trace_dir: Path | None = typer.Option(
        None,
        "--trace-dir",
        help="Override the jsonl_file sink path for local traces.",
        rich_help_panel=_PANEL_TRACING,
    ),
    logfire_token: str | None = typer.Option(
        None,
        "--logfire-token",
        help=(
            "Use MERGECRAFT_LOGFIRE_TOKEN or pipe a token into --logfire-token -. Wins over MERGECRAFT_LOGFIRE_TOKEN "
            "and the config block."
        ),
        rich_help_panel=_PANEL_TRACING,
    ),
    otel_endpoint: str | None = typer.Option(
        None,
        "--otel-endpoint",
        help=(
            "Override the OTLP collector endpoint. Wins over MERGECRAFT_OTEL_ENDPOINT "
            "and the config block."
        ),
        rich_help_panel=_PANEL_TRACING,
    ),
    tracing_content: str | None = typer.Option(
        None,
        "--tracing-content",
        help=(
            "Model-payload capture level: off, metadata, redacted, or full. "
            "Wins over MERGECRAFT_TRACING_CONTENT and tracing.content. "
            "Untrusted runs still cap at metadata unless "
            "--tracing-export-untrusted-content is also set."
        ),
        rich_help_panel=_PANEL_TRACING,
    ),
    tracing_export_untrusted_content: bool | None = typer.Option(
        None,
        "--tracing-export-untrusted-content/--no-tracing-export-untrusted-content",
        help=(
            "Allow prompt/completion bodies on untrusted runs when the capture "
            "level emits bodies. Required to ship fork-PR content to Logfire. "
            "Fork-controlled repository config cannot lift this cap. "
            "Wins over MERGECRAFT_TRACING_EXPORT_UNTRUSTED_CONTENT."
        ),
        rich_help_panel=_PANEL_TRACING,
    ),
    shell: ShellPermission = typer.Option(
        "disabled",
        "--shell",
        help=(
            "Shell permission for this review: disabled (default), restricted, or enabled. "
            "Raising it lets analyzers execute tooling provided by the repository under "
            "review (ruff, mypy, bandit, vulture and the other repo-native analyzers, which "
            "are withheld at disabled). --with-coverage / --with-mutation require enabled "
            "(they execute repo-provided test commands). Unsafe for untrusted code — an "
            "opt-in for repos you trust. Operator flag only; never read from repo config."
        ),
        rich_help_panel=_PANEL_TRUST,
    ),
    trust: str | None = typer.Option(
        None,
        "--trust",
        help=(
            "Explicit trust tier override for this review source (trusted or untrusted). "
            "Never read from repo config — operator flag only."
        ),
        rich_help_panel=_PANEL_TRUST,
    ),
    resume: bool = typer.Option(
        False,
        "--resume",
        help=(
            "Reuse a cached review result for this diff when one exists "
            "(same local result cache as --use-cache). Does not restore a live "
            "agent checkpoint."
        ),
        rich_help_panel=_PANEL_OUTPUT,
    ),
    use_cache: bool = typer.Option(
        False,
        "--use-cache/--no-use-cache",
        help=(
            "Read and write the local review result cache for this diff "
            "(same policy as --resume; distinct from `mergecraft cache`)."
        ),
        rich_help_panel=_PANEL_OUTPUT,
    ),
    with_coverage: bool = typer.Option(
        False,
        "--with-coverage",
        help=(
            "Run coverage locally and emit CRAP findings on changed functions. "
            "Requires --shell enabled. Trusted, sandboxed CLI only — refuses an "
            "untrusted tier, a fork checkout, or when no sandbox wrap is available."
        ),
        rich_help_panel=_PANEL_TRUST,
    ),
    with_mutation: bool = typer.Option(
        False,
        "--with-mutation",
        help=(
            "Run a bounded mutation pass locally and emit survivor findings. "
            "Requires --shell enabled. Trusted, sandboxed CLI only — refuses an "
            "untrusted tier, a fork checkout, or when no sandbox wrap is available."
        ),
        rich_help_panel=_PANEL_TRUST,
    ),
) -> None:
    if ctx.info_name == "diff-review":
        console.print(_DIFF_REVIEW_DEPRECATION)
    from mergecraft.cli.interactive import (
        command_was_invoked_bare,
        is_interactive_session,
        run_review_wizard,
    )

    if token == logfire_token == "-":
        cli_bail("Only one credential can read from standard input.", code=CLI_USAGE_EXIT_CODE)
    token = credential_option(token, option="--token", alternative="GH_TOKEN")
    logfire_token = credential_option(
        logfire_token, option="--logfire-token", alternative="MERGECRAFT_LOGFIRE_TOKEN"
    )

    if is_interactive_session() and command_was_invoked_bare(ctx):
        wizard = run_review_wizard()
        repo = wizard.repo
        if wizard.cwd is not None:
            cwd = wizard.cwd
        diff = wizard.diff
        staged = wizard.staged
        unstaged = wizard.unstaged
        base = wizard.base
        head = wizard.head
        commit_range = wizard.commit_range
        dry_run = wizard.dry_run
        agent_mode = wizard.agent_mode
        if wizard.json_output is not None:
            json_output = wizard.json_output
        if wizard.prompt is not None:
            prompt = wizard.prompt
    try:
        _validate_flag_conflicts(
            diff=diff,
            repo=repo,
            base=base,
            head=head,
            commit_range=commit_range,
            staged=staged,
            unstaged=unstaged,
        )
    except ValueError as exc:
        _exit_with_message(str(exc), CLI_USAGE_EXIT_CODE)
    if diff is not None:
        try:
            refuse_non_diff_text(diff.read_text(encoding="utf-8"), source=f"--diff file {diff}")
        except (OSError, ValueError) as exc:
            _exit_with_message(str(exc), CLI_USAGE_EXIT_CODE)
    try:
        if base is not None:
            refuse_option_like_revision(base, option="--base")
        if head is not None:
            refuse_option_like_revision(head, option="--head")
        if commit_range is not None:
            refuse_option_like_revision(commit_range, option="--range")
    except ValueError as exc:
        _exit_with_message(str(exc), CLI_USAGE_EXIT_CODE)
    configure_logging()
    # HS2 — one explicit opt-in. Setting the Action's own variable before the run
    # starts keeps the read-once-at-run-start contract on both paths.
    if capture_verdicts:
        os.environ["MERGECRAFT_CAPTURE_VERDICTS"] = "1"
    effective_output_format = _resolve_review_output_format(ctx, output_format=output_format)
    if effective_output_format in {"jsonl", "sarif"} and output is None:
        _exit_with_message(
            f"--output is required for --output-format {effective_output_format}",
            cli_exit_code_for_review(RunOutcome.configuration_error),
        )
    invocation_root = Path.cwd().resolve()
    root = cwd.resolve()
    if repo is not None and not _is_remote_source(repo):
        root = Path(repo.strip()).expanduser().resolve()
    elif repo is None:
        try:
            root = _resolve_review_root(root)
        except ConfigurationError as exc:
            _exit_with_message(str(exc), cli_exit_code_for_review(RunOutcome.configuration_error))
    source_spec = SourceResolverSpec(
        repo=repo,
        head=head,
        base=base,
        staged=staged,
        unstaged=unstaged,
        commit_range=commit_range,
        token=token,
        cwd=root,
        invocation_root=invocation_root,
    )
    if diff is None and repo is None and not (root / ".git").exists():
        _exit_with_message(
            f"not a git repository: {root} (or pass --diff PATH or --repo)",
            cli_exit_code_for_review(RunOutcome.configuration_error),
        )

    try:
        trust_override = parse_cli_trust_override(trust)
    except ValueError as exc:
        _exit_with_message(str(exc), CLI_USAGE_EXIT_CODE)

    if with_coverage or with_mutation:
        if shell != "enabled":
            _exit_with_message(
                "--with-coverage/--with-mutation require --shell enabled",
                cli_exit_code_for_review(RunOutcome.configuration_error),
            )
        if trust_override == "untrusted":
            _exit_with_message(
                "--with-coverage/--with-mutation require a trusted review source",
                cli_exit_code_for_review(RunOutcome.configuration_error),
            )
        from mergecraft.ci.local_evidence import checkout_is_fork_pr

        if checkout_is_fork_pr(root):
            _exit_with_message(
                "--with-coverage/--with-mutation require a trusted review source",
                cli_exit_code_for_review(RunOutcome.configuration_error),
            )

    try:
        from mergecraft.cli.config_surface_cmd import validate_repo_config_or_raise

        validate_repo_config_or_raise(cwd=root)
    except ValueError as exc:
        _exit_with_message(str(exc), cli_exit_code_for_review(RunOutcome.configuration_error))

    if (
        effective_output_format == "json"
        and json_output is None
        and output is None
        and not agent_mode
        and get_cli_globals(ctx).format != "json"
    ):
        _exit_with_message(
            "--output is required for --output-format json (or use --json PATH)",
            cli_exit_code_for_review(RunOutcome.configuration_error),
        )

    # Build the tracing CLI tokens (CLI > env > config precedence) and forward
    tracing_cli: list[str] = []
    if tracing is True:
        tracing_cli.append("--tracing")
    elif tracing is False:
        tracing_cli.append("--no-tracing")
    if tracing_to is not None:
        tracing_cli.extend(["--tracing-to", tracing_to])
    if trace_dir is not None:
        tracing_cli.extend(["--trace-dir", str(trace_dir)])
    if logfire_token is not None:
        tracing_cli.extend(["--logfire-token", logfire_token])
    if otel_endpoint is not None:
        tracing_cli.extend(["--otel-endpoint", otel_endpoint])
    if tracing_content is not None:
        tracing_cli.extend(["--tracing-content", tracing_content])
    if tracing_export_untrusted_content is True:
        tracing_cli.append("--tracing-export-untrusted-content")
    elif tracing_export_untrusted_content is False:
        tracing_cli.append("--no-tracing-export-untrusted-content")

    # A mistyped tracing sink (the flag, or MERGECRAFT_TRACING_TO) is a
    # configuration failure, caught here before any review work starts instead of
    # silently writing a local trace file for a sink nobody asked for (#930).
    try:
        from mergecraft.cli.tracing_precedence import resolve_tracing_settings
        from mergecraft.config.env import EnvSettingsError

        resolve_tracing_settings(
            cli_args=tracing_cli,
            env=dict(os.environ),
            config_root=root,
            warn_unknown_sink=True,
        )
    except EnvSettingsError as exc:
        _exit_with_message(str(exc), cli_exit_code_for_review(RunOutcome.configuration_error))

    # The CLI always asks the agent for structured findings. Precedence of the
    # structured sink path:
    # 1. ``--json PATH`` if supplied — that is the canonical findings file.
    # 2. ``--output PATH`` for ``--output-format json|jsonl|sarif`` — the writer is
    #    the same JSON in the requested container (jsonl/sarif readers get
    #    *real* findings instead of an empty file — PR #242 / 3f363546…).
    # 3. Default text mode — a temp file inside the run tmpdir that is parsed
    #    into the exit-code resolution and removed on exit (so the default
    #    text ``review`` can still exit 10/11 — PR #242 / 7a3cdf5e…; no
    #    findings.json is left next to the diff).
    json_path_for_run = json_output
    if (
        json_path_for_run is None
        and output is not None
        and effective_output_format
        in {
            "json",
            "jsonl",
            "sarif",
        }
    ):
        json_path_for_run = output
    if json_path_for_run is None:
        # ``needs_structured`` is always True now (default-text also asks).
        # Allocate a temp sink under our own ``tmpdir`` so cleanup is
        # straightforward; the file is removed at end of run regardless of
        # the text-format branch taken below.
        json_path_for_run = _allocate_findings_sink()

    internal_json_sink = json_output is None and not (
        output is not None and effective_output_format in {"json", "jsonl", "sarif"}
    )

    snapshot: ReviewSnapshot = canonical_review_snapshot(
        entry="cli",
        source=str(root),
        replay_key=str(diff) if diff is not None else None,
    )
    engine: ReviewEngine[OfflineReviewResult] = ReviewEngine(snapshot=snapshot)
    from mergecraft.tracing.review_context import resolve_review_id

    review_id = resolve_review_id()
    persist_review_id = _safe_review_id_for_persist(review_id)
    json_stdout = (
        effective_output_format == "json"
        and json_output is None
        and output is None
        and not agent_mode
        and get_cli_globals(ctx).format == "json"
    )

    stream: AgentProtocolStream | None = None
    seen: set[str] = set()
    streamed_short_ids: dict[str, str] = {}
    phases_emitted = False
    if agent_mode:
        agent_stream = _start_agent_protocol()
        stream = agent_stream

        def _on_stage(name: ReviewStageName) -> None:
            nonlocal phases_emitted
            phases_emitted = True
            agent_stream.phase(name)

        engine.set_on_stage(_on_stage)

    def _on_finding(finding: dict[str, Any]) -> None:
        if stream is None:
            return
        notify_findings(
            stream.finding,
            [_agent_finding_record(finding)],
            seen=seen,
            streamed_short_ids=streamed_short_ids,
        )

    read_cache = use_cache or resume

    try:
        try:
            result = asyncio.run(
                run_offline_diff_review(
                    cwd=root,
                    base=base,
                    diff_file=diff,
                    model=model,
                    prompt_extra=prompt,
                    dry_run=dry_run,
                    json_path=json_path_for_run,
                    evidence_packet_path=evidence_packet,
                    tracing_cli=tracing_cli,
                    invocation_root=invocation_root,
                    trust_override=trust_override,
                    shell=shell,
                    source_spec=source_spec,
                    on_finding=_on_finding if agent_mode else None,
                    use_cache=read_cache,
                    engine=engine,
                    verification_report_path=verification_report,
                    with_coverage=with_coverage,
                    with_mutation=with_mutation,
                )
            )
        except TimeoutError:
            cleanup_review_subprocesses()
            result = OfflineReviewResult(
                success=False,
                error="review timed out",
                outcome=RunOutcome.timed_out,
            )
        except (KeyboardInterrupt, asyncio.CancelledError):
            cleanup_review_subprocesses()
            raise

        if agent_mode and stream is not None and not phases_emitted:
            # Tests (and other stubs) replace ``run_offline_diff_review`` and
            # never drive ``ReviewEngine``; still emit the documented phases.
            stream.phase("materialize")
            stream.phase("review")

        if result.jev_skip_reason:
            logger.info("jev skip reason={}", result.jev_skip_reason)

        if result.diff_path and not get_cli_globals(ctx).quiet:
            display_path = _display_diff_path(result.diff_path, invocation_root=invocation_root)
            console.print(
                f"» diff path: {display_path}",
                markup=False,
                highlight=False,
                soft_wrap=True,
            )

        packet_path = result.evidence_packet_path
        if packet_path and Path(packet_path).is_file():
            logger.info("» evidence packet: {}", packet_path)
        if result.jev_shadow_path:
            logger.info("» jev shadow: {}", result.jev_shadow_path)

        outcome = _resolve_outcome(result)
        findings = parse_offline_review_findings(result)
        exit_code = cli_exit_code_for_review(outcome, findings)

        if result.success and not dry_run:
            _persist_completed_cli_review(
                review_id=persist_review_id,
                trace_session_id=review_id,
                snapshot=engine.snapshot,
                cwd=result.persistence_root or root,
                source_root=result.source_root,
                model=model,
                prompt=prompt,
                findings=findings,
                evidence_packet_path=result.evidence_packet_path,
                trace_dir=trace_dir,
            )

        if not result.success:
            from mergecraft.cli.review_output import _append_timing_to_text

            failed_text = _append_timing_to_text(
                result.output or "",
                result.llm_review_timing,
            )
            if failed_text and not agent_mode:
                console.print(failed_text)
            if agent_mode and stream is not None:
                _finish_agent_protocol(
                    stream,
                    outcome=outcome,
                    exit_code=exit_code,
                    findings=findings,
                    seen=seen,
                    streamed_short_ids=streamed_short_ids,
                )
            _exit_with_message(result.error or "diff-review failed", exit_code)

        if agent_mode and stream is not None:
            _finish_agent_protocol(
                stream,
                outcome=outcome,
                exit_code=exit_code,
                findings=findings,
                seen=seen,
                streamed_short_ids=streamed_short_ids,
            )
            raise typer.Exit(exit_code)

        dispatch_review_output(
            effective_output_format=effective_output_format,
            result=result,
            findings=findings,
            review_id=persist_review_id,
            output=output,
            json_output=json_output,
            json_stdout=json_stdout,
            hunk_file_findings=hunk_file_findings,
            exit_code=exit_code,
        )

        if (
            json_output is not None
            and result.success
            and not dry_run
            and effective_output_format != "json"
        ):
            console.print(f"[green]wrote[/green] {json_output}")

        raise typer.Exit(exit_code)
    finally:
        # Default-text reviews borrow an internal JSON sink to populate the
        # exit-code resolution (PR #242 / 7a3cdf5e…). That file is never a
        # user-visible artifact — clean it up so the run leaves no side
        # effects behind. User-supplied sinks (``--json``, ``--output``) stay.
        if internal_json_sink:
            with contextlib.suppress(OSError):
                json_path_for_run.unlink(missing_ok=True)


run.__doc__ = _REVIEW_COMMAND_HELP
