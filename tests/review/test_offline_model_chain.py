"""Offline dispatch uses the shared model policy and checks terminal outcomes."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from mergecraft.agents.curated_model_catalog import ULTRAMARINE_1_FLASH_SLUG
from mergecraft.agents.shared import AgentImpl, AgentResult, AgentUsage
from mergecraft.agents.stream_budget import charge_review_stream_step
from mergecraft.config.settings import ProviderRegistryEntry, RepoSettings, ReviewSettings
from mergecraft.review import offline_agent
from mergecraft.run_outcome import RunOutcome
from mergecraft.utils.agent_resolve import CredentialStatus
from mergecraft.utils.offline_diff import DiffMaterialization
from tests.support.chain_usage import CHAIN_SCRIPTS, expected_cost, install_chain_rates

PRIMARY = "anthropic/claude-sonnet"
BACKUP = "openai/gpt-5.3-codex"


@pytest.fixture
def dispatch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    seen: dict[str, Any] = {"models": [], "prompts": [], "results": {}, "available": True}
    seen["streams"] = {}
    monkeypatch.delenv("MERGECRAFT_MODEL", raising=False)
    monkeypatch.setattr(offline_agent, "load_repo_settings", lambda **_: seen["settings"])
    monkeypatch.setattr(
        offline_agent,
        "start_mcp_http_server",
        lambda *a, **kw: ("http://localhost:1/mcp", lambda: None),
    )
    monkeypatch.setattr(offline_agent, "install_bundled_skills", lambda **_: None)
    monkeypatch.setattr(offline_agent, "_emit_offline_packet", lambda *a, **kw: None)
    monkeypatch.setattr(
        offline_agent,
        "credential_status_for_slug",
        lambda *a, **kw: CredentialStatus(available=seen["available"], source=None, looked_for=()),
    )

    class Agent:
        name = "claude"

        async def install(self) -> None:
            pass

        async def run(self, ctx: Any) -> AgentResult:
            seen["models"].append(ctx.resolved_model)
            seen["prompts"].append(ctx.instructions.full)
            assert ctx.tool_state.terminal_submission is None
            assert ctx.tool_state.output is None
            ctx.tool_state.output = "attempt output"
            tokens, cost = seen["streams"].get(ctx.resolved_model, (0, 0.0))
            charge_review_stream_step(
                {"input_tokens": tokens, "output_tokens": 0},
                budget_tracker=ctx.budget_tracker,
                provider_budget=None,
                stream_charges=ctx.stream_charges,
                cost_usd=cost,
            )
            return seen["results"].get(
                ctx.resolved_model, AgentResult(success=True, terminal_submission_received=True)
            )

    async def install(_token: str | None = None) -> str:
        return "fake"

    impl = AgentImpl(name="claude", _install=install, _run=Agent().run)
    monkeypatch.setattr(offline_agent, "resolve_runtime_agent", lambda **_: impl)
    # Keep catalog alias resolution real, and identify the concrete IDs in assertions.
    patch = tmp_path / "diff.patch"
    patch.write_text("diff --git a/a b/a\n--- a/a\n+++ b/a\n@@ -1 +1 @@\n-a\n+b\n")
    seen["materialization"] = DiffMaterialization(
        path=patch, base_ref="HEAD", line_count=6, empty=False
    )
    seen["settings"] = RepoSettings(models=[PRIMARY, BACKUP])
    return seen


async def run(dispatch: dict[str, Any], tmp_path: Path, model: str | None = None) -> Any:
    return await offline_agent.run_offline_agent_review(
        cwd=tmp_path,
        materialization=dispatch["materialization"],
        prompt="review",
        model=model,
        tmpdir=tmp_path,
    )


@pytest.mark.parametrize("override", ["config", "explicit", "env"])
async def test_offline_model_precedence(
    dispatch: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, override: str
) -> None:
    if override == "env":
        monkeypatch.setenv("MERGECRAFT_MODEL", BACKUP)
    elif override == "explicit":
        monkeypatch.setenv("MERGECRAFT_MODEL", PRIMARY)
    result = await run(dispatch, tmp_path, BACKUP if override == "explicit" else None)
    expected = PRIMARY if override == "config" else BACKUP
    assert result.success, result.error
    assert dispatch["models"] == [
        offline_agent.resolve_model(slug=expected, respect_env_override=False)
    ]


@pytest.mark.parametrize(
    ("retryable", "allow", "pin"),
    [(True, True, False), (False, True, False), (True, False, False), (True, True, True)],
)
async def test_offline_model_fallback_policy(
    dispatch: dict[str, Any], tmp_path: Path, retryable: bool, allow: bool, pin: bool
) -> None:
    dispatch["settings"] = RepoSettings.model_validate(
        {"models": [PRIMARY, BACKUP], "allow_fallback": allow, "model_pin": pin}
    )
    primary = offline_agent.resolve_model(slug=PRIMARY, respect_env_override=False)
    dispatch["results"][primary] = AgentResult(
        success=False, error="provider unavailable", metadata={"retryable": retryable}
    )
    result = await run(dispatch, tmp_path)
    assert result.success is (retryable and allow and not pin)
    if not allow:
        expected_outcome = RunOutcome.configuration_error
    elif retryable and pin:
        expected_outcome = RunOutcome.infra_error
    else:
        expected_outcome = RunOutcome.failed
    assert result.outcome == (RunOutcome.passed if result.success else expected_outcome)
    backup = offline_agent.resolve_model(slug=BACKUP, respect_env_override=False)
    expected = [primary, primary] if pin else [primary]
    assert dispatch["models"] == ([primary, backup] if result.success else expected)


async def test_capped_sdk_harvest_pins_the_actual_dispatch(
    dispatch: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MERGECRAFT_AGENTS_SDK_HARVEST_PORT", "1234")
    dispatch["settings"] = RepoSettings.model_validate(
        {"models": [BACKUP, PRIMARY], "allow_fallback": True}
    )
    head = offline_agent.resolve_model(slug=BACKUP, respect_env_override=False)
    dispatch["results"][head] = AgentResult(
        success=False, error="provider unavailable", metadata={"retryable": True}
    )
    result = await run(dispatch, tmp_path, BACKUP)
    assert not result.success
    # The normal same-model retry remains within the shared allowance.
    assert dispatch["models"] == [head, head]


@pytest.fixture
def priced_provider() -> ProviderRegistryEntry:
    return ProviderRegistryEntry(label="paperinstruments", harness="opencode", envIndex=1)


async def test_offline_prices_fallback_usage_for_live_review_budgets(
    dispatch: dict[str, Any],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    priced_provider: ProviderRegistryEntry,
) -> None:
    dispatch["settings"] = RepoSettings(
        models=[PRIMARY, ULTRAMARINE_1_FLASH_SLUG], providers=[priced_provider]
    )
    primary = offline_agent.resolve_model(slug=PRIMARY, respect_env_override=False)
    dispatch["results"][primary] = AgentResult(
        success=False,
        error="temporary provider failure",
        metadata={"retryable": True},
        usage=AgentUsage(agent="claude", input_tokens=100, output_tokens=0, cost_usd=0.01),
    )
    dispatch["results"][ULTRAMARINE_1_FLASH_SLUG] = AgentResult(
        success=True,
        terminal_submission_received=True,
        usage=AgentUsage(agent="claude", input_tokens=10_000, output_tokens=1000),
    )

    result = await run(dispatch, tmp_path)
    assert result.success, result.error
    assert result.total_tokens == 11_100
    # Primary reported $0.01. The fallback's input and output cost $0.0015 and $0.0005.
    assert result.cost_usd == pytest.approx(0.012)

    # Live eval passes its per-review cost limit into offline dispatch via this variable.
    monkeypatch.setenv("MERGECRAFT_COST_BUDGET_USD", "0.011")
    limited = await run(dispatch, tmp_path)
    assert limited.outcome == RunOutcome.inconclusive
    assert "cost budget exhausted" in limited.error
    assert limited.cost_usd == pytest.approx(0.012)
    assert limited.total_tokens == 11_100


@pytest.mark.parametrize(
    ("model", "usage", "expected_cost"),
    [
        (PRIMARY, AgentUsage(agent="claude", input_tokens=100, output_tokens=10), None),
        (ULTRAMARINE_1_FLASH_SLUG, None, None),
        (
            ULTRAMARINE_1_FLASH_SLUG,
            AgentUsage(agent="claude", input_tokens=100, output_tokens=10, cost_usd=0.03),
            0.03,
        ),
    ],
)
async def test_offline_preserves_unknown_and_reported_costs(
    dispatch: dict[str, Any],
    tmp_path: Path,
    model: str,
    usage: AgentUsage | None,
    expected_cost: float | None,
    priced_provider: ProviderRegistryEntry,
) -> None:
    dispatch["settings"] = RepoSettings(models=[model], providers=[priced_provider])
    resolved = offline_agent.resolve_model(slug=model, respect_env_override=False)
    dispatch["results"][resolved] = AgentResult(
        success=True, terminal_submission_received=True, usage=usage
    )
    result = await run(dispatch, tmp_path, model)
    assert result.success, result.error
    assert result.cost_usd == expected_cost


async def test_offline_no_credentials_never_dispatches(
    dispatch: dict[str, Any], tmp_path: Path
) -> None:
    dispatch["available"] = False
    result = await run(dispatch, tmp_path)
    assert not result.success
    assert "credential" in result.error
    assert dispatch["models"] == []


async def test_offline_process_success_without_terminal_is_inconclusive(
    dispatch: dict[str, Any], tmp_path: Path
) -> None:
    dispatch["settings"] = RepoSettings.model_validate({"models": [PRIMARY], "model_pin": True})
    primary = offline_agent.resolve_model(slug=PRIMARY, respect_env_override=False)
    dispatch["results"][primary] = AgentResult(success=True)
    result = await run(dispatch, tmp_path)
    assert not result.success
    assert result.outcome == RunOutcome.inconclusive


async def test_offline_empty_model_chain_is_configuration_error(
    dispatch: dict[str, Any], tmp_path: Path
) -> None:
    dispatch["settings"] = RepoSettings()
    result = await run(dispatch, tmp_path)
    assert result.outcome == RunOutcome.configuration_error
    assert dispatch["models"] == []


async def test_offline_real_resolver_cross_harness_and_credential_status(
    dispatch: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dataclasses import replace

    from mergecraft.agents.resolution import runtime
    from mergecraft.modes import compute_modes
    from mergecraft.utils import agent_resolve

    monkeypatch.setattr(offline_agent, "resolve_runtime_agent", agent_resolve.resolve_runtime_agent)
    monkeypatch.setattr(
        offline_agent, "credential_status_for_slug", agent_resolve.credential_status_for_slug
    )
    monkeypatch.setenv("ANTHROPIC_API_KEY", "fake-anthropic-key")
    monkeypatch.setenv("OPENAI_API_KEY", "fake-openai-key")
    monkeypatch.delenv("MERGECRAFT_AGENT", raising=False)
    seen: list[str] = []

    async def install(_token: str | None = None) -> str:
        return "stub"

    # ``run_offline_agent_review`` renders each candidate's modes with the same
    # settings object it loaded, interpolating ``settings.analyzers.inline_budget``
    # into the prompt (PD-D4). Mirror that call exactly rather than hardcoding the
    # default so this pins the harness-specific tool-reference rendering.
    inline_budget = dispatch["settings"].analyzers.inline_budget

    async def claude_run(ctx: Any) -> AgentResult:
        seen.append("claude")
        assert ctx.tool_state.modes == compute_modes("claude", inline_budget=inline_budget)
        return AgentResult(
            success=False, error="temporary provider failure", metadata={"retryable": True}
        )

    async def codex_run(ctx: Any) -> AgentResult:
        seen.append("codex")
        assert ctx.tool_state.modes == compute_modes("codex", inline_budget=inline_budget)
        return AgentResult(success=True, terminal_submission_received=True)

    monkeypatch.setattr(
        runtime,
        "agents",
        {
            "claude": replace(runtime.agents["claude"], _install=install, _run=claude_run),
            "codex": replace(runtime.agents["codex"], _install=install, _run=codex_run),
        },
    )
    for slug in (PRIMARY, BACKUP):
        assert agent_resolve.credential_status_for_slug(
            slug, settings=dispatch["settings"], cwd=tmp_path, wired=True
        ).available
    result = await run(dispatch, tmp_path)
    assert result.success, result.error
    assert seen == ["claude", "codex"]


async def test_offline_missing_fallback_discards_prior_output(
    dispatch: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    primary = offline_agent.resolve_model(slug=PRIMARY, respect_env_override=False)
    dispatch["results"][primary] = AgentResult(
        success=False, error="temporary failure", metadata={"retryable": True}
    )
    monkeypatch.setattr(
        offline_agent,
        "credential_status_for_slug",
        lambda slug, **kw: CredentialStatus(available=slug == PRIMARY, source=None, looked_for=()),
    )
    result = await run(dispatch, tmp_path)
    assert not result.success
    assert result.structured_output is None
    assert dispatch["models"] == [primary]


async def test_offline_residency_rejection_never_dispatches(
    dispatch: dict[str, Any], tmp_path: Path
) -> None:
    from mergecraft.enterprise.controls import EnterpriseSettings
    from mergecraft.enterprise.runtime import bind_enterprise_from_settings

    dispatch["settings"] = RepoSettings.model_validate(
        {
            "models": [PRIMARY],
            "enterprise": EnterpriseSettings.model_validate({"allowed_regions": ("eu-west-1",)}),
        }
    )
    try:
        result = await run(dispatch, tmp_path)
        assert not result.success
        assert "permitted" in result.error or "residency" in result.error
        assert dispatch["models"] == []
    finally:
        bind_enterprise_from_settings(EnterpriseSettings())


@pytest.mark.parametrize("kind", ["token", "cost"])
async def test_offline_fallback_budget_is_cumulative(
    dispatch: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    from dataclasses import replace

    from mergecraft.agents.shared import AgentUsage
    from mergecraft.utils.run_bounds import resolve_run_bounds

    for slug in (PRIMARY, BACKUP):
        model = offline_agent.resolve_model(slug=slug, respect_env_override=False)
        dispatch["results"][model] = AgentResult(
            success=slug == BACKUP,
            error="temporary" if slug == PRIMARY else None,
            metadata={"retryable": True},
            usage=AgentUsage(
                agent="claude",
                input_tokens=12 if slug == PRIMARY else 6,
                output_tokens=0,
                cost_usd=0.006,
            ),
            terminal_submission_received=slug == BACKUP,
        )
    bounds = replace(
        resolve_run_bounds(settings=dispatch["settings"]),
        token_budget=10,
        token_budget_tolerance=0,
        cost_budget_usd=0.01 if kind == "cost" else 1.0,
    )
    tracker = offline_agent.BudgetTracker(bounds)
    monkeypatch.setattr(offline_agent, "BudgetTracker", lambda _bounds: tracker)
    result = await offline_agent.run_offline_agent_review(
        cwd=tmp_path,
        materialization=dispatch["materialization"],
        prompt="review",
        model=None,
        tmpdir=tmp_path,
        run_bounds=bounds,
    )
    assert result.success is (kind == "token")
    assert len(dispatch["models"]) == 2
    assert tracker.tokens_used == 18
    assert tracker.cost_used == pytest.approx(0.012)
    is_cost = kind == "cost"
    assert result.outcome is (RunOutcome.inconclusive if is_cost else RunOutcome.passed)
    assert ("cost budget" in (result.error or "").lower()) is is_cost
    assert tracker.over_target is True


async def test_offline_fallback_charge_is_not_reduced_by_the_failed_stream(
    dispatch: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A fallback attempt pays its whole usage; the failed attempt's stream is not its own."""
    from mergecraft.utils.run_bounds import resolve_run_bounds

    primary, backup = (
        offline_agent.resolve_model(slug=slug, respect_env_override=False)
        for slug in (PRIMARY, BACKUP)
    )
    dispatch["streams"][primary] = (120_000, 1.0)
    dispatch["results"][primary] = AgentResult(
        success=False,
        error="temporary",
        metadata={"retryable": True},
        usage=AgentUsage(agent="claude", input_tokens=120_000, output_tokens=0, cost_usd=1.0),
    )
    dispatch["results"][backup] = AgentResult(
        success=True,
        terminal_submission_received=True,
        usage=AgentUsage(agent="claude", input_tokens=100_000, output_tokens=0, cost_usd=0.9),
    )
    bounds = resolve_run_bounds(settings=dispatch["settings"])
    tracker = offline_agent.BudgetTracker(bounds)
    monkeypatch.setattr(offline_agent, "BudgetTracker", lambda _bounds: tracker)

    await offline_agent.run_offline_agent_review(
        cwd=tmp_path,
        materialization=dispatch["materialization"],
        prompt="review",
        model=None,
        tmpdir=tmp_path,
        run_bounds=bounds,
    )

    assert dispatch["models"] == [primary, backup]
    assert tracker.tokens_used == 220_000
    assert tracker.cost_used == pytest.approx(1.9)


