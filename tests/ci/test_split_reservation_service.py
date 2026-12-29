"""Offline contracts for the durable split-review reservation service.

The tests use real SQLite transactions and real RS256 verification with a locally
generated key and an injected key resolver. No network, live OIDC token or deployment
is involved.
"""

from __future__ import annotations

import io
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from email.message import Message
from pathlib import Path
from typing import Any, cast

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

from scripts import split_reservation_service as service
from scripts import split_review

_REPO = "acme/demo"
_AUDIENCE = "mergecraft-split-reservations"
_WORKFLOW_REF = "acme/demo/.github/workflows/mergecraft.yml@refs/heads/main"
_CHANGE = "acme/demo#7"
_HEAD = "a" * 40
_BASE = "b" * 40
_DIGEST = "c" * 64


class _Keys:
    def __init__(self) -> None:
        self.private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.public = self.private.public_key()
        self.pem = self.private.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        ).decode("ascii")

    def resolver(self, kid: str) -> Any:
        if kid == "test-kid":
            return self.public
        return None


@pytest.fixture(scope="module")
def keys() -> _Keys:
    return _Keys()


def _claims(**overrides: Any) -> dict[str, Any]:
    now = int(time.time())
    claims: dict[str, Any] = {
        "iss": service.OIDC_ISSUER,
        "aud": _AUDIENCE,
        "sub": f"repo:{_REPO}:pull_request",
        "iat": now - 10,
        "nbf": now - 10,
        "exp": now + 300,
        "jti": "jti-1",
        "repository": _REPO,
        "workflow_ref": _WORKFLOW_REF,
        "event_name": "pull_request_target",
        "run_id": "1001",
        "run_attempt": "1",
    }
    claims.update(overrides)
    return claims


def _token(keys: _Keys, **overrides: Any) -> str:
    return jwt.encode(
        _claims(**overrides), keys.pem, algorithm="RS256", headers={"kid": "test-kid"}
    )


def _verifier(keys: _Keys) -> service.OidcVerifier:
    return service.OidcVerifier(
        repository=_REPO,
        audience=_AUDIENCE,
        workflow_ref=_WORKFLOW_REF,
        key_resolver=keys.resolver,
    )


def _client(tmp_path: Path, keys: _Keys) -> tuple[TestClient, service.ReservationStore]:
    app = service.create_app(tmp_path / "ledger.sqlite3", _verifier(keys))
    return TestClient(app), cast("service.ReservationStore", app.state.store)


def _auth(keys: _Keys, **overrides: Any) -> dict[str, str]:
    return {"Authorization": f"Bearer {_token(keys, **overrides)}"}


def _plan_body(**overrides: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "change_id": _CHANGE,
        "head_sha": _HEAD,
        "base_sha": _BASE,
        "plan_digest": _DIGEST,
        "parts": 2,
        "maxRuns": 6,
        "concurrency": 2,
        "runId": "1001",
        "runAttempt": "1",
        "job": "review",
    }
    body.update(overrides)
    return body


def _begin_body(launch_id: str, kind: str, *, part: int | None, **overrides: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "change_id": _CHANGE,
        "head_sha": _HEAD,
        "plan_digest": _DIGEST,
        "launchId": launch_id,
        "kind": kind,
        "part": part,
        "runId": "1001",
        "runAttempt": "1",
        "job": "split-part" if kind == "part" else "split-integration",
        "executionAttempt": 1,
    }
    body.update(overrides)
    return body


def _reserve(client: TestClient, keys: _Keys, **overrides: Any) -> dict[str, Any]:
    response = client.post("/v1/split/plans", json=_plan_body(**overrides), headers=_auth(keys))
    assert response.status_code == 200, response.text
    payload: dict[str, Any] = response.json()
    return payload


def _admission(
    plan: dict[str, Any], kind: str, *, part: int | None = None, retry: bool = False
) -> str:
    wanted = "retry" if retry else kind
    for row in plan["admissions"]:
        if row["kind"] == wanted and row["part"] == part:
            return str(row["token"])
    raise AssertionError(f"no {wanted} admission for part {part}")


