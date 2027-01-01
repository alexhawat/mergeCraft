"""The stage table and the summaries the server sends (spec §4.3, §6.3)."""

from __future__ import annotations

from typing import Any

STAGE_IDS = ["event", "trust", "gates", "analyzers", "context", "verdict", "publish"]


def _stages() -> tuple[Any, ...]:
    from mergecraft.friend.stages import STAGES

    return STAGES


def _by_id() -> dict[str, Any]:
    return {stage.id: stage for stage in _stages()}


def _resolve(schema: dict[str, Any], path: str) -> dict[str, Any]:
    defs = schema.get("$defs", {})
    node = schema
    for part in path.split("."):
        if "$ref" in node:
            node = defs[node["$ref"].rsplit("/", 1)[-1]]
        node = node["properties"][part]
    if "$ref" in node:
        node = defs[node["$ref"].rsplit("/", 1)[-1]]
    return node


def test_stage_ids_and_order_unchanged() -> None:
    assert [stage.id for stage in _stages()] == STAGE_IDS


def test_every_key_is_a_settings_field_or_nested_field() -> None:
    from mergecraft.config.settings import RepoSettings

    schema = RepoSettings.model_json_schema(by_alias=True)
    unresolved = [
        (stage.id, key)
        for stage in _stages()
        for key in stage.keys
        if not isinstance(_resolve(schema, key), dict)
    ]
    assert unresolved == []


def test_event_and_context_are_not_editable() -> None:
    stages = _by_id()
    for stage_id in ("event", "context"):
        assert stages[stage_id].editable is False
        assert stages[stage_id].keys == ()


def test_trust_summary() -> None:
    from mergecraft.friend.stages import trust_summary

    assert (
        trust_summary({"trust": {"agentSandbox": "full", "selfReview": "analyzers"}})
        == "full: analyzers"
    )
    assert trust_summary({}) == "dispatch: off"


def test_gates_summary_follows_fast_path() -> None:
    from mergecraft.friend.stages import gates_summary

    assert gates_summary({"review": {"fastPath": {"enabled": True}}}) == "fast path on"
    assert gates_summary({"review": {"fastPath": {"enabled": False}}}) == "fast path off"
    assert gates_summary({}) == "fast path off"


def test_analyzers_summary_counts() -> None:
    from mergecraft.analyzers.registry import load_catalog
    from mergecraft.friend.stages import analyzers_summary

    total = len(load_catalog())
    disabled = analyzers_summary({"analyzers": {"enabled": False}})
    assert disabled == f"0 of {total} on"
    base = analyzers_summary({})
    assert base.endswith(f"of {total} on")
    default_on = next(
        manifest.id for manifest in load_catalog() if manifest.default_enabled is True
    )
    without_one = analyzers_summary({"analyzers": {"overrides": {default_on: {"enabled": False}}}})
    assert without_one == f"{int(base.split()[0]) - 1} of {total} on"
    # An explicit override wins over the global switch, as the registry decides.
    assert (
        analyzers_summary(
            {"analyzers": {"enabled": False, "overrides": {default_on: {"enabled": True}}}}
        )
        == f"1 of {total} on"
    )


def test_verdict_summary() -> None:
    from mergecraft.friend.stages import verdict_summary

    assert verdict_summary({"gates": {"terminal_verdict": "shadow"}}) == "diagnostics only"
    assert verdict_summary({}) == "blocks on findings"


def test_publish_summary_mentions_approve_when_enabled() -> None:
    from mergecraft.friend.stages import publish_summary

    assert publish_summary({}) == "comments + check"
    assert publish_summary({"prApproveEnabled": True}) == "comments + check + approve"


def test_summaries_are_at_most_28_characters() -> None:
    from mergecraft.friend.stages import summaries

    values = summaries(
        {
            "trust": {"agentSandbox": "merged-only", "selfReview": "analyzers"},
            "review": {"fastPath": {"enabled": True}},
            "analyzers": {"enabled": True},
            "gates": {"terminal_verdict": "shadow"},
            "prApproveEnabled": True,
        }
    )
    assert set(values) == set(STAGE_IDS)
    assert {stage_id: len(value) for stage_id, value in values.items() if len(value) > 28} == {}


