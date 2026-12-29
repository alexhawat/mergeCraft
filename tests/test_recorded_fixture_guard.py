"""No test builds an external provider or GitHub shape outside the loader (D10).

A provider stream event or a GitHub error body written inline in a parser test
is a guess about what the service sends. The corpus under
``tests/fixtures/recorded`` and ``tests/support/recorded.py`` are the one place
an external shape may live; ``tests/support/github_error_bodies.py`` serves the
recorded GitHub answers through the loader and keeps the kinds no capture
covers yet.

``ALLOW_LIST`` is the snapshot of files that still build a shape inline, each
with its reason. It only shrinks: a migrated file is removed from
``ALLOW_LIST``, and the frozen snapshot below keeps the ratchet honest.
"""

from __future__ import annotations

import ast
import json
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
        # Claude Code stream-json and its Anthropic message events.
        "assistant",
        "user",
        "message_start",
        "message_delta",
        "message_stop",
        "content_block_start",
        "content_block_delta",
        "content_block_stop",
        # Codex exec --json.
        "item.started",
        "message.completed",
        "turn.failed",
    }
)

#: Event types that are a provider event only with a given key: an opencode
#: ``text`` event carries its ``part``; a bare ``{"type": "text", "text": ...}``
#: is a request content block, not a stream event.
PROVIDER_EVENT_TYPES_WITH_KEY: Final[dict[str, str]] = {"text": "part"}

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
    "tests/agents/test_codex_credential_expired.py": (
        "structural: expired-credential error shapes drive the infra-error branch"
    ),
    "tests/agents/test_cov_codex_paths.py": (
        "structural: synthetic tool, reasoning and error branch shapes; "
        "ok/auth_error/truncated load recordings"
    ),
    "tests/agents/test_cov_gemini_paths.py": (
        "awaiting capture: gemini-cli rate_limit (a severity error event; no recording holds one)"
    ),
    "tests/agents/test_driver_exec_recording.py": (
        "structural: no capture holds a run that calls tools (claude, codex, opencode)"
    ),
    "tests/agents/test_opencode_v2_run.py": (
        "structural: synthetic multi-chunk text and step usage/cost variants; "
        "ok/auth_error/truncated load recordings"
    ),
    "tests/agents/test_provider_error_results.py": (
        "structural: synthetic classifier shapes; rate_limit and error_exit0 remain "
        "not_captured in the index"
    ),
    "tests/agents/test_reviewer_resilience_stream_logging.py": (
        "structural: synthetic event streams exercise consumer logging and concurrency"
    ),
    "tests/agents_sdk/test_harvest_budget.py": "structural: 502 fails the call",
    "tests/mcp/test_publication_anchor_recovery.py": (
        "structural: a 403 on review creation drives the recovery branch"
    ),
    "tests/mcp/test_review_422_recovery_619.py": (
        "defensive: a secret planted in a 422 message to test log redaction"
    ),
    "tests/mcp/test_review_comment_wire_fields.py": (
        "structural: a review refused for an unknown comment field drives the wire-field branch"
    ),
    "tests/mcp/test_review_write_retry.py": (
        "awaiting capture: secondary_rate_limit_403, server_error_5xx"
    ),
    "tests/publication_attribution/support.py": (
        "structural: the object-form anchor 422 with an index (no capture shows it) "
        "for parse_comment_422_index"
    ),
    "tests/review/test_budget_trend.py": "structural: a 422 drives a branch",
    "tests/scm/test_run_data_memo.py": "structural: 403 fails the call",
    "tests/scm/test_run_data_ownership.py": "structural: 403 and 500 fail the call",
    "tests/support/publication.py": "structural: fake publication client",
    "tests/tracing/streaming/conftest.py": (
        "structural: W5 span fixtures in the streaming-API vocabulary claude stream-json "
        "does not send; awaiting a recorded run that calls tools"
    ),
    "tests/utils/test_github_rate_limit_retry.py": "awaiting capture: secondary_rate_limit_403",
    "tests/utils/test_retry_policy.py": "structural: a GitHub 429 body drives the retry policy branch",
}

