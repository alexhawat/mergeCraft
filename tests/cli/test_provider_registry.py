"""RED unit tests for provider registry helpers (#477 / BA).

Pins index allocation, built-in harness defaults, and registry module contracts
that back ``mergecraft provider`` verbs.
"""

from __future__ import annotations

import pytest
from tests.cli.support_provider_registry import (
    BUILTIN_HARNESS_DEFAULTS,
    import_provider_registry,
)

from mergecraft.utils import agent_resolve as ar


@pytest.mark.parametrize(
    ("label", "expected_harness"),
    sorted(BUILTIN_HARNESS_DEFAULTS.items()),
)
def test_builtin_harness_defaults_match_agent_resolve_table(
    label: str,
    expected_harness: str,
) -> None:
    registry = import_provider_registry()
    defaults = getattr(registry, "BUILTIN_HARNESS_DEFAULTS", None)
    if defaults is None:
        pytest.fail("provider_registry.BUILTIN_HARNESS_DEFAULTS is not defined")
    assert defaults[label] == expected_harness
    assert ar._harness_supports_provider(expected_harness, label)


def test_allocate_env_index_returns_max_plus_one() -> None:
    registry = import_provider_registry()
    allocate = getattr(registry, "allocate_env_index", None)
    if allocate is None:
        pytest.fail("provider_registry.allocate_env_index is not implemented")

    assert allocate([{"envIndex": 1}, {"envIndex": 3}]) == 4
    assert allocate([{"envIndex": 7}]) == 8
    assert allocate([]) == 1


def test_allocate_env_index_never_reuses_gaps() -> None:
    registry = import_provider_registry()
    allocate = getattr(registry, "allocate_env_index", None)
    if allocate is None:
        pytest.fail("provider_registry.allocate_env_index is not implemented")

    # Gap at 2 must not be recycled — always max + 1.
    assert allocate([{"envIndex": 1}, {"envIndex": 5}]) == 6


def test_allocate_env_index_stays_above_freed_and_occupied_indices() -> None:
    registry = import_provider_registry()

    assert registry.allocate_env_index([], high_water=3) == 4
    assert registry.allocate_env_index([{"envIndex": 1}], high_water=2) == 3
    assert registry.allocate_env_index([{"envIndex": 5}], high_water=2) == 6
    assert registry.allocate_env_index([{"envIndex": 1}], occupied={1, 4}) == 5


def test_harness_support_predicate_agrees_with_agent_resolve() -> None:
    registry = import_provider_registry()
    supports = getattr(registry, "harness_supports_provider", None)
    if supports is None:
        pytest.fail("provider_registry.harness_supports_provider is not implemented")
    assert supports is ar._harness_supports_provider
    expected = {
        "opencode": {"openai", "anthropic"},
        "codex": {"openai"},
        "claude": {"anthropic"},
        "gemini": {"google"},
        "cursor": {"cursor"},
    }
    labels = [*("openai", "anthropic", "google", "cursor", "openrouter")]
    entries = list(expected.items())
    assert entries
    for harness, supported in entries:
        assert labels
        for label in labels:
            assert supports(harness, label) is (label in supported), (harness, label)


def test_list_supported_harnesses_is_generated_from_code() -> None:
    registry = import_provider_registry()
    list_fn = getattr(registry, "list_supported_harnesses", None)
    if list_fn is None:
        pytest.fail("provider_registry.list_supported_harnesses is not implemented")

    names = {row[0] if isinstance(row, (tuple, list)) else row.name for row in list_fn()}
    assert names == {"agents-sdk", "opencode", "codex", "claude", "gemini", "cursor"}


def test_sdk_provider_collects_an_api_key() -> None:
    from mergecraft.cli.provider_cmd import AUTH_KIND_API_KEY, _entry_auth_kind

    assert _entry_auth_kind({"label": "openai", "harness": "agents-sdk"}) == AUTH_KIND_API_KEY