def _admission_auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _begin(
    client: TestClient,
    plan: dict[str, Any],
    *,
    kind: str,
    part: int | None,
    retry: bool = False,
    run_attempt: str = "1",
    **overrides: Any,
) -> Any:
    token = _admission(plan, kind, part=part, retry=retry)
    body = _begin_body(
        plan["launch_id"],
        kind,
        part=part,
        runAttempt=run_attempt,
        executionAttempt=2 if retry else 1,
        **overrides,
    )
    return client.post("/v1/split/begin", json=body, headers=_admission_auth(token))


def _complete(
    client: TestClient,
    plan: dict[str, Any],
    *,
    reservation_id: str,
    kind: str,
    part: int | None,
    retry: bool = False,
    run_attempt: str = "1",
    outcome: str,
    **overrides: Any,
) -> Any:
    token = _admission(plan, kind, part=part, retry=retry)
    payload = {
        "change_id": _CHANGE,
        "head_sha": _HEAD,
        "reservationId": reservation_id,
        "runId": "1001",
        "runAttempt": run_attempt,
        "job": "split-part" if kind == "part" else "split-integration",
        "outcome": outcome,
        **overrides,
    }
    return client.post("/v1/split/complete", json=payload, headers=_admission_auth(token))


# ── OIDC verification ───────────────────────────────────────────────────────


def test_valid_github_oidc_token_is_accepted_and_bound(keys: _Keys) -> None:
    claims = _verifier(keys).verify(_token(keys))
    assert claims["repository"] == _REPO
    assert claims["run_id"] == "1001"
    assert claims["run_attempt"] == "1"


@pytest.mark.parametrize(
    "overrides",
    [
        {"iss": "https://evil.example"},
        {"aud": "other-audience"},
        {"repository": "evil/repo"},
        {"workflow_ref": "evil/repo/.github/workflows/other.yml@refs/heads/main"},
        {"event_name": "workflow_dispatch"},
        {"sub": "repo:evil/repo:pull_request"},
        {"run_id": "abc"},
        {"run_attempt": "0/1"},
    ],
)
def test_oidc_claims_must_match_strictly(keys: _Keys, overrides: dict[str, Any]) -> None:
    with pytest.raises(service.AuthError):
        _verifier(keys).verify(_token(keys, **overrides))


def test_expired_or_tampered_or_wrong_algorithm_tokens_are_rejected(keys: _Keys) -> None:
    with pytest.raises(service.AuthError):
        _verifier(keys).verify(
            _token(keys, exp=int(time.time()) - 1000, nbf=int(time.time()) - 2000)
        )
    token = _token(keys)
    tampered = token[:-2] + ("AA" if not token.endswith("AA") else "BB")
    with pytest.raises(service.AuthError):
        _verifier(keys).verify(tampered)
    unsigned = jwt.encode(_claims(), "", algorithm="none")
    with pytest.raises(service.AuthError):
        _verifier(keys).verify(unsigned)
    with pytest.raises(service.AuthError):
        _verifier(keys).verify("not-a-token")


def test_endpoints_require_a_bearer_token_and_exact_run_binding(
    tmp_path: Path, keys: _Keys
) -> None:
    client, _store = _client(tmp_path, keys)
    assert client.post("/v1/split/plans", json=_plan_body()).status_code == 401
    assert (
        client.post(
            "/v1/split/plans",
            json=_plan_body(),
            headers={"Authorization": "Bearer not-a-token"},
        ).status_code
        == 401
    )
    response = client.post(
        "/v1/split/plans",
        json=_plan_body(runId="9999"),
        headers=_auth(keys),
    )
    assert response.status_code == 403
    assert response.json()["detail"]["code"] == "binding_mismatch"


# ── year/head ledger and ceilings ───────────────────────────────────────────


