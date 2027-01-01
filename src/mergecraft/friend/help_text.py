"""Operator guidance for the bundled review lenses, independent of reviewer prompts."""

from __future__ import annotations

LENS_HELP: dict[str, tuple[str, str]] = {
    "api-compatibility": (
        "Checks whether existing clients can still use a changed public interface.",
        "A new required argument breaks callers that still use the old signature.",
    ),
    "concurrency": (
        "Looks for races, deadlocks and work that finishes out of order.",
        "A slow earlier response overwrites the result of a newer edit.",
    ),
    "copy-vs-code": (
        "Compares user-facing promises in messages, docs and the PR with actual behavior.",
        "Help promises automatic restart even when the background service is disabled.",
    ),
    "correctness": (
        "Checks edge cases, error handling and rules that must hold as state changes.",
        "An empty result is treated as success after a failed lookup.",
    ),
    "cross-repo": (
        "Checks access, checkout paths and contracts shared across repositories.",
        "A job reads the workflow repository instead of the checked-out target.",
    ),
    "data-integrity": (
        "Checks that writes finish together and retries preserve consistent data.",
        "A receipt is marked paid before the payment service confirms the charge.",
    ),
    "dependency-build": (
        "Reviews dependency and build changes for reproducibility and supply-chain risks.",
        "A package update leaves the lockfile stale and breaks clean installs.",
    ),
    "holistic": (
        "Reviews the whole change for missing steps and inconsistent workflows.",
        "Creating a workspace also creates a queue, but deleting it leaves the queue behind.",
    ),
    "impact": (
        "Looks for stale references after a rename or removal across code, tests and docs.",
        "A renamed setting still appears under its old name in an example workflow.",
    ),
    "integration": (
        "Checks that components still exchange compatible data in the right order.",
        "A producer sends a new status before the consumer understands it.",
    ),
    "operational-readiness": (
        "Checks how operators will monitor, roll out and recover from the change.",
        "A failed background job has no alert or recovery instructions.",
    ),
    "performance": (
        "Looks for unnecessary queries, allocations and latency on frequently used paths.",
        "A list page makes another database query for every row.",
    ),
    "policy": (
        "Checks changes to permissions, workflow restrictions and repository safeguards.",
        "A read-only reporting job gains permission to write repository contents.",
    ),
    "privilege-drop-ordering": (
        "Checks whether files created before a privilege change remain usable afterward.",
        "A service account cannot update a cache directory created by root.",
    ),
    "requirements": (
        "Compares the implementation with the issue and PR acceptance criteria.",
        "Export supports the requested CSV format but omits the promised date filter.",
    ),
    "research-validated-assumptions": (
        "Verifies external API or framework behavior that the change depends on.",
        "A retry relies on an SDK guarantee introduced after the pinned version.",
    ),
    "schema-migration": (
        "Checks rollout order, data backfills and rollback safety for schema changes.",
        "A migration requires a value before older rows have been backfilled.",
    ),
    "security": (
        "Checks authorization, input validation, secret exposure, injection, CSRF and replay risks.",
        "A new endpoint returns records from another tenant without checking access.",
    ),
    "test-integrity": (
        "Checks whether tests detect the changed behavior reliably and independently.",
        "A test passes only when an earlier test has populated a shared cache.",
    ),
    "user-journey": (
        "Follows the user through the normal workflow and recovery from errors.",
        "A failed save clears the form and forces the user to start again.",
    ),
}


def lens_help(lens_id: str) -> dict[str, str]:
    """Return display text only. Older or external catalogs may lack a description."""
    if lens_id not in LENS_HELP:
        return {}
    purpose, example = LENS_HELP[lens_id]
    return {"purpose": purpose, "example": example}
