"""Contract for ``review.precedent``: off by default, shadow at most, base side only."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest
from pydantic import ValidationError

from mergecraft.analyzers.settings_pin import repo_settings_from_text
from mergecraft.config.settings import RepoSettings, ReviewSettings
from tests.history.precedent_support import base_config_scm, module, precedent_run

if TYPE_CHECKING:
    from pathlib import Path


def _precedent(**values: Any) -> dict[str, Any]:
    assert "precedent" in ReviewSettings.model_fields, "review.precedent does not exist"
    review = RepoSettings.model_validate({"review": {"precedent": values}}).review
    dumped = review.model_dump(by_alias=True)
    assert "precedent" in dumped
    found = dumped["precedent"]
    assert isinstance(found, dict)
    return found


def test_default_is_off() -> None:
    dumped = RepoSettings().review.model_dump(by_alias=True)
    assert dumped.get("precedent") == {"mode": "off", "limit": 3}


@pytest.mark.parametrize("mode", ["off", "shadow"])
def test_only_off_and_shadow_validate(mode: str) -> None:
    assert "precedent" in ReviewSettings.model_fields, "review.precedent does not exist"
    text = f"review:\n  precedent:\n    mode: {mode}\n"
    dumped = repo_settings_from_text(text).review.model_dump(by_alias=True)
    assert dumped.get("precedent") == {"mode": mode, "limit": 3}


@pytest.mark.parametrize("mode", ["advisory", "on", "Shadow", "", True])
def test_advisory_is_rejected_with_named_key(mode: object) -> None:
    assert _precedent(mode="shadow")["mode"] == "shadow"
    with pytest.raises(ValidationError) as caught:
        _precedent(mode=mode)
    assert [error["loc"] for error in caught.value.errors()] == [("review", "precedent", "mode")]


def test_limit_bounds() -> None:
    assert [_precedent(limit=limit)["limit"] for limit in (1, 10)] == [1, 10]
    for limit in (0, 11, True, "3"):
        with pytest.raises(ValidationError) as caught:
            _precedent(limit=limit)
        assert caught.value.errors()[0]["loc"] == ("review", "precedent", "limit")


def test_unknown_key_is_rejected() -> None:
    assert _precedent()["mode"] == "off"
    with pytest.raises(ValidationError):
        _precedent(enabled=True)


@pytest.mark.parametrize(("base", "head", "written"), [("off", "shadow", 0), ("shadow", "off", 1)])
async def test_mode_in_pull_request_head_config_is_ignored(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, base: str, head: str, written: int
) -> None:
    """On an event that checks out the head, the base commit's config decides."""
    record_precedent_shadow = module("mergecraft.action.review_precedent").record_precedent_shadow
    run = precedent_run(tmp_path, monkeypatch, mode=head, operator_owned=False)
    assert run.tool_context is not None
    run.tool_context.scm = base_config_scm(f"review:\n  precedent:\n    mode: {base}\n")
    await record_precedent_shadow(run)
    found = list((tmp_path / "runner-temp" / "mergecraft").glob("precedent-shadow.json"))
    assert len(found) == written


async def test_unreadable_base_config_means_off(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    record_precedent_shadow = module("mergecraft.action.review_precedent").record_precedent_shadow
    run = precedent_run(tmp_path, monkeypatch, mode="shadow", operator_owned=False)
    assert run.tool_context is not None
    run.tool_context.scm = base_config_scm("review: [not, a, mapping]\n")
    await record_precedent_shadow(run)
    assert list((tmp_path / "runner-temp").rglob("precedent-shadow.json")) == []
