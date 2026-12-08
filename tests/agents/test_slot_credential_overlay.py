"""The attempt overlay: one writer, restored on every exit path (D4).

Every test here is RED on the base and green after W3. The overlay is the only
code that writes a provider's target variable; it hides a provider's competing
credentials for the length of one attempt and restores all of them afterwards,
on success, on an exception and on task cancellation. The per-target lock is
shared by attempts that target the same variable and not by different ones.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
import yaml
from tests.cli.support_agent_roster import write_config

from mergecraft.config.settings import RepoSettings, load_repo_settings

A = "anthropic/claude-sonnet"
B = "openai/gpt-5.3-codex"
SOURCE = "REVIEW_KEY_0"
OTHER_SOURCE = "REVIEW_KEY_1"
VALUE = "slot-key-0-DO-NOT-LEAK"
OTHER_VALUE = "slot-key-1-DO-NOT-LEAK"


def _settings() -> RepoSettings:
    return RepoSettings.model_validate({"models": [A]})


def _registry(tmp_path: Path, config: dict[str, object]) -> object:
    from mergecraft.agents.registry import load_registry

    write_config(tmp_path, yaml.safe_dump(config))
    settings = load_repo_settings(root=tmp_path, load_learnings_files=False)
    return load_registry(settings=settings, repo_root=tmp_path)


def _bound_config(second_slug: str) -> dict[str, object]:
    return {
        "models": [A, B],
        "agents": {
            "reviewer": {
                "role": "reviewer",
                "modelChain": [A],
                "credentialEnv": [SOURCE],
            },
            "reviewer2": {
                "role": "reviewer",
                "modelChain": [second_slug],
                "credentialEnv": [OTHER_SOURCE],
            },
        },
    }


@pytest.mark.xfail(reason="green after W3: the overlay writes and restores the target", strict=True)
def test_target_is_set_inside_and_the_previous_value_restored(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The target carries the slot value for the attempt and the ambient value after."""
    from mergecraft.agents.resolution.credentials import SlotBinding, slot_credential, slot_target

    settings = _settings()
    slot = SlotBinding(slug=A, source=SOURCE)
    target = slot_target(A, settings)
    monkeypatch.setenv(SOURCE, VALUE)
    monkeypatch.setenv(target, "ambient-provider-key")

    with slot_credential(slot, settings):
        import os

        assert os.environ[target] == VALUE

    import os

    assert os.environ[target] == "ambient-provider-key"


@pytest.mark.xfail(reason="green after W3: the overlay restores a previous absence", strict=True)
def test_previous_absence_is_restored_after_the_attempt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A target that was absent before the attempt is absent afterwards."""
    import os

    from mergecraft.agents.resolution.credentials import SlotBinding, slot_credential, slot_target

    settings = _settings()
    target = slot_target(A, settings)
    monkeypatch.setenv(SOURCE, VALUE)
    monkeypatch.delenv(target, raising=False)

    with slot_credential(SlotBinding(slug=A, source=SOURCE), settings):
        assert os.environ[target] == VALUE

    assert target not in os.environ


@pytest.mark.xfail(reason="green after W3: competing provider credentials are hidden", strict=True)
def test_alternative_credential_names_are_hidden_inside_and_restored(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Every other credential name the provider consults is removed for the attempt."""
    import os

    from mergecraft.agents.resolution.credentials import SlotBinding, slot_credential

    settings = _settings()
    monkeypatch.setenv(SOURCE, VALUE)
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "ambient-oauth-token")

    with slot_credential(SlotBinding(slug=A, source=SOURCE), settings):
        assert "CLAUDE_CODE_OAUTH_TOKEN" not in os.environ

    assert os.environ["CLAUDE_CODE_OAUTH_TOKEN"] == "ambient-oauth-token"


