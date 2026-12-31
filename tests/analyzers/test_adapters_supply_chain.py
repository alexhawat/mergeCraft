"""C2 supply-chain adapters."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import pytest

from mergecraft.analyzers.execution import TrustTier
from tests.analyzers.support import (
    C2_SUPPLY_CHAIN_TOOLS,
    FORK_PULL_REQUEST_EVENT,
    PLANTED_AWS_SECRET,
)


def _catalog_ids() -> set[str]:
    import mergecraft.analyzers.registry as registry

    return {manifest.id for manifest in registry.load_catalog()}


def _run(tool_id: str, repo_root: Path, changed_files: list[str], *, tier: TrustTier = "trusted"):
    import mergecraft.analyzers.adapters as adapters

    return adapters.run_adapter(
        tool_id=tool_id,
        repo_root=repo_root,
        changed_files=changed_files,
        tier=tier,
        base_ref="fixture-base",
    )


def _cve_run_is_transient(tool_id: str, result: Any) -> bool:
    """Whether a fixture CVE run may be retried — this helper is fixture-only.

    Production scans must not treat every empty or skipped result as
    transient, so the two retryable modes stay here:

    * ``trivy`` fetches its vulnerability DB over the network; a slow download
      can yield valid JSON with zero findings before the DB is ready (see
      ``supply_chain._run_trivy_and_parse``).
    * either tool self-skips when the userspace egress probe
      (``unshare --user --map-root-user --net``) fails transiently on a loaded
      runner (see ``analyzers.egress_userspace.probe_userspace_egress``).
    """
    if result.skipped:
        return True
    return tool_id == "trivy" and not result.findings


def _run_expecting_cve(
    tool_id: str, repo_root: Path, changed_files: list[str], *, tier: TrustTier = "trusted"
) -> Any:
    """Run a supply-chain adapter that must report the planted CVE.

    Both tools are retried on a transient skip, and ``trivy`` also on the
    live-DB race that yields zero findings (see ``_cve_run_is_transient``).
    Retry only in this fixture test — production scans must not treat every
    empty or skipped result as transient. Retries are bounded by the same
    attempt/delay shape trivy's parse retry uses, and a persistent skip is
    returned to the caller's ``assert not result.skipped``.
    """
    import mergecraft.analyzers.supply_chain as supply_chain

    result = _run(tool_id, repo_root, changed_files, tier=tier)
    for _ in range(1, supply_chain._TRIVY_MAX_ATTEMPTS):
        if not _cve_run_is_transient(tool_id, result):
            return result
        time.sleep(supply_chain._TRIVY_RETRY_DELAY_S)
        result = _run(tool_id, repo_root, changed_files, tier=tier)
    return result


#: The namespace invocation the userspace filtered-egress probe shells out to.
#: Its presence in a skip reason is the stable signal that *this environment*
#: could not apply filtered egress — not a product failure.
_USERSPACE_EGRESS_NAMESPACE = "unshare --user --map-root-user --net"


def _userspace_egress_skip_reason(result: Any) -> str | None:
    """Return the skip reason iff it names the userspace filtered-egress probe.

    Matched **narrowly**: the reason must both carry the ``egress policy``
    prefix and name the ``unshare --user --map-root-user --net`` probe. Any
    other skip — a missing binary, an unsupported platform, the older
    sandbox-isolation message — returns ``None`` so it still reaches
    ``assert not result.skipped``.
    """
    if not result.skipped:
        return None
    reason = result.skip_reason or ""
    if "egress policy" not in reason.casefold():
        return None
    if _USERSPACE_EGRESS_NAMESPACE not in reason:
        return None
    return reason


@pytest.mark.integration
@pytest.mark.network
@pytest.mark.parametrize("tool_id", ["osv-scanner", "trivy"])
def test_newly_introduced_cve_reported_with_fix_and_transitive_status(
    tool_id: str, adapter_fixture_repo: Path
) -> None:
    if tool_id not in _catalog_ids():
        pytest.fail(f"{tool_id} manifest missing from catalog")

    # Plant CVE-2024-37891 only in this test's disposable copy so dependency
    # updates to the checked-in manifest cannot remove the positive control.
    base = (adapter_fixture_repo / "requirements.base.txt").read_text(encoding="utf-8")
    (adapter_fixture_repo / "requirements.txt").write_text(
        f"{base.rstrip()}\nurllib3==1.26.18\n", encoding="utf-8"
    )
    result = _run_expecting_cve(
        tool_id,
        adapter_fixture_repo,
        ["requirements.txt"],
        tier="trusted",
    )
    assert bool(result.skip_reason) is result.skipped, tool_id
    egress_skip = _userspace_egress_skip_reason(result)
    if egress_skip is not None:
        # The runner cannot apply userspace filtered egress. That is an
        # environment limitation, not a product failure, so report a visible,
        # named skip (``-rs``) instead of a red assertion. Any other skip is
        # not excused and falls through to the assertion below.
        pytest.skip(
            f"{tool_id}: userspace filtered egress unavailable "
            f"({_USERSPACE_EGRESS_NAMESPACE}); cannot apply declared network "
            f"hosts — {egress_skip}"
        )
    assert not result.skipped, result.skip_reason
    assert result.findings, f"{tool_id} must report the newly introduced CVE"

    finding = result.findings[0]
    assert finding.remediation, f"{tool_id} must include fix version guidance"
    assert "2." in finding.remediation or "fix" in finding.remediation.casefold()
    assert finding.evidence, f"{tool_id} must state direct vs transitive status"
    joined = " ".join(finding.evidence).casefold()
    assert "direct" in joined or "transitive" in joined


@pytest.mark.parametrize("tool_id", ["osv-scanner", "trivy"])
def test_pre_existing_cve_stays_silent(
    tool_id: str, adapter_fixture_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A manifest equal to its baseline is scanned on both sides and reports nothing."""
    from tests.analyzers.support_recorded_runs import DependencyScans, record_runs

    pinned = "requests==2.33.0\n"
    (adapter_fixture_repo / "requirements.txt").write_text(pinned, encoding="utf-8")
    (adapter_fixture_repo / "requirements.base.txt").write_text(pinned, encoding="utf-8")
    scans = DependencyScans()
    record_runs(monkeypatch, scans)

    result = _run(tool_id, adapter_fixture_repo, ["requirements.txt"], tier="trusted")

    assert scans.contents() == [[pinned], [pinned]]
    assert result.findings == []
    assert result.skipped is False


