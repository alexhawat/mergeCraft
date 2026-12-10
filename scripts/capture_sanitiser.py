"""Sanitise one captured provider stream or GitHub response before it is written.

Rules (D8), applied in this order: an account id keyed by name, run
identifiers (UUIDs and prefixed provider ids), tokens, email addresses, repository slugs, local paths, private
IPv4 addresses and URLs whose host is not a public API. GitHub web URLs
(``github.com/<owner>/<repo>``, ``github.com/<login>``), API account paths
(``users/<login>``, a bot's ``users/<login>%5Bbot%5D`` included, and
``orgs/<org>``), App pages (``github.com/apps/<slug>``) and avatar paths
(``avatars.githubusercontent.com/u/<id>`` and ``/in/<app id>``) are rewritten to the same
placeholders as the fields they repeat. A placeholder is stable
inside one capture: the same input value always maps to the same output value.
Run identifiers are replaced before the token rule, whose entropy heuristic
would otherwise redact some of them and keep others: a UUID becomes
``00000000-0000-4000-8000-<n>`` (still a valid UUID), a prefixed provider id
such as ``req_…`` or ``ses_…`` becomes ``<prefix>-placeholder-<n>``. A numeric
account id (``id``, ``user_id`` and the other account keys) stays a JSON
number: it becomes a small placeholder integer, the same one in the field, in
an avatar path and in a review permalink fragment, never equal to a number the
capture already holds; ``verify_clean`` refuses an account number above
``MAX_PLACEHOLDER_NUMBER`` and any replaced id of four or more digits that
survives. Pass one
``CaptureState`` to every file of a capture (its stream and its stderr) so they
share the placeholders.

``verify_clean`` re-runs every rule's detection pattern and every forbidden
literal (in any letter case, also JSON-escaped and URL-encoded, and in its exact
base64 forms) over the result and raises ``SanitisationError`` on the first residue. Forbidden literals are
checked on the rewritten text only, and a refusal names the literal's label,
never its value. ``sanitise_capture`` calls it
before returning, so a capture that still carries a secret is never written.

Module: scripts.capture_sanitiser
Depends: base64, dataclasses, json, re, urllib.parse, mergecraft.analyzers.redact

Exports:
    PUBLIC_HOSTS — hosts a capture may keep.
    CaptureState — the placeholders and rule counts shared by the files of one capture.
    SanitisationError — a residue survives, or a forbidden literal is present.
    SanitisedCapture — the rewritten text and the rule counts.
    check_literals — raise when a forbidden literal is present in any written text.
    sanitise_capture — rewrite one capture and verify the result.
    verify_clean — raise when a secret shape or a forbidden literal survives.
"""

from __future__ import annotations

import base64
import json
import re
import urllib.parse
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any, Final

from mergecraft.analyzers.redact import redact_secrets

#: Hosts a capture keeps: the public APIs the product talks to and the public
#: documentation sites a stream may cite.
PUBLIC_HOSTS: Final[frozenset[str]] = frozenset(
    {
        "api.github.com",
        "github.com",
        "raw.githubusercontent.com",
        "ghcr.io",
        "objects.githubusercontent.com",
        "avatars.githubusercontent.com",
        "api.anthropic.com",
        "api.openai.com",
        "generativelanguage.googleapis.com",
        "api.opencode.ai",
        "registry.npmjs.org",
        "pypi.org",
        "files.pythonhosted.org",
        "docs.anthropic.com",
        "platform.openai.com",
    }
)

#: JSON keys whose value is an account identifier.
_ACCOUNT_KEYS: Final[frozenset[str]] = frozenset(
    {
        "id",
        "node_id",
        "login",
        "actor_id",
        "user_id",
        "installation_id",
        "sender_id",
        "owner_id",
        "gravatar_id",
    }
)

_TOKEN_PATTERNS: Final[tuple[re.Pattern[str], ...]] = (
    re.compile(r"github_pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"gh[pso]_[A-Za-z0-9]{20,}"),
    re.compile(r"sk-ant-[A-Za-z0-9._-]{10,}"),
    re.compile(r"sk-[A-Za-z0-9]{20,}"),
    re.compile(r"AIza[A-Za-z0-9_-]{30,}"),
    re.compile(r"eyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}"),
    re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._-]{10,}"),
)

