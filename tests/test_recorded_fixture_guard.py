"""No test builds an external provider or GitHub shape outside the loader (D10).

A provider stream event or a GitHub error body written inline in a parser test
is a guess about what the service sends. The corpus under
``tests/fixtures/recorded`` and ``tests/support/recorded.py`` are the one place
an external shape may live; ``tests/support/github_error_bodies.py`` keeps the
kinds no capture covers yet.

``ALLOW_LIST`` is the snapshot of files that still build a shape inline, each
with its reason. It only shrinks: a migrated file is removed from
``ALLOW_LIST``, and the frozen snapshot below keeps the ratchet honest.
"""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Final

import pytest

TESTS_ROOT: Final[Path] = Path(__file__).resolve().parent

#: Provider stream events the harnesses parse.
PROVIDER_EVENT_TYPES: Final[frozenset[str]] = frozenset(
    {
        "result",
        "init",
        "message",
        "tool_use",
        "tool_result",
        "thread.started",
        "item.completed",
        "turn.completed",
        "step_finish",
        "step_start",
        "error",
    }
)

#: Directories whose tests assert how a provider stream is parsed.
PROVIDER_SCAN_PREFIXES: Final[tuple[str, ...]] = ("tests/agents/", "tests/tracing/streaming/")

#: GitHub refusal statuses whose body a parser test must not invent.
GITHUB_ERROR_STATUSES: Final[frozenset[int]] = frozenset({403, 422, 429}) | frozenset(
    range(500, 600)
)

#: Modules that own the external shapes and are allowed to build them.
SHAPE_OWNERS: Final[frozenset[str]] = frozenset(
    {"tests/support/recorded.py", "tests/support/github_error_bodies.py"}
)

#: Files that still build an external shape inline, with the reason.
#:
#: ``structural`` files drive control flow with a shape; ``awaiting capture``
#: files are parser tests whose migration is blocked on a scenario the operator
#: has not captured yet. Remove an entry when the shape moves behind the loader.
ALLOW_LIST: Final[dict[str, str]] = {
    "tests/agents/test_cli_runner_parity.py": "awaiting capture: ok (per-CLI usage events)",
    "tests/agents/test_codex_credential_expired.py": "awaiting capture: auth_error",
    "tests/agents/test_cov_codex_paths.py": "awaiting capture: ok, error_exit0",
    "tests/agents/test_cov_gemini_paths.py": "awaiting capture: ok, error_exit0",
    "tests/agents/test_driver_exec_recording.py": "awaiting capture: ok (tool events)",
    "tests/agents/test_opencode_v2_run.py": "awaiting capture: ok, error_exit0",
    "tests/agents/test_provider_error_results.py": (
        "awaiting capture: auth_error, rate_limit, error_exit0"
    ),
    "tests/agents/test_provider_span_tokens_hd.py": "awaiting capture: ok",
    "tests/agents/test_reviewer_resilience_stream_logging.py": "awaiting capture: ok",
    "tests/agents/test_stream_usage_cache.py": "awaiting capture: ok",
    "tests/agents_sdk/test_harvest_budget.py": "structural: 502 fails the call",
    "tests/mcp/test_publication_anchor_recovery.py": ("awaiting capture: review_422_unanchorable"),
    "tests/mcp/test_review.py": "awaiting capture: review_422_unanchorable",
    "tests/mcp/test_review_422_recovery_619.py": "awaiting capture: review_422_unanchorable",
    "tests/mcp/test_review_comment_wire_fields.py": "awaiting capture: review_422_unanchorable",
    "tests/mcp/test_review_write_retry.py": (
        "awaiting capture: secondary_rate_limit_403, server_error_5xx"
    ),
    "tests/publication_attribution/support.py": "structural: support helper for a refused review",
    "tests/review/test_budget_trend.py": "structural: a 422 drives a branch",
    "tests/review/test_recovered_receipt.py": (
        "awaiting capture: review_422_unanchorable, server_error_5xx"
    ),
    "tests/review_record/test_w16_anchor_422_recovery.py": (
        "awaiting capture: review_422_unanchorable"
    ),
    "tests/scm/test_run_data_memo.py": "structural: 403 fails the call",
    "tests/scm/test_run_data_ownership.py": "structural: 403 and 500 fail the call",
    "tests/support/publication.py": "structural: fake publication client",
    "tests/tracing/streaming/conftest.py": "structural: shared stream fixtures for the suite",
    "tests/tracing/streaming/test_regression_pins.py": "awaiting capture: ok",
    "tests/utils/test_github_rate_limit_retry.py": "awaiting capture: secondary_rate_limit_403",
    "tests/utils/test_retry_policy.py": "awaiting capture: rate_limit_429",
}