def test_summary_of_an_invalid_document_does_not_raise() -> None:
    from mergecraft.friend.stages import summaries

    values = summaries(
        {"trust": 3, "review": "nope", "analyzers": "x", "gates": [], "prApproveEnabled": "yes"}
    )
    assert set(values) == set(STAGE_IDS)
    checked_values = list(values.values())
    assert checked_values
    assert all(isinstance(value, str) for value in checked_values)


def test_analyzer_library_matches_packaged_defaults_and_resets_only_enabled() -> None:
    from mergecraft.analyzers.registry import load_catalog
    from mergecraft.friend.hosted.effective import apply_stage_set
    from mergecraft.friend.stages import analyzers_summary, stage_schema

    entries = stage_schema("analyzers")["schema"]["properties"]["analyzers"]["x-analyzers"]
    assert {row["id"]: row["default"] for row in entries} == {
        tool.id: tool.default_enabled for tool in load_catalog()
    }
    overrides = {row["id"]: {"enabled": False} for row in entries}
    overrides["unknown"] = {"enabled": True}
    document = {"analyzers": {"enabled": False, "overrides": overrides}}
    path = "analyzers.overrides.antislop.enabled"
    changed = apply_stage_set(document, {"path": path, "value": True})
    assert analyzers_summary(changed) == f"1 of {len(entries)} on"
    reset = apply_stage_set(changed, {"path": path, "unset": True})
    assert analyzers_summary(reset) == f"0 of {len(entries)} on"
    assert reset["analyzers"]["overrides"] == {
        key: value for key, value in overrides.items() if key != "antislop"
    }


def test_analyzer_guidance_covers_the_bundled_registry() -> None:
    from mergecraft.analyzers.registry import load_catalog
    from mergecraft.friend.stages import stage_schema

    pinned = [
        "actionlint",
        "agentsec",
        "antislop",
        "ast-grep",
        "bandit",
        "basedpyright",
        "biome",
        "blinter",
        "brakeman",
        "buf",
        "bundler-audit",
        "cargo-audit",
        "cargo-deny",
        "checkmake",
        "checkov",
        "circleci",
        "clang-tidy",
        "clippy",
        "cppcheck",
        "detekt",
        "dotenv-linter",
        "ember-template-lint",
        "eslint",
        "flake8",
        "fortitude",
        "gherkin-lint",
        "golangci-lint",
        "govulncheck",
        "hadolint",
        "htmlhint",
        "infer",
        "jscpd",
        "knip",
        "languagetool",
        "luacheck",
        "markdownlint",
        "mypy",
        "oasdiff",
        "opengrep",
        "osv-scanner",
        "oxlint",
        "phpcs",
        "phpmd",
        "phpstan",
        "pmd",
        "presidio",
        "prisma-lint",
        "psscriptanalyzer",
        "pylint",
        "pyright",
        "regal",
        "rubocop",
        "ruff",
        "self-silencing",
        "semgrep",
        "shellcheck",
        "shopify-theme-check",
        "smarty-lint",
        "sqlfluff",
        "squawk",
        "stylelint",
        "swiftlint",
        "tflint",
        "trivy",
        "trufflehog",
        "tsc",
        "typos",
        "vulture",
        "yamllint",
        "zizmor",
    ]
    entries = stage_schema("analyzers")["schema"]["properties"]["analyzers"]["x-analyzers"]
    assert len(entries) == len(pinned) == 70
    assert sorted(row["id"] for row in entries) == sorted(pinned)
    missing = [
        (row["id"], key)
        for row in entries
        for key in ("purpose", "example", "remedy")
        if not row.get(key, "").strip() or "→" in row[key]
    ]
    assert not missing
    assert {row["id"]: row["severity"] for row in entries} == {
        t.id: next((f"{k} → {v}" for k, v in t.severity_map.items()), None) for t in load_catalog()
    }