def test_plan_reserves_unique_runs_before_execution_and_counts_across_launches(
    tmp_path: Path, keys: _Keys
) -> None:
    client, _store = _client(tmp_path, keys)
    first = _reserve(client, keys, parts=2, maxRuns=6)
    assert first["launch_id"]
    assert first["used_runs_before"] == 0
    assert first["used_runs_after"] == 3
    rows = first["reservations"]
    assert [row["kind"] for row in rows] == ["integration", "part", "part"]
    ids = [row["reservation_id"] for row in rows]
    assert len(set(ids)) == 3
    assert all(row["state"] == "planned" for row in rows)
    assert len(first["admissions"]) == 5
    assert len({row["token"] for row in first["admissions"]}) == 5
    again = _reserve(client, keys, parts=2, maxRuns=6)
    assert again["launch_id"] == first["launch_id"]
    assert again["idempotent"] is True
    assert again["admissions"] == []
    assert again["used_runs_after"] == 3
    # A second attempt for the same head counts its own parts and integration.
    allowed = client.post(
        "/v1/split/plans",
        json=_plan_body(parts=2, maxRuns=8, runId="1002", runAttempt="1"),
        headers=_auth(keys, run_id="1002", run_attempt="1"),
    )
    assert allowed.status_code == 200
    sent = allowed.json()
    assert sent["used_runs_before"] == 3
    assert sent["used_runs_after"] == 6
    assert sent["max_runs"] == 6  # a later launch cannot raise the stored ceiling
    assert sent["launch_id"] != first["launch_id"]
    third = client.post(
        "/v1/split/plans",
        json=_plan_body(parts=2, maxRuns=24, runId="1003", runAttempt="1"),
        headers=_auth(keys, run_id="1003", run_attempt="1"),
    )
    assert third.status_code == 409
    assert third.json()["detail"]["code"] == "ceiling_exceeded"


def test_unaffordable_initial_plan_is_refused_atomically(tmp_path: Path, keys: _Keys) -> None:
    client, store = _client(tmp_path, keys)
    response = client.post(
        "/v1/split/plans",
        json=_plan_body(parts=2, maxRuns=2),
        headers=_auth(keys),
    )
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "ceiling_exceeded"
    assert store._used(store._connect(), _REPO, _CHANGE, _HEAD) == 0
    at_boundary = client.post(
        "/v1/split/plans",
        json=_plan_body(parts=2, maxRuns=3),
        headers=_auth(keys),
    )
    assert at_boundary.status_code == 200
    assert at_boundary.json()["used_runs_after"] == 3


def test_concurrent_launches_serialize_on_real_transactions(tmp_path: Path, keys: _Keys) -> None:
    _client_obj, store = _client(tmp_path, keys)

    # Plan needs 3 runs with a ceiling of 5: only one of six concurrent reservations fits.
    def launch(number: int) -> dict[str, Any]:
        try:
            return store.reserve_plan(
                repository=_REPO,
                change_id=_CHANGE,
                head_sha=_HEAD,
                base_sha=_BASE,
                plan_digest=_DIGEST,
                parts=2,
                max_runs=5,
                concurrency=2,
                run_id=str(2000 + number),
                run_attempt="1",
                job="review",
            )
        except service.ReservationError as err:
            return {"error": err.code}

    with ThreadPoolExecutor(max_workers=6) as pool:
        outcomes = list(pool.map(launch, range(6)))
    assert len([row for row in outcomes if "error" not in row]) == 1
    checks = [row.get("error") == "ceiling_exceeded" for row in outcomes if "error" in row]
    assert checks
    assert all(checks)
    conn = store._connect()
    try:
        assert store._used(conn, _REPO, _CHANGE, _HEAD) == 3
    finally:
        conn.close()