_PROVIDER_ID_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"\b(?P<prefix>org|user|req|sess|ses|thr|msg|prt)(?:-|_)[A-Za-z0-9]{4,}"
)

#: A UUID in any version: Claude Code's ``session_id`` and ``uuid``, Codex's
#: ``thread_id``. It is a run identifier, not a credential, so it keeps its shape.
_UUID_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"\b[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}\b"
)

#: The UUID placeholder: version 4, RFC 4122 variant, numbered in the last group.
_UUID_PLACEHOLDER_TEMPLATE: Final[str] = "00000000-0000-4000-8000-{n:012d}"
_UUID_PLACEHOLDER_PATTERN: Final[re.Pattern[str]] = re.compile(r"00000000-0000-4000-8000-\d{12}")

_EMAIL_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}"
)

_REPOSITORY_PATTERN: Final[re.Pattern[str]] = re.compile(r"repos/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")

#: ``github.com`` path segments that are not an owner, a repository or a login.
_GITHUB_RESERVED_SEGMENTS: Final[frozenset[str]] = frozenset(
    {
        "about",
        "actions",
        "app",
        "contents",
        "deployments",
        "git",
        "hooks",
        "installations",
        "marketplace",
        "packages",
        "projects",
        "rate_limit",
        "reactions",
        "repos",
        "teams",
        "apps",
        "codespaces",
        "collections",
        "contact",
        "customer-stories",
        "dashboard",
        "discussions",
        "enterprise",
        "events",
        "explore",
        "features",
        "issues",
        "join",
        "login",
        "new",
        "notifications",
        "orgs",
        "organizations",
        "pricing",
        "pulls",
        "readme",
        "search",
        "security",
        "settings",
        "site",
        "sponsors",
        "star",
        "team",
        "topics",
        "trending",
        "users",
    }
)

#: A web URL names the owner and repository (or a login) in its path.
_GITHUB_WEB_URL_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"github\.com/(?P<first>[A-Za-z0-9_.-]+)(?P<second>/[A-Za-z0-9_.-]+)?"
)

#: A GitHub API path that names an account: ``users/<login>`` or ``orgs/<org>``.
#: An App's bot login ends in ``[bot]``, URL-encoded as ``%5Bbot%5D`` in a path;
#: the suffix belongs to the login, so the path gets the login's placeholder.
_GITHUB_ACCOUNT_PATH_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"(?P<kind>users|orgs)/(?P<name>[A-Za-z0-9-]+)(?P<bot>%5Bbot%5D|\[bot\])?"
)

#: A web URL that names a GitHub App by its slug (a bot user's ``html_url``).
_GITHUB_APP_URL_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"github\.com/apps/(?P<slug>[A-Za-z0-9_.-]+)"
)

#: An avatar URL repeats the account id (``/u/<id>``) or, for an App's bot, the
#: App id (``/in/<id>``) in its path.
_AVATAR_PATH_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"avatars\.githubusercontent\.com/(?P<kind>u|in)/(?P<id>\d+)"
)

#: A JSON object key made of lowercase words (``user_view_type``). It is a word
#: of the format, never a value, even where it starts like a provider id.
_FORMAT_KEY_PATTERN: Final[re.Pattern[str]] = re.compile(r'"[a-z]+(?:_[a-z]+)+"(?=\s*:)')

#: The largest numeric placeholder. Placeholders count up from 1, so a number
#: above this under an account key, or in an avatar path, is a real id.
MAX_PLACEHOLDER_NUMBER: Final[int] = 999

#: A replaced numeric id shorter than this is not searched for in the result:
#: a one- to three-digit number matches too much unrelated text.
_MIN_SEARCHED_NUMBER_DIGITS: Final[int] = 4

_DIGIT_RUN_PATTERN: Final[re.Pattern[str]] = re.compile(r"\d+")