#: The snapshot ``ALLOW_LIST`` may only shrink from.
FROZEN_ALLOW_LIST: Final[dict[str, str]] = {
    "tests/agents/test_cli_runner_parity.py": "awaiting capture: ok (per-CLI usage events)",
    "tests/agents/test_codex_credential_expired.py": "awaiting capture: auth_error",
    "tests/agents/test_cov_codex_paths.py": "awaiting capture: ok, error_exit0",
    "tests/agents/test_cov_gemini_paths.py": "awaiting capture: ok, error_exit0",
    "tests/agents/test_driver_exec_recording.py": "awaiting capture: ok (tool events)",
    "tests/agents/test_opencode_v2_run.py": "awaiting capture: ok, error_exit0",
    "tests/agents/test_provider_error_results.py": (
        "awaiting capture: auth_error, rate_limit, error_exit0"
    ),
    "tests/agents/test_provider_span_tokens_hd.py": "awaiting capture: ok",
    "tests/agents/test_reviewer_resilience_stream_logging.py": "awaiting capture: ok",
    "tests/agents/test_stream_usage_cache.py": "awaiting capture: ok",
    "tests/agents_sdk/test_harvest_budget.py": "structural: 502 fails the call",
    "tests/mcp/test_publication_anchor_recovery.py": ("awaiting capture: review_422_unanchorable"),
    "tests/mcp/test_review.py": "awaiting capture: review_422_unanchorable",
    "tests/mcp/test_review_422_recovery_619.py": "awaiting capture: review_422_unanchorable",
    "tests/mcp/test_review_comment_wire_fields.py": "awaiting capture: review_422_unanchorable",
    "tests/mcp/test_review_write_retry.py": (
        "awaiting capture: secondary_rate_limit_403, server_error_5xx"
    ),
    "tests/publication_attribution/support.py": "structural: support helper for a refused review",
    "tests/review/test_budget_trend.py": "structural: a 422 drives a branch",
    "tests/review/test_recovered_receipt.py": (
        "awaiting capture: review_422_unanchorable, server_error_5xx"
    ),
    "tests/review_record/test_w16_anchor_422_recovery.py": (
        "awaiting capture: review_422_unanchorable"
    ),
    "tests/scm/test_run_data_memo.py": "structural: 403 fails the call",
    "tests/scm/test_run_data_ownership.py": "structural: 403 and 500 fail the call",
    "tests/support/publication.py": "structural: fake publication client",
    "tests/tracing/streaming/conftest.py": "structural: shared stream fixtures for the suite",
    "tests/tracing/streaming/test_regression_pins.py": "awaiting capture: ok",
    "tests/utils/test_github_rate_limit_retry.py": "awaiting capture: secondary_rate_limit_403",
    "tests/utils/test_retry_policy.py": "awaiting capture: rate_limit_429",
}

_ERROR_STATUS_KEYWORDS: Final[frozenset[str]] = frozenset({"json", "content", "text"})


def _string_constant(node: ast.AST | None) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _dict_keys(node: ast.Dict) -> set[str]:
    return {key for key in (_string_constant(k) for k in node.keys) if key is not None}


def _provider_event_finding(relative: str, node: ast.Dict) -> str | None:
    if not relative.startswith(PROVIDER_SCAN_PREFIXES):
        return None
    for key, value in zip(node.keys, node.values, strict=False):
        if _string_constant(key) != "type":
            continue
        event = _string_constant(value)
        if event in PROVIDER_EVENT_TYPES:
            return f"{relative}:{node.lineno}: inline provider event {event!r}"
    return None


