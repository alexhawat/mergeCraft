#!/usr/bin/env python3
"""Durable, transactional split-review reservation service.

The automatic split review path reserves every model run for one pull-request head
before the run starts. This module is the opt-in reference service for that ledger:
a small SQLite-backed transactional store plus a FastAPI app that authenticates
GitHub Actions OIDC bearer tokens.

Nothing here is deployed by this repository. The workflow's automatic split route is
off unless base settings select ``review.splitReview.mode: auto`` and the repository
configures a trusted reservation endpoint. With no endpoint configured the ordinary
single-review path is unchanged.

Security properties:
- Only the plan-reservation endpoint (``POST /v1/split/plans``) authenticates a GitHub
  Actions OIDC bearer token. Its issuer, audience, repository, workflow reference,
  event, subject, run id and run attempt are checked strictly; the request body's
  run id and attempt must match the signed claims.
- Begin, complete and throttle endpoints never accept OIDC or GitHub credentials.
  They authenticate opaque, single-use *admission tokens* issued with the reserved
  plan: random bearer capabilities bound to the reservation, head, purpose, launch,
  expected workflow attempt and execution attempt. The database stores only their
  SHA-256 hashes, and each admission can admit one execution and complete only its
  own reservation.
- A reservation is written in one ``BEGIN IMMEDIATE`` transaction before execution.
  Concurrent launches serialize on the database; oversubscription is refused.
- Reservations are never released by cancellation or failure: spend is durable across
  attempts and can only grow. A completed part with findings cannot request a retry.
- No bearer token, request header or credential value is logged or persisted raw.

Run locally (reference only, loopback by default)::

    python scripts/split_reservation_service.py serve \
      --db .ignorelocal/split-reservations.sqlite3 \
      --repository alexhawat/mergeCraft \
      --audience mergecraft-split-reservations \
      --workflow-ref alexhawat/mergeCraft/.github/workflows/mergecraft.yml@refs/heads/main
"""

from __future__ import annotations

import argparse
import hashlib
import json
import secrets
import sqlite3
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

if TYPE_CHECKING:
    from collections.abc import Callable

import jwt
from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel, ConfigDict, Field

OIDC_ISSUER: Final = "https://token.actions.githubusercontent.com"
OIDC_JWKS_URI: Final = f"{OIDC_ISSUER}/.well-known/jwks"
DEFAULT_AUDIENCE: Final = "mergecraft-split-reservations"
SCHEMA_VERSION: Final = 1
MIN_PARTS: Final = 2
MAX_PARTS: Final = 20
MIN_MAX_RUNS: Final = 1
MAX_MAX_RUNS: Final = 41
MIN_CONCURRENCY: Final = 1
MAX_CONCURRENCY: Final = 20
_PLAN_JOBS: Final = frozenset({"review", "split-plan"})
_KIND_JOBS: Final = {"part": "split-part", "integration": "split-integration"}


class AuthError(Exception):
    """The bearer token is missing, malformed or not trusted."""


class ReservationError(Exception):
    """A transactional reservation request was refused."""

    def __init__(self, code: str, message: str, *, status: int = 409) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


class OidcVerifier:
    """Strict GitHub Actions OIDC verifier built on PyJWT's RS256 validation."""

    def __init__(
        self,
        *,
        repository: str,
        audience: str,
        workflow_ref: str,
        issuer: str = OIDC_ISSUER,
        event_name: str = "pull_request_target",
        key_resolver: Callable[[str], Any] | None = None,
        jwks_uri: str = OIDC_JWKS_URI,
        leeway_seconds: int = 30,
    ) -> None:
        if not repository or "/" not in repository:
            msg = "repository must be owner/name"
            raise ValueError(msg)
        if not audience or not workflow_ref or "/" not in workflow_ref:
            msg = "audience and workflow_ref are required"
            raise ValueError(msg)
        self.repository = repository
        self.audience = audience
        self.workflow_ref = workflow_ref
        self.issuer = issuer
        self.event_name = event_name
        self.leeway_seconds = leeway_seconds
        self._jwks_client = jwt.PyJWKClient(jwks_uri, cache_keys=True, lifespan=300)
        self._key_resolver = key_resolver

    def _key_for(self, kid: str, token: str) -> Any:
        if self._key_resolver is not None:
            key = self._key_resolver(kid)
            if key is None:
                msg = "unknown signing key"
                raise AuthError(msg)
            return key
        del kid
        try:
            return self._jwks_client.get_signing_key_from_jwt(token).key
        except jwt.PyJWKClientError as err:
            msg = "unknown signing key"
            raise AuthError(msg) from err

    def verify(self, token: str) -> dict[str, Any]:
        try:
            header = jwt.get_unverified_header(token)
        except jwt.PyJWTError as err:
            msg = "malformed bearer token"
            raise AuthError(msg) from err
        if header.get("alg") != "RS256":
            msg = "unsupported token algorithm"
            raise AuthError(msg)
        kid = header.get("kid")
        if not isinstance(kid, str) or not kid:
            msg = "token has no signing key id"
            raise AuthError(msg)
        key = self._key_for(kid, token)
        try:
            claims = jwt.decode(
                token,
                key,
                algorithms=["RS256"],
                audience=self.audience,
                issuer=self.issuer,
                leeway=self.leeway_seconds,
                options={
                    "require": [
                        "exp",
                        "iat",
                        "nbf",
                        "iss",
                        "aud",
                        "sub",
                        "jti",
                        "repository",
                        "workflow_ref",
                        "event_name",
                        "run_id",
                        "run_attempt",
                    ],
                    "verify_signature": True,
                    "verify_exp": True,
                    "verify_iat": True,
                    "verify_nbf": True,
                    "verify_iss": True,
                    "verify_aud": True,
                },
            )
        except jwt.PyJWTError as err:
            msg = "bearer token failed verification"
            raise AuthError(msg) from err
        if not isinstance(claims, dict):
            msg = "bearer token claims are malformed"
            raise AuthError(msg)
        if claims.get("repository") != self.repository:
            msg = "token repository does not match"
            raise AuthError(msg)
        if claims.get("workflow_ref") != self.workflow_ref:
            msg = "token workflow does not match"
            raise AuthError(msg)
        if claims.get("event_name") != self.event_name:
            msg = "token event does not match"
            raise AuthError(msg)
        subject = claims.get("sub")
        if not isinstance(subject, str) or not subject.startswith(f"repo:{self.repository}:"):
            msg = "token subject does not bind the repository"
            raise AuthError(msg)
        for field in ("run_id", "run_attempt"):
            value = claims.get(field)
            if (
                isinstance(value, bool)
                or not isinstance(value, int | str)
                or not str(value).isdigit()
            ):
                msg = f"token {field} is malformed"
                raise AuthError(msg)
        return claims


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _require_sha(value: object, field: str) -> str:
    if (
        not isinstance(value, str)
        or len(value) != 40
        or any(c not in "0123456789abcdef" for c in value)
    ):
        msg = f"{field} must be a full lowercase commit SHA"
        raise ReservationError("invalid_request", msg, status=422)
    return value


