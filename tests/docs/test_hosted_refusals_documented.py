"""The hosted client's refusals stay named in THREAT-MODEL.md and docs/friend.md (§X13).

Each outbound-client refusal has a hosted-editor row naming an enforcing
``module:function`` and a test that exists; each "What the hosted process never
does" bullet in docs/friend.md is covered by such a row; every client constant
that bounds a call and the redirect/proxy settings are named by a row whose test
exists.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
THREAT_MODEL = REPO_ROOT / "docs" / "THREAT-MODEL.md"
FRIEND_DOC = REPO_ROOT / "docs" / "friend.md"

_TEST_TOKEN = re.compile(r"`([^`]+)`")


def _hosted_rows() -> list[dict[str, str]]:
    text = THREAT_MODEL.read_text(encoding="utf-8")
    start = text.index("## Hosted editor")
    end = text.find("\n## ", start + 1)
    section = text[start:] if end == -1 else text[start:end]
    rows: list[dict[str, str]] = []
    for line in section.splitlines():
        if not line.startswith("|"):
            continue
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if len(cells) < 4 or cells[0].lower() == "threat":
            continue
        if set(cells[0]) <= set("-: "):
            continue
        rows.append(
            {
                "threat": cells[0],
                "control": cells[1],
                "where": cells[2],
                "test": cells[3],
                "text": line,
            }
        )
    return rows


def _test_refs(cell: str) -> list[tuple[str, str | None]]:
    """Return every (test path, function) pair named in one Test cell."""
    refs: list[tuple[str, str | None]] = []
    last_path: str | None = None
    for token in _TEST_TOKEN.findall(cell):
        token = token.strip()
        if token.startswith("::"):
            if last_path is None:
                continue
            names = [part for part in token[2:].split("::") if part]
            refs.extend((last_path, name) for name in names)
            continue
        if not token.startswith("tests/"):
            continue
        parts = token.split("::")
        path = parts[0]
        last_path = path
        names = [part for part in parts[1:] if part]
        if names:
            refs.extend((path, name) for name in names)
        else:
            refs.append((path, None))
    return refs


def _missing_refs(cell: str) -> list[str]:
    missing: list[str] = []
    for path, name in _test_refs(cell):
        test_file = REPO_ROOT / path
        if not test_file.is_file():
            missing.append(path)
            continue
        if name is not None and f"def {name}(" not in test_file.read_text(encoding="utf-8"):
            missing.append(f"{path}::{name}")
    return missing


def _rows_naming(*needles: str) -> list[dict[str, str]]:
    return [
        row
        for row in _hosted_rows()
        if all(needle.lower() in row["text"].lower() for needle in needles)
    ]


def _rows_with_existing_test(*needles: str) -> list[dict[str, str]]:
    return [
        row
        for row in _rows_naming(*needles)
        if _test_refs(row["test"]) and not _missing_refs(row["test"])
    ]


def test_every_hosted_row_names_an_existing_test() -> None:
    """Characterisation: every hosted-editor row keeps pointing at a real test."""
    rows = _hosted_rows()
    assert rows
    unreferenced = [row["threat"] for row in rows if not _test_refs(row["test"])]
    missing = {
        row["threat"]: _missing_refs(row["test"]) for row in rows if _missing_refs(row["test"])
    }
    assert unreferenced == []
    assert missing == {}


REQUIRED_REFUSALS: list[tuple[str, tuple[str, ...]]] = [
    ("--my-ci scheme and loopback rule", ("--my-ci", "loopback")),
    ("redirect refusal", ("redirect",)),
    ("proxy variables ignored", ("proxy",)),
    ("answer size cap", ("MAX_ANSWER_BYTES",)),
    ("ten second timeout", ("TIMEOUT_SECONDS",)),
    ("--my-ci refused with --hosted", ("--my-ci", "--hosted")),
]


@pytest.mark.xfail(reason="green after W5", strict=True)
def test_every_hosted_client_refusal_has_a_row_with_an_existing_test() -> None:
    """D12: each outbound-client refusal is named by a row whose test exists."""
    missing = [
        description
        for description, needles in REQUIRED_REFUSALS
        if not _rows_with_existing_test(*needles)
    ]
    assert missing == []


@pytest.mark.xfail(reason="green after W5", strict=True)
def test_hosted_client_bounds_and_settings_are_named_by_rows() -> None:
    """D13: the call-bounding constants and the two httpx settings are named by rows."""
    from mergecraft.friend.hosted import client as my_ci_client

    assert my_ci_client.MAX_ANSWER_BYTES == 2 * 1024 * 1024
    assert my_ci_client.TIMEOUT_SECONDS == 10.0
    missing = [
        name
        for name in ("MAX_ANSWER_BYTES", "TIMEOUT_SECONDS", "follow_redirects", "trust_env")
        if not _rows_with_existing_test(name)
    ]
    assert missing == []


def _friend_bullets() -> list[str]:
    text = FRIEND_DOC.read_text(encoding="utf-8")
    marker = "What the hosted process never does:"
    start = text.index(marker)
    bullets: list[str] = []
    for line in text[start + len(marker) :].splitlines():
        stripped = line.strip()
        if stripped.startswith("- "):
            bullets.append(stripped[2:].strip())
        elif bullets and not stripped:
            break
    return bullets


def _bullet_needles(bullet: str) -> tuple[str, ...]:
    lowered = bullet.lower()
    if "tcp listener" in lowered:
        return ("tcp listener", "socket")
    if "subprocess" in lowered:
        return ("subprocess", "credential")
    if "between requests" in lowered:
        return ("repository", "temporary directory")
    if "host's token" in lowered:
        return ("token-file", "memory")
    if "bearer token" in lowered:
        return ("bearer token", "json")
    return ()


@pytest.mark.xfail(reason="green after W5", strict=True)
def test_docs_friend_never_bullets_are_named_by_rows_with_existing_tests() -> None:
    """D13: each 'What the hosted process never does' bullet has a backed row."""
    bullets = _friend_bullets()
    assert len(bullets) == 5, bullets
    uncovered: list[str] = []
    for bullet in bullets:
        needles = _bullet_needles(bullet)
        if not needles:
            uncovered.append(f"unmapped bullet: {bullet}")
            continue
        if not _rows_with_existing_test(*needles):
            uncovered.append(bullet)
    assert uncovered == []
