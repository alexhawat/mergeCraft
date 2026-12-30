"""Host-boundary doubles for tests that drive the real analyzer path.

The tests that use this module call ``run_analyzer_pipeline`` / ``run_adapter`` /
``detect_enabled`` on real git repositories. Only what depends on the host is
replaced: the capability probe (so sandbox argv is built on any machine), the
egress session, managed-binary provisioning (nothing is downloaded) and the final
process spawn, which is recorded and answered by the test instead of executed.
"""

from __future__ import annotations

import json
import os
import shlex
import subprocess
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

from mergecraft.analyzers import adapters, execution
from mergecraft.analyzers import run as run_mod
from mergecraft.analyzers import sandbox as sandbox_mod
from mergecraft.analyzers.sandbox import SandboxCapabilities

if TYPE_CHECKING:
    from collections.abc import Callable

    import pytest

    from mergecraft.analyzers.resolve import AnalyzerPlan

_GIT = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false"]
MANAGED_PREFIX = "/managed/"
#: ``$0`` of the sandbox bootstrap shell; the analyzer argv follows it.
_PAYLOAD_MARKER = " mergecraft-analyzer "


def git(repo: Path, *args: str) -> str:
    """Run git in ``repo`` with a fixed identity and return its trimmed stdout."""
    return subprocess.run(
        [*_GIT, "-C", str(repo), *args], check=True, capture_output=True, text=True
    ).stdout.strip()


def isolate_git_config(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the developer's git configuration out of the test repositories."""
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")


def commit_all(repo: Path, message: str) -> str:
    """Commit everything in ``repo`` and return the new commit id."""
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "--allow-empty", "-m", message)
    return git(repo, "rev-parse", "HEAD")


def init_repo(path: Path, files: dict[str, str]) -> str:
    """Create a repository at ``path`` holding ``files``; return the first commit id."""
    path.mkdir(parents=True, exist_ok=True)
    git(path, "init", "-q", "-b", "main")
    write_files(path, files)
    return commit_all(path, "base")


def write_files(repo: Path, files: dict[str, str]) -> None:
    """Write ``files`` (repo-relative path to text) under ``repo``."""
    for rel, text in files.items():
        target = repo / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")


def pr_event(base_sha: str) -> dict[str, Any]:
    """A pull-request event payload whose base commit is ``base_sha``."""
    return {"pull_request": {"number": 7, "base": {"sha": base_sha, "ref": "main"}}}


@dataclass(frozen=True)
class Spawn:
    """One analyzer process the run would have started."""

    argv: tuple[str, ...]
    cwd: Path | None
    env: dict[str, str]

    @property
    def payload(self) -> tuple[str, ...]:
        """The analyzer's own argv, without the sandbox wrapper around it."""
        script = self.argv[-1] if self.argv else ""
        if _PAYLOAD_MARKER in script:
            return tuple(shlex.split(script.rsplit(_PAYLOAD_MARKER, 1)[1]))
        return self.argv

    @property
    def tool(self) -> str:
        """The managed tool id this spawn runs, or ``""`` for anything else."""
        managed = [part for part in self.payload if part.startswith(MANAGED_PREFIX)]
        return managed[0].removeprefix(MANAGED_PREFIX) if managed else ""


@dataclass
class RecordedRuns:
    """Every recorded spawn plus the callable that answers it with stdout."""

    respond: Callable[[Spawn], str]
    spawns: list[Spawn] = field(default_factory=list)

    def tools(self) -> list[str]:
        """Managed tool ids in spawn order."""
        return [spawn.tool for spawn in self.spawns]

    def of(self, tool: str) -> list[Spawn]:
        """The spawns of one managed tool, in order."""
        return [spawn for spawn in self.spawns if spawn.tool == tool]


class _FakeEgressSession:
    def start(self) -> None:
        return None

    def close(self) -> None:
        return None

    def wrap_argv(self, argv: list[str]) -> list[str]:
        return list(argv)


def _managed(plan: AnalyzerPlan, **_: Any) -> AnalyzerPlan:
    return replace(plan, argv=(f"{MANAGED_PREFIX}{plan.manifest_id}", *plan.argv[1:]))