def _github_literal_finding(relative: str, node: ast.Dict) -> str | None:
    keys = _dict_keys(node)
    if "errors" in keys and "message" in keys:
        return f"{relative}:{node.lineno}: inline GitHub error object"
    return None


def _httpx_response_finding(relative: str, node: ast.Call) -> str | None:
    func = node.func
    name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
    if name != "Response":
        return None
    if not node.args:
        return None
    status = node.args[0]
    if not isinstance(status, ast.Constant) or status.value not in GITHUB_ERROR_STATUSES:
        return None
    if not any(keyword.arg in _ERROR_STATUS_KEYWORDS for keyword in node.keywords):
        return None
    return f"{relative}:{node.lineno}: inline GitHub {status.value} response body"


def scan_source(relative: str, text: str) -> list[str]:
    """Return every inline external shape in ``text`` for the scanned ``relative`` path."""
    if relative.startswith("tests/fixtures/") or relative in SHAPE_OWNERS:
        return []
    findings: list[str] = []
    for node in ast.walk(ast.parse(text, filename=relative)):
        if isinstance(node, ast.Dict):
            for finding in (
                _provider_event_finding(relative, node),
                _github_literal_finding(relative, node),
            ):
                if finding is not None:
                    findings.append(finding)
        elif isinstance(node, ast.Call):
            finding = _httpx_response_finding(relative, node)
            if finding is not None:
                findings.append(finding)
    return findings


def scan_tree(root: Path = TESTS_ROOT.parent) -> dict[str, list[str]]:
    """Return ``{relative path: findings}`` for every test module under ``root/tests``."""
    scanned: dict[str, list[str]] = {}
    for path in sorted((root / "tests").rglob("*.py")):
        relative = path.relative_to(root).as_posix()
        findings = scan_source(relative, path.read_text(encoding="utf-8"))
        if findings:
            scanned[relative] = findings
    return scanned


def test_todays_tree_builds_no_unlisted_external_shape() -> None:
    """Every inline shape left in the tree is in ``ALLOW_LIST`` with a reason."""
    flagged = scan_tree()
    unlisted = {path: findings for path, findings in flagged.items() if path not in ALLOW_LIST}
    assert not unlisted, (
        "inline provider/GitHub shapes outside the loader; load them through "
        f"tests.support.recorded or allow-list them with a reason: {unlisted}"
    )
    stale = sorted(set(ALLOW_LIST) - set(flagged))
    assert not stale, f"allow-list entries with no inline shape left; drop them: {stale}"


def test_allow_list_only_shrinks() -> None:
    """A migrated file leaves ``ALLOW_LIST``; nothing is added back."""
    assert set(ALLOW_LIST) <= set(FROZEN_ALLOW_LIST), (
        "a new inline external shape was allow-listed instead of using the loader: "
        f"{sorted(set(ALLOW_LIST) - set(FROZEN_ALLOW_LIST))}"
    )
    assert all(reason.strip() for reason in ALLOW_LIST.values())


def test_guard_flags_a_new_inline_provider_event() -> None:
    """A parser test that invents a stream event fails the guard."""
    event = "result"
    source = f'EVENT = {{"type": "{event}", "result": "ok"}}\n'

    findings = scan_source("tests/agents/test_new_parser.py", source)

    assert findings, "the guard missed an inline provider event in a parser test"
    assert "inline provider event" in findings[0]


def test_guard_flags_a_new_inline_github_error() -> None:
    """A test that invents a GitHub error body fails the guard."""
    status = 422
    source = (
        "import httpx\n"
        f"response = httpx.Response({status}, json={{'message': 'no'}})\n"
        "other = {'message': 'no', 'errors': ['nope']}\n"
    )

    findings = scan_source("tests/mcp/test_new_body.py", source)

    assert len(findings) == 2, findings
    assert findings[0].startswith("tests/mcp/test_new_body.py:")