#: A JSON ``gravatar_id`` value that still looks like a real hash.
_GRAVATAR_VALUE_PATTERN: Final[re.Pattern[str]] = re.compile(
    r'"gravatar_id"\s*:\s*"(?P<id>[0-9a-f]{8,})"'
)

#: A review permalink carries the review's numeric id in its fragment. The
#: fragment is rewritten to ``#review-<n>`` because ``redact_secrets`` treats the
#: original word-plus-number token as a secret and replaces the whole URL.
_REVIEW_FRAGMENT_PATTERN: Final[re.Pattern[str]] = re.compile(r"#pullrequestreview-(?P<id>\d+)")

_HOME_PATH_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"(?:/(?:home|Users)/[^\s\"'<>]+|/tmp/[^\s\"'<>]+)"
)

_PRIVATE_IP_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"\b(?:10\.\d{1,3}\.\d{1,3}\.\d{1,3}"
    r"|172\.(?:1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3}"
    r"|192\.168\.\d{1,3}\.\d{1,3})\b"
)

#: Private suffixes a hostname carries even when it appears in prose, not a URL.
_PRIVATE_HOST_SUFFIXES: Final[str] = "corp|internal|local|lan|home|intranet|localdomain|svc"

_PRIVATE_BARE_HOST_PATTERN: Final[re.Pattern[str]] = re.compile(
    rf"\b(?P<host>[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?"
    rf"(?:\.[A-Za-z0-9-]+)*\.(?:{_PRIVATE_HOST_SUFFIXES}))\b"
)

_URL_HOST_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"(?<=https://)(?P<host>[A-Za-z0-9.-]+)|(?<=http://)(?P<plain_host>[A-Za-z0-9.-]+)"
)

_PLACEHOLDER_HOST = "example.invalid"
_DOCUMENTATION_IP = "192.0.2."


class SanitisationError(RuntimeError):
    """A capture cannot be written: a secret shape or a forbidden literal survives."""


@dataclass(frozen=True, slots=True)
class SanitisedCapture:
    """The rewritten capture text and the rule counts applied to it."""

    content: str
    rules: tuple[dict[str, Any], ...]


class CaptureState:
    """Per-capture counters and the value -> placeholder map.

    One instance passed to ``sanitise_capture`` for every file of a capture
    keeps their placeholders consistent; its counts then cover all of them.
    """

    def __init__(self) -> None:
        self._counts: dict[str, int] = {}
        self._placeholders: dict[tuple[str, str, str], str] = {}
        self._next: dict[str, int] = {}
        self._numbers: dict[str, int] = {}
        self._reserved: set[int] = set()
        #: The numeric ids replaced so far; the post-check refuses any that survive.
        self.replaced_numbers: set[str] = set()

    def reserve_numbers(self, text: str) -> None:
        """Keep every number ``text`` holds out of the numeric placeholders.

        A placeholder that equalled a number the capture already holds (a pull
        request number, a line number) would make the body ambiguous.
        """
        self._reserved.update(int(run) for run in _DIGIT_RUN_PATTERN.findall(text))

    def number(self, value: str) -> int:
        """Return the small placeholder integer for the numeric id ``value``.

        The same value always gets the same integer, wherever it occurs (a JSON
        field, an avatar link, a permalink fragment); no integer is given twice
        or equals a reserved number.
        """
        existing = self._numbers.get(value)
        if existing is not None:
            return existing
        candidate = max(self._numbers.values(), default=0) + 1
        while candidate in self._reserved:
            candidate += 1
        if candidate > MAX_PLACEHOLDER_NUMBER:
            raise SanitisationError("too many numeric ids in one capture for the placeholders")
        self._numbers[value] = candidate
        self.replaced_numbers.add(value)
        self.bump("account_id")
        return candidate

    def bump(self, rule: str, count: int = 1) -> None:
        if count:
            self._counts[rule] = self._counts.get(rule, 0) + count

    def placeholder(self, rule: str, value: str, template: str) -> str:
        # The template is part of the key: one value rendered in two forms (a
        # review id as a field and as a URL fragment) gets one placeholder each.
        key = (rule, value, template)
        existing = self._placeholders.get(key)
        if existing is not None:
            return existing
        self._next[rule] = self._next.get(rule, 0) + 1
        rendered = template.format(n=self._next[rule])
        self._placeholders[key] = rendered
        self.bump(rule)
        return rendered

    def rules(self) -> tuple[dict[str, Any], ...]:
        return tuple(
            {"rule": rule, "count": count} for rule, count in self._counts.items() if count
        )