def record_runs(
    monkeypatch: pytest.MonkeyPatch, respond: Callable[[Spawn], str] | None = None
) -> RecordedRuns:
    """Replace the host boundary and return the recorder for this test."""
    caps = SandboxCapabilities(
        pid_namespace=True,
        network_namespace=True,
        read_only_bind=True,
        tmpfs=True,
        cgroup_memory=True,
        rlimit_nproc=True,
        pid_namespace_method="unshare",
        unavailable_reasons=[],
    )
    monkeypatch.setattr(sandbox_mod, "probe_capabilities", lambda: caps)
    monkeypatch.setattr("mergecraft.mcp.shell.detect_sandbox_method", lambda: "unshare")
    monkeypatch.setattr("mergecraft.analyzers.egress.filtered_egress_available", lambda: True)
    monkeypatch.setattr(
        "mergecraft.analyzers.egress.start_filtered_egress_session",
        lambda _allowlist: _FakeEgressSession(),
    )
    monkeypatch.setattr(sandbox_mod, "build_privilege_drop_argv", lambda **_: [])
    monkeypatch.setattr(sandbox_mod, "resolve_drop_target_uid", lambda: None)
    monkeypatch.setattr(sandbox_mod, "resolve_drop_target_gid", lambda: None)
    monkeypatch.setattr(sandbox_mod, "process_limit_for_drop", lambda limit, **_: (limit, limit))
    monkeypatch.setattr(adapters, "provision_managed_argv", _managed)
    monkeypatch.setattr(execution, "provision_managed_argv", _managed)

    runs = RecordedRuns(respond=respond or (lambda _spawn: "[]"))

    def _record(
        run_argv: list[str],
        *,
        cwd: Path | None,
        timeout_s: int,
        env: dict[str, str],
        pass_fds: tuple[int, ...],
        preexec_fn: Callable[[], None] | None,
    ) -> subprocess.CompletedProcess[str]:
        _ = timeout_s, pass_fds, preexec_fn
        spawn = Spawn(tuple(run_argv), cwd, dict(env))
        runs.spawns.append(spawn)
        return run_mod._CapturedProcess(run_argv, 0, runs.respond(spawn), "", truncated=frozenset())

    monkeypatch.setattr(run_mod, "_run_in_own_session", _record)
    return runs


def advisory_id(package: str) -> str:
    """The advisory id :class:`DependencyScans` reports for ``package``."""
    return f"PYSEC-2099-{package.upper()}"


def _requirements(text: str) -> list[tuple[str, str]]:
    return [(name, version) for name, _, version in (line.partition("==") for line in text.split())]


@dataclass
class DependencyScans:
    """Answers ``osv-scanner`` / ``trivy`` spawns: one advisory per requirement scanned.

    ``scanned`` keeps, per spawn, the files the scanner was given (path relative to
    the directory it ran in, mapped to the text it would have read), so a test can
    tell which copy of a manifest each side of the comparison saw.
    """

    scanned: list[dict[str, str]] = field(default_factory=list)

    def __call__(self, spawn: Spawn) -> str:
        # The working directory and the arguments may spell the temp dir differently
        # (macOS links ``/var`` to ``/private/var``), so compare resolved paths.
        root = (spawn.cwd or Path.cwd()).resolve()
        payload = spawn.payload
        if spawn.tool == "osv-scanner":
            absolute = [Path(part) for part in payload if part.startswith("/")]
            targets = [path for path in absolute if path.resolve().is_relative_to(root)]
        else:
            targets = sorted(path for path in Path(payload[-1]).rglob("*") if path.is_file())
        given = {str(path.resolve().relative_to(root)): path for path in targets}
        files = {rel: path.read_text(encoding="utf-8") for rel, path in given.items()}
        self.scanned.append(files)
        if spawn.tool == "osv-scanner":
            return json.dumps({"results": [_osv_result(given[rel], files[rel]) for rel in files]})
        return json.dumps(
            {"SchemaVersion": 2, "Results": [_trivy_result(rel, files[rel]) for rel in files]}
        )

    def contents(self) -> list[list[str]]:
        """Per spawn, the texts scanned (in path order)."""
        return [list(files.values()) for files in self.scanned]

    def paths(self) -> list[list[str]]:
        """Per spawn, the paths scanned, relative to the scanner's directory."""
        return [list(files) for files in self.scanned]


def _osv_result(path: Path, text: str) -> dict[str, Any]:
    return {
        "source": {"path": str(path), "type": "lockfile"},
        "packages": [
            {
                "package": {"name": name, "version": version, "ecosystem": "PyPI"},
                "vulnerabilities": [{"id": advisory_id(name), "summary": f"{name} advisory"}],
            }
            for name, version in _requirements(text)
        ],
    }


def _trivy_result(rel: str, text: str) -> dict[str, Any]:
    return {
        "Target": rel,
        "Class": "lang-pkgs",
        "Type": "pip",
        "Vulnerabilities": [
            {
                "VulnerabilityID": advisory_id(name),
                "PkgName": name,
                "InstalledVersion": version,
                "Severity": "HIGH",
                "Title": f"{name} advisory",
            }
            for name, version in _requirements(text)
        ],
    }
