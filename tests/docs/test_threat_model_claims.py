"""THREAT-MODEL.md names a real enforcing function and a real test per control (W2.3-5).

The controls table in ``docs/THREAT-MODEL.md`` lists ``module:function`` references
and test paths. A reference that does not resolve, a function that is never called
from product code, or a test that does not exist is a claim the code does not back.
Functions the document says are *not* controls must stay uncalled, so the document
cannot drift back to presenting them as gates.
"""

from __future__ import annotations

import importlib
import ipaddress
import re

import pytest

from mergecraft.security.egress import _blocked_address
from tests.ci.workflow_support import REPO_ROOT

_DOC = REPO_ROOT / "docs" / "THREAT-MODEL.md"
_FUNC = re.compile(r"`(mergecraft(?:\.[a-z_]+)+):([A-Za-z_]+)`")
_TEST = re.compile(r"`(tests/[\w/]+\.py)(?:::(\w+))?`")
_IP_LITERAL = re.compile(r"`([0-9A-Fa-f:.]+(?:/\d{1,3})?)`")
_NOT_CONTROLS = (
    "allow_egress",
    "dependency_vulnerability_gate",
    "container_image_vulnerability_gate",
)
_REFUSAL_REPRESENTATIVES: dict[str, str] = {
    "loopback": "127.0.0.1",
    "ipv6": "::1",
    "link-local": "169.254.169.254",
    "private": "10.0.0.1",
    "reserved": "198.18.0.1",
    "multicast": "224.0.0.1",
}


def _document() -> str:
    return _DOC.read_text(encoding="utf-8")


def _section(heading: str) -> str:
    text = _document()
    assert heading in text, f"docs/THREAT-MODEL.md has no {heading!r} section"
    start = text.index(heading)
    end = text.find("\n## ", start + 1)
    return text[start:] if end == -1 else text[start:end]


def _addresses(text: str) -> list[tuple[str, ipaddress.IPv4Address | ipaddress.IPv6Address]]:
    """Return each backticked IP literal or CIDR in *text* with its address."""
    found: list[tuple[str, ipaddress.IPv4Address | ipaddress.IPv6Address]] = []
    for token in _IP_LITERAL.findall(text):
        try:
            if "/" in token:
                found.append((token, ipaddress.ip_network(token, strict=False).network_address))
            else:
                found.append((token, ipaddress.ip_address(token)))
        except ValueError:
            continue
    return found


def _controls_table() -> str:
    text = _DOC.read_text(encoding="utf-8")
    start = text.index("## What is enforced, and where")
    end = text.index("\n## ", start + 1)
    return text[start:end]


def _product_source() -> dict[str, str]:
    return {
        str(path.relative_to(REPO_ROOT)): path.read_text(encoding="utf-8")
        for path in (REPO_ROOT / "src").rglob("*.py")
    }


def test_enforcing_functions_resolve() -> None:
    refs = _FUNC.findall(_controls_table())
    assert refs, "controls table names no enforcing functions"
    for module_name, func in refs:
        module = importlib.import_module(module_name)
        assert callable(getattr(module, func, None)), f"{module_name}:{func} does not exist"


def test_enforcing_functions_have_a_product_caller() -> None:
    source = _product_source()
    controls = set(_FUNC.findall(_controls_table()))
    assert controls
    for module_name, func in controls:
        defining = f"src/{module_name.replace('.', '/')}.py"
        callers = [
            path
            for path, text in source.items()
            if path != defining and re.search(rf"\b{re.escape(func)}\b", text)
        ]
        within = len(re.findall(rf"\b{re.escape(func)}\(", source.get(defining, ""))) > 1
        sites = len(callers) + int(within)
        assert sites > 0, f"{module_name}:{func} is named as a control but never called"


def test_named_tests_exist() -> None:
    refs = _TEST.findall(_controls_table())
    assert refs, "controls table names no tests"
    for path, _name in refs:
        test_file = REPO_ROOT / path
        assert test_file.is_file(), f"{path} does not exist"
        assert test_file.stat().st_size > 0
    named = [(path, name) for path, name in refs if name]
    assert named
    for path, name in named:
        assert f"def {name}(" in (REPO_ROOT / path).read_text(encoding="utf-8"), f"{path}::{name}"


def test_documented_non_controls_stay_uncalled_by_product_code() -> None:
    """If one of these gains a caller, the document must be updated to say so."""
    source = _product_source()
    doc = _DOC.read_text(encoding="utf-8")
    not_controls = list(_NOT_CONTROLS)
    assert not_controls
    for func in not_controls:
        assert func in doc, f"THREAT-MODEL.md no longer mentions {func}"
        callers = [
            path
            for path, text in source.items()
            if re.search(rf"\b{func}\(", text) and "def " + func not in text
        ]
        assert not callers, f"{func} is now called from {callers}; update THREAT-MODEL.md"


def test_known_gaps_are_still_gaps() -> None:
    """Every address the Known gaps table names must still pass the SSRF guard."""
    section = _section("## Known gaps")
    table = "\n".join(line for line in section.split("\n") if line.startswith("|"))
    addresses = _addresses(table)
    assert addresses, "the Known gaps table must name at least one probe address"
    now_refused = [token for token, address in addresses if _blocked_address(address) is not None]
    assert not now_refused, (
        "the SSRF guard now refuses a documented gap — remove that row from "
        f"docs/THREAT-MODEL.md Known gaps: {sorted(set(now_refused))}"
    )


@pytest.mark.parametrize("address", ["64:ff9b::7f00:1", "::ffff:127.0.0.1"])
def test_embedded_loopback_addresses_are_refused(address: str) -> None:
    """The Known-gaps NAT64 and IPv4-mapped note is true: both forms are refused."""
    assert _blocked_address(ipaddress.ip_address(address)) is not None


def test_known_gaps_embedded_loopback_note_is_backed() -> None:
    """Every address the Known-gaps prose calls refused is refused by the guard."""
    section = _section("## Known gaps")
    prose = "\n".join(line for line in section.split("\n") if not line.startswith("|"))
    addresses = dict(_addresses(prose))
    assert {"64:ff9b::7f00:1", "::ffff:127.0.0.1"} <= set(addresses)
    passing = [token for token, address in addresses.items() if _blocked_address(address) is None]
    assert not passing, f"Known gaps calls these refused but they pass: {passing}"


def test_documented_refusals_are_refused() -> None:
    """A representative of each class the SSRF section says is refused must be."""
    section = _section("## SSRF on external retrieval")
    lowered = section.lower()
    problems: list[str] = []
    for label, address in _REFUSAL_REPRESENTATIVES.items():
        if label not in lowered:
            problems.append(f"the SSRF section does not name the {label!r} class it refuses")
        if _blocked_address(ipaddress.ip_address(address)) is None:
            problems.append(f"the SSRF section says {label} is refused but {address} passes")
    for token, address in _addresses(section):
        if _blocked_address(address) is None:
            problems.append(f"the SSRF section names {token} as refused but it passes")
    assert not problems, "\n".join(problems)


def test_test_paths_in_every_section_exist() -> None:
    """Every test path anywhere in the document must exist, not only in the table."""
    refs = _TEST.findall(_document())
    assert refs, "THREAT-MODEL.md names no tests at all"
    missing: list[str] = []
    for path, name in refs:
        test_file = REPO_ROOT / path
        if not test_file.is_file():
            missing.append(path)
            continue
        if name and f"def {name}(" not in test_file.read_text(encoding="utf-8"):
            missing.append(f"{path}::{name}")
    assert not missing, "THREAT-MODEL.md names tests that do not exist: " + ", ".join(missing)