def _skipped_egress_result(tool_id: str) -> Any:
    """The self-skip ``probe_userspace_egress`` produces on a transient failure."""
    import mergecraft.analyzers.adapters as adapters

    return adapters.AdapterRunResult(
        findings=[],
        skipped=True,
        skip_reason=(
            f"egress policy — {tool_id} declares network hosts but filtered egress "
            "could not be applied (userspace filtered egress unavailable: "
            "unshare --user --map-root-user --net)"
        ),
    )


def _cve_result(tool_id: str) -> Any:
    """A successful run carrying one analyzer finding."""
    import mergecraft.analyzers.adapters as adapters
    import mergecraft.analyzers.finding as finding_mod

    return adapters.AdapterRunResult(
        findings=[
            finding_mod.Finding(
                tool=tool_id,
                rule_id="CVE-2024-0001",
                category="Security & Privacy",
                severity="Major",
                confidence="certain",
                message="planted CVE",
                path="requirements.txt",
                start_line=1,
                end_line=1,
                fingerprint="cve-fixture",
                evidence=["direct dependency"],
                remediation="upgrade to 2.0.0",
                autofix=None,
                introduced_by_pr="true",
                source="analyzer",
                cluster_id=None,
            )
        ]
    )


@pytest.mark.parametrize("tool_id", ["osv-scanner", "trivy"])
def test_run_expecting_cve_retries_a_transient_egress_skip(
    tool_id: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A first-attempt skip must be retried, for osv-scanner as well as trivy."""
    import mergecraft.analyzers.adapters as adapters
    import mergecraft.analyzers.supply_chain as supply_chain

    monkeypatch.setattr(supply_chain, "_TRIVY_RETRY_DELAY_S", 0.0)

    calls: list[int] = []

    def _fake_run_adapter(**_kwargs: Any) -> Any:
        calls.append(1)
        if len(calls) == 1:
            return _skipped_egress_result(tool_id)
        return _cve_result(tool_id)

    monkeypatch.setattr(adapters, "run_adapter", _fake_run_adapter)

    result = _run_expecting_cve(tool_id, tmp_path, ["requirements.txt"], tier="trusted")

    assert len(calls) == 2, "a transient skip must be retried exactly once"
    assert not result.skipped, result.skip_reason
    assert result.findings, f"{tool_id} must report the CVE once egress is available"


def test_run_expecting_cve_persistent_skip_still_fails_the_assertion(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Retries must not paper over a genuine skip: it survives to the assertion."""
    import mergecraft.analyzers.adapters as adapters
    import mergecraft.analyzers.supply_chain as supply_chain

    monkeypatch.setattr(supply_chain, "_TRIVY_RETRY_DELAY_S", 0.0)

    calls: list[int] = []

    def _fake_run_adapter(**_kwargs: Any) -> Any:
        calls.append(1)
        return _skipped_egress_result("osv-scanner")

    monkeypatch.setattr(adapters, "run_adapter", _fake_run_adapter)

    result = _run_expecting_cve("osv-scanner", tmp_path, ["requirements.txt"], tier="trusted")

    assert len(calls) == supply_chain._TRIVY_MAX_ATTEMPTS
    assert result.skipped, "a persistent skip must reach `assert not result.skipped`"
    assert result.skip_reason, "the skip reason must be preserved for diagnosis"


@pytest.mark.parametrize("tool_id", ["osv-scanner", "trivy"])
def test_userspace_egress_skip_is_named_by_tool_and_probed_namespace(tool_id: str) -> None:
    """The environment skip is recognised, and the surfaced reason names both."""
    result = _skipped_egress_result(tool_id)

    reason = _userspace_egress_skip_reason(result)

    assert reason == result.skip_reason
    assert reason is not None
    assert tool_id in reason, "the named skip must identify the tool"
    assert _USERSPACE_EGRESS_NAMESPACE in reason, "the named skip must name the probed namespace"


@pytest.mark.parametrize(
    "reason",
    [
        "Skipped: egress policy — trivy declares network hosts but trusted PR "
        "cannot enforce filtered egress (sandbox isolation unavailable on this runner)",
        "Skipped: egress policy — trivy declares network hosts (ghcr.io) but "
        "untrusted (pull_request, fork head) cannot enforce filtered egress",
        "trivy binary not found on PATH",
        "requires Linux",
        # Names the probe but is not the egress-policy refusal: still not excused.
        "userspace filtered egress unavailable: unshare --user --map-root-user --net",
    ],
)
def test_other_skips_are_not_excused_by_the_userspace_egress_gate(reason: str) -> None:
    """A skip that is not the named userspace egress failure still fails the test."""
    import mergecraft.analyzers.adapters as adapters

    result = adapters.AdapterRunResult(findings=[], skipped=True, skip_reason=reason)

    assert _userspace_egress_skip_reason(result) is None


def test_a_successful_run_is_not_excused_by_the_userspace_egress_gate() -> None:
    """The gate only ever excuses a skip; a real result is untouched."""
    assert _userspace_egress_skip_reason(_cve_result("trivy")) is None


@pytest.mark.integration
@pytest.mark.network
def test_trufflehog_reports_secret_by_type_and_location(adapter_fixture_repo: Path) -> None:
    tool_id = "trufflehog"
    if tool_id not in _catalog_ids():
        pytest.fail(f"{tool_id} manifest missing from catalog")

    path = C2_SUPPLY_CHAIN_TOOLS[tool_id]
    result = _run(tool_id, adapter_fixture_repo, [path])
    assert not result.skipped, result.skip_reason
    assert result.findings, "TruffleHog must report the planted secret"

    finding = result.findings[0]
    assert finding.path == path
    assert finding.rule_id, "secret finding must name detector/type"
    assert finding.start_line is not None
    assert finding.start_line >= 1


@pytest.mark.integration
@pytest.mark.network
def test_trufflehog_remediation_is_rotation_first(adapter_fixture_repo: Path) -> None:
    tool_id = "trufflehog"
    if tool_id not in _catalog_ids():
        pytest.fail(f"{tool_id} manifest missing from catalog")

    path = C2_SUPPLY_CHAIN_TOOLS[tool_id]
    result = _run(tool_id, adapter_fixture_repo, [path])
    assert result.findings
    remediation = (result.findings[0].remediation or "").casefold()
    assert "rotate" in remediation, "remediation must mention rotation first (C2.4)"
    rotate_idx = remediation.find("rotate")
    remove_idx = remediation.find("remove")
    assert remove_idx < 0 or rotate_idx < remove_idx, "rotation must precede removal guidance"


@pytest.mark.integration
@pytest.mark.network
def test_trufflehog_never_emits_secret_value(adapter_fixture_repo: Path) -> None:
    tool_id = "trufflehog"
    if tool_id not in _catalog_ids():
        pytest.fail(f"{tool_id} manifest missing from catalog")

    path = C2_SUPPLY_CHAIN_TOOLS[tool_id]
    result = _run(tool_id, adapter_fixture_repo, [path])
    import mergecraft.analyzers.redact as redact

    findings = result.findings
    assert findings
    for finding in findings:
        for field in (finding.message, finding.remediation or "", *finding.evidence):
            cleaned = redact.redact_analyzer_output(field, tool_id=tool_id)
            assert PLANTED_AWS_SECRET not in field
            assert PLANTED_AWS_SECRET not in cleaned


def test_supply_chain_provisioning_failure_stays_a_visible_skip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import mergecraft.analyzers.provision as provision
    import mergecraft.analyzers.registry as registry
    import mergecraft.analyzers.resolve as resolve
    import mergecraft.analyzers.supply_chain as supply_chain

    manifest = registry.get_manifest("osv-scanner")
    plan = resolve.AnalyzerPlan(
        manifest_id=manifest.id,
        mode="managed",
        argv=("osv-scanner",),
    )

    def fail_provision(*_args: object, **_kwargs: object) -> None:
        raise provision.ProvisionError("unsafe redirect refused")

    monkeypatch.setattr(supply_chain, "provision_resolved_plan", fail_provision)

    resolved, reason = supply_chain._provision_plan(plan, manifest=manifest, repo_root=tmp_path)

    assert resolved is None
    assert "managed binary provisioning failed" in (reason or "")
    assert "unsafe redirect refused" in (reason or "")


def test_trufflehog_verification_off_on_fork(
    adapter_fixture_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tool_id = "trufflehog"
    if tool_id not in _catalog_ids():
        pytest.fail(f"{tool_id} manifest missing from catalog")

    import mergecraft.analyzers.trust as trust

    monkeypatch.setenv("GITHUB_EVENT_NAME", "pull_request")
    tier = trust.derive_trust_tier(FORK_PULL_REQUEST_EVENT)
    assert tier == "untrusted"

    import mergecraft.analyzers.config as config

    verify_enabled = config.trufflehog_verify_enabled(
        repo_root=adapter_fixture_repo,
        tier=tier,
    )
    assert verify_enabled is False, "TruffleHog verification must be off on fork PRs (C2)"