def _replace_tokens(text: str, state: CaptureState) -> str:
    if not text:
        return text
    redacted = redact_secrets(text)
    if redacted != text:
        state.bump("token")
        text = redacted
    for pattern in _TOKEN_PATTERNS:
        text = pattern.sub(
            lambda match: state.placeholder("token", match.group(), "<TOKEN-{n}>"), text
        )
    return text


def _replace_uuids(text: str, state: CaptureState) -> str:
    def _sub(match: re.Match[str]) -> str:
        value = match.group()
        if _UUID_PLACEHOLDER_PATTERN.fullmatch(value):
            return value
        return state.placeholder("run_id", value.lower(), _UUID_PLACEHOLDER_TEMPLATE)

    return _UUID_PATTERN.sub(_sub, text)


def _replace_provider_ids(text: str, state: CaptureState) -> str:
    def _sub(match: re.Match[str]) -> str:
        if "-placeholder" in match.group():
            return match.group()
        return state.placeholder(
            "account_id", match.group(), match.group("prefix") + "-placeholder-{n}"
        )

    return _PROVIDER_ID_PATTERN.sub(_sub, text)


def _replace_emails(text: str, state: CaptureState) -> str:
    def _sub(match: re.Match[str]) -> str:
        value = match.group()
        if value.endswith("@" + _PLACEHOLDER_HOST):
            return value
        return state.placeholder("email", value, "user-{n}@" + _PLACEHOLDER_HOST)

    return _EMAIL_PATTERN.sub(_sub, text)


def _replace_repositories(text: str, state: CaptureState) -> str:
    def _sub(match: re.Match[str]) -> str:
        value = match.group()
        if value == "repos/acme/demo":
            return value
        state.bump("repository")
        return "repos/acme/demo"

    return _REPOSITORY_PATTERN.sub(_sub, text)


def _replace_review_fragments(text: str, state: CaptureState) -> str:
    def _sub(match: re.Match[str]) -> str:
        return f"#review-{state.number(match.group('id'))}"

    return _REVIEW_FRAGMENT_PATTERN.sub(_sub, text)


def _replace_avatar_paths(text: str, state: CaptureState) -> str:
    def _sub(match: re.Match[str]) -> str:
        placeholder = state.number(match.group("id"))
        return f"avatars.githubusercontent.com/{match.group('kind')}/{placeholder}"

    return _AVATAR_PATH_PATTERN.sub(_sub, text)


def _replace_github_account_paths(text: str, state: CaptureState) -> str:
    def _sub(match: re.Match[str]) -> str:
        kind, name = match.group("kind"), match.group("name")
        if "-placeholder" in name:
            return match.group()
        login = name + "[bot]" if match.group("bot") else name
        template = "acct-placeholder-{n}" if kind == "users" else "org-placeholder-{n}"
        return f"{kind}/" + state.placeholder("account_id", login, template)

    return _GITHUB_ACCOUNT_PATH_PATTERN.sub(_sub, text)


def _replace_github_app_urls(text: str, state: CaptureState) -> str:
    def _sub(match: re.Match[str]) -> str:
        slug = match.group("slug")
        if "-placeholder" in slug:
            return match.group()
        return "github.com/apps/" + state.placeholder("account_id", slug, "app-placeholder-{n}")

    return _GITHUB_APP_URL_PATTERN.sub(_sub, text)


