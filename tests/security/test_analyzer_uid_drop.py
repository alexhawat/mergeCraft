"""In-image proof that the analyzer sandbox drops root identity (S11).

Runs only on the privileged Linux backend the action image provides: the
untrusted analyzer payload must be a non-root process that can write its scratch
and ``HOME``, cannot write a root-owned file outside the read-only checkout, and
never reaches UID 0 on the userspace-egress path (or fails closed with a named
reason). On any host without euid 0, Linux, ``unshare`` and ``setpriv`` the whole
module skips with the precondition reason — except in the privileged lane
(``MERGECRAFT_PRIVILEGED_LANE=1``, ``make test-uid-drop-privileged``), where a
missing precondition fails.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

import pytest

from tests.uid_drop_support import make_traversable_for_dropped_uid

_ROOT_PRECONDITION_REASON = "requires euid 0, Linux, unshare and setpriv — runs in the action image"


def _preconditions_met() -> bool:
    if sys.platform != "linux" or os.geteuid() != 0:
        return False
    return shutil.which("unshare") is not None and shutil.which("setpriv") is not None


def _privileged_lane() -> bool:
    """Inside the lane built for this module, a missing precondition fails, not skips."""
    return os.environ.get("MERGECRAFT_PRIVILEGED_LANE") == "1"


pytestmark = pytest.mark.skipif(
    not _preconditions_met() and not _privileged_lane(), reason=_ROOT_PRECONDITION_REASON
)


@pytest.fixture(autouse=True)
def _require_preconditions_in_the_privileged_lane() -> None:
    if not _preconditions_met():
        pytest.fail(
            "MERGECRAFT_PRIVILEGED_LANE=1 but the lane cannot run this module: "
            f"{_ROOT_PRECONDITION_REASON}"
        )


def _untrusted_context(tmp_path: Path) -> Any:
    from mergecraft.analyzers import sandbox as sandbox_mod

    scratch = tmp_path / "analyzer-scratch"
    make_traversable_for_dropped_uid(tmp_path)
    plan = sandbox_mod.plan_sandbox(
        repo_root=tmp_path,
        scratch_dir=scratch,
        tier="untrusted",
    )
    assert plan.can_run, f"the untrusted sandbox must be available in the image: {plan.skip_reason}"
    assert plan.context is not None
    return plan.context


def _run_payload(tmp_path: Path, script: str, *, env: dict[str, str] | None = None) -> str:
    from mergecraft.analyzers.resolve import AnalyzerPlan
    from mergecraft.analyzers.run import _run_subprocess, _sandboxed_argv

    context = _untrusted_context(tmp_path)
    plan = AnalyzerPlan(
        manifest_id="uid-probe",
        argv=("bash", "-c", script),
        cwd=tmp_path,
        env=env if env is not None else {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin"},
        mode="repo-native",
    )
    argv, preexec = _sandboxed_argv(plan, context)
    result = _run_subprocess(
        argv,
        plan=plan,
        cwd=tmp_path,
        timeout_s=60,
        preexec_fn=preexec,
        command="uid-probe",
        sandboxed=True,
    )
    assert isinstance(result, subprocess.CompletedProcess), result
    return (result.stdout or "") + (result.stderr or "")


def test_analyzer_payload_runs_without_root_identity(tmp_path: Path) -> None:
    output = _run_payload(tmp_path, "id -u")
    uid_lines = [line.strip() for line in output.splitlines() if line.strip().isdigit()]
    assert uid_lines, output
    assert uid_lines[-1] != "0", output


def test_analyzer_payload_can_write_scratch_and_home(tmp_path: Path) -> None:
    context = _untrusted_context(tmp_path)
    scratch = context.scratch_dir
    output = _run_payload(
        tmp_path,
        f'touch "{scratch}/scratch-probe" && echo SCRATCH_OK || echo SCRATCH_DENIED; '
        'echo "HOME=$HOME"; '
        'touch "$HOME/.mergecraft-home-probe" && echo HOME_OK || echo HOME_DENIED',
    )
    assert "SCRATCH_OK" in output, output
    assert "HOME_OK" in output, output
    assert f"HOME={scratch}" in output or f"HOME={scratch.resolve()}" in output, output


def test_analyzer_payload_cannot_write_outside_scratch(tmp_path: Path) -> None:
    outside_dir = Path(tempfile.mkdtemp(dir="/tmp"))
    os.chmod(outside_dir, 0o755)
    try:
        outside = outside_dir / "root-owned.txt"
        outside.write_text("root-owned\n", encoding="utf-8")
        os.chmod(outside, 0o644)
        output = _run_payload(
            tmp_path,
            f'touch "{outside}" 2>/dev/null && echo OUTSIDE_WRITE_OK || echo OUTSIDE_WRITE_DENIED',
        )
        assert "OUTSIDE_WRITE_OK" not in output, output
        assert "OUTSIDE_WRITE_DENIED" in output, output
        assert outside.read_text(encoding="utf-8") == "root-owned\n"
    finally:
        shutil.rmtree(outside_dir, ignore_errors=True)


def _egress_plan(tmp_path: Path) -> Any:
    from mergecraft.analyzers.resolve import AnalyzerPlan

    return AnalyzerPlan(
        manifest_id="uid-probe",
        argv=("id", "-u"),
        cwd=tmp_path,
        env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin"},
        mode="repo-native",
    )


class _StubEgressSession:
    def __init__(self, *, bridge: bool) -> None:
        self.bridge = bridge

    def wrap_argv(self, argv: list[str]) -> list[str]:
        if self.bridge:
            return ["python", "-m", "mergecraft.analyzers.egress_bridge", *argv]
        return list(argv)


def test_userspace_egress_refuses_a_root_mapped_bridge(tmp_path: Path) -> None:
    from mergecraft.analyzers.egress import FilteredEgressSetupError
    from mergecraft.analyzers.run import _sandboxed_argv

    context = _untrusted_context(tmp_path)
    with pytest.raises(FilteredEgressSetupError, match="bridge cannot carry the privilege drop"):
        _sandboxed_argv(
            _egress_plan(tmp_path),
            context,
            event_name="pull_request_target",
            event={"_uid_probe": True},
            egress_session=_StubEgressSession(bridge=True),
        )


def test_userspace_egress_analysis_never_reaches_uid_zero(tmp_path: Path) -> None:
    from mergecraft.analyzers.run import _run_subprocess, _sandboxed_argv

    plan = _egress_plan(tmp_path)
    argv, preexec = _sandboxed_argv(
        plan,
        _untrusted_context(tmp_path),
        event_name="pull_request_target",
        event={"_uid_probe": True},
        egress_session=_StubEgressSession(bridge=False),
    )
    result = _run_subprocess(
        argv,
        plan=plan,
        cwd=tmp_path,
        timeout_s=60,
        preexec_fn=preexec,
        command="id -u",
        sandboxed=True,
    )
    assert isinstance(result, subprocess.CompletedProcess), result
    output = (result.stdout or "") + (result.stderr or "")
    uid_lines = [line.strip() for line in output.splitlines() if line.strip().isdigit()]
    assert uid_lines, output
    assert uid_lines[-1] != "0", output
