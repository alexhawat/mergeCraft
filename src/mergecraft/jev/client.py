"""Pinned async Jev client: retry, trace, cost, kill-switch.

Wraps TypeSafe's ``AsyncTypeSafeClient`` behind the :class:`JevTransport`
seam. Tests pass a recorded transport; CI makes zero live TypeSafe calls.

Exports:
    PINNED_MODEL: Versioned Jev model id.
    TYPESAFE_API_KEY_ENV: Credential environment variable.
    TypeSafeAPIError: HTTP/API failure with ``status_code`` and ``code``.
    AsyncJevClient: Public async client.
    JevTransport: Async ``system_one`` seam — recorded in tests, live in production.
    LiveTypeSafeTransport: Dispatch through ``AsyncTypeSafeClient``.
    map_typesafe_error: Map ``TypeSafeAPIError`` onto ``ProviderFailureClass``.
    mapped_retry_policy: TypeSafe ``RetryPolicy`` using repo retry conventions.
"""

from __future__ import annotations

import os
import time
from typing import TYPE_CHECKING, Any, Protocol

from loguru import logger
from tenacity import AsyncRetrying, retry_if_exception

from mergecraft.jev.architecture import filter_state_for_pack
from mergecraft.jev.cost import TokenBudget, compute_cost
from mergecraft.jev.types import (
    PINNED_MODEL,
    JevCallResult,
    JevError,
    SystemOneResponse,
    parse_system_one_response,
)
from mergecraft.tracing.genai import (
    request_attrs,
    response_attrs,
    usage_attrs,
    usage_unavailable_attrs,
)
from mergecraft.utils.fence import Fence
from mergecraft.utils.provider_failure import ProviderFailureClass
from mergecraft.utils.retry_policy import DEFAULT_STOP, DEFAULT_WAIT

if TYPE_CHECKING:
    from mergecraft.config.settings import JevSettings
    from mergecraft.tracing import Tracer

TYPESAFE_API_KEY_ENV: str = "TYPESAFE_API_KEY"

# TypeSafe RetryPolicy.max_retries is "retries after the first attempt".
# DEFAULT_STOP is stop_after_attempt(3) → 2 retries.
_TYPESAFE_MAX_RETRIES: int = 2
_TYPESAFE_BACKOFF_INITIAL: float = 0.5
_TYPESAFE_BACKOFF_MAX: float = 8.0
_TYPESAFE_RETRY_TIMEOUT: float = 30.0


class TypeSafeAPIError(Exception):
    """TypeSafe HTTP/API failure with the fields the provider-failure path needs.

    The SDK class uses ``status`` and has no ``code``. This wrapper is the
    seam tests and ``map_typesafe_error`` share; live SDK errors are adapted
    into it before they leave the client.
    """

    def __init__(
        self,
        message: str = "",
        *,
        status_code: int,
        code: str,
        body: object | None = None,
    ) -> None:
        super().__init__(message or code)
        self.status_code = status_code
        self.code = code
        self.body = body


class JevTransport(Protocol):
    """Async ``system_one`` seam — recorded in CI, live TypeSafe in production."""

    calls: int
    last_model: str | None

    async def system_one(
        self,
        *,
        state: dict[str, Any],
        questions: dict[str, Any],
        model: str,
    ) -> SystemOneResponse: ...


def map_typesafe_error(exc: TypeSafeAPIError) -> ProviderFailureClass:
    """Map a TypeSafe HTTP error onto the repo provider-failure taxonomy.

    Args:
        exc: Structured TypeSafe failure.

    Returns:
        ProviderFailureClass: ``RETRYABLE`` for 429 / 5xx (repo retry
        convention); ``PERMANENT`` for other 4xx.
    """
    if exc.status_code == 429 or exc.status_code >= 500:
        return ProviderFailureClass.RETRYABLE
    return ProviderFailureClass.PERMANENT


