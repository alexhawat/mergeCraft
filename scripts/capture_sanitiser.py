"""Sanitise one captured provider stream or GitHub response before it is written.

Rules (D8), applied in this order: the capture's registered working
directories (``workdirs``; each becomes ``<WORKDIR>`` and the rest of its paths
is kept), an account id keyed by name, run identifiers (UUIDs and prefixed
provider ids, ``msg_…`` and ``toolu_…`` included), commit SHAs, other local
paths (the directory becomes a stable ``<PATH-n>``, a file name with an
extension is kept; every kept segment, and every segment after ``<WORKDIR>``,
gets the whole-string secret judgement plus long-hex, named-shape and
dense-random-run rules and becomes ``<redacted>`` when it trips), tokens, email addresses, repository slugs, private IPv4
addresses and URLs whose host is not a public API. Paths go before tokens:
a temporary directory's random suffix makes ``redact_secrets`` redact the
whole path, and the placeholders read as plain path roots when it runs. One
original string gets one placeholder wherever it occurs, under any key, as a
dictionary key (keys get the identifier rules and the named-shape, long-hex
and dense-run rules, not the whole-string check, which trips on ordinary keys;
a key that trips becomes ``<SECRET-KEY-n>``) and in
text: a provider id under ``id`` gets its provider-id placeholder, and a
placeholder is kept as it is when a capture is sanitised again. GitHub web URLs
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
id (an integer, an integral float or a digit-only string under a key that is
``id`` or ends in ``_id``, in any letter case and any nesting, a JSON document
held whole in a string included) keeps its JSON type: it becomes a small
placeholder number, the same one in
the field, in an avatar path, in a review permalink
(``#pullrequestreview-<n>``, GitHub's own form) and wherever the original
value is a whole segment of a URL path or the number ending a URL fragment,
never equal to a number any file of the capture holds. A 40-hex commit SHA
becomes ``0`` * 32 followed by eight hex digits, still a valid SHA; the
all-zero SHA is kept as it is. ``verify_clean`` refuses an id above
``MAX_PLACEHOLDER_NUMBER`` (in parsed JSON, in an embedded document, and in
raw text after an id key), a replaced id of four or more digits that survives
anywhere, a replaced id of one to three digits that survives as a standalone
number (unless the capture legitimately holds that number: a non-id integer
field, or a pull or issue number in a URL), and any 40-hex string that is not
a placeholder. Sanitise the files of one capture together with
``sanitise_files`` so they share the placeholders and the reserved numbers.

``verify_clean`` also refuses a kept path segment or a dictionary key that
still holds a named credential shape, 32 or more hex digits or a dense run of
32 or more characters at 4.3 bits per character or more. It re-runs every rule's detection pattern and every forbidden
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
    sanitise_capture — rewrite one capture file and verify the result.
    sanitise_files — rewrite every file of one capture together and verify them.
    verify_clean — raise when a secret shape or a forbidden literal survives.
"""

from __future__ import annotations

import base64
import json
import math
import re
import urllib.parse
from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any, Final

from mergecraft.analyzers.redact import redact_known_secret_patterns, redact_secrets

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

#: D8 — identifiers the Codex and OpenCode streams carry. Keyed by the
#: normalised field name (lowercase, hyphens as underscores); value is
#: ``(rule, placeholder template)``. A value matching the shared provider-id
#: pattern still uses its existing stable provider placeholder.
_IDENTIFIER_FIELDS: Final[dict[str, tuple[str, str]]] = {
    "thread_id": ("thread_id", "thread-placeholder-{n}"),
    "item_id": ("codex_item_id", "item-placeholder-{n}"),
    "call_id": ("codex_item_id", "call-placeholder-{n}"),
    "tool_call_id": ("codex_item_id", "call-placeholder-{n}"),
    "callid": ("codex_item_id", "call-placeholder-{n}"),
    "session_id": ("opencode_session_id", "session-placeholder-{n}"),
    "sessionid": ("opencode_session_id", "session-placeholder-{n}"),
    "message_id": ("opencode_message_id", "message-placeholder-{n}"),
    "messageid": ("opencode_message_id", "message-placeholder-{n}"),
    "request_id": ("request_id", "request-placeholder-{n}"),
    "x_request_id": ("request_id", "request-placeholder-{n}"),
    "organization_id": ("organization_id", "organization-placeholder-{n}"),
    "organisation_id": ("organization_id", "organization-placeholder-{n}"),
    "organizationid": ("organization_id", "organization-placeholder-{n}"),
    "organisationid": ("organization_id", "organization-placeholder-{n}"),
    "org_id": ("organization_id", "organization-placeholder-{n}"),
    "organization": ("organization_id", "organization-placeholder-{n}"),
    "organisation": ("organization_id", "organization-placeholder-{n}"),
    "project_id": ("project_id", "project-placeholder-{n}"),
    "projectid": ("project_id", "project-placeholder-{n}"),
    "project": ("project_id", "project-placeholder-{n}"),
}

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
    r"\b(?P<prefix>org|user|req|sess|ses|thr|msg|prt|toolu|srvtoolu)(?:-|_)[A-Za-z0-9]{4,}"
)

