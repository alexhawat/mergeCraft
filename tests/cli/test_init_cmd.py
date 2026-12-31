"""RV1.6 — ``mergecraft init`` scaffold contracts (RED until RV6).

Pins published Action ref, ``pull_request`` trigger, ``models`` list config, and pin
consistency across init output, ``defaults.yaml``, and the landing README.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING

import yaml
from tests.ci.workflow_support import REPO_ROOT, read_text
from typer.testing import CliRunner

from mergecraft.cli.app import app
from mergecraft.cli.workflow_wf_yaml import apply_provider_env_wiring
from mergecraft.models import PROVIDERS
from mergecraft.pins import action_pin_minimal, load_example_defaults

if TYPE_CHECKING:
    from _pytest.monkeypatch import MonkeyPatch

runner = CliRunner()
README = REPO_ROOT / "README.md"
_ACTION_USES = re.compile(r"uses:\s*alexhawat/mergeCraft@(\S+)", re.IGNORECASE)


def _init_git_repo(tmp_path: Path) -> None:
    subprocess.run(["git", "init"], cwd=tmp_path, check=True, capture_output=True)
    subprocess.run(
        ["git", "config", "user.email", "init@test.local"],
        cwd=tmp_path,
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "config", "user.name", "Init Test"],
        cwd=tmp_path,
        check=True,
        capture_output=True,
    )
    (tmp_path / "README.md").write_text("init scaffold\n", encoding="utf-8")
    subprocess.run(["git", "add", "README.md"], cwd=tmp_path, check=True, capture_output=True)
    subprocess.run(
        ["git", "commit", "-m", "init"],
        cwd=tmp_path,
        check=True,
        capture_output=True,
    )


def _readme_example_one_ref() -> str | None:
    text = read_text("README.md")
    match = re.search(
        r"### Example 1[^\n]*\n(.*?)(?=\n### Example 2|\n## [^\#]|\Z)",
        text,
        re.DOTALL,
    )
    if not match:
        return None
    uses = _ACTION_USES.search(match.group(1))
    return uses.group(1).rstrip("#").strip() if uses else None


def _defaults_pin() -> str:
    """The `uses:` ref the scaffold must carry: the immutable SHA when present.

    Before the shared SHA key lands the scaffold emits the release tag, so fall
    back to it and keep this helper green on both sides of that change.
    """
    return load_example_defaults().get("action_sha_minimal") or action_pin_minimal()


def test_scaffolded_workflow_references_published_action(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    _init_git_repo(tmp_path)
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(app, ["init", "--force"])
    assert result.exit_code == 0, result.output
    workflow = (tmp_path / ".github" / "workflows" / "mergecraft.yml").read_text(encoding="utf-8")
    assert "uses: ./" not in workflow, "init must not emit uses: ./ in consumer repos (V8)"
    assert "alexhawat/mergeCraft@" in workflow


def test_scaffolded_workflow_triggers_on_pull_request(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    _init_git_repo(tmp_path)
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(app, ["init", "--force"])
    assert result.exit_code == 0, result.output
    workflow = (tmp_path / ".github" / "workflows" / "mergecraft.yml").read_text(encoding="utf-8")
    assert re.search(r"^\s*pull_request\s*:", workflow, re.MULTILINE), (
        "init scaffold must include a pull_request trigger (D13)"
    )


def test_scaffolded_workflow_handles_merge_groups_without_review_credentials(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    _init_git_repo(tmp_path)
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(app, ["init", "--force"])
    assert result.exit_code == 0, result.output
    workflow_path = tmp_path / ".github" / "workflows" / "mergecraft.yml"
    workflow = yaml.safe_load(workflow_path.read_text(encoding="utf-8"))
    assert workflow[True]["merge_group"] == {"types": ["checks_requested"]}
    jobs = workflow["jobs"]
    assert list(jobs) == ["mergecraft"]
    job = jobs["mergecraft"]
    assert "env" not in job

    def enabled(condition: str, event: str) -> bool:
        allowed_events = [
            re.fullmatch(r"github[.]event_name == '([a-z_]+)'", clause.strip())
            for clause in condition.split("||")
        ]
        assert all(match is not None for match in allowed_events), condition
        return any(match is not None and event == match[1] for match in allowed_events)

    checkout, review, gate, queue = job["steps"]
    assert "github.event_name == 'pull_request'" in gate["if"]
    assert "merge_group" not in gate["if"]
    for event, expected in (
        ("merge_group", [queue]),
        ("pull_request", [checkout, review]),
        ("workflow_dispatch", [checkout, review]),
    ):
        assert enabled(job["if"], event)
        assert [
            step for step in (checkout, review, queue) if enabled(step["if"], event)
        ] == expected

    assert workflow["permissions"]["checks"] == "write"
    assert checkout["uses"].startswith("actions/checkout@")
    assert review["uses"].startswith("alexhawat/mergeCraft@")
    assert queue["uses"] == review["uses"]
    assert queue["with"] == {"status_checks": "enabled"}
    assert queue["env"] == {"MERGECRAFT_ACTION_SHA": queue["uses"].rsplit("@", 1)[1]}
    assert not queue.get("continue-on-error", False)


def test_scaffolded_queue_step_stays_credential_free_when_wiring_all_review_steps(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    _init_git_repo(tmp_path)
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(app, ["init", "--force"])
    assert result.exit_code == 0, result.output
    workflow_path = tmp_path / ".github" / "workflows" / "mergecraft.yml"
    original = yaml.safe_load(workflow_path.read_text(encoding="utf-8"))

    change = apply_provider_env_wiring(
        workflow_path=workflow_path,
        env_index=1,
        label="custom",
        base_url="https://llm.example.test/v1",
        secret_name="LLM_PROVIDER_1_API_KEY",
        step_selector="all",
        force=False,
    )

    wired = yaml.safe_load(change.new_text)
    _, review, gate, queue = wired["jobs"]["mergecraft"]["steps"]
    assert review["env"]["LLM_PROVIDER_1_API_KEY"]
    assert gate == original["jobs"]["mergecraft"]["steps"][-2]
    assert queue == original["jobs"]["mergecraft"]["steps"][-1]


def test_scaffolded_config_uses_models_list(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    _init_git_repo(tmp_path)
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(app, ["init", "--force"])
    assert result.exit_code == 0, result.output
    config_path = tmp_path / ".mergecraft" / "config.yaml"
    data = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    assert "signedCommits" not in data
    assert "signed_commits" not in data
    assert "models" in data
    assert isinstance(data["models"], list), (
        "init must scaffold models: list, not singular model: (D13)"
    )
    assert "model" not in data


def test_scaffolded_workflow_has_no_comment_triggers(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    _init_git_repo(tmp_path)
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(app, ["init", "--force"])
    assert result.exit_code == 0, result.output
    workflow = (tmp_path / ".github" / "workflows" / "mergecraft.yml").read_text(encoding="utf-8")
    assert "issue_comment" not in workflow, (
        "init scaffold must not include issue_comment trigger (prompt injection surface)"
    )
    assert "pull_request_review_comment" not in workflow, (
        "init scaffold must not include pull_request_review_comment trigger"
    )
    assert "github.event.comment.body" not in workflow, (
        "init scaffold must not pass comment body as agent prompt"
    )


def test_scaffolded_workflow_uses_claude_oauth_secret(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    _init_git_repo(tmp_path)
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(app, ["init", "--force"])
    assert result.exit_code == 0, result.output
    workflow = (tmp_path / ".github" / "workflows" / "mergecraft.yml").read_text(encoding="utf-8")
    assert "CLAUDE_CODE_OAUTH_TOKEN: ${{ secrets.CLAUDE_CODE_OAUTH_TOKEN }}" in workflow, (
        "init scaffold must default to CLAUDE_CODE_OAUTH_TOKEN (README Example 1 / mergecraft auth claude)"
    )


def test_scaffolded_workflow_pin_matches_defaults_yaml(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    _init_git_repo(tmp_path)
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(app, ["init", "--force"])
    assert result.exit_code == 0, result.output
    workflow = (tmp_path / ".github" / "workflows" / "mergecraft.yml").read_text(encoding="utf-8")
    uses = _ACTION_USES.search(workflow)
    assert uses, "scaffolded workflow missing uses: alexhawat/mergeCraft@…"
    init_pin = uses.group(1).rstrip("#").strip()
    defaults_pin = _defaults_pin()
    readme_pin = _readme_example_one_ref()
    assert init_pin == defaults_pin, (
        f"init pin {init_pin!r} must match defaults.yaml {defaults_pin!r}"
    )
    assert init_pin == readme_pin, (
        f"init pin {init_pin!r} must match README Example 1 {readme_pin!r}"
    )


def test_init_scaffolds_agent_sandbox_default_with_tier_comment(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    """init writes agentSandbox at dispatch with inline tier documentation."""
    _init_git_repo(tmp_path)
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(app, ["init", "--force"])
    assert result.exit_code == 0, result.stdout + result.stderr
    raw = (tmp_path / ".mergecraft" / "config.yaml").read_text(encoding="utf-8")
    data = yaml.safe_load(raw)
    assert isinstance(data, dict)
    trust = data.get("trust")
    assert isinstance(trust, dict)
    assert trust.get("agentSandbox") == "dispatch"
    assert re.search(r"never|merged-only|dispatch|same-repo", raw, re.IGNORECASE)
    assert "fork" in raw.lower()


def test_init_seeds_builtin_provider_registry(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    """Init must register built-in provider rows once for registry-backed runtime."""
    _init_git_repo(tmp_path)
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(app, ["init", "--force"])
    assert result.exit_code == 0, result.stdout + result.stderr

    config = yaml.safe_load((tmp_path / ".mergecraft" / "config.yaml").read_text(encoding="utf-8"))
    assert isinstance(config, dict)
    assert config.get("providersSeeded") is True
    providers = config.get("providers")
    assert isinstance(providers, list)
    labels = {str(entry.get("label")) for entry in providers if isinstance(entry, dict)}
    assert labels == set(PROVIDERS.keys())


def test_scaffolded_workflow_exports_the_action_pin(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    """A consumer install must record the pin it actually runs (#641).

    `resolve_action_pin_sha()` reads `MERGECRAFT_ACTION_SHA` and nothing else,
    and the container cannot see the workflow's `uses:` line. Before this, every
    repo scaffolded by `mergecraft init` reported an empty Action pin and could
    not surface a pin/image mismatch — the feature was inert for consumers while
    the dogfood workflow, which sets the variable by hand, looked healthy.

    Asserted against the *generated* workflow rather than by supplying the
    environment variable directly, which is what let the gap ship.
    """
    _init_git_repo(tmp_path)
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(app, ["init", "--force"])
    assert result.exit_code == 0, result.output
    workflow = (tmp_path / ".github" / "workflows" / "mergecraft.yml").read_text(encoding="utf-8")

    assert "MERGECRAFT_ACTION_SHA:" in workflow, "generated workflow does not export the pin"

    uses_pins = re.findall(r"uses:\s*alexhawat/mergeCraft@(\S+)", workflow)
    env_pins = re.findall(r"MERGECRAFT_ACTION_SHA:\s*(\S+)", workflow)
    assert uses_pins, "no alexhawat/mergeCraft@ reference in the scaffold"
    assert env_pins, "no MERGECRAFT_ACTION_SHA in the scaffold"
    assert set(env_pins) == set(uses_pins), (
        f"exported pin {env_pins} disagrees with the uses: pin {uses_pins}; "
        "the recorded pin would not be the code that ran"
    )


def test_the_scaffolded_pin_is_what_resolve_action_pin_sha_reads(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    """Close the loop: the generated value is the one the runtime consumes."""
    from mergecraft.build_metadata import resolve_action_pin_sha

    _init_git_repo(tmp_path)
    monkeypatch.chdir(tmp_path)
    assert runner.invoke(app, ["init", "--force"]).exit_code == 0
    workflow = (tmp_path / ".github" / "workflows" / "mergecraft.yml").read_text(encoding="utf-8")
    exported = re.search(r"MERGECRAFT_ACTION_SHA:\s*(\S+)", workflow)
    assert exported is not None

    monkeypatch.setenv("MERGECRAFT_ACTION_SHA", exported.group(1))
    assert resolve_action_pin_sha() == exported.group(1)


# ── the scaffold consumers copy: least privilege and per-PR serialization ──


def _scaffold_doc(tmp_path: Path, monkeypatch: MonkeyPatch) -> dict[str, object]:
    _init_git_repo(tmp_path)
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(app, ["init", "--force"])
    assert result.exit_code == 0, result.output
    workflow = (tmp_path / ".github" / "workflows" / "mergecraft.yml").read_text(encoding="utf-8")
    doc = yaml.safe_load(workflow)
    assert isinstance(doc, dict)
    return doc


def test_scaffolded_workflow_requests_read_only_contents(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    """The scaffold reviews PRs; it must not hold a content-write token."""
    doc = _scaffold_doc(tmp_path, monkeypatch)
    permissions = doc.get("permissions")
    assert isinstance(permissions, dict), "scaffold has no top-level permissions block"
    assert permissions.get("contents") == "read", "the scaffold must default to contents: read"
    workflow_text = (tmp_path / ".github" / "workflows" / "mergecraft.yml").read_text(
        encoding="utf-8"
    )
    assert "contents: write" in workflow_text, (
        "the read-only default needs a comment naming the contents: write that "
        "dispatch-driven pushes require, or operators will not know how to opt up"
    )
    jobs = doc.get("jobs") or {}
    assert isinstance(jobs, dict)
    checkout_steps = [
        step
        for job in jobs.values()
        if isinstance(job, dict)
        for step in (job.get("steps") or [])
        if isinstance(step, dict)
        and isinstance(step.get("uses"), str)
        and step["uses"].startswith("actions/checkout@")
    ]
    assert checkout_steps, "scaffold has no checkout step"
    for step in checkout_steps:
        with_block = step.get("with") or {}
        assert isinstance(with_block, dict)
        assert with_block.get("persist-credentials") is False, (
            "the scaffold's checkout must not persist its token into .git/config"
        )


def test_scaffolded_workflow_serializes_runs_per_pull_request(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    doc = _scaffold_doc(tmp_path, monkeypatch)
    concurrency = doc.get("concurrency")
    assert isinstance(concurrency, dict), "scaffold must declare a concurrency group"
    assert "pull_request.number" in str(concurrency.get("group", "")), (
        "the group must be keyed on the PR number so two runs cannot race the same PR"
    )
    assert concurrency.get("cancel-in-progress") is True


def test_sample_config_omits_retired_write_settings() -> None:
    data = yaml.safe_load((REPO_ROOT / "examples" / "config.yaml").read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    for key in ("signedCommits", "signed_commits", "autoMergeEnabled", "auto_merge_enabled"):
        assert key not in data