#: The snapshot ``ALLOW_LIST`` may only shrink from.
FROZEN_ALLOW_LIST: Final[dict[str, str]] = {
    "tests/agents/test_codex_credential_expired.py": (
        "structural: expired-credential error shapes drive the infra-error branch"
    ),
    "tests/agents/test_cov_codex_paths.py": (
        "structural: synthetic tool, reasoning and error branch shapes; "
        "ok/auth_error/truncated load recordings"
    ),
    "tests/agents/test_cov_gemini_paths.py": (
        "awaiting capture: gemini-cli rate_limit (a severity error event; no recording holds one)"
    ),
    "tests/agents/test_driver_exec_recording.py": (
        "structural: no capture holds a run that calls tools (claude, codex, opencode)"
    ),
    "tests/agents/test_opencode_v2_run.py": (
        "structural: synthetic multi-chunk text and step usage/cost variants; "
        "ok/auth_error/truncated load recordings"
    ),
    "tests/agents/test_provider_error_results.py": (
        "structural: synthetic classifier shapes; rate_limit and error_exit0 remain "
        "not_captured in the index"
    ),
    "tests/agents/test_reviewer_resilience_stream_logging.py": (
        "structural: synthetic event streams exercise consumer logging and concurrency"
    ),
    "tests/agents_sdk/test_harvest_budget.py": "structural: 502 fails the call",
    "tests/mcp/test_publication_anchor_recovery.py": (
        "structural: a 403 on review creation drives the recovery branch"
    ),
    "tests/mcp/test_review_422_recovery_619.py": (
        "defensive: a secret planted in a 422 message to test log redaction"
    ),
    "tests/mcp/test_review_comment_wire_fields.py": (
        "structural: a review refused for an unknown comment field drives the wire-field branch"
    ),
    "tests/mcp/test_review_write_retry.py": (
        "awaiting capture: secondary_rate_limit_403, server_error_5xx"
    ),
    "tests/publication_attribution/support.py": (
        "structural: the object-form anchor 422 with an index (no capture shows it) "
        "for parse_comment_422_index"
    ),
    "tests/review/test_budget_trend.py": "structural: a 422 drives a branch",
    "tests/scm/test_run_data_memo.py": "structural: 403 fails the call",
    "tests/scm/test_run_data_ownership.py": "structural: 403 and 500 fail the call",
    "tests/support/publication.py": "structural: fake publication client",
    "tests/tracing/streaming/conftest.py": (
        "structural: W5 span fixtures in the streaming-API vocabulary claude stream-json "
        "does not send; awaiting a recorded run that calls tools"
    ),
    "tests/utils/test_github_rate_limit_retry.py": "awaiting capture: secondary_rate_limit_403",
    "tests/utils/test_retry_policy.py": "structural: a GitHub 429 body drives the retry policy branch",
}

_ERROR_STATUS_KEYWORDS: Final[frozenset[str]] = frozenset({"json", "content", "text"})


def _string_constant(node: ast.AST | None) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _dict_keys(node: ast.Dict) -> set[str]:
    return {key for key in (_string_constant(k) for k in node.keys) if key is not None}


def _is_provider_event(event: object, keys: set[str]) -> bool:
    if not isinstance(event, str):
        return False
    if event in PROVIDER_EVENT_TYPES:
        return True
    required = PROVIDER_EVENT_TYPES_WITH_KEY.get(event)
    return required is not None and required in keys


def _is_github_error_body(body: dict[str, object]) -> bool:
    message = body.get("message")
    if not isinstance(message, str):
        return False
    if "errors" in body or "documentation_url" in body:
        return True
    return "secondary rate limit" in message.lower()


def _provider_event_finding(relative: str, node: ast.Dict) -> str | None:
    if not relative.startswith(PROVIDER_SCAN_PREFIXES):
        return None
    keys = _dict_keys(node)
    for key, value in zip(node.keys, node.values, strict=False):
        if _string_constant(key) != "type":
            continue
        event = _string_constant(value)
        if _is_provider_event(event, keys):
            return f"{relative}:{node.lineno}: inline provider event {event!r}"
    return None


def _provider_call_finding(relative: str, node: ast.Call) -> str | None:
    if not relative.startswith(PROVIDER_SCAN_PREFIXES):
        return None
    if not isinstance(node.func, ast.Name) or node.func.id != "dict":
        return None
    keys = {keyword.arg for keyword in node.keywords if keyword.arg is not None}
    for keyword in node.keywords:
        if keyword.arg != "type":
            continue
        event = _string_constant(keyword.value)
        if _is_provider_event(event, keys):
            return f"{relative}:{node.lineno}: inline provider event {event!r}"
    return None


def _json_objects(text: str) -> list[dict[str, object]]:
    """Return every JSON object in ``text``, whole or one per line."""
    if "{" not in text or '"' not in text:
        return []
    candidates = [text, *text.splitlines()]
    objects: list[dict[str, object]] = []
    for candidate in candidates:
        try:
            parsed = json.loads(candidate)
        except ValueError:
            continue
        if isinstance(parsed, dict):
            objects.append(parsed)
    return objects


def _json_string_finding(relative: str, node: ast.Constant) -> str | None:
    if not isinstance(node.value, str):
        return None
    for parsed in _json_objects(node.value):
        event = parsed.get("type")
        if relative.startswith(PROVIDER_SCAN_PREFIXES) and _is_provider_event(event, set(parsed)):
            return f"{relative}:{node.lineno}: inline provider event {event!r} in a JSON string"
        if _is_github_error_body(parsed):
            return f"{relative}:{node.lineno}: inline GitHub error body in a JSON string"
    return None