#: A UUID in any version: Claude Code's ``session_id`` and ``uuid``, Codex's
#: ``thread_id``. It is a run identifier, not a credential, so it keeps its shape.
_UUID_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"\b[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}\b"
)

#: A full commit SHA. Hex runs of any other length (a SHA-256, an abbreviated
#: SHA) are not commit ids of the GitHub API and are left to the other rules.
_SHA_PATTERN: Final[re.Pattern[str]] = re.compile(r"(?<![0-9A-Fa-f])[0-9A-Fa-f]{40}(?![0-9A-Fa-f])")

#: The SHA placeholder: still 40 hex digits, numbered in the last eight. The
#: all-zero SHA (the one the capture script sends for a commit outside the pull
#: request) matches too and is kept as it is.
_SHA_PLACEHOLDER_TEMPLATE: Final[str] = "0" * 32 + "{n:08x}"
_SHA_PLACEHOLDER_PATTERN: Final[re.Pattern[str]] = re.compile(r"0{32}[0-9a-f]{8}")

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

#: A replaced numeric id this long or longer is residue wherever it occurs as
#: a whole number. A shorter one matches too much unrelated text (a clock time,
#: a version, a line count), so it is residue only as a standalone number.
_MIN_SEARCHED_NUMBER_DIGITS: Final[int] = 4

#: A JSON key whose integer value is an id: ``id`` itself or any ``*_id``.
_ID_KEY_SUFFIX: Final[str] = "_id"

#: A URL, for the rule that rewrites an id in its path or fragment.
_URL_PATTERN: Final[re.Pattern[str]] = re.compile(r"https?://[^\s\"'<>]+")

#: A whole numeric segment of a URL path: after ``/``, before ``/``, ``?``,
#: ``#`` or the end of the URL.
_URL_SEGMENT_NUMBER_PATTERN: Final[re.Pattern[str]] = re.compile(r"(?<=/)\d+(?=[/?#]|$)")

#: The number that ends a URL fragment (``#issuecomment-<id>``, ``#discussion_r<id>``).
_URL_FRAGMENT_NUMBER_PATTERN: Final[re.Pattern[str]] = re.compile(r"(?<=[A-Za-z_-])\d+$")

#: A pull request or issue number in a URL path: a number the capture holds
#: legitimately, never an id.
_PULL_NUMBER_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"/(?:pull|pulls|issues)/(?P<number>\d+)(?![0-9])"
)

_DIGIT_RUN_PATTERN: Final[re.Pattern[str]] = re.compile(r"\d+")

#: A JSON ``gravatar_id`` value that still looks like a real hash.
_GRAVATAR_VALUE_PATTERN: Final[re.Pattern[str]] = re.compile(
    r'"gravatar_id"\s*:\s*"(?P<id>[0-9a-f]{8,})"'
)

#: A review permalink carries the review's numeric id in its fragment. Its id
#: becomes the placeholder and the fragment keeps GitHub's form; the text around
#: it is rewritten without it, because ``redact_secrets`` treats the
#: word-plus-number token as a secret and would replace the whole URL.
_REVIEW_FRAGMENT_PATTERN: Final[re.Pattern[str]] = re.compile(r"#pullrequestreview-(?P<id>\d+)")

_HOME_PATH_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"(?:/(?:home|Users)/[^\s\"'<>]+|/tmp/[^\s\"'<>]+)"
)

#: A key made of lowercase words joined by underscores is a format key.
_FORMAT_WORD_KEY_PATTERN: Final[re.Pattern[str]] = re.compile(r"[a-z]+(?:_[a-z]+)+")

#: A run of 32 or more hex digits: ``redact_secrets`` keeps pure hex, a common
#: secret form (an API key, an HMAC). A SHA placeholder is not one.
_LONG_HEX_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"(?<![0-9A-Fa-f])[0-9A-Fa-f]{32,}(?![0-9A-Fa-f])"
)

