"""The SSRF guard refuses every non-global address, including 100.64.0.0/10.

Plan 0019 W1.7: before the change, Python classes 100.64.0.0/10 (carrier-grade
NAT) as none of private, reserved or multicast, so `_blocked_address` returned
None and `guard_external_url` accepted it. The guard now refuses any address
whose IPv4 form (after unmapping) is not ``is_global``; loopback and link-local
keep their existing messages.
"""

from __future__ import annotations

import ipaddress

import pytest

from mergecraft.security.egress import (
    SsrfBlockedError,
    _blocked_address,
    guard_external_url,
)

# Addresses that passed `_blocked_address` on the untouched base and must now
# be refused. Marked RED until W6.
_NEWLY_REFUSED = [
    ("100.64.0.1", "100.64.0.1"),
    ("100.127.255.254", "100.127.255.254"),
    ("::ffff:100.64.0.1", "::ffff:100.64.0.1"),
]

# Addresses the guard already refused before W6; these are characterisation
# guards that must stay refused with the existing message.
_ALREADY_REFUSED = [
    ("192.0.0.8", "ssrf: blocked non-public address"),
    ("198.18.0.1", "ssrf: blocked non-public address"),
    ("240.0.0.1", "ssrf: blocked non-public address"),
    ("127.0.0.1", "ssrf: blocked loopback address"),
    ("169.254.169.254", "ssrf: blocked link-local / metadata address"),
    ("::ffff:127.0.0.1", "ssrf: blocked loopback address"),
]


@pytest.mark.xfail(reason="green after W6", strict=True)
@pytest.mark.parametrize(("label", "address"), _NEWLY_REFUSED, ids=[r[0] for r in _NEWLY_REFUSED])
def test_newly_refused_addresses_are_blocked(label: str, address: str) -> None:
    _ = label
    assert _blocked_address(ipaddress.ip_address(address)) == "ssrf: blocked non-public address"


@pytest.mark.xfail(reason="green after W6", strict=True)
@pytest.mark.parametrize(
    "url",
    [
        "http://100.64.0.1/",
        "http://100.127.255.254/",
        "http://[::ffff:100.64.0.1]/",
        "http://100.64.1/",
        "http://1681915905/",
        "http://0144.0100.0.1/",
    ],
)
def test_guard_external_url_refuses_shared_address_space_and_odd_forms(url: str) -> None:
    with pytest.raises(SsrfBlockedError, match=r"blocked non-public address"):
        guard_external_url(url)


@pytest.mark.parametrize(("address", "message"), _ALREADY_REFUSED)
def test_existing_refusals_keep_their_messages(address: str, message: str) -> None:
    assert _blocked_address(ipaddress.ip_address(address)) == message


def test_public_address_still_passes() -> None:
    assert _blocked_address(ipaddress.ip_address("140.82.112.3")) is None
    assert guard_external_url("http://140.82.112.3/") == "http://140.82.112.3/"
