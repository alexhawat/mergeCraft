"""``mergecraft gha`` — run main(); also ``gha token [--post]``."""

from __future__ import annotations

import asyncio
import json
import os
import uuid
from pathlib import Path

import typer
from loguru import logger

from mergecraft.analyzers.redact import redact_secrets
from mergecraft.cli.consoles import err_console as console
from mergecraft.cli.exits import (
    CLI_CONFIGURATION_EXIT_CODE,
    RunOutcome,
    error_code_for_outcome,
)
from mergecraft.cli.typer_group import mergecraft_typer
from mergecraft.utils import gha_log

app = mergecraft_typer(
    help="Run the GitHub Action runtime flow.",
    invoke_without_command=True,
    no_args_is_help=False,
)

STATE_TOKEN = "token"
_STATE_ENV = "STATE_token"


def _set_failed(message: str) -> None:
    """Fail the step with exactly one escaped ``::error::`` line on stdout.

    The command line is written directly to stdout (not through Rich): Rich
    would interpret ``[...]`` as markup, soft-wrap long lines (mangling the
    command) and target stderr. The message can carry raw exception text and
    PR-controlled titles/paths, so it is escaped through the shared workflow
    command escaper. The human-readable ``logger.error`` line stays.
    """
    gha_log.error(message)
    logger.error("{}", message)
    raise typer.Exit(CLI_CONFIGURATION_EXIT_CODE)


def _save_state(name: str, value: str) -> None:
    state_file = os.environ.get("GITHUB_STATE")
    if state_file:
        with open(state_file, "a", encoding="utf-8") as fh:
            fh.write(f"{name}={value}\n")
    os.environ[f"STATE_{name}"] = value


def _get_state(name: str) -> str:
    return os.environ.get(f"STATE_{name}", "") or os.environ.get(
        _STATE_ENV if name == STATE_TOKEN else f"STATE_{name}", ""
    )


def _set_output(name: str, value: str, *, mask: bool = False) -> None:
    """Write a step output. Never ``::add-mask::`` multiline values (H1 / Final).

    GitHub's add-mask is line-oriented; masking a pretty-printed JSON body only
    registers the first line (often ``{``) and leaves the rest in the log.
    Non-secret outputs (``result``, ``evidence_packet``) default to ``mask=False``.
    """
    out_file = os.environ.get("GITHUB_OUTPUT")
    if out_file:
        # Multi-line values must use the heredoc form; a bare `name=value` with
        # newlines makes the runner reject the file command ("Invalid format")
        # and fail the step. Pick a delimiter that cannot occur in the value.
        with open(out_file, "a", encoding="utf-8") as fh:
            if "\n" in value:
                delimiter = f"ghadelimiter_{uuid.uuid4().hex}"
                while delimiter in value:
                    delimiter = f"ghadelimiter_{uuid.uuid4().hex}"
                fh.write(f"{name}<<{delimiter}\n{value}\n{delimiter}\n")
            else:
                fh.write(f"{name}={value}\n")
    if mask and "\n" not in value and value:
        gha_log.add_mask(value)


def _structured_failure_result(outcome: RunOutcome, message: str) -> str:
    """Render the ``result`` output payload for a failed run (W5.3, ``#9``).

    JSON, not just ``::error::`` + exit 1, so a workflow step can branch on
    ``outcome`` / ``error.code`` without string-matching the human-readable
    message. ``error.code`` is a pure function of the outcome (stable across
    releases); ``error.message`` is redacted the same way analyzer output is
    (``analyzers.redact.redact_secrets``) before it ever reaches the output
    file, which GitHub echoes back into logs.
    """
    payload = {
        "outcome": outcome.value,
        "error": {
            "code": error_code_for_outcome(outcome),
            "message": redact_secrets(message),
        },
    }
    return json.dumps(payload)


def _write_evidence_packet_output(packet_path: str) -> None:
    """Wire the declared ``evidence_packet`` output to the packet on disk (W5.4, ``#47``/``#96``).

    The packet was already written by ``emit_run_packet``; this only has to
    read it back and hand it to ``_set_output`` — the existing UUID-heredoc
    form already handles a multiline JSON body correctly (``#38``), so no new
    output-writing path is introduced.
    """
    try:
        packet_json = Path(packet_path).read_text(encoding="utf-8")
    except OSError as err:
        logger.warning("evidence_packet output: could not read {} — {}", packet_path, err)
        return
    _set_output("evidence_packet", packet_json)
    from mergecraft.findings.fix_brief import action_fix_brief_output, fix_brief_path

    brief_path = fix_brief_path(Path(packet_path))
    if brief_path.is_file():
        try:
            brief_json = action_fix_brief_output(brief_path)
        except (OSError, ValueError):
            logger.warning("fix_brief output: could not read a valid brief")
            return
        if brief_json is None:
            logger.warning("fix_brief output: brief is too large; use the file artifact")
        else:
            _set_output("fix_brief", brief_json)


async def _run_main() -> None:
    from mergecraft.main import main

    result = await main()
    if result.evidence_packet_path:
        _write_evidence_packet_output(result.evidence_packet_path)
    # The GHA output file is the one surface that needs the bare code: the enum
    # is what every other consumer reads.
    diagnostic = result.verdict_diagnostic
    _set_output("verdict_diagnostic", diagnostic.value if diagnostic is not None else "")
    # #1009 — "move to the next vendor", distinct from the failure itself: the
    # workflow cascade reads it to spend its backstop on a dead credential.
    _set_output("failover_eligible", "true" if result.failover_eligible else "false")
    if not result.success:
        outcome = result.outcome or RunOutcome.infra_error
        error_message = result.error or "agent execution failed"
        _set_output("result", _structured_failure_result(outcome, error_message))
        _set_failed(f"action failed: {error_message}")
    if result.result:
        _set_output("result", result.result)


async def _token_main() -> None:
    from mergecraft.utils.token import acquire_installation_token

    repos_input = os.environ.get("INPUT_REPOS", "").strip()
    additional = [r.strip() for r in repos_input.split(",") if r.strip()] if repos_input else []
    token = await acquire_installation_token(repos=additional or None)
    _set_output("token", token, mask=True)
    _save_state(STATE_TOKEN, token)
    scope = f"current repo + {', '.join(additional)}" if additional else "current repo only"
    console.print(f"» installation token acquired ({scope})")


async def _token_post() -> None:
    from mergecraft.utils.token import revoke_installation_token

    token = _get_state(STATE_TOKEN)
    if not token:
        logger.debug("no token found in state, skipping revocation")
        return
    await revoke_installation_token(token)
    console.print("» installation token revoked")


@app.callback(invoke_without_command=True)
def gha_root(ctx: typer.Context) -> None:
    """Run ``main()`` (default when invoked as the action entrypoint)."""
    if ctx.invoked_subcommand is not None:
        return
    from pydantic import ValidationError

    from mergecraft.config.validation_errors import config_error_text

    try:
        asyncio.run(_run_main())
    except typer.Exit:
        raise
    except ValidationError as error:
        _set_failed(config_error_text(error))
    except Exception as error:
        _set_failed(str(error))


@app.command("token")
def gha_token(
    post: bool = typer.Option(
        False,
        "--post",
        help="Revoke the previously-acquired token (post-step usage only).",
    ),
) -> None:
    """Acquire a GitHub App installation token, or revoke it with ``--post``."""
    try:
        if post:
            asyncio.run(_token_post())
        else:
            asyncio.run(_token_main())
    except typer.Exit:
        raise
    except Exception as error:
        _set_failed(str(error))