def _replace_github_web_urls(text: str, state: CaptureState) -> str:
    def _sub(match: re.Match[str]) -> str:
        first = match.group("first")
        second = match.group("second")
        if first in _GITHUB_RESERVED_SEGMENTS:
            return match.group()
        if second is None:
            if "-placeholder" in first:
                return match.group()
            return "github.com/" + state.placeholder("account_id", first, "acct-placeholder-{n}")
        if first == "acme" and second == "/demo":
            return match.group()
        state.bump("repository")
        return "github.com/acme/demo"

    return _GITHUB_WEB_URL_PATTERN.sub(_sub, text)


def _replace_paths(text: str, state: CaptureState) -> str:
    def _sub(match: re.Match[str]) -> str:
        value = match.group()
        if value.startswith("<WORKDIR>"):
            return value
        state.bump("path")
        return "<WORKDIR>"

    return _HOME_PATH_PATTERN.sub(_sub, text)


def _replace_ips(text: str, state: CaptureState) -> str:
    def _sub(match: re.Match[str]) -> str:
        return state.placeholder("ip", match.group(), _DOCUMENTATION_IP + "{n}")

    return _PRIVATE_IP_PATTERN.sub(_sub, text)


def _replace_hosts(text: str, state: CaptureState) -> str:
    def _sub(match: re.Match[str]) -> str:
        host = match.group("host") or match.group("plain_host")
        if host in PUBLIC_HOSTS or host.endswith("." + _PLACEHOLDER_HOST):
            return host
        return state.placeholder("hostname", host, "host-{n}." + _PLACEHOLDER_HOST)

    return _URL_HOST_PATTERN.sub(_sub, text)


def _replace_bare_hosts(text: str, state: CaptureState) -> str:
    def _sub(match: re.Match[str]) -> str:
        host = match.group("host")
        if host in PUBLIC_HOSTS or host.endswith("." + _PLACEHOLDER_HOST):
            return host
        return state.placeholder("hostname", host, "host-{n}." + _PLACEHOLDER_HOST)

    return _PRIVATE_BARE_HOST_PATTERN.sub(_sub, text)


def _apply_rules(text: str, state: CaptureState) -> str:
    # Web URLs go first: redact_secrets treats a numeric review fragment as a
    # secret and would replace the whole URL, losing the shape a capture records.
    text = _replace_review_fragments(text, state)
    text = _replace_github_app_urls(text, state)
    text = _replace_github_web_urls(text, state)
    text = _replace_avatar_paths(text, state)
    text = _replace_github_account_paths(text, state)
    # Run identifiers go before tokens: the entropy heuristic of redact_secrets
    # redacts some of them and keeps others, which breaks a parser test that
    # follows one session across lines.
    text = _replace_uuids(text, state)
    text = _replace_provider_ids(text, state)
    text = _replace_tokens(text, state)
    text = _replace_emails(text, state)
    text = _replace_repositories(text, state)
    text = _replace_paths(text, state)
    text = _replace_ips(text, state)
    text = _replace_hosts(text, state)
    return _replace_bare_hosts(text, state)


def _rewrite_value(value: Any, state: CaptureState, key: str | None = None) -> Any:
    if isinstance(value, dict):
        return {name: _rewrite_value(item, state, key=name) for name, item in value.items()}
    if isinstance(value, list):
        return [_rewrite_value(item, state, key=key) for item in value]
    if isinstance(value, str) and _UUID_PATTERN.fullmatch(value):
        # A UUID keeps its shape under any key, an account key included.
        return _replace_uuids(value, state)
    if key in _ACCOUNT_KEYS and isinstance(value, int) and not isinstance(value, bool):
        # A numeric id stays a JSON number: the product reads it as an integer.
        return state.number(str(value))
    if key in _ACCOUNT_KEYS and isinstance(value, str) and value != "":
        return state.placeholder("account_id", value, "acct-placeholder-{n}")
    if isinstance(value, str):
        return _apply_rules(value, state)
    return value


def _rewrite_line(line: str, state: CaptureState) -> str:
    if not line.strip():
        return line
    try:
        parsed = json.loads(line)
    except json.JSONDecodeError:
        return _apply_rules(line, state)
    rewritten = _rewrite_value(parsed, state)
    if rewritten == parsed:
        return line
    return json.dumps(rewritten, ensure_ascii=False)