async def test_offline_attempts_keep_the_nearest_instructions_under_a_tight_cap(
    dispatch: dict[str, Any], tmp_path: Path
) -> None:
    from tests.context.support import REPO_INSTRUCTIONS_HEADER, section_text

    config = tmp_path / ".mergecraft" / "config.yaml"
    config.parent.mkdir()
    config.write_text("review:\n  instructionBundleByteCap: 768\n", encoding="utf-8")
    dispatch["settings"] = RepoSettings.model_validate(
        {
            "models": [PRIMARY, BACKUP],
            "allow_fallback": True,
            "review": ReviewSettings(instructionBundleByteCap=768),
        }
    )
    dispatch["materialization"].path.write_text(
        "diff --git a/packages/z/src.py b/packages/z/src.py\n"
        "--- a/packages/z/src.py\n+++ b/packages/z/src.py\n@@ -1 +1 @@\n-old\n+new\n"
        "diff --git a/README.md b/README.md\n--- a/README.md\n+++ b/README.md\n"
        "@@ -1 +1 @@\n-old\n+new\n",
        encoding="utf-8",
    )
    unrelated = tmp_path / "packages" / "a" / "AGENTS.md"
    unrelated.parent.mkdir(parents=True)
    unrelated.write_text("UNRELATED_INSTRUCTION " + "filler " * 1000, encoding="utf-8")
    closest = tmp_path / "packages" / "z" / "AGENTS.md"
    closest.parent.mkdir()
    closest.write_text("NEAREST_PACKAGE_RULE", encoding="utf-8")
    (tmp_path / "AGENTS.md").write_text("ROOT_INSTRUCTION " + "filler " * 1000, encoding="utf-8")
    primary = offline_agent.resolve_model(slug=PRIMARY, respect_env_override=False)
    dispatch["results"][primary] = AgentResult(
        success=False, error="temporary provider failure", metadata={"retryable": True}
    )

    result = await run(dispatch, tmp_path)

    assert result.success, result.error
    assert len(dispatch["prompts"]) == 2
    prompts = dispatch["prompts"]
    assert prompts
    for prompt in prompts:
        section = section_text(prompt, REPO_INSTRUCTIONS_HEADER)
        assert "NEAREST_PACKAGE_RULE" in section


