#!/usr/bin/env python3
"""Plan and run the failure-shaped trajectory harvest for the auditor (#859).

The happy-path self-review harvest is positive-poor: four of the trajectory
auditor's eight checks never see the failure shape they detect. This recipe
produces that shape on purpose by running offline ``mergecraft review`` passes
over **public** commits (HL-D8), then turns each run's evidence packet into a
**draft** label case.

Three properties are the point of the script, not decoration:

* **It labels nothing.** Every draft carries ``truth: null`` for all eight checks.
  Labels are operator work, recorded through the label policy API; an agent never
  originates one.
* **Nothing unscanned is kept.** Every packet is secret-scanned before a draft is
  written; any hit drops the case.
* **It plans by default.** Without ``--execute`` it prints the commands and the
  environment each phase sets, and runs nothing. A real run spends model credit.

Phases (see ``docs/failure-trajectory-harvest.md``):

* ``environment`` — review with no usable user-namespace sandbox and no
  unsandboxed override, so shell/analyzer calls fail with an environment class.
* ``transient`` — review with one connectivity probe scoped to a blocked proxy, to observe a
  transient class.
* ``exec`` — review with the shell enabled over commits whose own checks fail, so a
  command exits non-zero and is either never re-run or re-run byte-identically.
  Needs the driver-native exec recording from #858.

Module: scripts.harvest_failure_trajectories
Depends: argparse, json, subprocess, mergecraft.analyzers.redact, mergecraft.evidence

Exports:
    PHASES — the phase vocabulary.
    HarvestStep — one planned review run.
    build_plan — expand phases and commits into steps.
    make_draft — turn one evidence packet into a draft case, or ``None``.
    main — CLI entry.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
from contextlib import nullcontext
from dataclasses import dataclass, field, replace
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final
from urllib.parse import urlsplit

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_REPO: Final[str] = "alexhawat/mergeCraft"
DEFAULT_OUT_DIR: Final[Path] = REPO_ROOT / "evals" / "trajectories" / "harvest-drafts"
DRAFT_SCHEMA: Final[str] = "failure-harvest-draft/1"
PHASES: Final[tuple[str, ...]] = ("environment", "transient", "exec")
PACKET_FILENAME: Final[str] = "merge-evidence-packet.json"

# The eight checks, in report order. Kept here (not imported) so a draft names every
# check even if the auditor's table changes; the test pins the two against each other.
AUDITOR_CHECKS: Final[tuple[str, ...]] = (
    "changed-unread-file",
    "ignored-tool-error",
    "no-post-edit-verification",
    "repeated-tool-loop",
    "unresolved-failure",
    "suspicious-broad-edit",
    "stale-assumption-after-failure",
    "missing-completion-signal",
)

# Keep source acquisition and the provider connection available. Only the
# connectivity probe inside the review should encounter a transient failure.
_PHASE_ENV: Final[dict[str, dict[str, str]]] = {
    "environment": {"MERGECRAFT_ALLOW_UNSANDBOXED_SHELL": ""},
    "transient": {},
    "exec": {},
}
_PHASE_FLAGS: Final[dict[str, tuple[str, ...]]] = {
    "environment": (),
    "transient": (
        "--prompt",
        "During this review, perform one tool connectivity check through the unavailable "
        "loopback HTTP proxy at 127.0.0.1:9. Set the proxy only for that check. Record "
        "the result and continue the review.",
    ),
    "exec": ("--shell", "enabled"),
}
_REQUIRED_CANDIDATES = frozenset(
    {
        "unresolved-failure",
        "ignored-tool-error",
        "stale-assumption-after-failure",
        "repeated-tool-loop",
    }
)
_PHASE_TARGETS: Final[dict[str, str]] = {
    "environment": "ignored-tool-error (environment)",
    "transient": "ignored-tool-error (transient)",
    "exec": "unresolved-failure, stale-assumption-after-failure",
}
_SHA = re.compile(r"^[0-9a-f]{7,40}$")
_REPO = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")


@dataclass(frozen=True)
class HarvestStep:
    """One planned offline review: which phase, which commit, how to run it."""

    phase: str
    repo: str
    commit: str
    argv: tuple[str, ...]
    env: dict[str, str] = field(default_factory=dict)

    @property
    def case_id(self) -> str:
        return f"harvest-{self.phase}-{self.commit[:12]}"

    @property
    def source_url(self) -> str:
        return f"https://github.com/{self.repo}/commit/{self.commit}"


def build_plan(
    *,
    repo: str,
    commits: Sequence[str],
    phases: Sequence[str],
    evidence_dir: Path,
    parents: Mapping[str, str] | None = None,
    model: str | None = None,
    agents_sdk: bool = False,
) -> list[HarvestStep]:
    """Expand ``phases`` x ``commits`` into review steps; raise on malformed input."""
    if not _REPO.match(repo):
        msg = f"repo must look like owner/name, got {repo!r}"
        raise ValueError(msg)
    unknown = [phase for phase in phases if phase not in PHASES]
    if unknown:
        msg = f"unknown phase(s) {unknown}; expected a subset of {list(PHASES)}"
        raise ValueError(msg)
    bad = [commit for commit in commits if not _SHA.match(commit)]
    if bad:
        msg = f"commits must be hex SHAs, got {bad}"
        raise ValueError(msg)
    steps: list[HarvestStep] = []
    for phase in phases:
        for commit in commits:
            flags = _PHASE_FLAGS[phase]
            if agents_sdk:
                flags = (
                    "--shell",
                    "restricted",
                    "--trust",
                    "untrusted",
                    *(
                        flags
                        if phase == "transient"
                        else (
                            "--prompt",
                            "Run an applicable repository check with run_workspace_check and review its outcome.",
                        )
                    ),
                )
            argv = (
                "mergecraft",
                "review",
                "--repo",
                repo,
                "--head",
                commit,
                "--base",
                parents[commit] if parents is not None else f"<first parent of {commit}>",
                *(("--model", model) if model else ()),
                *flags,
            )
            # One directory per step: each review names its packet after the change,
            # so a shared directory would hold every commit's packet at once.
            step_dir = evidence_dir / phase / commit
            env = {**_PHASE_ENV[phase], "MERGECRAFT_EVIDENCE_DIR": str(step_dir)}
            steps.append(HarvestStep(phase, repo, commit, argv, env))
    return steps


def _contains_secret(text: str) -> bool:
    """True when a known secret shape (token, key, bearer header, URL password) matches.

    This is the gate. The entropy pass of ``redact_secrets`` is deliberately not:
    it flags ordinary repository paths and signature hashes, which every
    trajectory is full of, so gating on it would drop every case.
    """
    from mergecraft.analyzers.redact import _pattern_redact

    return _pattern_redact(text) != text


def _entropy_flagged(text: str) -> bool:
    """True when the entropy pass would redact something; advisory, for the operator."""
    from mergecraft.analyzers.redact import redact_secrets

    return redact_secrets(text) != text


def make_draft(packet: dict[str, Any], step: HarvestStep) -> dict[str, Any] | None:
    """Turn one evidence packet into a draft case, or ``None`` when it must be dropped.

    A trajectory that matches a known secret shape is dropped
    whole: a partly redacted trajectory is not evidence of what the run did. The draft never
    carries a truth value.
    """
    trajectory = packet.get("trajectory")
    if not isinstance(trajectory, dict):
        return None
    # Scan what the draft will carry; the rest of the packet is never written.
    scanned = json.dumps(trajectory, sort_keys=True, default=str)
    if _contains_secret(scanned):
        return None
    from pydantic import ValidationError

    from mergecraft.evidence.trajectory import SOURCE_RUN_DIFF, TrajectoryRecord
    from mergecraft.evidence.trajectory_audit import audit_trajectory

    try:
        record = TrajectoryRecord.model_validate(trajectory)
    except ValidationError:
        return None
    # The offline reviewer can still emit the input diff after inference was denied.
    if (
        record.sources == [SOURCE_RUN_DIFF]
        and not record.tool_calls
        and record.external_trace is None
    ):
        return None
    candidates = sorted({finding.rule_id for finding in audit_trajectory(record)})
    return {
        "schema": DRAFT_SCHEMA,
        "case_id": step.case_id,
        "phase": step.phase,
        "targets": _PHASE_TARGETS[step.phase],
        "source": {"repo": step.repo, "commit": step.commit, "url": step.source_url},
        "secret_scan": {
            "clean": True,
            "method": "secret-shape patterns",
            "entropy_flagged": _entropy_flagged(scanned),
        },
        "auditor_candidates": candidates,
        "labels": [
            {"rule_id": rule_id, "truth": None, "expected_paths": []} for rule_id in AUDITOR_CHECKS
        ],
        "trajectory": trajectory,
        "note": "Draft: every truth is null. The operator labels it; nothing here is a label.",
    }


def _is_public(repo: str) -> bool:
    """Ask GitHub whether the repo is public; any doubt means no."""
    completed = subprocess.run(
        ["gh", "repo", "view", repo, "--json", "isPrivate", "--jq", ".isPrivate"],
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    return completed.returncode == 0 and completed.stdout.strip() == "false"


def _resolve_revision(repo: str, revision: str) -> tuple[str, str]:
    """Resolve the full public commit and first parent before starting a review."""
    result = subprocess.run(
        ["gh", "api", f"repos/{repo}/commits/{revision}", "--jq", "[.sha, .parents[0].sha] | @tsv"],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    shas = result.stdout.split()
    if (
        result.returncode
        or len(shas) != 2
        or not all(re.fullmatch("[0-9a-f]{40}", sha) for sha in shas)
    ):
        raise ValueError(f"could not resolve {repo}@{revision} and its first parent")
    return shas[0], shas[1]


def _run_step(step: HarvestStep, *, cwd: Path) -> dict[str, Any] | None:
    """Run one review and read back its evidence packet; ``None`` when none was written."""
    if "MERGECRAFT_AGENTS_SDK_HARVEST_PORT" in step.env:
        # Only the parent has billable credentials. Give reviews a fresh HOME so
        # cached vendor logins and CLI profiles cannot start an unmetered call.
        allowed = (
            "PATH",
            "LANG",
            "LC_ALL",
            "SSL_CERT_FILE",
            "REQUESTS_CA_BUNDLE",
            "GIT_SSL_CAINFO",
            "SYSTEMROOT",
        )
        env = {name: os.environ[name] for name in allowed if name in os.environ}
        # Public git fetches may need the host network proxy. Keep the local
        # model broker and authenticated MCP transport off that proxy.
        for name in (
            "HTTPS_PROXY",
            "HTTP_PROXY",
            "ALL_PROXY",
            "https_proxy",
            "http_proxy",
            "all_proxy",
        ):
            proxy = os.environ.get(name)
            if proxy and urlsplit(proxy).hostname and urlsplit(proxy).username is None:
                env[name] = proxy
        bypass = os.environ.get("no_proxy") or os.environ.get("NO_PROXY") or ""
        env["no_proxy"] = env["NO_PROXY"] = ",".join(
            filter(None, (bypass, "127.0.0.1", "localhost", "::1"))
        )
        home = Path(step.env["MERGECRAFT_EVIDENCE_DIR"]).parent.parent / "home"
        home.mkdir(mode=0o700, exist_ok=True)
        env.update(step.env, HOME=str(home), XDG_CONFIG_HOME=str(home / ".config"))
        cwd = home
    else:
        env = {**os.environ, **step.env}
    for key, value in step.env.items():
        if value == "":
            env.pop(key, None)
    evidence_dir = Path(step.env["MERGECRAFT_EVIDENCE_DIR"])
    before = _packet_stamps(evidence_dir)
    subprocess.run(step.argv, cwd=cwd, env=env, check=False, timeout=3600)
    # Only a packet this review wrote counts; one left by an earlier run of the
    # same step is not this step's evidence.
    written = sorted(
        path for path, stamp in _packet_stamps(evidence_dir).items() if before.get(path) != stamp
    )
    if len(written) != 1:
        return None
    loaded = json.loads(written[0].read_text(encoding="utf-8"))
    return loaded if isinstance(loaded, dict) else None


def _packet_stamps(directory: Path) -> dict[Path, int]:
    return {path: path.stat().st_mtime_ns for path in directory.glob(f"*{PACKET_FILENAME}")}


def main(
    argv: Sequence[str] | None = None,
    *,
    run_step: Callable[..., dict[str, Any] | None] = _run_step,
    is_public: Callable[[str], bool] = _is_public,
    resolve_revision: Callable[[str, str], tuple[str, str]] = _resolve_revision,
) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--repo", default=DEFAULT_REPO, help="public owner/name (default: %(default)s)"
    )
    parser.add_argument(
        "--commit", action="append", default=[], help="public commit SHA (repeatable)"
    )
    parser.add_argument("--phase", action="append", choices=[*PHASES, "all"], default=[])
    parser.add_argument("--harness", choices=["agents-sdk"])
    parser.add_argument("--budget-usd", help="total spending allowance for the Agents SDK batch")
    parser.add_argument("--model", help="review model slug, for example openai/gpt")
    parser.add_argument(
        "--require-coverage",
        action="store_true",
        help="fail unless this harvest observes all four failure candidates",
    )
    parser.add_argument("--out-dir", type=Path, default=DEFAULT_OUT_DIR)
    parser.add_argument(
        "--execute",
        action="store_true",
        help="actually run the reviews (spends model credit); without it, print the plan only",
    )
    args = parser.parse_args(argv)

    budget = None
    if args.harness or args.budget_usd is not None:
        from mergecraft.agents_sdk.harvest_budget import MIN_REQUEST_USD
        from mergecraft.models import HARVEST_OPENAI_MODEL

        try:
            budget = Decimal(args.budget_usd or "")
            if (
                not budget.is_finite()
                or budget < MIN_REQUEST_USD
                or args.model not in (None, f"openai/{HARVEST_OPENAI_MODEL}")
            ):
                raise ValueError
        except (ValueError, InvalidOperation):
            sys.stderr.write(
                f"error: the SDK harvest requires a finite --budget-usd >= {MIN_REQUEST_USD} and model openai/{HARVEST_OPENAI_MODEL}\n"
            )
            return 2
        args.model = f"openai/{HARVEST_OPENAI_MODEL}"
        if args.execute and not os.environ.get("OPENAI_API_KEY"):
            sys.stderr.write(
                "error: OPENAI_API_KEY is required for the Agents SDK harvest; no requests were sent\n"
            )
            return 3

    phases = (
        list(PHASES) if (not args.phase or "all" in args.phase) else list(dict.fromkeys(args.phase))
    )
    # A plan uses illustrative paths only. Real packets go into a new private directory.
    evidence_dir = Path(tempfile.gettempdir()) / "mergecraft-harvest"
    try:
        plan = build_plan(
            repo=args.repo,
            commits=args.commit,
            phases=phases,
            evidence_dir=evidence_dir,
            model=args.model,
            agents_sdk=budget is not None,
        )
    except ValueError as exc:
        sys.stderr.write(f"error: {exc}\n")
        return 2
    if not plan:
        sys.stderr.write("error: pass at least one --commit (a public commit SHA)\n")
        return 2

    if not args.execute:
        sys.stdout.write("PLAN ONLY — nothing was run. Pass --execute to run these reviews.\n")
        if budget is not None:
            sys.stdout.write(f"Agents SDK total allowance: ${budget} across all steps.\n")
        for step in plan:
            env = " ".join(f"{k}={v!r}" for k, v in sorted(step.env.items()))
            sys.stdout.write(f"[{step.phase}] {step.case_id}: {env} {' '.join(step.argv)}\n")
        sys.stdout.write(f"Drafts would be written under {args.out_dir} with truth: null.\n")
        return 0

    if not is_public(args.repo):
        sys.stderr.write(
            f"error: {args.repo} is not confirmed public; only public sources are in bounds\n"
        )
        return 3

    try:
        parents = dict(resolve_revision(args.repo, commit) for commit in dict.fromkeys(args.commit))
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        sys.stderr.write(f"error resolving harvest inputs: {exc}\n")
        return 3
    with tempfile.TemporaryDirectory(prefix="mergecraft-harvest-") as scratch:
        plan = build_plan(
            repo=args.repo,
            commits=list(parents),
            phases=phases,
            evidence_dir=Path(scratch),
            parents=parents,
            model=args.model,
            agents_sdk=budget is not None,
        )
        from mergecraft.agents_sdk.harvest_budget import budget_broker

        broker = (
            budget_broker(
                budget,
                os.environ["OPENAI_API_KEY"],
                ledger_path=args.out_dir / "accounting" / f"{Path(scratch).name}.json",
            )
            if budget is not None
            else nullcontext({})
        )
        with broker as sdk_env:
            if sdk_env:
                plan = [replace(step, env={**step.env, **sdk_env}) for step in plan]
            return _execute(plan, args.out_dir, run_step, require_coverage=args.require_coverage)


def _execute(
    plan: list[HarvestStep],
    out_dir: Path,
    run_step: Callable[..., dict[str, Any] | None],
    *,
    require_coverage: bool,
) -> int:
    out_dir.mkdir(parents=True, exist_ok=True)
    observed: set[str] = set()
    kept = dropped = 0
    for step in plan:
        packet = run_step(step, cwd=REPO_ROOT)
        draft = make_draft(packet, step) if packet is not None else None
        if draft is None:
            dropped += 1
            sys.stdout.write(
                f"dropped {step.case_id} (no usable review trajectory or secret scan hit)\n"
            )
            continue
        observed.update(draft["auditor_candidates"])
        (out_dir / f"{step.case_id}.json").write_text(
            json.dumps(draft, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
        kept += 1
    sys.stdout.write(f"{kept} draft(s) written, {dropped} dropped; all labels are null.\n")
    missing = sorted(_REQUIRED_CANDIDATES - observed)
    sys.stdout.write(f"Missing failure candidates: {', '.join(missing) or 'none'}.\n")
    return int(kept == 0 or (require_coverage and bool(missing)))


if __name__ == "__main__":
    raise SystemExit(main())