@pytest.mark.xfail(reason="green after W3: the overlay restores on an exception", strict=True)
def test_restore_on_an_exception(monkeypatch: pytest.MonkeyPatch) -> None:
    """An exception inside the attempt must not leave the target behind."""
    import os

    from mergecraft.agents.resolution.credentials import SlotBinding, slot_credential, slot_target

    settings = _settings()
    target = slot_target(A, settings)
    monkeypatch.setenv(SOURCE, VALUE)
    monkeypatch.setenv(target, "ambient-provider-key")

    def _enter_and_fail() -> None:
        with slot_credential(SlotBinding(slug=A, source=SOURCE), settings):
            assert os.environ[target] == VALUE
            raise RuntimeError("scripted inside-attempt failure")

    with pytest.raises(RuntimeError):
        _enter_and_fail()

    assert os.environ[target] == "ambient-provider-key"


@pytest.mark.xfail(reason="green after W3: the overlay restores on cancellation", strict=True)
def test_restore_on_task_cancellation(monkeypatch: pytest.MonkeyPatch) -> None:
    """Cancelling the task inside the attempt must restore the target."""
    import os

    from mergecraft.agents.resolution.credentials import SlotBinding, slot_credential, slot_target

    settings = _settings()
    target = slot_target(A, settings)
    monkeypatch.setenv(SOURCE, VALUE)
    monkeypatch.setenv(target, "ambient-provider-key")

    async def scenario() -> None:
        started = asyncio.Event()

        async def worker() -> None:
            with slot_credential(SlotBinding(slug=A, source=SOURCE), settings):
                started.set()
                await asyncio.Event().wait()

        task = asyncio.create_task(worker())
        await started.wait()
        assert os.environ[target] == VALUE
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(scenario())
    assert os.environ[target] == "ambient-provider-key"


@pytest.mark.xfail(reason="green after W3: attempts on one target serialize", strict=True)
def test_two_attempts_on_one_target_never_overlap(tmp_path: Path) -> None:
    """One shared lock per target serializes two attempts that share it."""
    from mergecraft.agents.resolution.credentials import slot_locks_for_registry

    locks = slot_locks_for_registry(_registry(tmp_path, _bound_config(A)))

    assert list(locks) == ["ANTHROPIC_API_KEY"]
    lock = locks["ANTHROPIC_API_KEY"]
    order: list[str] = []

    async def hold() -> None:
        async with lock:
            order.append("start")
            await asyncio.sleep(0)
            order.append("end")

    async def scenario() -> None:
        await asyncio.gather(hold(), hold())

    asyncio.run(scenario())
    assert order == ["start", "end", "start", "end"], "attempts on one target overlapped"


@pytest.mark.xfail(
    reason="green after W3: attempts on different targets run concurrently", strict=True
)
def test_two_attempts_on_different_targets_do_not_serialize(tmp_path: Path) -> None:
    """Two different targets get two locks, so their attempts may overlap."""
    from mergecraft.agents.resolution.credentials import slot_locks_for_registry

    locks = slot_locks_for_registry(_registry(tmp_path, _bound_config(B)))
    assert set(locks) == {"ANTHROPIC_API_KEY", "OPENAI_API_KEY"}
    lock_a = locks["ANTHROPIC_API_KEY"]
    lock_b = locks["OPENAI_API_KEY"]
    assert lock_a is not lock_b

    both_started = asyncio.Event()
    entered = 0

    async def hold(lock: asyncio.Lock) -> None:
        nonlocal entered
        async with lock:
            entered += 1
            if entered == 2:
                both_started.set()
            await asyncio.wait_for(both_started.wait(), timeout=1.0)

    async def scenario() -> None:
        await asyncio.gather(hold(lock_a), hold(lock_b))

    asyncio.run(scenario())
    assert entered == 2, "different targets were serialized"


@pytest.mark.xfail(reason="green after W3: an unbound registry creates no lock", strict=True)
def test_no_lock_exists_for_a_registry_with_no_bound_reviewer(tmp_path: Path) -> None:
    """A run with no bound reviewer creates no lock at all."""
    from mergecraft.agents.resolution.credentials import slot_locks_for_registry

    registry = _registry(
        tmp_path,
        {
            "models": [A],
            "agents": {
                "reviewer": {"role": "reviewer", "modelChain": [A]},
                "reviewer2": {"role": "reviewer", "modelChain": [A]},
            },
        },
    )
    assert slot_locks_for_registry(registry) == {}
