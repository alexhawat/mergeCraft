"""Review flag conflict policy for the CLI: inputs, and outputs of a dry run."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import Path

_FLAG_CONFLICTS: tuple[tuple[str, str], ...] = (
    ("--base", "--staged"),
    ("--base", "--unstaged"),
    ("--head", "--staged"),
    ("--head", "--unstaged"),
    ("--diff", "--token"),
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
    # No reviewer runs in a dry run: these files would read as "no findings".
    ("--dry-run", "--output-format sarif"),
    ("--dry-run", "--output-format jsonl"),
    ("--dry-run", "--output-format hunk"),
    ("--dry-run", "--output-format json --output"),
    ("--dry-run", "--json"),
    ("--dry-run", "--evidence-packet"),
    ("--dry-run", "--agent --output"),
)


def validate_review_flag_conflicts(
    *,
    diff: Path | None,
    repo: str | None,
    base: str | None,
    head: str | None,
    commit_range: str | None,
    staged: bool,
    unstaged: bool,
    explicit_cwd: bool = False,
    token: str | None = None,
    dry_run: bool = False,
    output_format: str = "text",
    output: Path | None = None,
    json_output: Path | None = None,
    evidence_packet: Path | None = None,
    agent_mode: bool = False,
) -> None:
    """Refuse two different review inputs, and an output a dry run would leave empty."""
    from mergecraft.utils.source_resolve import is_remote_source

    active = {
        "--token": token is not None,
        "--cwd": explicit_cwd,
        "--diff": diff is not None,
        "--repo": repo is not None,
        "--range": commit_range is not None,
        "--base": base is not None,
        "--head": head is not None,
        "--staged": staged,
        "--unstaged": unstaged,
        "--dry-run": dry_run,
        "--output-format sarif": output_format == "sarif",
        "--output-format jsonl": output_format == "jsonl",
        "--output-format hunk": output_format == "hunk",
        "--output-format json --output": output_format == "json" and output is not None,
        "--json": json_output is not None,
        "--evidence-packet": evidence_packet is not None,
        "--agent --output": agent_mode and output is not None,
    }
    conflicts = _FLAG_CONFLICTS
    if repo is not None:
        conflicts += (
            (("--repo", "--staged"), ("--repo", "--unstaged"))
            if is_remote_source(repo)
            else (("--repo", "--cwd"),)
        )
    for first, second in conflicts:
        if active[first] and active[second]:
            msg = f"{first} and {second} cannot be used together"
            if first == "--dry-run":
                msg += ": no review runs, so there are no findings to write"
            raise ValueError(msg)


__all__ = ["validate_review_flag_conflicts"]
