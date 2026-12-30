"""No credential-shaped text survives into a record."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from tests.history.support import (
    PLANTED_SECRET,
    RETRY_FP,
    FakeHistoryScm,
    FakePull,
    comment,
    history_module,
    read_record,
    thread,
)

pytestmark = pytest.mark.xfail(reason="pending: history record builder", strict=False)


def _leaky_repository() -> FakeHistoryScm:
    marker = f"<!-- mergecraft-finding:v1:{RETRY_FP} -->"
    return FakeHistoryScm(
        [
            FakePull(
                7,
                title=f"Rotate {PLANTED_SECRET}",
                base_ref=f"leak/{PLANTED_SECRET}",
                threads=[
                    thread(
                        comment(
                            f"Hardcoded token {PLANTED_SECRET} here.\n{marker}",
                            path=f"src/{PLANTED_SECRET}/app.py",
                        ),
                        comment(f"It was {PLANTED_SECRET}, rotated.", login="octo-dev"),
                    )
                ],
            )
        ]
    )


async def test_credential_shaped_text_is_redacted_in_record() -> None:
    record = await read_record(_leaky_repository())
    assert PLANTED_SECRET not in record.model_dump_json()
    [finding] = record.findings
    assert finding.text.startswith("Hardcoded token <redacted>")
    assert finding.replies[0].text.startswith("It was <redacted>")
    assert record.pull_request.title == "Rotate <redacted>"
    assert finding.path == "src/<redacted>/app.py"


async def test_secret_crossing_the_length_limit_is_redacted_first() -> None:
    """Cutting before redacting would leave a prefix no rule recognizes."""
    padding = "word " * 397
    marker = f"<!-- mergecraft-finding:v1:{RETRY_FP} -->"
    body = f"{padding}{PLANTED_SECRET}\n{marker}"
    pull = FakePull(7, threads=[thread(comment(body))])
    [finding] = (await read_record(FakeHistoryScm([pull]))).findings
    assert PLANTED_SECRET[:12] not in finding.text


async def test_model_redacts_text_the_builder_never_saw() -> None:
    """A record read back from a file passes the same redactor."""
    record = await read_record(_leaky_repository())
    payload = record.model_dump(mode="json")
    payload["pull_request"]["title"] = f"Again {PLANTED_SECRET}"
    loaded = history_module("record").HistoryRecord.model_validate(payload)
    assert loaded.pull_request.title == "Again <redacted>"


async def test_validation_error_does_not_echo_the_value() -> None:
    record = await read_record(_leaky_repository())
    payload = record.model_dump(mode="json")
    payload["findings"][0]["fingerprint"] = PLANTED_SECRET
    with pytest.raises(ValidationError, match="fingerprint") as caught:
        history_module("record").HistoryRecord.model_validate(payload)
    assert PLANTED_SECRET not in str(caught.value)


async def test_ordinary_paths_stay_searchable() -> None:
    """Whole-path entropy would blank names such as ``docs/assets/README.md``."""
    marker = f"<!-- mergecraft-finding:v1:{RETRY_FP} -->"
    pull = FakePull(7, threads=[thread(comment(f"Stale.\n{marker}", path="docs/assets/README.md"))])
    [finding] = (await read_record(FakeHistoryScm([pull]))).findings
    assert finding.path == "docs/assets/README.md"


async def test_text_cleaning_is_stable() -> None:
    """Cleaning a stored text again changes nothing, so a reloaded record is equal."""
    clean = history_module("record").clean_text
    for text in (
        f"https://user:pa55w0rd@example.com/{PLANTED_SECRET}",
        f'["--token", "{PLANTED_SECRET}"]',
        "lone surrogate \ud800 and nul \x00",
        "word " * 900 + PLANTED_SECRET,
    ):
        once = clean(text, limit=2_000)
        assert clean(once, limit=2_000) == once
        once.encode("utf-8")