def test_add_the_second_launch_with_concurrent_same_key(tmp_path: Path, keys: _Keys) -> None:
    client, store = _client(tmp_path, keys)
    _reserve(client, keys, parts=2, maxRuns=6)
    attempts: list[dict[str, Any]] = []

    def same(_: int) -> dict[str, Any]:
        try:
            return store.reserve_plan(
                repository=_REPO,
                change_id=_CHANGE,
                head_sha=_HEAD,
                base_sha=_BASE,
                plan_digest=_DIGEST,
                parts=2,
                max_runs=6,
                concurrency=2,
                run_id="3001",
                run_attempt="1",
                job="review",
            )
        except service.ReservationError as err:
            return {"error": err.code}

    with ThreadPoolExecutor(max_workers=8) as pool:
        attempts = list(pool.map(same, range(8)))
    successes = [row for row in attempts if "error" not in row]
    assert len(successes) == 8
    assert len({row["launch_id"] for row in successes}) == 1
    assert successes[0]["used_runs_after"] == 6
    conn = store._connect()
    try:
        assert store._used(conn, _REPO, _CHANGE, _HEAD) == 6
    finally:
        conn.close()


# ── execution leases, retries, throttling, stale state ───────────────────────


def test_begin_consumes_single_use_admission_and_enforces_concurrency(
    tmp_path: Path, keys: _Keys
) -> None:
    client, _store = _client(tmp_path, keys)
    plan = _reserve(client, keys, parts=3, maxRuns=8, concurrency=2)
    first = _begin(client, plan, kind="part", part=1)
    assert first.status_code == 200, first.text
    admission = first.json()
    assert admission["admitted"] is True
    assert admission["active_leases"] == 1
    # Replaying the same admission token cannot start another execution.
    replay = _begin(client, plan, kind="part", part=1)
    assert replay.status_code == 409
    assert replay.json()["detail"]["code"] == "admission_used"
    second = _begin(client, plan, kind="part", part=2)
    assert second.status_code == 200
    busy = _begin(client, plan, kind="part", part=3)
    assert busy.status_code == 409
    assert busy.json()["detail"]["code"] == "concurrency_busy"
    # A busy admission stays issued so the same job can retry after capacity frees.
    completed = _complete(
        client,
        plan,
        reservation_id=admission["reservation_id"],
        kind="part",
        part=1,
        outcome="finished",
    )
    assert completed.status_code == 200
    assert completed.json()["active_leases"] == 1
    third = _begin(client, plan, kind="part", part=3)
    assert third.status_code == 200
    assert third.json()["active_leases"] == 2


def test_completed_findings_are_never_retried_and_retry_is_single_use(
    tmp_path: Path, keys: _Keys
) -> None:
    client, _store = _client(tmp_path, keys)
    plan = _reserve(client, keys, parts=2, maxRuns=8, concurrency=2)
    first = _begin(client, plan, kind="part", part=1).json()
    assert (
        _complete(
            client,
            plan,
            reservation_id=first["reservation_id"],
            kind="part",
            part=1,
            outcome="finished",
        ).status_code
        == 200
    )
    retry_finished = _begin(client, plan, kind="part", part=1, retry=True)
    assert retry_finished.status_code == 409
    assert retry_finished.json()["detail"]["code"] == "retry_forbidden"

    second = _begin(client, plan, kind="part", part=2).json()
    assert (
        _complete(
            client,
            plan,
            reservation_id=second["reservation_id"],
            kind="part",
            part=2,
            outcome="unfinished",
        ).status_code
        == 200
    )
    retried = _begin(client, plan, kind="part", part=2, retry=True)
    assert retried.status_code == 200, retried.text
    assert retried.json()["retry"] is True
    assert retried.json()["used_runs"] == plan["used_runs_after"] + 1
    # The retry admission is single-use and there is no third attempt token.
    replay = _begin(client, plan, kind="part", part=2, retry=True)
    assert replay.status_code == 409
    assert replay.json()["detail"]["code"] == "admission_used"
    third = _begin(client, plan, kind="part", part=2, retry=True, run_attempt="3")
    assert third.status_code == 403
    assert third.json()["detail"]["code"] == "stale_admission"