def _require_digest(value: object, field: str) -> str:
    if (
        not isinstance(value, str)
        or len(value) != 64
        or any(c not in "0123456789abcdef" for c in value)
    ):
        msg = f"{field} must be a sha256 hex digest"
        raise ReservationError("invalid_request", msg, status=422)
    return value


def _require_int(value: object, field: str, *, minimum: int, maximum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not minimum <= value <= maximum:
        msg = f"{field} must be an integer in {minimum}..{maximum}"
        raise ReservationError("invalid_request", msg, status=422)
    return value


def _require_str(value: object, field: str, *, max_length: int = 200) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > max_length or "\n" in value:
        msg = f"{field} must be a non-empty single-line string"
        raise ReservationError("invalid_request", msg, status=422)
    return value


def _require_digits(value: object, field: str) -> str:
    text = str(value)
    if not text.isdigit() or len(text) > 30:
        msg = f"{field} must be a decimal run identifier"
        raise ReservationError("invalid_request", msg, status=422)
    return text


class ReservationStore:
    """SQLite ledger whose writes are serialized by ``BEGIN IMMEDIATE``."""

    def __init__(self, path: str | Path) -> None:
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=30.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA busy_timeout = 30000")
        return conn

    def _init_schema(self) -> None:
        conn = self._connect()
        try:
            if self.path != ":memory:":
                conn.execute("PRAGMA journal_mode = WAL")
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS heads (
                    repository TEXT NOT NULL,
                    change_id TEXT NOT NULL,
                    head_sha TEXT NOT NULL,
                    base_sha TEXT NOT NULL,
                    max_runs INTEGER NOT NULL,
                    effective_concurrency INTEGER NOT NULL,
                    created_at TEXT NOT NULL,
                    PRIMARY KEY (repository, change_id, head_sha)
                );
                CREATE TABLE IF NOT EXISTS launches (
                    launch_id TEXT PRIMARY KEY,
                    repository TEXT NOT NULL,
                    change_id TEXT NOT NULL,
                    head_sha TEXT NOT NULL,
                    run_id TEXT NOT NULL,
                    run_attempt TEXT NOT NULL,
                    job TEXT NOT NULL,
                    plan_digest TEXT NOT NULL,
                    parts INTEGER NOT NULL,
                    integration INTEGER NOT NULL,
                    idempotency_key TEXT NOT NULL UNIQUE,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS reservations (
                    reservation_id TEXT PRIMARY KEY,
                    launch_id TEXT NOT NULL REFERENCES launches(launch_id),
                    repository TEXT NOT NULL,
                    change_id TEXT NOT NULL,
                    head_sha TEXT NOT NULL,
                    kind TEXT NOT NULL CHECK (kind IN ('part', 'integration', 'retry')),
                    part INTEGER,
                    execution_attempt INTEGER NOT NULL DEFAULT 1,
                    state TEXT NOT NULL CHECK (state IN ('planned', 'active', 'completed')),
                    run_id TEXT,
                    run_attempt TEXT,
                    job TEXT,
                    plan_key TEXT NOT NULL UNIQUE,
                    begin_key TEXT UNIQUE,
                    created_at TEXT NOT NULL,
                    started_at TEXT,
                    completed_at TEXT,
                    outcome TEXT
                );
                CREATE INDEX IF NOT EXISTS reservations_head
                    ON reservations(repository, change_id, head_sha);
                CREATE INDEX IF NOT EXISTS reservations_launch
                    ON reservations(launch_id, kind, part);
                CREATE TABLE IF NOT EXISTS throttle_reports (
                    idempotency_key TEXT PRIMARY KEY,
                    repository TEXT NOT NULL,
                    change_id TEXT NOT NULL,
                    head_sha TEXT NOT NULL,
                    run_id TEXT NOT NULL,
                    run_attempt TEXT NOT NULL,
                    job TEXT NOT NULL,
                    part INTEGER,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS admissions (
                    token_hash TEXT PRIMARY KEY,
                    launch_id TEXT NOT NULL REFERENCES launches(launch_id),
                    reservation_id TEXT,
                    repository TEXT NOT NULL,
                    change_id TEXT NOT NULL,
                    head_sha TEXT NOT NULL,
                    plan_digest TEXT NOT NULL,
                    kind TEXT NOT NULL CHECK (kind IN ('part', 'integration', 'retry')),
                    part INTEGER,
                    execution_attempt INTEGER NOT NULL,
                    purpose TEXT NOT NULL,
                    run_id TEXT NOT NULL,
                    run_attempt TEXT NOT NULL,
                    expected_attempt TEXT NOT NULL,
                    state TEXT NOT NULL CHECK (state IN ('issued', 'active', 'completed')),
                    outcome TEXT,
                    created_at TEXT NOT NULL,
                    activated_at TEXT,
                    completed_at TEXT
                );
                """
            )
        finally:
            conn.close()

    @staticmethod
    def _transaction(conn: sqlite3.Connection) -> None:
        conn.execute("BEGIN IMMEDIATE")

    def _head(
        self, conn: sqlite3.Connection, repository: str, change_id: str, head_sha: str
    ) -> sqlite3.Row:
        row = conn.execute(
            "SELECT * FROM heads WHERE repository = ? AND change_id = ? AND head_sha = ?",
            (repository, change_id, head_sha),
        ).fetchone()
        if row is None:
            msg = "no reservation ledger exists for this pull request head"
            raise ReservationError("missing_ledger", msg)
        return row

    def _used(
        self, conn: sqlite3.Connection, repository: str, change_id: str, head_sha: str
    ) -> int:
        row = conn.execute(
            "SELECT COUNT(*) AS n FROM reservations WHERE repository = ? AND change_id = ? AND head_sha = ?",
            (repository, change_id, head_sha),
        ).fetchone()
        return int(row["n"])

    def _active(
        self, conn: sqlite3.Connection, repository: str, change_id: str, head_sha: str
    ) -> int:
        row = conn.execute(
            "SELECT COUNT(*) AS n FROM reservations WHERE repository = ? AND change_id = ? "
            "AND head_sha = ? AND state = 'active'",
            (repository, change_id, head_sha),
        ).fetchone()
        return int(row["n"])

    @staticmethod
    def _launch_rows(conn: sqlite3.Connection, launch_id: str) -> list[dict[str, Any]]:
        rows = conn.execute(
            "SELECT reservation_id, kind, part, state, execution_attempt FROM reservations "
            "WHERE launch_id = ? ORDER BY CASE kind WHEN 'integration' THEN 0 ELSE 1 END, "
            "COALESCE(part, 0), rowid",
            (launch_id,),
        ).fetchall()
        return [
            {
                "reservation_id": str(row["reservation_id"]),
                "kind": str(row["kind"]),
                "part": row["part"],
                "state": str(row["state"]),
                "execution_attempt": int(row["execution_attempt"]),
            }
            for row in rows
        ]

    def reserve_plan(
        self,
        *,
        repository: str,
        change_id: str,
        head_sha: str,
        base_sha: str,
        plan_digest: str,
        parts: int,
        max_runs: int,
        concurrency: int,
        run_id: str,
        run_attempt: str,
        job: str,
    ) -> dict[str, Any]:
        head_sha = _require_sha(head_sha, "head_sha")
        base_sha = _require_sha(base_sha, "base_sha")
        plan_digest = _require_digest(plan_digest, "plan_digest")
        parts = _require_int(parts, "parts", minimum=MIN_PARTS, maximum=MAX_PARTS)
        max_runs = _require_int(max_runs, "max_runs", minimum=MIN_MAX_RUNS, maximum=MAX_MAX_RUNS)
        concurrency = _require_int(
            concurrency, "concurrency", minimum=MIN_CONCURRENCY, maximum=MAX_CONCURRENCY
        )
        run_id = _require_digits(run_id, "run_id")
        run_attempt = _require_digits(run_attempt, "run_attempt")
        job = _require_str(job, "job")
        if job not in _PLAN_JOBS:
            msg = "job is not allowed to reserve a split plan"
            raise ReservationError("invalid_request", msg, status=422)
        change_id = _require_str(change_id, "change_id")
        if not change_id.startswith(f"{repository}#"):
            msg = "change_id does not belong to this repository"
            raise ReservationError("invalid_request", msg, status=422)
        idempotency = (
            f"plan:{repository}:{change_id}:{head_sha}:{run_id}:{run_attempt}:{job}:{plan_digest}"
        )
        conn = self._connect()
        try:
            self._transaction(conn)
            existing = conn.execute(
                "SELECT launch_id FROM launches WHERE idempotency_key = ?", (idempotency,)
            ).fetchone()
            if existing is not None:
                launch_id = str(existing["launch_id"])
                head = self._head(conn, repository, change_id, head_sha)
                conn.execute("COMMIT")
                return self._plan_response(
                    conn,
                    launch_id,
                    head,
                    parts,
                    used_before=self._used(conn, repository, change_id, head_sha),
                    lowered=False,
                    idempotent=True,
                    admissions=[],
                    plan_run_id=run_id,
                    plan_run_attempt=run_attempt,
                )
            head = conn.execute(
                "SELECT * FROM heads WHERE repository = ? AND change_id = ? AND head_sha = ?",
                (repository, change_id, head_sha),
            ).fetchone()
            before = self._used(conn, repository, change_id, head_sha)
            if head is None:
                effective_max = max_runs
                effective_concurrency = concurrency
                conn.execute(
                    "INSERT INTO heads (repository, change_id, head_sha, base_sha, max_runs, "
                    "effective_concurrency, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (
                        repository,
                        change_id,
                        head_sha,
                        base_sha,
                        effective_max,
                        effective_concurrency,
                        _now(),
                    ),
                )
            else:
                effective_max = min(int(head["max_runs"]), max_runs)
                effective_concurrency = min(int(head["effective_concurrency"]), concurrency)
                if effective_max < int(head["max_runs"]) or effective_concurrency < int(
                    head["effective_concurrency"]
                ):
                    conn.execute(
                        "UPDATE heads SET max_runs = ?, effective_concurrency = ? "
                        "WHERE repository = ? AND change_id = ? AND head_sha = ?",
                        (effective_max, effective_concurrency, repository, change_id, head_sha),
                    )
            needed = parts + 1
            if before + needed > effective_max:
                raise ReservationError(
                    "ceiling_exceeded",
                    f"plan needs {needed} run(s) with {before} already reserved, "
                    f"exceeding the ceiling of {effective_max}",
                )
            launch_id = str(uuid.uuid4())
            created = _now()
            conn.execute(
                "INSERT INTO launches (launch_id, repository, change_id, head_sha, run_id, "
                "run_attempt, job, plan_digest, parts, integration, idempotency_key, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)",
                (
                    launch_id,
                    repository,
                    change_id,
                    head_sha,
                    run_id,
                    run_attempt,
                    job,
                    plan_digest,
                    parts,
                    idempotency,
                    created,
                ),
            )
            for number in range(1, parts + 1):
                rid = str(uuid.uuid4())
                conn.execute(
                    "INSERT INTO reservations (reservation_id, launch_id, repository, change_id, "
                    "head_sha, kind, part, execution_attempt, state, plan_key, created_at) "
                    "VALUES (?, ?, ?, ?, ?, 'part', ?, 1, 'planned', ?, ?)",
                    (
                        rid,
                        launch_id,
                        repository,
                        change_id,
                        head_sha,
                        number,
                        f"{launch_id}:part:{number}",
                        created,
                    ),
                )
            integration_id = str(uuid.uuid4())
            conn.execute(
                "INSERT INTO reservations (reservation_id, launch_id, repository, change_id, "
                "head_sha, kind, part, execution_attempt, state, plan_key, created_at) "
                "VALUES (?, ?, ?, ?, ?, 'integration', NULL, 1, 'planned', ?, ?)",
                (
                    integration_id,
                    launch_id,
                    repository,
                    change_id,
                    head_sha,
                    f"{launch_id}:integration",
                    created,
                ),
            )
            admissions = self._issue_admissions(
                conn,
                launch_id=launch_id,
                repository=repository,
                change_id=change_id,
                head_sha=head_sha,
                plan_digest=plan_digest,
                parts=parts,
                run_id=run_id,
                run_attempt=run_attempt,
                created=created,
            )
            head = self._head(conn, repository, change_id, head_sha)
            response = self._plan_response(
                conn,
                launch_id,
                head,
                parts,
                used_before=before,
                lowered=False,
                idempotent=False,
                admissions=admissions,
                plan_run_id=run_id,
                plan_run_attempt=run_attempt,
            )
            conn.execute("COMMIT")
            return response
        except Exception:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

    def _issue_admissions(
        self,
        conn: sqlite3.Connection,
        *,
        launch_id: str,
        repository: str,
        change_id: str,
        head_sha: str,
        plan_digest: str,
        parts: int,
        run_id: str,
        run_attempt: str,
        created: str,
    ) -> list[dict[str, Any]]:
        """Issue non-transferable single-use admissions bound to this launch attempt."""
        admitted: list[dict[str, Any]] = []
        for number in range(1, parts + 1):
            row = conn.execute(
                "SELECT reservation_id FROM reservations WHERE launch_id = ? AND kind = 'part' "
                "AND part = ?",
                (launch_id, number),
            ).fetchone()
            assert row is not None
            token = secrets.token_urlsafe(32)
            conn.execute(
                "INSERT INTO admissions (token_hash, launch_id, reservation_id, repository, "
                "change_id, head_sha, plan_digest, kind, part, execution_attempt, purpose, "
                "run_id, run_attempt, expected_attempt, state, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, 'part', ?, 1, ?, ?, ?, ?, 'issued', ?)",
                (
                    _token_hash(token),
                    launch_id,
                    str(row["reservation_id"]),
                    repository,
                    change_id,
                    head_sha,
                    plan_digest,
                    number,
                    f"part:{number}:initial",
                    run_id,
                    run_attempt,
                    run_attempt,
                    created,
                ),
            )
            admitted.append(
                {
                    "purpose": f"part:{number}:initial",
                    "kind": "part",
                    "part": number,
                    "execution_attempt": 1,
                    "token": token,
                }
            )
            retry_token = secrets.token_urlsafe(32)
            conn.execute(
                "INSERT INTO admissions (token_hash, launch_id, reservation_id, repository, "
                "change_id, head_sha, plan_digest, kind, part, execution_attempt, purpose, "
                "run_id, run_attempt, expected_attempt, state, created_at) "
                "VALUES (?, ?, NULL, ?, ?, ?, ?, 'retry', ?, 2, ?, ?, ?, ?, 'issued', ?)",
                (
                    _token_hash(retry_token),
                    launch_id,
                    repository,
                    change_id,
                    head_sha,
                    plan_digest,
                    number,
                    f"part:{number}:retry",
                    run_id,
                    run_attempt,
                    run_attempt,
                    created,
                ),
            )
            admitted.append(
                {
                    "purpose": f"part:{number}:retry",
                    "kind": "retry",
                    "part": number,
                    "execution_attempt": 2,
                    "token": retry_token,
                }
            )
        integration_row = conn.execute(
            "SELECT reservation_id FROM reservations WHERE launch_id = ? AND kind = 'integration'",
            (launch_id,),
        ).fetchone()
        assert integration_row is not None
        token = secrets.token_urlsafe(32)
        conn.execute(
            "INSERT INTO admissions (token_hash, launch_id, reservation_id, repository, "
            "change_id, head_sha, plan_digest, kind, part, execution_attempt, purpose, "
            "run_id, run_attempt, expected_attempt, state, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, 'integration', NULL, 1, 'integration:initial', "
            "?, ?, ?, 'issued', ?)",
            (
                _token_hash(token),
                launch_id,
                str(integration_row["reservation_id"]),
                repository,
                change_id,
                head_sha,
                plan_digest,
                run_id,
                run_attempt,
                run_attempt,
                created,
            ),
        )
        admitted.append(
            {
                "purpose": "integration:initial",
                "kind": "integration",
                "part": None,
                "execution_attempt": 1,
                "token": token,
            }
        )
        return admitted

    def _plan_response(
        self,
        conn: sqlite3.Connection,
        launch_id: str,
        head: sqlite3.Row,
        parts: int,
        *,
        used_before: int,
        lowered: bool,
        idempotent: bool,
        admissions: list[dict[str, Any]],
        plan_run_id: str,
        plan_run_attempt: str,
    ) -> dict[str, Any]:
        rows = self._launch_rows(conn, launch_id)
        return {
            "schema_version": SCHEMA_VERSION,
            "kind": "mergecraft-split-reservation-plan",
            "launch_id": launch_id,
            "change_id": str(head["change_id"]),
            "head_sha": str(head["head_sha"]),
            "max_runs": int(head["max_runs"]),
            "concurrency": int(head["effective_concurrency"]),
            "effective_concurrency": int(head["effective_concurrency"]),
            "parts": parts,
            "integration": True,
            "used_runs_before": used_before,
            "used_runs_after": self._used(
                conn, str(head["repository"]), str(head["change_id"]), str(head["head_sha"])
            ),
            "reservations": rows,
            "admissions": admissions,
            "run_id": plan_run_id,
            "run_attempt": plan_run_attempt,
            "lowered": lowered,
            "idempotent": idempotent,
        }

    def _admission_for_token(self, conn: sqlite3.Connection, token: str) -> sqlite3.Row:
        token = _require_str(token, "admission token", max_length=500)
        row = conn.execute(
            "SELECT * FROM admissions WHERE token_hash = ?", (_token_hash(token),)
        ).fetchone()
        if row is None:
            msg = "admission token is not recognized"
            raise ReservationError("invalid_admission", msg, status=401)
        return row

    def begin(
        self,
        *,
        admission_token: str,
        change_id: str,
        head_sha: str,
        plan_digest: str,
        launch_id: str,
        kind: str,
        part: int | None,
        run_id: str,
        run_attempt: str,
        job: str,
        execution_attempt: int = 1,
    ) -> dict[str, Any]:
        head_sha = _require_sha(head_sha, "head_sha")
        plan_digest = _require_digest(plan_digest, "plan_digest")
        launch_id = _require_str(launch_id, "launch_id")
        change_id = _require_str(change_id, "change_id")
        run_id = _require_digits(run_id, "run_id")
        run_attempt = _require_digits(run_attempt, "run_attempt")
        job = _require_str(job, "job")
        kind = _require_str(kind, "kind")
        if kind not in _KIND_JOBS:
            msg = "kind must be part or integration"
            raise ReservationError("invalid_request", msg, status=422)
        execution_attempt = _require_int(
            execution_attempt, "execution_attempt", minimum=1, maximum=2
        )
        if kind == "part":
            part = _require_int(part, "part", minimum=1, maximum=MAX_PARTS)
        elif part is not None:
            msg = "integration reservations carry no part number"
            raise ReservationError("invalid_request", msg, status=422)
        conn = self._connect()
        try:
            self._transaction(conn)
            admission = self._admission_for_token(conn, admission_token)
            actual_kind = "part" if admission["kind"] == "retry" else str(admission["kind"])
            expected = (
                str(admission["repository"]),
                str(admission["change_id"]),
                str(admission["head_sha"]),
                str(admission["plan_digest"]),
                str(admission["launch_id"]),
                actual_kind,
                admission["part"],
                int(admission["execution_attempt"]),
            )
            given = (
                str(admission["repository"]),
                change_id,
                head_sha,
                plan_digest,
                launch_id,
                kind,
                part,
                execution_attempt,
            )
            if expected != given:
                msg = "admission does not bind this plan, head, part or attempt"
                raise ReservationError("admission_mismatch", msg, status=403)
            if run_id != str(admission["run_id"]):
                msg = "admission belongs to another workflow run"
                raise ReservationError("admission_mismatch", msg, status=403)
            if run_attempt != str(admission["expected_attempt"]):
                msg = "admission belongs to another workflow attempt"
                raise ReservationError("stale_admission", msg, status=403)
            if job != _KIND_JOBS[kind]:
                msg = "job does not match reservation kind"
                raise ReservationError("invalid_request", msg, status=422)
            if admission["state"] != "issued":
                msg = "admission token was already used"
                raise ReservationError("admission_used", msg, status=409)
            repository = str(admission["repository"])
            head = self._head(conn, repository, change_id, head_sha)
            now = _now()
            if admission["kind"] == "retry":
                previous = conn.execute(
                    "SELECT * FROM reservations WHERE launch_id = ? AND kind = 'part' AND part = ?",
                    (launch_id, part),
                ).fetchone()
                if previous is None or previous["state"] == "planned":
                    msg = "no planned part reservation exists for this launch"
                    raise ReservationError("reservation_missing", msg)
                if previous["state"] == "active":
                    msg = "the first execution of this part is still active"
                    raise ReservationError("part_still_active", msg)
                if int(admission["execution_attempt"]) != 2:
                    msg = "retry admission must use execution attempt 2"
                    raise ReservationError("invalid_request", msg, status=422)
                retried = conn.execute(
                    "SELECT COUNT(*) AS n FROM reservations WHERE launch_id = ? AND part = ? "
                    "AND kind = 'retry'",
                    (launch_id, part),
                ).fetchone()
                if int(retried["n"]) > 0:
                    msg = "this part has already used its one allowed retry"
                    raise ReservationError("retry_exhausted", msg)
                if previous["outcome"] == "finished":
                    msg = "a completed part is never retried"
                    raise ReservationError("retry_forbidden", msg)
                used = self._used(conn, repository, change_id, head_sha)
                if used + 1 > int(head["max_runs"]):
                    msg = f"retry would exceed the ceiling of {int(head['max_runs'])} runs"
                    raise ReservationError("ceiling_exceeded", msg)
                self._check_capacity(conn, head)
                rid = str(uuid.uuid4())
                conn.execute(
                    "INSERT INTO reservations (reservation_id, launch_id, repository, change_id, "
                    "head_sha, kind, part, execution_attempt, state, run_id, run_attempt, job, "
                    "plan_key, begin_key, created_at, started_at) "
                    "VALUES (?, ?, ?, ?, ?, 'retry', ?, ?, 'active', ?, ?, ?, ?, ?, ?, ?)",
                    (
                        rid,
                        launch_id,
                        repository,
                        change_id,
                        head_sha,
                        part,
                        execution_attempt,
                        run_id,
                        run_attempt,
                        job,
                        f"{launch_id}:retry:{part}:{rid}",
                        f"admission:{_token_hash(admission_token)}",
                        now,
                        now,
                    ),
                )
                conn.execute(
                    "UPDATE admissions SET state = 'active', reservation_id = ?, activated_at = ? "
                    "WHERE token_hash = ?",
                    (rid, now, admission["token_hash"]),
                )
            else:
                if execution_attempt != 1:
                    msg = "initial admission must use execution attempt 1"
                    raise ReservationError("invalid_request", msg, status=422)
                planned = conn.execute(
                    "SELECT * FROM reservations WHERE reservation_id = ? AND launch_id = ?",
                    (admission["reservation_id"], launch_id),
                ).fetchone()
                if planned is None or planned["state"] != "planned":
                    msg = "the planned reservation for this admission is unavailable"
                    raise ReservationError("reservation_missing", msg)
                self._check_capacity(conn, head)
                rid = str(planned["reservation_id"])
                conn.execute(
                    "UPDATE reservations SET state = 'active', run_id = ?, run_attempt = ?, job = ?, "
                    "execution_attempt = ?, begin_key = ?, started_at = ? WHERE reservation_id = ?",
                    (
                        run_id,
                        run_attempt,
                        job,
                        execution_attempt,
                        f"admission:{_token_hash(admission_token)}",
                        now,
                        rid,
                    ),
                )
                conn.execute(
                    "UPDATE admissions SET state = 'active', activated_at = ? WHERE token_hash = ?",
                    (now, admission["token_hash"]),
                )
            row = conn.execute(
                "SELECT * FROM reservations WHERE reservation_id = ?", (rid,)
            ).fetchone()
            response = self._admission(row, head, conn, idempotent=False)
            conn.execute("COMMIT")
            return response
        except Exception:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

    def _check_capacity(self, conn: sqlite3.Connection, head: sqlite3.Row) -> None:
        active = self._active(
            conn, str(head["repository"]), str(head["change_id"]), str(head["head_sha"])
        )
        limit = int(head["effective_concurrency"])
        if active >= limit:
            msg = f"{active} run(s) already active at concurrency limit {limit}"
            raise ReservationError("concurrency_busy", msg)

    def _admission(
        self,
        row: sqlite3.Row,
        head: sqlite3.Row,
        conn: sqlite3.Connection,
        *,
        idempotent: bool,
    ) -> dict[str, Any]:
        repository = str(head["repository"])
        change_id = str(head["change_id"])
        head_sha = str(head["head_sha"])
        launch = conn.execute(
            "SELECT plan_digest FROM launches WHERE launch_id = ?", (row["launch_id"],)
        ).fetchone()
        assert launch is not None
        return {
            "schema_version": SCHEMA_VERSION,
            "kind": "mergecraft-split-reservation-admission",
            "admitted": True,
            "idempotent": idempotent,
            "repository": repository,
            "change_id": change_id,
            "plan_digest": str(launch["plan_digest"]),
            "reservation_id": str(row["reservation_id"]),
            "launch_id": str(row["launch_id"]),
            "head_sha": head_sha,
            "reservation_kind": str(row["kind"]),
            "part": row["part"],
            "retry": str(row["kind"]) == "retry",
            "execution_attempt": int(row["execution_attempt"]),
            "run_id": str(row["run_id"]),
            "run_attempt": str(row["run_attempt"]),
            "job": str(row["job"]),
            "state": str(row["state"]),
            "max_runs": int(head["max_runs"]),
            "effective_concurrency": int(head["effective_concurrency"]),
            "active_leases": self._active(conn, repository, change_id, head_sha),
            "used_runs": self._used(conn, repository, change_id, head_sha),
        }

    def complete(
        self,
        *,
        admission_token: str,
        change_id: str,
        head_sha: str,
        reservation_id: str,
        run_id: str,
        run_attempt: str,
        job: str,
        outcome: str,
    ) -> dict[str, Any]:
        head_sha = _require_sha(head_sha, "head_sha")
        reservation_id = _require_str(reservation_id, "reservation_id")
        run_id = _require_digits(run_id, "run_id")
        run_attempt = _require_digits(run_attempt, "run_attempt")
        job = _require_str(job, "job")
        outcome = _require_str(outcome, "outcome")
        if outcome not in {"finished", "unfinished"}:
            msg = "outcome must be finished or unfinished"
            raise ReservationError("invalid_request", msg, status=422)
        conn = self._connect()
        try:
            self._transaction(conn)
            admission = self._admission_for_token(conn, admission_token)
            if (
                str(admission["change_id"]) != change_id
                or str(admission["head_sha"]) != head_sha
                or str(admission["run_id"]) != run_id
                or str(admission["expected_attempt"]) != run_attempt
            ):
                msg = "admission belongs to another change, head, run or attempt"
                raise ReservationError("admission_mismatch", msg, status=403)
            if admission["reservation_id"] != reservation_id:
                msg = "completion does not match the admitted reservation"
                raise ReservationError("admission_mismatch", msg, status=403)
            expected_job = _KIND_JOBS[
                "part" if admission["kind"] == "retry" else str(admission["kind"])
            ]
            if job != expected_job:
                msg = "completion job does not match the admission"
                raise ReservationError("admission_mismatch", msg, status=403)
            repository = str(admission["repository"])
            head = self._head(conn, repository, change_id, head_sha)
            if admission["state"] == "completed":
                if admission["outcome"] != outcome:
                    msg = "admission already completed with another outcome"
                    raise ReservationError("outcome_conflict", msg)
            elif admission["state"] != "active":
                msg = "only an active admission can complete"
                raise ReservationError("not_active", msg)
            else:
                now = _now()
                conn.execute(
                    "UPDATE reservations SET state = 'completed', completed_at = ?, outcome = ? "
                    "WHERE reservation_id = ?",
                    (now, outcome, reservation_id),
                )
                conn.execute(
                    "UPDATE admissions SET state = 'completed', completed_at = ?, outcome = ? "
                    "WHERE token_hash = ?",
                    (now, outcome, admission["token_hash"]),
                )
            row = conn.execute(
                "SELECT * FROM reservations WHERE reservation_id = ?", (reservation_id,)
            ).fetchone()
            response = {
                "schema_version": SCHEMA_VERSION,
                "kind": "mergecraft-split-reservation-completion",
                "repository": repository,
                "change_id": change_id,
                "head_sha": head_sha,
                "launch_id": str(admission["launch_id"]),
                "plan_digest": str(admission["plan_digest"]),
                "reservation_id": reservation_id,
                "run_id": run_id,
                "run_attempt": run_attempt,
                "job": job,
                "state": "completed",
                "outcome": outcome,
                "active_leases": self._active(conn, repository, change_id, head_sha),
                "effective_concurrency": int(head["effective_concurrency"]),
                "used_runs": self._used(conn, repository, change_id, head_sha),
            }
            assert row is not None
            conn.execute("COMMIT")
            return response
        except Exception:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

    def report_throttle(
        self,
        *,
        admission_token: str,
        change_id: str,
        head_sha: str,
        launch_id: str,
        part: int | None,
        run_id: str,
        run_attempt: str,
        job: str,
        execution_attempt: int = 1,
    ) -> dict[str, Any]:
        head_sha = _require_sha(head_sha, "head_sha")
        launch_id = _require_str(launch_id, "launch_id")
        run_id = _require_digits(run_id, "run_id")
        run_attempt = _require_digits(run_attempt, "run_attempt")
        job = _require_str(job, "job")
        if job != "split-part":
            msg = "only a part may report provider throttling"
            raise ReservationError("invalid_request", msg, status=422)
        if part is not None:
            part = _require_int(part, "part", minimum=1, maximum=MAX_PARTS)
        execution_attempt = _require_int(
            execution_attempt, "execution_attempt", minimum=1, maximum=2
        )
        conn = self._connect()
        try:
            self._transaction(conn)
            admission = self._admission_for_token(conn, admission_token)
            if admission["kind"] not in {"part", "retry"}:
                msg = "only a part admission may report throttling"
                raise ReservationError("invalid_request", msg, status=422)
            if (
                str(admission["change_id"]) != change_id
                or str(admission["head_sha"]) != head_sha
                or str(admission["launch_id"]) != launch_id
                or admission["part"] != part
                or int(admission["execution_attempt"]) != execution_attempt
                or str(admission["run_id"]) != run_id
                or str(admission["expected_attempt"]) != run_attempt
                or admission["state"] != "active"
            ):
                msg = "admission does not bind this active part attempt"
                raise ReservationError("admission_mismatch", msg, status=403)
            repository = str(admission["repository"])
            head = self._head(conn, repository, change_id, head_sha)
            key = f"throttle:{admission['token_hash']}"
            existing = conn.execute(
                "SELECT idempotency_key FROM throttle_reports WHERE idempotency_key = ?", (key,)
            ).fetchone()
            before = int(head["effective_concurrency"])
            after = before
            if existing is None:
                conn.execute(
                    "INSERT INTO throttle_reports (idempotency_key, repository, change_id, head_sha, "
                    "run_id, run_attempt, job, part, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (key, repository, change_id, head_sha, run_id, run_attempt, job, part, _now()),
                )
                after = max(1, before - 1)
                if after != before:
                    conn.execute(
                        "UPDATE heads SET effective_concurrency = ? WHERE repository = ? "
                        "AND change_id = ? AND head_sha = ?",
                        (after, repository, change_id, head_sha),
                    )
            response = {
                "schema_version": SCHEMA_VERSION,
                "kind": "mergecraft-split-reservation-throttle",
                "repository": repository,
                "change_id": change_id,
                "head_sha": head_sha,
                "launch_id": launch_id,
                "part": part,
                "run_id": run_id,
                "run_attempt": run_attempt,
                "job": job,
                "execution_attempt": execution_attempt,
                "changed": before != after,
                "effective_concurrency": after,
                "previous_concurrency": before,
                "idempotent": existing is not None,
            }
            conn.execute("COMMIT")
            return response
        except Exception:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()


class PlanRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    change_id: str
    head_sha: str
    base_sha: str
    plan_digest: str
    parts: int
    max_runs: int = Field(alias="maxRuns")
    concurrency: int
    run_id: str = Field(alias="runId")
    run_attempt: str = Field(alias="runAttempt")
    job: str


class BeginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    change_id: str
    head_sha: str
    plan_digest: str
    launch_id: str = Field(alias="launchId")
    kind: str
    part: int | None = None
    run_id: str = Field(alias="runId")
    run_attempt: str = Field(alias="runAttempt")
    job: str
    execution_attempt: int = Field(default=1, alias="executionAttempt")


class CompleteRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    change_id: str
    head_sha: str
    reservation_id: str = Field(alias="reservationId")
    run_id: str = Field(alias="runId")
    run_attempt: str = Field(alias="runAttempt")
    job: str
    outcome: str


class ThrottleRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    change_id: str
    head_sha: str
    launch_id: str = Field(alias="launchId")
    part: int | None = None
    run_id: str = Field(alias="runId")
    run_attempt: str = Field(alias="runAttempt")
    job: str
    execution_attempt: int = Field(default=1, alias="executionAttempt")


def _identity(claims: dict[str, Any], *, run_id: str, run_attempt: str) -> tuple[str, str, str]:
    repository = str(claims["repository"])
    token_run = str(claims["run_id"])
    token_attempt = str(claims["run_attempt"])
    if token_run != run_id or token_attempt != run_attempt:
        raise HTTPException(
            status_code=403,
            detail={
                "code": "binding_mismatch",
                "message": "request run id and attempt must match the signed token",
            },
        )
    return repository, token_run, token_attempt


def create_app(db_path: str | Path, verifier: OidcVerifier) -> FastAPI:
    store = ReservationStore(db_path)
    app = FastAPI(title="mergecraft split reservations", docs_url=None, redoc_url=None)
    app.state.store = store
    app.state.verifier = verifier

    def authenticate(authorization: str | None) -> dict[str, Any]:
        if not authorization or not authorization.startswith("Bearer "):
            raise HTTPException(status_code=401, detail="missing bearer token")
        token = authorization.removeprefix("Bearer ").strip()
        if not token:
            raise HTTPException(status_code=401, detail="missing bearer token")
        try:
            return verifier.verify(token)
        except AuthError as err:
            raise HTTPException(status_code=401, detail=str(err)) from err

    def handle(call: Callable[[], dict[str, Any]]) -> dict[str, Any]:
        try:
            return call()
        except ReservationError as err:
            raise HTTPException(
                status_code=err.status,
                detail={"code": err.code, "message": err.message},
            ) from err

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.post("/v1/split/plans")
    def post_plan(
        body: PlanRequest, authorization: str | None = Header(default=None)
    ) -> dict[str, Any]:
        claims = authenticate(authorization)
        repository, run_id, attempt = _identity(
            claims, run_id=body.run_id, run_attempt=body.run_attempt
        )
        return handle(
            lambda: store.reserve_plan(
                repository=repository,
                change_id=body.change_id,
                head_sha=body.head_sha,
                base_sha=body.base_sha,
                plan_digest=body.plan_digest,
                parts=body.parts,
                max_runs=body.max_runs,
                concurrency=body.concurrency,
                run_id=run_id,
                run_attempt=attempt,
                job=body.job,
            )
        )

    def admission_token(authorization: str | None) -> str:
        if not authorization or not authorization.startswith("Bearer "):
            raise HTTPException(status_code=401, detail="missing admission token")
        token = authorization.removeprefix("Bearer ").strip()
        if not token:
            raise HTTPException(status_code=401, detail="missing admission token")
        return token

    @app.post("/v1/split/begin")
    def post_begin(
        body: BeginRequest, authorization: str | None = Header(default=None)
    ) -> dict[str, Any]:
        token = admission_token(authorization)
        return handle(
            lambda: store.begin(
                admission_token=token,
                change_id=body.change_id,
                head_sha=body.head_sha,
                plan_digest=body.plan_digest,
                launch_id=body.launch_id,
                kind=body.kind,
                part=body.part,
                run_id=body.run_id,
                run_attempt=body.run_attempt,
                job=body.job,
                execution_attempt=body.execution_attempt,
            )
        )

    @app.post("/v1/split/complete")
    def post_complete(
        body: CompleteRequest, authorization: str | None = Header(default=None)
    ) -> dict[str, Any]:
        token = admission_token(authorization)
        return handle(
            lambda: store.complete(
                admission_token=token,
                change_id=body.change_id,
                head_sha=body.head_sha,
                reservation_id=body.reservation_id,
                run_id=body.run_id,
                run_attempt=body.run_attempt,
                job=body.job,
                outcome=body.outcome,
            )
        )

    @app.post("/v1/split/throttle")
    def post_throttle(
        body: ThrottleRequest, authorization: str | None = Header(default=None)
    ) -> dict[str, Any]:
        token = admission_token(authorization)
        return handle(
            lambda: store.report_throttle(
                admission_token=token,
                change_id=body.change_id,
                head_sha=body.head_sha,
                launch_id=body.launch_id,
                part=body.part,
                run_id=body.run_id,
                run_attempt=body.run_attempt,
                job=body.job,
                execution_attempt=body.execution_attempt,
            )
        )

    return app


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Split-review reservation service")
    commands = parser.add_subparsers(required=True)
    serve = commands.add_parser("serve", help="run the transactional reservation API")
    serve.add_argument("--db", required=True)
    serve.add_argument("--repository", required=True)
    serve.add_argument("--audience", required=True)
    serve.add_argument("--workflow-ref", required=True)
    serve.add_argument("--issuer", default=OIDC_ISSUER)
    serve.add_argument("--jwks-uri", default=OIDC_JWKS_URI)
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8787)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    verifier = OidcVerifier(
        repository=args.repository,
        audience=args.audience,
        workflow_ref=args.workflow_ref,
        issuer=args.issuer,
        jwks_uri=args.jwks_uri,
    )
    app = create_app(args.db, verifier)
    try:
        import uvicorn
    except ImportError:
        print(json.dumps({"error": "uvicorn is required to serve"}))
        return 1
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
