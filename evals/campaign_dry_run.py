"""Run the detection-campaign runbook end to end on a synthetic campaign.

The dry run builds a synthetic campaign at the release bar's size in a
directory outside the checkout, then reads the fenced ``bash`` command block of
``docs/live-captures-and-campaign.md`` § Detection campaign, substitutes
its placeholders with dry-run paths, and runs each command in order. Before
them it runs the runbook's ``detection-draw`` command on each recorded
population; the printed sample must be the one the manifest records. The gate
step must end with exactly the synthetic refusal; any other failure is a
runbook or tooling defect.

Everything it writes is synthetic and marked so, and nothing is a review-quality
result. The tool refuses to write inside the checkout or with the published
campaign id.

Module: evals.campaign_dry_run
Depends: mergecraft.evals.release, evals.synthetic_campaign

Exports:
    Functions:
        extract_runbook_commands — Read the ordered campaign commands from the runbook.
        run_dry_run — Build the synthetic campaign, run the commands, and verify the refusal.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Sequence

REPO_ROOT = Path(__file__).resolve().parents[1]
RUNBOOK_PATH = REPO_ROOT / "docs" / "live-captures-and-campaign.md"
DEFAULT_CAMPAIGN_ID = "synthetic-campaign-001"
SYNTHETIC_REFUSAL = "synthetic campaign input cannot be published"

_RATERS = ("synthetic-rater-a", "synthetic-rater-b")
_FENCE = re.compile(r"```bash\n(.*?)```", re.DOTALL)
_SAFE_CAMPAIGN_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*\Z")
_DRAW = re.compile(r"`(make [^`]*\bdetection-draw\b[^`]*)`")
_ASSIGNMENT = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)=(.*)$", re.DOTALL)


class DryRunError(RuntimeError):
    """The dry run failed because a command or a placeholder violated the runbook."""


@dataclass(frozen=True)
class _Paths:
    """The synthetic campaign directories used for one dry run."""

    input_dir: Path
    results_dir: Path
    campaign_id: str


def _repo_toplevel() -> Path:
    proc = subprocess.run(
        ["git", "rev-parse", "--show-toplevel"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode == 0 and proc.stdout.strip():
        return Path(proc.stdout.strip()).resolve()
    return REPO_ROOT.resolve()


def _inside_checkout(path: Path, root: Path) -> bool:
    resolved = path.resolve()
    return resolved == root or root in resolved.parents


def _section(text: str, heading: str) -> str:
    start = text.find(heading)
    if start == -1:
        raise DryRunError(f"runbook section not found: {heading}")
    rest = text[start + len(heading) :]
    next_heading = re.search(r"^## ", rest, re.MULTILINE)
    return rest[: next_heading.start()] if next_heading else rest


def extract_runbook_commands(text: str) -> list[str]:
    """Return the ordered campaign commands from the runbook's bash block.

    Shell comments, blank lines and backslash continuations are folded so every
    entry is one command line. Conditional recovery examples after the main
    command list are not part of the sequential dry run.
    """
    section = _section(text, "## Detection campaign")
    commands_part = section.split("### Commands", 1)[-1].split("If a run fails", 1)[0]
    blocks = _FENCE.findall(commands_part)
    if not blocks:
        raise DryRunError("runbook § Detection campaign has no bash command block")
    commands: list[str] = []
    for block in blocks:
        pending = ""
        for raw in block.splitlines():
            line = raw.strip()
            if not pending and (not line or line.startswith("#")):
                continue
            if line.endswith("\\"):
                pending = f"{pending} {line[:-1]}".strip()
                continue
            combined = f"{pending} {line}".strip() if pending else line
            pending = ""
            if combined:
                commands.append(combined)
        if pending:
            commands.append(pending)
    return commands


def _placeholder_value(
    key: str, command: str, paths: _Paths, *, rater: str | None, first_case: str
) -> str:
    if key == "CASES":
        return str(paths.input_dir / "cases.json")
    if key == "MANIFEST":
        return str(paths.input_dir / "manifest.json")
    if key == "PROTOCOL":
        return str(paths.input_dir / "protocol.json")
    if key == "RESULTS":
        return str(paths.results_dir / "runs")
    if key == "SUMMARY":
        return str(paths.results_dir / "summary.json")
    if key == "LABELS_A":
        return str(paths.input_dir / "labels" / "rater-a.json")
    if key == "LABELS_B":
        return str(paths.input_dir / "labels" / "rater-b.json")
    if key == "RESOLUTION":
        return str(paths.input_dir / "resolution.json")
    if key == "RECEIPT":
        return str(paths.input_dir / "receipts" / "frozen-labels.json")
    if key == "OUTPUT":
        if "adjudication-blank" in command:
            name = f"{rater or _RATERS[0]}-sheet.md"
            return str(paths.input_dir / "labels" / name)
        if "adjudication-compare" in command:
            return str(paths.input_dir / "resolution-template.json")
        if "adjudication-freeze" in command:
            return str(paths.input_dir / "receipts" / "frozen-labels.json")
        if "quality-report" in command:
            return str(paths.results_dir / "report.md")
    raise DryRunError(
        f"cannot fill placeholder {key}=… in runbook command: {command} (first case {first_case})"
    )


def _fill_token(
    value: str,
    command: str,
    paths: _Paths,
    *,
    key: str | None,
    rater: str | None,
    first_case: str,
) -> str:
    filled = value.replace("evals/results/campaigns/<id>", str(paths.results_dir))
    filled = filled.replace("evals/campaigns/<id>", str(paths.input_dir))
    filled = filled.replace("<case>/repo", str(paths.input_dir / "cases" / first_case / "repo"))
    filled = filled.replace("<id>", paths.campaign_id)
    if "<rater>" in filled:
        if rater is None:
            raise DryRunError(f"cannot fill <rater> in runbook command: {command}")
        filled = filled.replace("<rater>", rater)
    if filled == "…":
        if key is None:
            raise DryRunError(f"cannot fill placeholder … in runbook command: {command}")
        filled = _placeholder_value(key, command, paths, rater=rater, first_case=first_case)
    elif "…" in filled:
        raise DryRunError(f"cannot fill every placeholder in runbook command: {command}")
    if re.search(r"<[a-z][^>]*>", filled):
        raise DryRunError(f"cannot fill every placeholder in runbook command: {command}")
    return filled


def _fill_command(
    command: str,
    paths: _Paths,
    *,
    rater: str | None,
    first_case: str,
) -> str:
    parts: list[str] = []
    for token in shlex.split(command):
        if token == ">":
            parts.append(">")
            continue
        match = _ASSIGNMENT.match(token)
        if match is not None:
            key, raw = match.group(1), match.group(2)
            value = _fill_token(raw, command, paths, key=key, rater=rater, first_case=first_case)
            parts.append(f"{key}={shlex.quote(value)}")
        else:
            value = _fill_token(token, command, paths, key=None, rater=rater, first_case=first_case)
            parts.append(shlex.quote(value))
    return " ".join(parts)


def _command_environment() -> dict[str, str]:
    env = dict(os.environ)
    env.setdefault("UV_PROJECT_ENVIRONMENT", str(REPO_ROOT / ".venv-dev"))
    env["SYNTHETIC_REVIEW"] = "1"
    return env


def _run_command(command: str, *, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", "-c", command],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def _last_line(output: str) -> str:
    lines = [line.strip() for line in output.splitlines() if line.strip()]
    return lines[-1] if lines else ""


def _build_synthetic_campaign(paths: _Paths) -> None:
    from evals.synthetic_campaign import build
    from mergecraft.evals.release import RELEASE_BAR_CASES_PER_CLASS

    campaign = build(
        paths.input_dir,
        clean=RELEASE_BAR_CASES_PER_CLASS,
        defective=RELEASE_BAR_CASES_PER_CLASS,
        campaign_id=paths.campaign_id,
    )
    protocol = json.loads(campaign.protocol_path.read_text(encoding="utf-8"))
    protocol["synthetic"] = True
    campaign.protocol_path.write_text(
        json.dumps(protocol, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )


def _run_draws(
    text: str, samples: Sequence[dict[str, Any]], paths: _Paths, *, env: dict[str, str]
) -> list[str]:
    """Run the runbook's ``detection-draw`` command on each recorded population.

    Returns the commands that ran. Raises ``DryRunError`` when the runbook has
    no such command, it fails, or it prints another sample than the recorded one.
    """
    match = _DRAW.search(_section(text, "## Detection campaign"))
    if match is None:
        raise DryRunError("runbook § Detection campaign has no detection-draw command")
    ran: list[str] = []
    for index, sample in enumerate(samples, start=1):
        population = paths.results_dir.parent / f"{paths.campaign_id}-population-{index}.json"
        population.write_text(json.dumps(sample["population"]) + "\n", encoding="utf-8")
        template = match.group(1).replace("<n>", str(sample["size"]))
        template = template.replace("<urls.json>", shlex.quote(str(population)))
        command = _fill_command(template, paths, rater=None, first_case="")
        sys.stdout.write(f"RUN {command}\n")
        sys.stdout.flush()
        proc = _run_command(command, env=env)
        ran.append(command)
        if proc.returncode != 0:
            raise DryRunError(
                f"runbook command failed (exit {proc.returncode}): {command}\n"
                f"{proc.stdout}{proc.stderr}"
            )
        try:
            drawn = json.loads(proc.stdout)
        except ValueError as exc:
            raise DryRunError(f"detection-draw did not print one sample: {proc.stdout}") from exc
        for field in ("seed", "size", "population"):
            if drawn.get(field) != sample[field]:
                raise DryRunError(f"detection-draw printed another {field} than the manifest")
    return ran


def run_dry_run(
    out: Path,
    *,
    campaign_id: str = DEFAULT_CAMPAIGN_ID,
    runbook_path: Path = RUNBOOK_PATH,
) -> list[str]:
    """Run every runbook campaign command on a synthetic campaign outside the checkout.

    Args:
        out: Directory to build the dry-run tree in; must be outside the checkout.
        campaign_id: Synthetic campaign id; ``published`` is refused.
        runbook_path: Runbook to read the commands from.

    Returns:
        list[str]: The filled commands that ran, ending with the gate refusal.

    Raises:
        DryRunError: A runbook command failed, a placeholder could not be
            filled, a draw differs from the recorded sample, or the gate did not end with the synthetic refusal.
    """
    root = _repo_toplevel()
    resolved = out.expanduser().resolve()
    if _inside_checkout(resolved, root):
        raise ValueError(f"OUT must resolve outside the checkout: {out}")
    if (
        campaign_id == "published"
        or not campaign_id.startswith("synthetic-")
        or _SAFE_CAMPAIGN_ID.fullmatch(campaign_id) is None
    ):
        raise ValueError(
            "the dry-run campaign id must be one safe synthetic- path component and not published"
        )

    input_dir = resolved / "evals" / "campaigns" / campaign_id
    results_dir = resolved / "evals" / "results" / "campaigns" / campaign_id
    paths = _Paths(
        input_dir=input_dir,
        results_dir=results_dir,
        campaign_id=campaign_id,
    )
    runbook = runbook_path.read_text(encoding="utf-8")
    commands = extract_runbook_commands(runbook)
    results_dir.mkdir(parents=True, exist_ok=True)
    _build_synthetic_campaign(paths)
    manifest = json.loads((input_dir / "manifest.json").read_text(encoding="utf-8"))
    first_case = str(manifest["cases"][0]["case_id"])
    env = _command_environment()

    ran = _run_draws(runbook, manifest["samples"], paths, env=env)
    rater_index = 0
    gate_seen = False
    for template in commands:
        rater: str | None = None
        if "<rater>" in template:
            if rater_index >= len(_RATERS):
                raise DryRunError(
                    f"runbook has more <rater> commands than dry-run raters: {template}"
                )
            rater = _RATERS[rater_index]
            rater_index += 1
        command = _fill_command(template, paths, rater=rater, first_case=first_case)
        sys.stdout.write(f"RUN {command}\n")
        sys.stdout.flush()
        proc = _run_command(command, env=env)
        ran.append(command)
        output = proc.stdout + proc.stderr
        if "mergecraft eval gate --require-published-detection" in command:
            gate_seen = True
            if proc.returncode == 0:
                raise DryRunError("the published-detection gate passed a synthetic campaign")
            if proc.returncode != 30 or _last_line(output) != SYNTHETIC_REFUSAL:
                raise DryRunError(
                    "the published-detection gate did not refuse with the expected synthetic "
                    f"message (exit {proc.returncode}): {_last_line(output)}"
                )
            continue
        if proc.returncode != 0:
            raise DryRunError(
                f"runbook command failed (exit {proc.returncode}): {command}\n{output}"
            )
    if not gate_seen:
        raise DryRunError("the runbook command block has no published-detection gate step")
    return ran


def main(argv: Sequence[str] | None = None) -> int:
    """Run the dry run and print a one-line result; exit 2 on invalid placement."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("out", type=Path, help="Output directory outside the checkout.")
    parser.add_argument(
        "--campaign-id",
        default=DEFAULT_CAMPAIGN_ID,
        help="Synthetic campaign id (must start with synthetic- and not be published).",
    )
    args = parser.parse_args(argv)
    try:
        run_dry_run(args.out, campaign_id=str(args.campaign_id))
    except ValueError as exc:
        sys.stderr.write(f"campaign dry run refused: {exc}\n")
        return 2
    except DryRunError as exc:
        sys.stderr.write(f"campaign dry run failed: {exc}\n")
        return 1
    sys.stdout.write(SYNTHETIC_REFUSAL + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