#: Credential shapes neither ``_TOKEN_PATTERNS`` nor ``redact_known_secret_patterns``
#: names, checked in what the path rule keeps and in dictionary keys.
_EXTRA_SECRET_PATTERNS: Final[tuple[re.Pattern[str], ...]] = (
    re.compile(r"glpat-[A-Za-z0-9_-]{20,}"),
    re.compile(r"\b[rs]k_(?:live|test)_[A-Za-z0-9]{16,}"),
    re.compile(r"\bhf_[A-Za-z0-9]{30,}"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
)

#: A dense run of token characters this long whose entropy reaches
#: ``_MIN_DENSE_ENTROPY`` bits per character reads as a credential. Random base62
#: or base64 of 32 characters scores about 4.6 to 4.7; ordinary keys and file
#: names score below 4.2 (``cacheCreationEphemeral5mInputTokens`` 4.1).
_DENSE_RUN_PATTERN: Final[re.Pattern[str]] = re.compile(r"[A-Za-z0-9+/=_-]{32,}")
_MIN_DENSE_ENTROPY: Final[float] = 4.3

#: What follows a path placeholder: the segments the path rule kept.
_KEPT_PATH_PATTERN: Final[re.Pattern[str]] = re.compile(r"(?:<WORKDIR>|<PATH-\d+>)(/[^\s\"'<>\\]*)")

#: The placeholders the path rules write.
_PATH_PLACEHOLDER_PATTERN: Final[re.Pattern[str]] = re.compile(r"<WORKDIR>|<PATH-\d+>")

#: The last segment of a path that is a file name with an extension.
_FILE_NAME_PATTERN: Final[re.Pattern[str]] = re.compile(r"[\w.-]*\w\.[A-Za-z0-9]{1,8}")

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


#: What replaces a kept path segment that carries a secret.
REDACTED_SEGMENT: Final[str] = "<redacted>"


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

    def __init__(self, *, workdirs: Iterable[str] = ()) -> None:
        #: The capture's working directories, longest first: each becomes
        #: ``<WORKDIR>`` wherever it occurs, the rest of its paths kept.
        self.workdirs: tuple[str, ...] = tuple(
            sorted(
                {str(path).rstrip("/") for path in workdirs if str(path).strip("/")},
                key=len,
                reverse=True,
            )
        )
        self._counts: dict[str, int] = {}
        self._placeholders: dict[tuple[str, str, str], str] = {}
        self._next: dict[str, int] = {}
        self._numbers: dict[str, int] = {}
        self._reserved: set[int] = set()
        #: The numeric ids replaced so far; the post-check refuses any that survive.
        self.replaced_numbers: set[str] = set()
        #: Numbers the capture holds legitimately (a non-id integer field, a pull
        #: or issue number in a URL); an id equal to one is not searched in text.
        self.kept_numbers: set[str] = set()
        #: D8 — raw identifier value -> placeholder, so the same value in text
        #: gets the same placeholder as in its field.
        self._identifiers: dict[str, str] = {}

    def known_identifier(self, value: str) -> str | None:
        """Return the placeholder already given to an identifier value, if any."""
        return self._identifiers.get(value)

    def remember_identifier(self, value: str, placeholder: str) -> None:
        """Keep one identifier value mapped to its placeholder for text rewrites."""
        if value and "-placeholder-" not in value:
            self._identifiers.setdefault(value, placeholder)

    def identifiers(self) -> tuple[tuple[str, str], ...]:
        """Return the remembered identifier pairs, longest raw value first."""
        return tuple(sorted(self._identifiers.items(), key=lambda item: len(item[0]), reverse=True))

    def reserve_numbers(self, text: str) -> None:
        """Keep every number ``text`` holds out of the numeric placeholders.

        A placeholder that equalled a number the capture already holds (a pull
        request number, a line number) would make the body ambiguous. Reserve
        every file of a capture before the first placeholder is given (as
        ``sanitise_files`` does): a number reserved after a placeholder took it
        cannot be undone, and is refused.
        """
        runs = {int(run) for run in _DIGIT_RUN_PATTERN.findall(text)}
        if runs & set(self._numbers.values()):
            raise SanitisationError(
                "a numeric placeholder equals a number of a later file of the capture; "
                "sanitise every file of a capture together"
            )
        self._reserved.update(runs)

    def knows_id(self, value: str) -> bool:
        """True when ``value`` is a numeric id this capture replaces."""
        return value in self._numbers and value not in self.kept_numbers

    def number_of(self, value: str) -> int:
        """The placeholder already given to the numeric id ``value``."""
        return self._numbers[value]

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


def _identifier_spec(key: str | None) -> tuple[str, str] | None:
    """Return the D8 (rule, template) for an identifier field key, else ``None``."""
    if not isinstance(key, str) or not key:
        return None
    folded = key.replace("-", "_").lower()
    mapped = _IDENTIFIER_FIELDS.get(folded)
    if mapped is not None:
        return mapped
    if len(key) > 2 and key[-2:] in {"ID", "Id"}:
        return ("identifier", "id-placeholder-{n}")
    return None


def _identifier_placeholder(value: str, state: CaptureState, *, rule: str, template: str) -> str:
    """Return the stable placeholder for one D8 identifier value."""
    if "-placeholder-" in value:
        return value
    existing = state.known_identifier(value)
    if existing is not None:
        return existing
    if _PROVIDER_ID_PATTERN.fullmatch(value):
        placeholder = _replace_provider_ids(value, state)
    else:
        placeholder = state.placeholder(rule, value, template)
    state.remember_identifier(value, placeholder)
    return placeholder


def _replace_known_identifiers(text: str, state: CaptureState) -> str:
    """Replace an identifier already given a placeholder in a field inside free text."""
    for value, placeholder in state.identifiers():
        pattern = re.compile(r"(?<![A-Za-z0-9_-])" + re.escape(value) + r"(?![A-Za-z0-9_-])")
        text = pattern.sub(lambda _match, replacement=placeholder: replacement, text)
    return text


def _is_id_key(key: str | None) -> bool:
    """True when a number under ``key`` is an id: ``id``, any ``*_id``, an account key.

    The match ignores letter case (``ID``, ``Repository_ID``).
    """
    if key is None:
        return False
    folded = key.lower()
    return folded in _ACCOUNT_KEYS or folded == "id" or folded.endswith(_ID_KEY_SUFFIX)


def _is_account_key(key: str | None) -> bool:
    return key is not None and key.lower() in _ACCOUNT_KEYS


def _numeric_id(value: Any, key: str | None) -> str | None:
    """The digits of an id under an id key, else ``None``.

    An id is an integer, an integral float or a string of digits only; a
    boolean, a fraction or any other string (``tool_id``, a UUID, ``""``) is not,
    and neither is a 40-digit string: that is a commit SHA (``commit_id``), which
    the SHA rule replaces.
    """
    if not _is_id_key(key) or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    if isinstance(value, str) and value.isascii() and value.isdigit():
        return None if _SHA_PATTERN.fullmatch(value) else value
    return None


def _placeholder_like(value: Any, number: int) -> Any:
    """``number`` in the JSON type of the id it replaces."""
    if isinstance(value, float):
        return float(number)
    if isinstance(value, str):
        return str(number)
    return number


def _embedded_document(value: str) -> Any:
    """The JSON object or list ``value`` holds as a whole, else ``None``.

    A JSON document embedded in a larger text is not parsed: cutting it out
    soundly needs a parser that knows where it ends. The post-check's raw-text
    backstop refuses a long id in one instead.
    """
    stripped = value.strip()
    if not stripped or stripped[0] not in "[{":
        return None
    try:
        parsed = json.loads(stripped)
    except (json.JSONDecodeError, RecursionError):
        return None
    return parsed if isinstance(parsed, (dict, list)) else None


def _collect_text(text: str, state: CaptureState) -> None:
    state.kept_numbers.update(
        match.group("number") for match in _PULL_NUMBER_PATTERN.finditer(text)
    )


def _collect_value(value: Any, state: CaptureState, key: str | None = None) -> None:
    """Give every id its placeholder and note the numbers the capture holds legitimately.

    Run over every file of a capture before any is rewritten, so an id is known
    wherever it occurs first (a URL may come before the field it repeats).
    """
    if isinstance(value, dict):
        for name, item in value.items():
            _collect_value(item, state, key=name)
    elif isinstance(value, list):
        for item in value:
            _collect_value(item, state, key=key)
    elif (digits := _numeric_id(value, key)) is not None:
        state.number(digits)
    elif isinstance(value, bool):
        return
    elif isinstance(value, int):
        state.kept_numbers.add(str(value))
    elif isinstance(value, str):
        spec = _identifier_spec(key)
        if (
            spec is not None
            and value
            and "-placeholder-" not in value
            and not _UUID_PATTERN.fullmatch(value)
            and not _SHA_PATTERN.fullmatch(value)
        ):
            _identifier_placeholder(value, state, rule=spec[0], template=spec[1])
        embedded = _embedded_document(value)
        if embedded is not None:
            _collect_value(embedded, state)
        _collect_text(value, state)


def _collect_document(text_or_json: str | dict[str, Any] | list[Any], state: CaptureState) -> None:
    if not isinstance(text_or_json, str):
        _collect_value(text_or_json, state)
        return
    for line in text_or_json.split("\n"):
        try:
            parsed = json.loads(line)
        except json.JSONDecodeError:
            _collect_text(line, state)
            continue
        _collect_value(parsed, state)


def _redact_around_path_placeholders(text: str) -> str:
    """``redact_secrets`` with the path placeholders read as plain path roots.

    Its whole-string check redacts a single token it cannot classify, and
    ``<WORKDIR>/capture-note.txt`` is one: the angle brackets make it no known
    benign shape. Each placeholder (this sanitiser's own output) stands in as a
    short lowercase path root while ``redact_secrets`` judges the text, so
    every other byte is judged exactly as before, and is put back afterwards.
    """
    found = list(dict.fromkeys(_PATH_PLACEHOLDER_PATTERN.findall(text)))
    if not found:
        return redact_secrets(text)
    stand_ins: dict[str, str] = {}
    for index, placeholder in enumerate(found):
        stand_in = f"/zzph{index}"
        while stand_in in text or stand_in in stand_ins.values():
            stand_in = "/z" + stand_in[1:]
        stand_ins[placeholder] = stand_in
    for placeholder, stand_in in stand_ins.items():
        text = text.replace(placeholder, stand_in)
    text = redact_secrets(text)
    for placeholder, stand_in in sorted(stand_ins.items(), key=lambda item: -len(item[1])):
        text = re.sub(re.escape(stand_in) + r"(?![0-9])", placeholder, text)
    return text


def _replace_tokens(text: str, state: CaptureState) -> str:
    if not text:
        return text
    redacted = _redact_around_path_placeholders(text)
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


def _replace_shas(text: str, state: CaptureState) -> str:
    def _sub(match: re.Match[str]) -> str:
        value = match.group().lower()
        if _SHA_PLACEHOLDER_PATTERN.fullmatch(value):
            return match.group()
        return state.placeholder("commit_sha", value, _SHA_PLACEHOLDER_TEMPLATE)

    return _SHA_PATTERN.sub(_sub, text)


def _replace_url_ids(text: str, state: CaptureState) -> str:
    """Rewrite a known id where it is a whole URL path segment or ends the fragment."""

    def _id(match: re.Match[str]) -> str:
        value = match.group()
        return str(state.number_of(value)) if state.knows_id(value) else value

    def _url(match: re.Match[str]) -> str:
        before, hash_mark, fragment = match.group().partition("#")
        before = _URL_SEGMENT_NUMBER_PATTERN.sub(_id, before)
        if hash_mark:
            fragment = _URL_FRAGMENT_NUMBER_PATTERN.sub(_id, fragment)
        return before + hash_mark + fragment

    return _URL_PATTERN.sub(_url, text)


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


def _entropy(value: str) -> float:
    counts = Counter(value)
    return -sum(n / len(value) * math.log2(n / len(value)) for n in counts.values())


def _holds_secret_shape(text: str) -> bool:
    """True when ``text`` holds a named credential shape, long hex or a dense random run."""
    if any(
        not _SHA_PLACEHOLDER_PATTERN.fullmatch(match.group().lower())
        for match in _LONG_HEX_PATTERN.finditer(text)
    ):
        return True
    if any(pattern.search(text) for pattern in (*_TOKEN_PATTERNS, *_EXTRA_SECRET_PATTERNS)):
        return True
    if redact_known_secret_patterns(text) != text:
        return True
    return any(_entropy(run) >= _MIN_DENSE_ENTROPY for run in _DENSE_RUN_PATTERN.findall(text))


def _kept_segment_is_secret(segment: str) -> bool:
    """The judgement a whole string gets, applied to one segment the path rule keeps.

    ``redact_secrets`` judges a lone token as a whole (a name with an extension
    is also judged without it), and ``_holds_secret_shape`` adds long hex and
    the shapes it does not name. ``capture-note.txt`` passes.
    """
    if segment in {"", ".", "..", REDACTED_SEGMENT}:
        return False
    if _holds_secret_shape(segment):
        return True
    stem = segment.rsplit(".", 1)[0] if _FILE_NAME_PATTERN.fullmatch(segment) else segment
    return any(redact_secrets(piece) != piece for piece in {segment, stem} if piece)


def _judge_kept_segments(rest: str, state: CaptureState) -> str:
    """``rest`` (``/a/b.txt``) with every segment that carries a secret replaced."""
    segments = rest.split("/")
    for index, segment in enumerate(segments):
        if _kept_segment_is_secret(segment):
            segments[index] = REDACTED_SEGMENT
            state.bump("token")
    return "/".join(segments)


def _replace_workdirs(text: str, state: CaptureState) -> str:
    """Rewrite each registered working directory to ``<WORKDIR>``, keeping what follows it.

    It runs before every other rule: a temporary directory's random suffix looks
    like a secret to ``redact_secrets``, which would otherwise redact the whole
    path (``<redacted>.txt``) and lose the file the call named.
    """
    for workdir in state.workdirs:
        pattern = re.compile(re.escape(workdir) + r"(?=[/\s\"'<>]|$)(?P<rest>[^\s\"'<>]*)")
        text, count = pattern.subn(
            lambda match: "<WORKDIR>" + _judge_kept_segments(match.group("rest"), state), text
        )
        state.bump("path", count)
    return text


def _replace_paths(text: str, state: CaptureState) -> str:
    """Rewrite any other local path to a stable ``<PATH-n>``; a file keeps its name.

    The directory part becomes the placeholder (one per directory in a
    capture) and a last segment with an extension is kept, so a socket or log
    file still reads as one. The kept name then goes through the token rule
    like any text.
    """

    def _sub(match: re.Match[str]) -> str:
        value = match.group()
        directory, _, name = value.rpartition("/")
        if directory and _FILE_NAME_PATTERN.fullmatch(name):
            kept = _judge_kept_segments(name, state)
            return state.placeholder("path", directory, "<PATH-{n}>") + "/" + kept
        return state.placeholder("path", value, "<PATH-{n}>")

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
    """Rewrite ``text``; a review permalink fragment keeps GitHub's form.

    The fragment is cut out before the other rules run and put back with the
    placeholder id: redact_secrets treats ``pullrequestreview-<n>`` as a secret
    and would replace the whole URL, losing the shape a capture records.
    """
    pieces: list[str] = []
    last = 0
    for match in _REVIEW_FRAGMENT_PATTERN.finditer(text):
        pieces.append(_apply_text_rules(text[last : match.start()], state))
        pieces.append(f"#pullrequestreview-{state.number(match.group('id'))}")
        last = match.end()
    pieces.append(_apply_text_rules(text[last:], state))
    return "".join(pieces)


def _apply_text_rules(text: str, state: CaptureState) -> str:
    if not text:
        return text
    text = _replace_workdirs(text, state)
    # Web URLs go first, before redact_secrets can replace a whole URL.
    text = _replace_github_app_urls(text, state)
    text = _replace_github_web_urls(text, state)
    text = _replace_avatar_paths(text, state)
    text = _replace_github_account_paths(text, state)
    text = _replace_url_ids(text, state)
    text = _replace_known_identifiers(text, state)
    # Run identifiers and SHAs go before tokens: the entropy heuristic of
    # redact_secrets redacts some of them and keeps others, which breaks a
    # parser test that follows one session across lines.
    text = _replace_uuids(text, state)
    text = _replace_provider_ids(text, state)
    text = _replace_shas(text, state)
    # Paths go before tokens for the same reason: a random temporary directory
    # name would make redact_secrets redact the whole path.
    text = _replace_paths(text, state)
    text = _replace_tokens(text, state)
    text = _replace_emails(text, state)
    text = _replace_repositories(text, state)
    text = _replace_ips(text, state)
    text = _replace_hosts(text, state)
    return _replace_bare_hosts(text, state)


def _account_placeholder(value: str, state: CaptureState) -> str:
    """The placeholder of a string under an account key.

    A prefixed provider id (``msg_…``, ``toolu_…``) gets the provider-id
    placeholder, the same one it gets under any other key or in text, so a
    call still leads to its result. An id that also stands under an identifier
    key (``tool_call_id``) keeps that placeholder. A placeholder is kept as it is.
    """
    if "-placeholder-" in value:
        return value
    known = state.known_identifier(value)
    if known is not None:
        return known
    if _PROVIDER_ID_PATTERN.fullmatch(value):
        return _replace_provider_ids(value, state)
    return state.placeholder("account_id", value, "acct-placeholder-{n}")


def _rewrite_key(name: str, state: CaptureState) -> str:
    """A dictionary key gets the identifier rules of a value: an id used as a key is an id.

    The working directory, run ids, provider ids (``toolu_…`` as the key of
    ``wire_tool_inputs``), SHAs, paths, named token shapes and e-mail
    addresses are rewritten with the placeholders they get as values.
    ``redact_secrets``'s whole-string entropy check is not applied: it
    rewrites ordinary keys (``user_view_type``). The post-check scans keys
    like any other text.
    """
    known = state.known_identifier(name)
    if known is not None:
        return known
    if _UUID_PATTERN.fullmatch(name):
        return _replace_uuids(name, state)
    name = _replace_workdirs(name, state)
    name = _replace_uuids(name, state)
    if not _FORMAT_WORD_KEY_PATTERN.fullmatch(name):
        # ``user_view_type`` is a format key, not a ``user_…`` id.
        name = _replace_provider_ids(name, state)
    name = _replace_shas(name, state)
    name = _replace_paths(name, state)
    for pattern in _TOKEN_PATTERNS:
        name = pattern.sub(
            lambda match: state.placeholder("token", match.group(), "<TOKEN-{n}>"), name
        )
    name = _replace_emails(name, state)
    # A key that still holds a credential shape (named, long hex, a dense random
    # run) is replaced whole, one placeholder per key so keys stay distinct.
    if _holds_secret_shape(_PATH_PLACEHOLDER_PATTERN.sub("", name)):
        return state.placeholder("token", name, "<SECRET-KEY-{n}>")
    return name


def _rewrite_value(value: Any, state: CaptureState, key: str | None = None) -> Any:
    if isinstance(value, dict):
        return {
            _rewrite_key(name, state): _rewrite_value(item, state, key=name)
            for name, item in value.items()
        }
    if isinstance(value, list):
        return [_rewrite_value(item, state, key=key) for item in value]
    if isinstance(value, str) and _UUID_PATTERN.fullmatch(value):
        # A UUID keeps its shape under any key, an account key included.
        return _replace_uuids(value, state)
    digits = _numeric_id(value, key)
    if digits is not None:
        # An id keeps its JSON type: the product reads a number as a number.
        return _placeholder_like(value, state.number(digits))
    if _is_account_key(key) and isinstance(value, str) and value != "":
        return _account_placeholder(value, state)
    if isinstance(value, str):
        spec = _identifier_spec(key)
        if spec is not None and value != "" and "-placeholder-" not in value:
            return _identifier_placeholder(value, state, rule=spec[0], template=spec[1])
        return _apply_rules(_rewrite_embedded(value, state), state)
    return value


def _rewrite_ids(value: Any, state: CaptureState, key: str | None = None) -> Any:
    """``value`` with only its ids and account names replaced (no text rule)."""
    if isinstance(value, dict):
        return {name: _rewrite_ids(item, state, key=name) for name, item in value.items()}
    if isinstance(value, list):
        return [_rewrite_ids(item, state, key=key) for item in value]
    digits = _numeric_id(value, key)
    if digits is not None:
        return _placeholder_like(value, state.number(digits))
    if isinstance(value, str) and _UUID_PATTERN.fullmatch(value):
        return value  # the text rule replaces it in place
    if _is_account_key(key) and isinstance(value, str) and value != "":
        return _account_placeholder(value, state)
    if isinstance(value, str):
        spec = _identifier_spec(key)
        if spec is not None and value != "" and "-placeholder-" not in value:
            return _identifier_placeholder(value, state, rule=spec[0], template=spec[1])
        return _rewrite_embedded(value, state)
    return value


def _leaf_changes(
    before: Any, after: Any, key: str | None = None
) -> list[tuple[str, Any, Any]] | None:
    """The (key, old, new) scalar changes from ``before`` to ``after``.

    ``None`` when a change is not a keyed scalar (an element of a top-level
    list, say), which an in-place edit cannot address.
    """
    if isinstance(before, dict):
        changes: list[tuple[str, Any, Any]] = []
        for name, item in before.items():
            found = _leaf_changes(item, after[name], name)
            if found is None:
                return None
            changes.extend(found)
        return changes
    if isinstance(before, list):
        changes = []
        for item, new in zip(before, after, strict=True):
            if isinstance(item, (dict, list)):
                found = _leaf_changes(item, new, key)
                if found is None:
                    return None
                changes.extend(found)
            elif item != new or type(item) is not type(new):
                return None
        return changes
    if before == after and type(before) is type(after):
        return []
    return None if key is None else [(key, before, after)]


def _in_place(text: str, changes: list[tuple[str, Any, Any]]) -> str:
    """Replace each changed value right after its key, leaving every other byte."""
    for key, old, new in changes:
        literal = (
            rf"{int(old)}(?:\.0+)?"
            if isinstance(old, float)
            else re.escape(json.dumps(old, ensure_ascii=False))
        )
        pattern = re.compile(
            rf"(?P<head>(?:^|[{{,\[])\s*{re.escape(json.dumps(key))}\s*:\s*){literal}(?=\s*[,}}\]])"
        )
        replacement = json.dumps(new, ensure_ascii=False)
        text = pattern.sub(lambda match, value=replacement: match.group("head") + value, text)
    return text


def _rewrite_embedded(value: str, state: CaptureState) -> str:
    """Rewrite the ids of a JSON document ``value`` holds; keep every other byte.

    A document that needs no change is returned as it is. A changed one is
    edited in place (each value right after its key); only when the edited
    text does not parse back to the rewritten document is it serialised again.
    """
    embedded = _embedded_document(value)
    if embedded is None:
        return value
    rewritten = _rewrite_ids(embedded, state)
    if rewritten == embedded and json.dumps(rewritten) == json.dumps(embedded):
        return value
    changes = _leaf_changes(embedded, rewritten)
    if changes is not None:
        edited = _in_place(value, changes)
        try:
            if json.dumps(json.loads(edited)) == json.dumps(rewritten):
                return edited
        except json.JSONDecodeError:
            pass
    return json.dumps(rewritten, ensure_ascii=False)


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


def _keys_of(value: Any) -> Iterable[str]:
    if isinstance(value, dict):
        for name, item in value.items():
            yield str(name)
            yield from _keys_of(item)
    elif isinstance(value, list):
        for item in value:
            yield from _keys_of(item)
    elif isinstance(value, str):
        embedded = _embedded_document(value)
        if embedded is not None:
            yield from _keys_of(embedded)


def _document_keys(content: str) -> list[str]:
    """Every dictionary key of ``content``'s JSON documents, embedded ones included."""
    return [key for document in _json_documents(content) for key in _keys_of(document)]


def _large_account_numbers(value: Any, key: str | None = None) -> bool:
    """True when an id key holds an id above the placeholder range, at any depth.

    An id is an integer, an integral float or a digit-only string; a JSON
    document held in a string is searched too.
    """
    if isinstance(value, dict):
        return any(_large_account_numbers(item, name) for name, item in value.items())
    if isinstance(value, list):
        return any(_large_account_numbers(item, key) for item in value)
    digits = _numeric_id(value, key)
    if digits is not None:
        return int(digits) > MAX_PLACEHOLDER_NUMBER
    if isinstance(value, str):
        embedded = _embedded_document(value)
        return embedded is not None and _large_account_numbers(embedded)
    return False


#: The raw-text backstop: a key that is ``id`` or ends in ``_id`` (any letter
#: case, plain or backslash-escaped quotes) followed by a number or a digit-only
#: string of four to 39 digits (40 digits is a commit SHA). A placeholder is never that long, so any
#: match is a real id, wherever the text holds it (a document embedded in prose,
#: a stderr line, JSON escaped inside a string).
_RAW_ID_PATTERN: Final[re.Pattern[str]] = re.compile(
    r'(?i)\\*"(?:[a-z0-9_]*_)?id\\*"\s*:\s*'
    r'(?:\d{4,}(?:\.0+)?(?![\d.eE])|\\*"\d{4,39}\\*")'
)


def _surviving_ids(content: str, replaced: set[str], kept: set[str]) -> bool:
    for number in replaced:
        if len(number) >= _MIN_SEARCHED_NUMBER_DIGITS:
            if re.search(rf"(?<!\d){re.escape(number)}(?!\d)", content):
                return True
        elif number not in kept and re.search(
            rf"(?<![0-9A-Za-z_.:-]){re.escape(number)}(?![0-9A-Za-z_:-]|\.\d)", content
        ):
            return True
    return False


def verify_clean(
    content: str,
    *,
    forbid_literals: ForbiddenLiterals = (),
    replaced_numbers: Iterable[str] = (),
    kept_numbers: Iterable[str] = (),
) -> None:
    """Raise ``SanitisationError`` when a secret shape or a forbidden literal survives.

    ``replaced_numbers`` are the numeric ids the rewrite replaced; any of four
    or more digits that still occurs as a whole number is residue, and so is
    one of one to three digits that occurs as a standalone number (not inside
    a word, a clock time, a version or a placeholder), unless it is one of
    ``kept_numbers``, the numbers the capture holds legitimately.
    """
    _refuse_forbidden_literals(content, forbid_literals)
    residue: list[str] = []
    if any(
        _large_account_numbers(document) for document in _json_documents(content)
    ) or _RAW_ID_PATTERN.search(content):
        residue.append("account_id")
    replaced = set(replaced_numbers)
    if _surviving_ids(content, replaced, set(kept_numbers)):
        residue.append("account_id")
    if any(
        not _SHA_PLACEHOLDER_PATTERN.fullmatch(match.group().lower())
        for match in _SHA_PATTERN.finditer(content)
    ):
        residue.append("commit_sha")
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
    if any(
        int(match.group("id")) > MAX_PLACEHOLDER_NUMBER or match.group("id") in replaced
        for match in _REVIEW_FRAGMENT_PATTERN.finditer(content)
    ):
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
    if any(
        _holds_secret_shape(segment)
        for match in _KEPT_PATH_PATTERN.finditer(content)
        for segment in match.group(1).split("/")
    ) or any(_holds_secret_shape(key) for key in _document_keys(content)):
        residue.append("token")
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


Document = str | dict[str, Any] | list[Any]


def _serialised(text_or_json: Document) -> str:
    return text_or_json if isinstance(text_or_json, str) else json.dumps(text_or_json)


def _rewrite_document(text_or_json: Document, state: CaptureState) -> str:
    if isinstance(text_or_json, str):
        return _rewrite_text(text_or_json, state)
    return json.dumps(_rewrite_value(text_or_json, state), indent=2, ensure_ascii=False)


def _verify(content: str, state: CaptureState, forbid_literals: ForbiddenLiterals) -> None:
    verify_clean(
        content,
        forbid_literals=forbid_literals,
        replaced_numbers=state.replaced_numbers,
        kept_numbers=state.kept_numbers,
    )


def sanitise_capture(
    text_or_json: Document,
    *,
    forbid_literals: ForbiddenLiterals = (),
    state: CaptureState | None = None,
    workdirs: Iterable[str] = (),
) -> SanitisedCapture:
    """Rewrite one capture file and verify the result; raise when it is not clean.

    ``text_or_json`` may be a whole document (a string or parsed JSON) or the
    text of one capture file; every JSON line is rewritten structurally, every
    other line through the text rules. ``forbid_literals`` maps a label to a
    private value (a plain sequence is labelled by position); each value is
    checked on the rewritten text only, so a value the rewrite removes passes
    and a refusal names the label, never the value. A capture of several files
    goes through ``sanitise_files``; a ``state`` shared across calls refuses a
    later file that holds a number already given as a placeholder.
    """
    state = state if state is not None else CaptureState(workdirs=workdirs)
    state.reserve_numbers(_serialised(text_or_json))
    _collect_document(text_or_json, state)
    content = _rewrite_document(text_or_json, state)
    _verify(content, state, forbid_literals)
    return SanitisedCapture(content=content, rules=state.rules())


def sanitise_files(
    files: Mapping[str, Document],
    *,
    forbid_literals: ForbiddenLiterals = (),
    workdirs: Iterable[str] = (),
) -> dict[str, SanitisedCapture]:
    """Rewrite every file of one capture together; raise when any is not clean.

    The numbers of every file are reserved and every id is collected before the
    first file is rewritten, so no placeholder equals a number of any file and
    an id is replaced (or refused) in every file it occurs in. Each result
    carries the rule counts over the whole capture.
    """
    state = CaptureState(workdirs=workdirs)
    for document in files.values():
        state.reserve_numbers(_serialised(document))
    for document in files.values():
        _collect_document(document, state)
    contents = {name: _rewrite_document(document, state) for name, document in files.items()}
    for content in contents.values():
        _verify(content, state, forbid_literals)
    rules = state.rules()
    return {
        name: SanitisedCapture(content=content, rules=rules) for name, content in contents.items()
    }


__all__ = [
    "PUBLIC_HOSTS",
    "CaptureState",
    "SanitisationError",
    "SanitisedCapture",
    "check_literals",
    "sanitise_capture",
    "sanitise_files",
    "verify_clean",
]