def mapped_retry_policy() -> Any:
    """Build a TypeSafe ``RetryPolicy`` from ``utils.retry_policy`` conventions.

    Returns:
        typesafe_sdk.RetryPolicy: 3 attempts, 429+5xx, backoff max 8s.
    """
    from typesafe_sdk import RetryPolicy

    return RetryPolicy(
        max_retries=_TYPESAFE_MAX_RETRIES,
        backoff_initial=_TYPESAFE_BACKOFF_INITIAL,
        backoff_max=_TYPESAFE_BACKOFF_MAX,
        http_statuses={429, *range(500, 600)},
        timeout=_TYPESAFE_RETRY_TIMEOUT,
    )


def _is_retryable_typesafe(exc: BaseException) -> bool:
    return isinstance(exc, TypeSafeAPIError) and (exc.status_code == 429 or exc.status_code >= 500)


class LiveTypeSafeTransport:
    """Dispatch through ``AsyncTypeSafeClient``. Unused in CI."""

    def __init__(self, *, api_key: str) -> None:
        self._api_key = api_key
        self.calls = 0
        self.last_model: str | None = None

    async def system_one(
        self,
        *,
        state: dict[str, Any],
        questions: dict[str, Any],
        model: str,
    ) -> SystemOneResponse:
        from typesafe_sdk import AsyncTypeSafeClient

        self.calls += 1
        self.last_model = model
        try:
            async with AsyncTypeSafeClient(
                api_key=self._api_key,
                model=PINNED_MODEL,
                retry=mapped_retry_policy(),
            ) as sdk:
                response = await sdk.system_one(
                    state=state,
                    questions=questions,
                    model=model,
                )
        except Exception as exc:
            raise _adapt_sdk_error(exc) from exc
        return _response_from_sdk(response)


def _adapt_sdk_error(exc: BaseException) -> TypeSafeAPIError:
    status = getattr(exc, "status", None)
    if not isinstance(status, int):
        status = getattr(exc, "status_code", None)
    body = getattr(exc, "body", None)
    if not isinstance(status, int):
        code = _code_from_sdk_body(body) or "transport_error"
        return TypeSafeAPIError(str(exc), status_code=0, code=code, body=body)
    code = _code_from_sdk_body(body) or type(exc).__name__
    return TypeSafeAPIError(str(exc), status_code=status, code=code, body=body)


def _code_from_sdk_body(body: object) -> str | None:
    if isinstance(body, dict):
        error = body.get("error")
        if isinstance(error, dict):
            for key in ("code", "type"):
                value = error.get(key)
                if isinstance(value, str) and value:
                    return value
        for key in ("code", "type"):
            value = body.get(key)
            if isinstance(value, str) and value:
                return value
    return None


def _response_from_sdk(response: object) -> SystemOneResponse:
    usage = getattr(response, "usage", None)
    answers_obj = getattr(response, "answers", {}) or {}
    raw: dict[str, Any] = {
        "request_id": getattr(response, "request_id", None),
        "model": getattr(response, "model", PINNED_MODEL),
        "usage": {
            "input_tokens": getattr(usage, "input_tokens", None),
            "output_tokens": getattr(usage, "output_tokens", None),
        },
        "answers": {
            str(name): _answer_to_mapping(answer) for name, answer in dict(answers_obj).items()
        },
    }
    return parse_system_one_response(raw)


def _answer_to_mapping(answer: object) -> dict[str, Any]:
    """Convert an SDK answer object into mergeCraft's raw mapping form.

    SDK 0.7 answer models are pydantic and ``model_dump()`` includes the
    wire discriminator (``type``); mergeCraft's strict answer models dispatch
    on payload keys instead, so the discriminator is dropped at this seam.
    """
    if isinstance(answer, dict):
        return {str(key): value for key, value in answer.items() if key != "type"}
    dump = getattr(answer, "model_dump", None)
    dumped = dump() if callable(dump) else None
    if isinstance(dumped, dict):
        return {str(key): value for key, value in dumped.items() if key != "type"}
    mapped: dict[str, Any] = {}
    for key in ("noul", "choice", "confidence", "score", "probabilities", "legend"):
        if hasattr(answer, key):
            mapped[key] = getattr(answer, key)
    return mapped