def test_retry_refused_when_ceiling_has_no_remaining_allowance(tmp_path: Path, keys: _Keys) -> None:
    client, _store = _client(tmp_path, keys)
    plan = _reserve(client, keys, parts=2, maxRuns=3, concurrency=2)
    first = _begin(client, plan, kind="part", part=1).json()
    assert (
        _complete(
            client,
            plan,
            reservation_id=first["reservation_id"],
            kind="part",
            part=1,
            outcome="unfinished",
        ).status_code
        == 200
    )
    response = _begin(client, plan, kind="part", part=1, retry=True)
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "ceiling_exceeded"


def test_integration_run_is_single_use_and_stale_attempt_is_rejected(
    tmp_path: Path, keys: _Keys
) -> None:
    client, _store = _client(tmp_path, keys)
    plan = _reserve(client, keys, parts=2, maxRuns=6)
    first = _begin(client, plan, kind="integration", part=None)
    assert first.status_code == 200, first.text
    second = _begin(client, plan, kind="integration", part=None)
    assert second.status_code == 409
    assert second.json()["detail"]["code"] == "admission_used"
    assert _begin(client, plan, kind="integration", part=None, run_attempt="2").status_code == 403


def test_provider_throttling_lowers_remaining_concurrency_idempotently(
    tmp_path: Path, keys: _Keys
) -> None:
    client, _store = _client(tmp_path, keys)
    plan = _reserve(client, keys, parts=3, maxRuns=8, concurrency=2)
    first = _begin(client, plan, kind="part", part=1).json()
    token = _admission(plan, "part", part=1)
    report = {
        "change_id": _CHANGE,
        "head_sha": _HEAD,
        "launchId": plan["launch_id"],
        "part": 1,
        "runId": "1001",
        "runAttempt": "1",
        "job": "split-part",
        "executionAttempt": 1,
    }
    lowered = client.post("/v1/split/throttle", json=report, headers=_admission_auth(token))
    assert lowered.status_code == 200, lowered.text
    assert lowered.json()["changed"] is True
    assert lowered.json()["effective_concurrency"] == 1
    repeat = client.post("/v1/split/throttle", json=report, headers=_admission_auth(token))
    assert repeat.json()["changed"] is False
    assert repeat.json()["idempotent"] is True
    busy = _begin(client, plan, kind="part", part=2)
    assert busy.status_code == 409
    assert busy.json()["detail"]["code"] == "concurrency_busy"
    assert (
        _complete(
            client,
            plan,
            reservation_id=first["reservation_id"],
            kind="part",
            part=1,
            outcome="finished",
        ).status_code
        == 200
    )
    allowed = _begin(client, plan, kind="part", part=2)
    assert allowed.status_code == 200
    assert allowed.json()["effective_concurrency"] == 1


