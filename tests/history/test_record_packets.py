"""Category, severity and rule come from a matching evidence packet or stay empty."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest
from loguru import logger

from tests.history.support import (
    DEFERRED_FP,
    FIRST_HEAD,
    HEAD,
    OTHER_HEAD,
    REPOSITORY,
    RETRY_FP,
    FakeHistoryScm,
    history_module,
    read_record,
    write_packet,
)

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

pytestmark = pytest.mark.xfail(reason="pending: evidence packet fields", strict=False)


@pytest.fixture
def warnings() -> Iterator[list[str]]:
    """Collect warning messages logged during the test."""
    seen: list[str] = []
    handle = logger.add(lambda message: seen.append(str(message)), level="WARNING")
    yield seen
    logger.remove(handle)


async def _record(scm: FakeHistoryScm, directory: Path) -> Any:
    packets = history_module("sources").load_packets(directory, repository=REPOSITORY)
    return await read_record(scm, packets=packets)


def _labels(record: Any, fingerprint: str) -> tuple[str | None, str | None, str | None]:
    [finding] = [item for item in record.findings if item.fingerprint == fingerprint]
    return finding.category, finding.severity, finding.rule_id


@pytest.mark.parametrize("head", [HEAD, FIRST_HEAD])
async def test_packet_fills_category_severity_rule(
    scm: FakeHistoryScm, tmp_path: Path, head: str
) -> None:
    path = write_packet(tmp_path, head=head)
    record = await _record(scm, tmp_path)
    assert _labels(record, RETRY_FP) == ("Stability & Availability", "Major", "agent:retry")
    assert _labels(record, DEFERRED_FP) == (None, None, None)
    [reference] = record.packets
    assert (reference.reviewed_head_sha, reference.decision) == (head, "failure")
    assert reference.source == path.name


async def test_packet_of_the_later_round_wins(scm: FakeHistoryScm, tmp_path: Path) -> None:
    first = write_packet(tmp_path, head=FIRST_HEAD, name="z-first-merge-evidence-packet.json")
    first.write_text(first.read_text(encoding="utf-8").replace('"Major"', '"Trivial"'))
    write_packet(tmp_path, head=HEAD, name="a-second-merge-evidence-packet.json")
    record = await _record(scm, tmp_path)
    assert _labels(record, RETRY_FP)[1] == "Major"
    assert [item.reviewed_head_sha for item in record.packets] == [FIRST_HEAD, HEAD]


@pytest.mark.parametrize(
    "mismatch",
    [{"head": OTHER_HEAD}, {"change_id": f"{REPOSITORY}#8"}, {"change_id": "other/repo#7"}],
)
async def test_packet_for_other_head_is_ignored(
    scm: FakeHistoryScm, tmp_path: Path, mismatch: dict[str, str]
) -> None:
    write_packet(tmp_path, **mismatch)
    record = await _record(scm, tmp_path)
    assert _labels(record, RETRY_FP) == (None, None, None)
    assert record.packets == []


async def test_invalid_packet_is_skipped_with_warning(
    scm: FakeHistoryScm, tmp_path: Path, warnings: list[str]
) -> None:
    write_packet(tmp_path)
    broken = tmp_path / "broken-merge-evidence-packet.json"
    broken.write_text('{"schema_version": "1.25.0", "note": "do not print me"}', encoding="utf-8")
    (tmp_path / "text-merge-evidence-packet.json").write_text("not json", encoding="utf-8")
    (tmp_path / "unrelated.json").write_text("not json", encoding="utf-8")
    record = await _record(scm, tmp_path)
    assert _labels(record, RETRY_FP)[1] == "Major"
    assert len(record.packets) == 1
    text = "\n".join(warnings)
    assert broken.name in text
    assert "text-merge-evidence-packet.json" in text
    assert "do not print me" not in text
    assert "unrelated.json" not in text


async def test_no_packet_leaves_category_null(scm: FakeHistoryScm) -> None:
    record = await read_record(scm)
    assert _labels(record, RETRY_FP) == (None, None, None)
    assert record.packets == []