def _resolve_api_key(explicit: str | None) -> str | None:
    if explicit is not None and explicit.strip():
        return explicit.strip()
    from mergecraft.config.env import LocalDotEnv

    token = LocalDotEnv.from_env(os.environ).TYPESAFE_API_KEY
    env = token.get_secret_value().strip() if token is not None else ""
    return env or None


class AsyncJevClient:
    """Pinned async Jev client. Disabled / no-credential paths skip, never fail."""

    def __init__(
        self,
        *,
        api_key: str | None = None,
        transport: JevTransport | None = None,
        settings: JevSettings | None = None,
        budget: TokenBudget | None = None,
        tracer: Tracer | None = None,
    ) -> None:
        self._settings = settings
        self._api_key = _resolve_api_key(api_key)
        self.transport = transport
        self._tracer = tracer
        self._model = settings.model if settings is not None else PINNED_MODEL
        self._explicit_budget = budget
        self._fallback_budget: TokenBudget | None = None

    @property
    def _budget(self) -> TokenBudget:
        """Explicit constructor cap, else the bound run cap, else a local fallback.

        ``current_run_budget`` is read at use time so a client built before
        ``bind_run_budget`` still shares the per-run cap.
        """
        from mergecraft.agents.token_budget import current_run_budget, token_budget_for

        if self._explicit_budget is not None:
            return self._explicit_budget
        bound = current_run_budget()
        if bound is not None:
            return bound
        if self._fallback_budget is None:
            self._fallback_budget = token_budget_for(
                model=self._model, max_tokens=_budget_tokens(self._settings)
            )
        return self._fallback_budget

    def availability_skip(self, *, pack_id: str | None = None) -> JevCallResult | None:
        """Return an honest skip when this client must not dispatch.

        Args:
            pack_id: Optional pack to honor ``JevSettings.packs``.

        Returns:
            JevCallResult | None: A skip result, or ``None`` when a call may proceed.
        """
        if self._settings is not None and not self._settings.enabled:
            return _skip("disabled")
        if pack_id is not None and not _pack_enabled(self._settings, pack_id):
            return _skip("disabled")
        if self._api_key is None:
            return _skip("credential_absent")
        from mergecraft.agents.token_budget import apply_kill_switch

        if apply_kill_switch(self._budget) == "kill_switch":
            return _skip("kill_switch")
        return None

    async def call(
        self,
        *,
        state: dict[str, Any] | None,
        pack_id: str,
        unit_id: str,
        trust_tier: str = "untrusted",
        ratchet_applied: bool = False,
        questions: dict[str, Any] | None = None,
    ) -> JevCallResult:
        """Ask Jev one question pack about ``state``.

        Args:
            state: Structured unit payload. ``None`` is ``invalid_state``.
            pack_id: Versioned question-pack id recorded on the span.
            unit_id: Stable unit id recorded on the span.
            trust_tier: ``trusted`` or ``untrusted``. Defaults to
                ``untrusted`` so a caller that omits it keeps the nonce
                fence rather than silently losing it.
            ratchet_applied: Whether the one-way ratchet is in force.
            questions: Optional question dict forwarded to the transport.

        Returns:
            JevCallResult: A completed call or an honest skip.
        """
        skipped = self.availability_skip(pack_id=pack_id)
        if skipped is not None:
            return skipped
        if state is None:
            raise JevError("system_one state must be a mapping", code="invalid_state")

        transport = self._require_transport()
        started = time.perf_counter()
        call_questions = questions or {}
        call_state = filter_state_for_pack(
            pack_id,
            state,
            trust_tier=trust_tier,
            fence=Fence() if trust_tier == "untrusted" else None,
        )
        if isinstance(transport, LiveTypeSafeTransport):
            response = await transport.system_one(
                state=call_state, questions=call_questions, model=self._model
            )
        else:
            response = await self._dispatch(
                transport, state=call_state, questions=call_questions, model=self._model
            )
        latency_ms = (time.perf_counter() - started) * 1000.0
        usage = response.usage
        assessment = compute_cost(
            model=response.model,
            input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens,
        )
        from mergecraft.agents.token_budget import record_provider_usage

        accepted = record_provider_usage(
            self._budget,
            input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens,
        )
        if not accepted:
            logger.warning(
                "jev kill-switch armed after call unit_id={} pack_id={}", unit_id, pack_id
            )
        logger.info(
            "jev call complete model={} pack_id={} unit_id={} input_tokens={} output_tokens={}",
            response.model,
            pack_id,
            unit_id,
            usage.input_tokens,
            usage.output_tokens,
        )
        self._emit_span(
            pack_id=pack_id,
            unit_id=unit_id,
            trust_tier=trust_tier,
            ratchet_applied=ratchet_applied,
            response=response,
            cost_usd=assessment.cost_usd,
        )
        return JevCallResult(
            skipped=False,
            available=True,
            incomplete=False,
            model=response.model,
            response=response,
            latency_ms=latency_ms,
            cost_known=assessment.cost_known,
            cost_usd=assessment.cost_usd,
        )

    async def _dispatch(
        self,
        transport: JevTransport,
        *,
        state: dict[str, Any],
        questions: dict[str, Any],
        model: str,
    ) -> SystemOneResponse:
        async for attempt in AsyncRetrying(
            retry=retry_if_exception(_is_retryable_typesafe),
            wait=DEFAULT_WAIT,
            stop=DEFAULT_STOP,
            reraise=True,
        ):
            with attempt:
                return await transport.system_one(
                    state=state,
                    questions=questions,
                    model=model,
                )
        raise TypeSafeAPIError("retry exhausted", status_code=500, code="server_error")

    def _require_transport(self) -> JevTransport:
        if self.transport is not None:
            return self.transport
        if self._api_key is None:
            raise JevError("jev transport missing and credential absent", code="credential_absent")
        live = LiveTypeSafeTransport(api_key=self._api_key)
        self.transport = live
        return live

    def _emit_span(
        self,
        *,
        pack_id: str,
        unit_id: str,
        trust_tier: str,
        ratchet_applied: bool,
        response: SystemOneResponse,
        cost_usd: float | None,
    ) -> None:
        tracer = self._tracer
        if tracer is None:
            return
        attrs: dict[str, Any] = {}
        attrs.update(request_attrs(model=self._model))
        attrs.update(response_attrs(model=response.model))
        if response.usage.input_tokens is None or response.usage.output_tokens is None:
            attrs.update(usage_unavailable_attrs())
        attrs.update(
            usage_attrs(
                input_tokens=response.usage.input_tokens,
                output_tokens=response.usage.output_tokens,
                cost_usd=cost_usd,
            )
        )
        attrs["mergecraft.jev.unit_id"] = unit_id
        attrs["mergecraft.jev.pack_id"] = pack_id
        attrs["mergecraft.jev.trust_tier"] = trust_tier
        attrs["mergecraft.jev.ratchet_applied"] = ratchet_applied
        with tracer.start_span("llm.call") as span:
            for key, value in attrs.items():
                span.set_attribute(key, value)


def _pack_enabled(settings: JevSettings | None, pack_id: str) -> bool:
    from mergecraft.config.settings import default_settings

    packs = settings.packs if settings is not None else default_settings().jev.packs
    return bool(packs.get(pack_id, True))


def _budget_tokens(settings: JevSettings | None) -> int:
    if settings is not None:
        return settings.budget_tokens
    return 250_000


def _skip(reason: str) -> JevCallResult:
    logger.info("jev skip reason={}", reason)
    return JevCallResult(
        skipped=True,
        available=False,
        incomplete=False,
        reason=reason,
    )


__all__ = [
    "PINNED_MODEL",
    "TYPESAFE_API_KEY_ENV",
    "AsyncJevClient",
    "JevError",
    "JevTransport",
    "LiveTypeSafeTransport",
    "TypeSafeAPIError",
    "map_typesafe_error",
    "mapped_retry_policy",
]