def test_missing_wrong_or_stale_admissions_fail_closed(tmp_path: Path, keys: _Keys) -> None:
    client, _store = _client(tmp_path, keys)
    unknown = client.post(
        "/v1/split/begin",
        json=_begin_body("no-such-launch", "part", part=1),
        headers=_admission_auth("not-a-real-admission"),
    )
    assert unknown.status_code == 401
    assert unknown.json()["detail"]["code"] == "invalid_admission"
    plan = _reserve(client, keys, parts=2, maxRuns=6)
    token1 = _admission(plan, "part", part=1)
    wrong_digest = client.post(
        "/v1/split/begin",
        json=_begin_body(plan["launch_id"], "part", part=1, plan_digest="d" * 64),
        headers=_admission_auth(token1),
    )
    assert wrong_digest.status_code == 403
    assert wrong_digest.json()["detail"]["code"] == "admission_mismatch"
    wrong_part = client.post(
        "/v1/split/begin",
        json=_begin_body(plan["launch_id"], "part", part=2),
        headers=_admission_auth(token1),
    )
    assert wrong_part.status_code == 403
    stale = client.post(
        "/v1/split/begin",
        json=_begin_body(plan["launch_id"], "part", part=1, runAttempt="2"),
        headers=_admission_auth(token1),
    )
    assert stale.status_code == 403
    assert stale.json()["detail"]["code"] == "stale_admission"
    wrong_job = client.post(
        "/v1/split/begin",
        json=_begin_body(plan["launch_id"], "part", part=1, job="split-integration"),
        headers=_admission_auth(token1),
    )
    assert wrong_job.status_code == 422
    # Runner loss leaves the lease active and never frees spent budget.
    admitted = _begin(client, plan, kind="part", part=1).json()
    assert admitted["active_leases"] == 1
    complete_wrong = _complete(
        client,
        plan,
        reservation_id=admitted["reservation_id"],
        kind="part",
        part=1,
        outcome="finished",
        runId="9999",
    )
    assert complete_wrong.status_code == 403
    assert complete_wrong.json()["detail"]["code"] == "admission_mismatch"
    # Completion cannot be forged with another admission or unauthenticated caller.
    no_auth = client.post("/v1/split/complete", json={})
    assert no_auth.status_code in {401, 422}
    wrong_token = client.post(
        "/v1/split/complete",
        json={
            "change_id": _CHANGE,
            "head_sha": _HEAD,
            "reservationId": admitted["reservation_id"],
            "runId": "1001",
            "runAttempt": "1",
            "job": "split-part",
            "outcome": "finished",
        },
        headers=_admission_auth(_admission(plan, "part", part=2)),
    )
    assert wrong_token.status_code == 403


@pytest.mark.parametrize(
    "url",
    [
        "http://service.example",
        "https://u:pa@service.example",
        "https://service.example?x=1",
        "https://service.example#frag",
        "https://service.example/prefix",
        "https://service.example:8443",
        "",
    ],
)
def test_reservation_endpoint_must_be_a_trusted_https_origin(url: str) -> None:
    with pytest.raises(split_review.SplitReviewError, match=r"https origin|not configured"):
        split_review._validate_reservation_url(url)


def test_https_origin_is_normalised() -> None:
    assert split_review._validate_reservation_url("https://Service.Example/") == (
        "https://service.example"
    )


class _Response:
    def __init__(self, payload: dict[str, Any]) -> None:
        self._body = json.dumps(payload).encode("utf-8")

    def read(self) -> bytes:
        return self._body

    def __enter__(self) -> _Response:
        return self

    def __exit__(self, *args: object) -> None:
        del args


def test_client_sends_oidc_bearer_and_never_reports_it_in_errors() -> None:
    seen: list[urllib.request.Request] = []

    def opener(request: urllib.request.Request, timeout: int = 0) -> _Response:
        del timeout
        seen.append(request)
        return _Response({"ok": True})

    client = split_review.ReservationClient(
        "https://service.example",
        "aud",
        token_provider=lambda audience: f"token-for-{audience}",
        opener=opener,
    )
    assert client.request("/v1/split/begin", {"x": 1}) == {"ok": True}
    headers = seen[0].header_items()
    auth = dict(headers).get("Authorization")
    assert auth == "Bearer token-for-aud"
    assert seen[0].full_url == "https://service.example/v1/split/begin"

    def failing(request: urllib.request.Request, timeout: int = 0) -> _Response:
        del request, timeout
        raise urllib.error.URLError("down")

    broken = split_review.ReservationClient(
        "https://service.example",
        "aud",
        token_provider=lambda audience: "OIDC_SECRET_SENTINEL",
        opener=failing,
    )
    with pytest.raises(split_review.ReservationClientError) as caught:
        broken.request("/v1/split/begin", {})
    assert "OIDC_SECRET_SENTINEL" not in str(caught.value)
    assert caught.value.code == "service_unavailable"