@pytest.mark.parametrize("script", sorted(CHAIN_SCRIPTS))
async def test_offline_accounts_for_the_scripted_chain_like_the_action(
    dispatch: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, script: str
) -> None:
    """#1586 — the Action's chain test, scripted the same way on the offline entry point."""
    from mergecraft.utils.run_bounds import resolve_run_bounds

    attempts = CHAIN_SCRIPTS[script]
    first, second = (
        offline_agent.resolve_model(slug=slug, respect_env_override=False)
        for slug in (PRIMARY, BACKUP)
    )
    assert first is not None
    assert second is not None
    models = (first, second)
    install_chain_rates(monkeypatch, models)
    # The fixture streams input tokens only.
    streamed_output = [attempt.output_tokens for attempt in attempts if attempt.streamed]
    assert streamed_output == [0]
    for model, attempt in zip(models, attempts, strict=True):
        dispatch["results"][model] = attempt.result()
        if attempt.streamed:
            dispatch["streams"][model] = (attempt.input_tokens, attempt.cost_usd)
    bounds = resolve_run_bounds(settings=dispatch["settings"])
    tracker = offline_agent.BudgetTracker(bounds)
    monkeypatch.setattr(offline_agent, "BudgetTracker", lambda _bounds: tracker)

    result = await offline_agent.run_offline_agent_review(
        cwd=tmp_path,
        materialization=dispatch["materialization"],
        prompt="review",
        model=None,
        tmpdir=tmp_path,
        run_bounds=bounds,
    )

    costs = [expected_cost(attempt, position=index) for index, attempt in enumerate(attempts)]
    assert dispatch["models"] == list(models)
    assert result.total_tokens == sum(attempt.tokens for attempt in attempts)
    assert result.cost_usd == pytest.approx(sum(costs))
    assert tracker.tokens_used == sum(attempt.tokens for attempt in attempts)
    assert tracker.cost_used == pytest.approx(sum(costs))
