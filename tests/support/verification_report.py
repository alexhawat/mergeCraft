"""Minimal ``VerificationReport`` for the ``review --verification-report`` cache tests.

Exports:
    make_verification_report: Build a valid passing report.
"""

from __future__ import annotations

from mergecraft.verify.models import VerificationReport


def make_verification_report(*, observed: str) -> VerificationReport:
    """Build a valid passing verify-mode report that differs only in ``observed``."""
    return VerificationReport.model_validate(
        {
            "schema_version": "1.0.0",
            "mode": "verify",
            "target": "local app",
            "target_url": "http://127.0.0.1:3000",
            "status": "pass",
            "steps": [],
            "acceptance_criteria": [],
            "observed": observed,
            "expected": "Clear button removes the image",
            "observed_mismatches": [],
            "skipped_or_unverified": [],
            "artifacts": {
                "screenshots": [],
                "video": None,
                "trace": None,
                "logs": [],
                "network_summary": None,
            },
            "console_errors": [],
            "application_logs": [],
            "suggested_next_fix": "",
            "timestamp": "2026-12-21T00:00:00Z",
            "credential_names": [],
        }
    )