def test_oidc_token_minting_uses_runtime_env_and_never_returns_request_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("ACTIONS_ID_TOKEN_REQUEST_URL", raising=False)
    monkeypatch.delenv("ACTIONS_ID_TOKEN_REQUEST_TOKEN", raising=False)
    with pytest.raises(split_review.ReservationClientError, match="OIDC token request"):
        split_review._github_oidc_token("aud")
    monkeypatch.setenv("ACTIONS_ID_TOKEN_REQUEST_URL", "https://token.example/request")
    monkeypatch.setenv("ACTIONS_ID_TOKEN_REQUEST_TOKEN", "REQ_SECRET_SENTINEL")
    captured: list[urllib.request.Request] = []

    def opener(request: urllib.request.Request, timeout: int = 0) -> _Response:
        del timeout
        captured.append(request)
        return _Response({"value": "MINTED_OIDC_TOKEN"})

    token = split_review._github_oidc_token("aud", opener=opener)
    assert token == "MINTED_OIDC_TOKEN"
    assert captured[0].full_url == "https://token.example/request?audience=aud"
    assert dict(captured[0].header_items())["Authorization"] == "Bearer REQ_SECRET_SENTINEL"

    def failing(request: urllib.request.Request, timeout: int = 0) -> _Response:
        del request, timeout
        raise urllib.error.URLError("no")

    with pytest.raises(split_review.ReservationClientError) as caught:
        split_review._github_oidc_token("aud", opener=failing)
    assert "REQ_SECRET_SENTINEL" not in str(caught.value)