def _github_literal_finding(relative: str, node: ast.Dict) -> str | None:
    keys = _dict_keys(node)
    if "errors" in keys and "message" in keys:
        return f"{relative}:{node.lineno}: inline GitHub error object"
    body: dict[str, object] = {key: None for key in keys}
    for key, value in zip(node.keys, node.values, strict=False):
        if _string_constant(key) == "message":
            body["message"] = _string_constant(value)
    if _is_github_error_body(body):
        return f"{relative}:{node.lineno}: inline GitHub error object"
    return None


def _module_constants(tree: ast.Module) -> dict[str, ast.expr]:
    constants: dict[str, ast.expr] = {}
    for statement in tree.body:
        if isinstance(statement, ast.Assign) and len(statement.targets) == 1:
            target = statement.targets[0]
            if isinstance(target, ast.Name):
                constants[target.id] = statement.value
        elif (
            isinstance(statement, ast.AnnAssign)
            and statement.value is not None
            and isinstance(statement.target, ast.Name)
        ):
            constants[statement.target.id] = statement.value
    return constants


def _resolve(node: ast.expr | None, constants: dict[str, ast.expr]) -> ast.expr | None:
    if isinstance(node, ast.Name):
        return constants.get(node.id)
    return node


def _response_status(node: ast.Call, constants: dict[str, ast.expr]) -> tuple[object, bool]:
    """Return the status and whether it was written as a literal first argument."""
    if node.args and isinstance(node.args[0], ast.Constant):
        return node.args[0].value, True
    status_node: ast.expr | None = node.args[0] if node.args else None
    for keyword in node.keywords:
        if keyword.arg == "status_code":
            status_node = keyword.value
    resolved = _resolve(status_node, constants)
    if isinstance(resolved, ast.Constant):
        return resolved.value, False
    return None, False


def _httpx_response_finding(
    relative: str, node: ast.Call, constants: dict[str, ast.expr]
) -> str | None:
    func = node.func
    name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
    if name != "Response":
        return None
    status, literal = _response_status(node, constants)
    if status not in GITHUB_ERROR_STATUSES:
        return None
    bodies = [keyword for keyword in node.keywords if keyword.arg in _ERROR_STATUS_KEYWORDS]
    if not bodies:
        return None
    if not literal:
        # A status held in a name or keyword counts when the body could be
        # GitHub's: a dict that carries ``message``, or one the scan cannot see.
        body = _resolve(bodies[0].value, constants)
        if isinstance(body, ast.Dict) and "message" not in _dict_keys(body):
            return None
    return f"{relative}:{node.lineno}: inline GitHub {status} response body"


def scan_source(relative: str, text: str) -> list[str]:
    """Return every inline external shape in ``text`` for the scanned ``relative`` path."""
    if relative.startswith("tests/fixtures/") or relative in SHAPE_OWNERS:
        return []
    findings: list[str] = []
    tree = ast.parse(text, filename=relative)
    constants = _module_constants(tree)
    for node in ast.walk(tree):
        candidates: tuple[str | None, ...] = ()
        if isinstance(node, ast.Dict):
            candidates = (
                _provider_event_finding(relative, node),
                _github_literal_finding(relative, node),
            )
        elif isinstance(node, ast.Call):
            candidates = (
                _httpx_response_finding(relative, node, constants),
                _provider_call_finding(relative, node),
            )
        elif isinstance(node, ast.Constant):
            candidates = (_json_string_finding(relative, node),)
        findings.extend(finding for finding in candidates if finding is not None)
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
    checked_reasons = list(ALLOW_LIST.values())
    assert checked_reasons
    assert all(reason.strip() for reason in checked_reasons)


def test_allow_list_reasons_are_justified() -> None:  # honesty: allow text-only guard metadata
    """D13: every remaining entry is structural, defensive, or waits on a D3 gap."""
    index = json.loads((TESTS_ROOT / "fixtures" / "recorded" / "index.json").read_text())
    not_captured = {
        (entry["source"], entry["scenario"])
        for entry in index["captures"]
        if entry["status"] == "not_captured"
    }
    entries = [
        (name, path, reason.strip())
        for name, reasons in (("ALLOW_LIST", ALLOW_LIST), ("FROZEN_ALLOW_LIST", FROZEN_ALLOW_LIST))
        for path, reason in reasons.items()
    ]
    awaiting = [entry for entry in entries if entry[2].lower().startswith("awaiting capture")]
    todos = [entry for entry in entries if entry[2].startswith("TODO(")]
    unlabelled = [
        entry
        for entry in entries
        if not entry[2].startswith(("defensive:", "structural:", "awaiting capture:"))
    ]
    reasons = [entry for entry in entries if not entry[2].partition(":")[2].strip()]
    assert not todos, todos
    assert not unlabelled, unlabelled
    assert not reasons, f"allow-list entry needs a one-line reason after its label: {reasons}"
    missing_gaps = [
        (name, path, reason)
        for name, path, reason in awaiting
        if not any(
            f"{source} {scenario}" in reason or scenario in reason
            for source, scenario in not_captured
        )
    ]
    assert not missing_gaps, (
        f"allow-list entries wait on a capture the index does not list as "
        f"not_captured: {missing_gaps}"
    )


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