def _rewrite_text(text: str, state: CaptureState) -> str:
    return "\n".join(_rewrite_line(line, state) for line in text.split("\n"))


def _text_forms(literal: str) -> tuple[str, ...]:
    """The literal as plain, JSON-escaped and URL-encoded text, casefolded.

    A host or owner name is the same value in any letter case, and URL escapes
    are case-insensitive, so these forms are compared casefolded.
    """
    forms = {literal, json.dumps(literal)[1:-1], urllib.parse.quote(literal, safe="")}
    return tuple(form.casefold() for form in forms if form)


def _base64_forms(literal: str) -> tuple[str, ...]:
    """The literal base64-encoded; base64 is case-sensitive, so compared exactly."""
    raw = literal.encode("utf-8")
    forms = {
        base64.b64encode(raw).decode("ascii"),
        base64.urlsafe_b64encode(raw).decode("ascii").rstrip("="),
    }
    return tuple(form for form in forms if form)


ForbiddenLiterals = Mapping[str, str] | Iterable[str]


def _labelled(forbid_literals: ForbiddenLiterals) -> tuple[tuple[str, str], ...]:
    if isinstance(forbid_literals, Mapping):
        return tuple((str(label), str(value)) for label, value in forbid_literals.items())
    return tuple(
        (f"forbidden-literal-{index}", value)
        for index, value in enumerate(forbid_literals, start=1)
    )


def _refuse_forbidden_literals(text: str, forbid_literals: ForbiddenLiterals) -> None:
    folded = text.casefold()
    for label, literal in _labelled(forbid_literals):
        if not literal:
            continue
        if any(form in folded for form in _text_forms(literal)) or any(
            form in text for form in _base64_forms(literal)
        ):
            raise SanitisationError(
                f"forbidden literal {label} is present in the text about to be written; "
                "re-run the capture with a clean value"
            )


def check_literals(content: str, *, forbid_literals: ForbiddenLiterals = ()) -> None:
    """Raise ``SanitisationError`` when ``content`` holds a forbidden literal.

    The check for text the script writes that is not a capture (a manifest, the
    index); the refusal names the literal's label, never its value.
    """
    _refuse_forbidden_literals(content, forbid_literals)


def _json_documents(content: str) -> list[Any]:
    """``content`` parsed as one JSON document, else as JSON lines (others skipped)."""
    try:
        return [json.loads(content)]
    except json.JSONDecodeError:
        pass
    documents: list[Any] = []
    for line in content.splitlines():
        try:
            documents.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return documents


def _large_account_numbers(value: Any, key: str | None = None) -> bool:
    """True when an account key holds a number above the placeholder range."""
    if isinstance(value, dict):
        return any(_large_account_numbers(item, name) for name, item in value.items())
    if isinstance(value, list):
        return any(_large_account_numbers(item, key) for item in value)
    return (
        key in _ACCOUNT_KEYS
        and isinstance(value, int)
        and not isinstance(value, bool)
        and value > MAX_PLACEHOLDER_NUMBER
    )