def test_http_error_detail_is_mapped_without_exposing_the_response_body(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    token = "OIDC_SECRET_SENTINEL"

    class _FailingResponse(io.BytesIO):
        pass

    def failing(request: urllib.request.Request, timeout: int = 0) -> Any:
        del request, timeout
        payload = json.dumps(
            {"detail": {"code": "ceiling_exceeded", "message": "over the ceiling"}}
        ).encode("utf-8")
        raise urllib.error.HTTPError(
            "https://service.example/v1/split/plans",
            409,
            "conflict",
            Message(),
            _FailingResponse(payload),
        )

    client = split_review.ReservationClient(
        "https://service.example",
        "aud",
        token_provider=lambda audience: token,
        opener=failing,
    )
    with pytest.raises(split_review.ReservationClientError) as caught:
        client.request("/v1/split/plans", {})
    assert caught.value.code == "ceiling_exceeded"
    assert "over the ceiling" in str(caught.value)
    assert token not in str(caught.value)
    monkeypatch.undo()


def test_service_db_does_not_store_oidc_or_admission_tokens_plaintext(
    tmp_path: Path, keys: _Keys
) -> None:
    client, _store = _client(tmp_path, keys)
    plan = _reserve(client, keys)
    raw = (tmp_path / "ledger.sqlite3").read_bytes()
    assert b"Bearer" not in raw
    assert b"test-kid" not in raw
    assert b"eyJ" not in raw
    tokens = [str(row["token"]).encode() for row in plan["admissions"]]
    assert tokens
    assert all(token not in raw for token in tokens)


def test_throttle_requires_part_admission_and_known_launch(tmp_path: Path, keys: _Keys) -> None:
    client, _store = _client(tmp_path, keys)
    plan = _reserve(client, keys)
    body = {
        "change_id": _CHANGE,
        "head_sha": _HEAD,
        "launchId": plan["launch_id"],
        "part": 1,
        "runId": "1001",
        "runAttempt": "1",
        "job": "split-part",
        "executionAttempt": 1,
    }
    integration_token = _admission(plan, "integration")
    rejected = client.post(
        "/v1/split/throttle", json=body, headers=_admission_auth(integration_token)
    )
    assert rejected.status_code in {403, 422}
    # An issued-but-not-active admission cannot report throttling.
    part_token = _admission(plan, "part", part=1)
    inactive = client.post("/v1/split/throttle", json=body, headers=_admission_auth(part_token))
    assert inactive.status_code == 403
    _begin(client, plan, kind="part", part=1)
    body["launchId"] = "missing-launch"
    mismatch = client.post("/v1/split/throttle", json=body, headers=_admission_auth(part_token))
    assert mismatch.status_code == 403
    assert mismatch.json()["detail"]["code"] == "admission_mismatch"


def test_record_rate_limit_detection_and_plan_digest_exclude_receipt(
    tmp_path: Path, keys: _Keys
) -> None:
    assert split_review.record_rate_limited(
        {"result": json.dumps({"outcome": "failed", "error": {"message": "HTTP 429 too many"}})}
    )
    assert split_review.record_rate_limited(
        {"packet": {"run_metrics": {"agent_diagnostic": "HTTP 429"}}}
    )
    assert not split_review.record_rate_limited(
        {"result": json.dumps({"outcome": "failed", "error": {"message": "ordinary failure"}})}
    )
    assert not split_review.record_rate_limited(None)
    plan = {"head_sha": _HEAD, "change_id": _CHANGE, "parts": [], "max_runs": 4}
    digest = split_review.plan_digest(plan)
    assert split_review.plan_digest({**plan, "reservation": {"x": 1}}) == digest
    assert urllib.parse.urlsplit("https://service.example").hostname == "service.example"


def test_client_begin_waits_on_busy_with_only_the_admission_token() -> None:
    calls: list[urllib.request.Request] = []
    sleeps: list[float] = []

    def opener(request: urllib.request.Request, timeout: int = 0) -> Any:
        del timeout
        calls.append(request)
        if len(calls) == 1:
            payload = json.dumps(
                {"detail": {"code": "concurrency_busy", "message": "wait"}}
            ).encode("utf-8")
            raise urllib.error.HTTPError(
                request.full_url, 409, "conflict", Message(), io.BytesIO(payload)
            )
        return _Response({"admitted": True, "reservation_id": "r-1", "execution_attempt": 1})

    def no_oidc(audience: str) -> str:
        raise AssertionError(f"worker must not request OIDC for {audience}")

    client = split_review.ReservationClient(
        "https://service.example",
        "aud",
        token_provider=no_oidc,
        opener=opener,
        sleep=sleeps.append,
    )
    result = client.begin(
        admission_token="ADMISSION_SECRET",
        change_id=_CHANGE,
        head_sha=_HEAD,
        plan_digest_value=_DIGEST,
        launch_id="launch-1",
        kind="part",
        part=1,
        run_id="1001",
        run_attempt="1",
        job="split-part",
        execution_attempt=1,
        wait_seconds=5,
    )
    assert result["admitted"] is True
    assert len(calls) == 2
    assert sleeps == [2.0]
    auths = [dict(call.header_items()).get("Authorization") for call in calls]
    assert auths == ["Bearer ADMISSION_SECRET", "Bearer ADMISSION_SECRET"]
    assert all("OIDC" not in str(call.full_url) for call in calls)


def test_cancellation_keeps_spent_budget_and_active_lease(tmp_path: Path, keys: _Keys) -> None:
    client, store = _client(tmp_path, keys)
    plan = _reserve(client, keys, parts=2, maxRuns=3, concurrency=2)
    first = _begin(client, plan, kind="part", part=1)
    assert first.status_code == 200
    # A cancelled job never completes or refunds: the run stays spent and its
    # active lease keeps occupying concurrency.
    conn = store._connect()
    try:
        assert store._used(conn, _REPO, _CHANGE, _HEAD) == 3
        assert store._active(conn, _REPO, _CHANGE, _HEAD) == 1
    finally:
        conn.close()
    still_active = _begin(client, plan, kind="part", part=1, retry=True)
    assert still_active.status_code == 409
    assert still_active.json()["detail"]["code"] == "part_still_active"
    over_ceiling = client.post(
        "/v1/split/plans",
        json=_plan_body(parts=2, maxRuns=24, runId="9000", runAttempt="1"),
        headers=_auth(keys, run_id="9000", run_attempt="1"),
    )
    assert over_ceiling.status_code == 409
    assert over_ceiling.json()["detail"]["code"] == "ceiling_exceeded"