#: Shapes the parsers under ``src/mergecraft`` match on that a test may not invent.
_PARSER_SHAPES: Final[dict[str, tuple[str, str]]] = {
    "claude assistant": (
        "tests/agents/test_new_parser.py",
        'E = {"type": "assistant", "message": {"content": []}}\n',
    ),
    "claude user": ("tests/agents/test_new_parser.py", 'E = {"type": "user", "message": {}}\n'),
    "claude message_start": (
        "tests/agents/test_new_parser.py",
        'E = {"type": "message_start", "message": {}}\n',
    ),
    "claude message_delta": (
        "tests/agents/test_new_parser.py",
        'E = {"type": "message_delta", "usage": {}}\n',
    ),
    "claude message_stop": ("tests/agents/test_new_parser.py", 'E = {"type": "message_stop"}\n'),
    "claude content_block_start": (
        "tests/agents/test_new_parser.py",
        'E = {"type": "content_block_start", "content_block": {}}\n',
    ),
    "claude content_block_delta": (
        "tests/agents/test_new_parser.py",
        'E = {"type": "content_block_delta", "delta": {}}\n',
    ),
    "claude content_block_stop": (
        "tests/agents/test_new_parser.py",
        'E = {"type": "content_block_stop", "index": 0}\n',
    ),
    "codex item.started": (
        "tests/agents/test_new_parser.py",
        'E = {"type": "item.started", "item": {}}\n',
    ),
    "codex message.completed": (
        "tests/agents/test_new_parser.py",
        'E = {"type": "message.completed", "message": {}}\n',
    ),
    "codex turn.failed": (
        "tests/agents/test_new_parser.py",
        'E = {"type": "turn.failed", "error": {"message": "x"}}\n',
    ),
    "opencode text": (
        "tests/agents/test_new_parser.py",
        'E = {"type": "text", "part": {"type": "text", "text": "x"}}\n',
    ),
    "event as a JSON string": (
        "tests/agents/test_new_parser.py",
        'LINE = \'{"type": "result", "is_error": true}\'\n',
    ),
    "events as JSON lines": (
        "tests/tracing/streaming/test_new_stream.py",
        'LINES = \'{"type": "init"}\\n{"type": "turn.failed", "error": {}}\\n\'\n',
    ),
    "event built with dict()": (
        "tests/agents/test_new_parser.py",
        'E = dict(type="result", is_error=True)\n',
    ),
    "status as a keyword": (
        "tests/mcp/test_new_body.py",
        "import httpx\nr = httpx.Response(status_code=422, json={'message': 'no'})\n",
    ),
    "status in a constant": (
        "tests/mcp/test_new_body.py",
        "import httpx\nSTATUS = 403\nr = httpx.Response(STATUS, json={'message': 'no'})\n",
    ),
    "secondary rate limit body": (
        "tests/mcp/test_new_body.py",
        "B = {'message': 'You have exceeded a secondary rate limit.'}\n",
    ),
    "error body with documentation_url": (
        "tests/mcp/test_new_body.py",
        "B = {'message': 'Validation Failed', 'documentation_url': 'https://docs.github.com/rest'}\n",
    ),
    "error body as a JSON string": (
        "tests/mcp/test_new_body.py",
        'B = \'{"message": "Validation Failed", "errors": ["nope"]}\'\n',
    ),
}


@pytest.mark.xfail(reason="green after W6", strict=True)
@pytest.mark.parametrize("shape", sorted(_PARSER_SHAPES))
def test_guard_flags_every_shape_the_parsers_match(shape: str) -> None:
    """Each event type and error body a parser dispatches on is caught when invented."""
    relative, source = _PARSER_SHAPES[shape]

    findings = scan_source(relative, source)

    assert findings, f"the guard missed an inline {shape}"


@pytest.mark.parametrize(
    ("relative", "source"),
    [
        ("tests/agents/test_new_parser.py", 'BLOCK = {"type": "text", "text": "hi"}\n'),
        (
            "tests/friend/support_new.py",
            "import httpx\nSTATUS = 422\nBODY = {'detail': 'x', 'code': 'y'}\n"
            "r = httpx.Response(STATUS, json=BODY)\n",
        ),
    ],
    ids=["request-content-block", "non-github-refusal"],
)
def test_guard_leaves_shapes_no_parser_reads(relative: str, source: str) -> None:
    """A request content block and a non-GitHub service's refusal are not external shapes."""
    assert scan_source(relative, source) == []