def verify_clean(
    content: str,
    *,
    forbid_literals: ForbiddenLiterals = (),
    replaced_numbers: Iterable[str] = (),
) -> None:
    """Raise ``SanitisationError`` when a secret shape or a forbidden literal survives.

    ``replaced_numbers`` are the numeric ids the rewrite replaced; any of four
    or more digits that still occurs as a whole number is residue.
    """
    _refuse_forbidden_literals(content, forbid_literals)
    residue: list[str] = []
    if any(_large_account_numbers(document) for document in _json_documents(content)):
        residue.append("account_id")
    for number in replaced_numbers:
        if len(number) >= _MIN_SEARCHED_NUMBER_DIGITS and re.search(
            rf"(?<!\d){re.escape(number)}(?!\d)", content
        ):
            residue.append("account_id")
            break
    for pattern in _TOKEN_PATTERNS:
        if pattern.search(content):
            residue.append("token")
    format_keys = [match.span() for match in _FORMAT_KEY_PATTERN.finditer(content)]
    if any(
        "-placeholder" not in match.group()
        and not any(start <= match.start() < end for start, end in format_keys)
        for match in _PROVIDER_ID_PATTERN.finditer(content)
    ):
        residue.append("account_id")
    if any(
        not _UUID_PLACEHOLDER_PATTERN.fullmatch(match.group())
        for match in _UUID_PATTERN.finditer(content)
    ):
        residue.append("run_id")
    if any(
        not match.group().endswith("@" + _PLACEHOLDER_HOST)
        for match in _EMAIL_PATTERN.finditer(content)
    ):
        residue.append("email")
    if any(match.group() != "repos/acme/demo" for match in _REPOSITORY_PATTERN.finditer(content)):
        residue.append("repository")
    if _REVIEW_FRAGMENT_PATTERN.search(content):
        residue.append("account_id")
    for match in _GITHUB_WEB_URL_PATTERN.finditer(content):
        first = match.group("first")
        second = match.group("second")
        if first in _GITHUB_RESERVED_SEGMENTS:
            continue
        if second is None:
            if "-placeholder" in first:
                continue
            residue.append("account_id")
            break
        if first == "acme" and second == "/demo":
            continue
        residue.append("repository")
        break
    if any(
        "-placeholder" not in match.group("name")
        for match in _GITHUB_ACCOUNT_PATH_PATTERN.finditer(content)
    ):
        residue.append("account_id")
    if any(
        int(match.group("id")) > MAX_PLACEHOLDER_NUMBER
        for match in re.finditer(r"(?:/u/|avatars\.githubusercontent\.com/in/)(?P<id>\d+)", content)
    ) or _GRAVATAR_VALUE_PATTERN.search(content):
        residue.append("account_id")
    if any(
        "-placeholder" not in match.group("slug")
        for match in _GITHUB_APP_URL_PATTERN.finditer(content)
    ):
        residue.append("account_id")
    if _HOME_PATH_PATTERN.search(content):
        residue.append("path")
    if any(
        not match.group().startswith(_DOCUMENTATION_IP)
        for match in _PRIVATE_IP_PATTERN.finditer(content)
    ):
        residue.append("ip")
    for match in _URL_HOST_PATTERN.finditer(content):
        host = match.group("host") or match.group("plain_host")
        if host in PUBLIC_HOSTS or host.endswith("." + _PLACEHOLDER_HOST):
            continue
        residue.append("hostname")
        break
    if _PRIVATE_BARE_HOST_PATTERN.search(content):
        residue.append("hostname")
    if residue:
        raise SanitisationError(
            "sanitised capture still matches: " + ", ".join(sorted(set(residue)))
        )


def sanitise_capture(
    text_or_json: str | dict[str, Any] | list[Any],
    *,
    forbid_literals: ForbiddenLiterals = (),
    state: CaptureState | None = None,
) -> SanitisedCapture:
    """Rewrite one capture and verify the result; raise when it is not clean.

    ``text_or_json`` may be a whole document (a string or parsed JSON) or the
    text of one capture file; every JSON line is rewritten structurally, every
    other line through the text rules. ``forbid_literals`` maps a label to a
    private value (a plain sequence is labelled by position); each value is
    checked on the rewritten text only, so a value the rewrite removes passes
    and a refusal names the label, never the value. ``state`` shares the
    placeholders with the other files of the same capture; the returned rule
    counts are then the totals over every file it has rewritten.
    """
    state = state if state is not None else CaptureState()
    state.reserve_numbers(
        text_or_json if isinstance(text_or_json, str) else json.dumps(text_or_json)
    )
    if isinstance(text_or_json, str):
        content = _rewrite_text(text_or_json, state)
    else:
        content = json.dumps(_rewrite_value(text_or_json, state), indent=2, ensure_ascii=False)
    verify_clean(content, forbid_literals=forbid_literals, replaced_numbers=state.replaced_numbers)
    return SanitisedCapture(content=content, rules=state.rules())


__all__ = [
    "PUBLIC_HOSTS",
    "CaptureState",
    "SanitisationError",
    "SanitisedCapture",
    "check_literals",
    "sanitise_capture",
    "verify_clean",
]
