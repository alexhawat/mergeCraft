"""Secret redaction boundary for analyzer outputs (D8)."""

from __future__ import annotations

import hashlib
import json
import math
import re
from re import Pattern
from typing import TYPE_CHECKING, Any, NamedTuple
from urllib.parse import urlparse

from mergecraft.redaction_sentinel import REDACTION_SENTINEL
from mergecraft.redaction_structured import redact_structured_value

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

# The key may carry a prefix (``DB_PASSWORD``, ``GITHUB_TOKEN``,
# ``aws_secret_access_key``): the credential word only has to start a segment,
# so the lookbehind admits ``_`` and ``-`` where ``\b`` would not.
_ASSIGNMENT_SECRET_PATTERN: Pattern[str] = re.compile(
    r"(?<![A-Za-z0-9])"
    r"(?:api[_-]?key|access[_-]?key|private[_-]?key|secret[_-]?key|secret|token|password"
    r"""|passwd|credential)\s*[:=]\s*(?!(?:"<redacted>"|'<redacted>'|<redacted>)(?=$|\s|[\]\)\},;]))"""
    r"""(?:"(?:\\.|[^"\\]){8,}"|'(?:\\.|[^'\\]){8,}'|"""
    r"(?P<unquoted>[^\s'\"]{8,}))",
    re.I,
)
# A password is redacted whatever its length: ``password: hunter2`` falls under
# the 8-character floor the other credential words keep.
_PASSWORD_ASSIGNMENT_PATTERN: Pattern[str] = re.compile(
    r"""(?<![A-Za-z0-9])(?:password|passwd|pwd)[ \t]*[:=][ \t]*(?!(?:"<redacted>"|'<redacted>'|<redacted>)(?=$|\s|[\]\)\},;]))"""
    r"""(?:"(?:\\.|[^"\\\n])+"|'(?:\\.|[^'\\\n])+'|"""
    r"(?P<unquoted>[^\s'\"]+))",
    re.I,
)
_ASSIGNMENT_PATTERNS: frozenset[Pattern[str]] = frozenset(
    {_ASSIGNMENT_SECRET_PATTERN, _PASSWORD_ASSIGNMENT_PATTERN}
)

# A shell word is a run of unquoted pieces (backslash plus the next character is
# part of the word, including escaped spaces and quotes) and quoted segments,
# which shell joins into one value. Possessive quantifiers keep long inputs
# linear, and a pure quoted value keeps its quotes in the redacted output.
_SHELL_WORD_LOOSE_ATOM = r"""(?:['"]|[^\s'"\\]|\\[\s\S]|\\(?=\s|$))"""
_SHELL_QUOTED_SEGMENT = r"""(?:'(?:\\[\s\S]|[^'\\])*+'|"(?:\\[\s\S]|[^"\\])*+")"""
_SHELL_WORD = rf"""(?:{_SHELL_QUOTED_SEGMENT}|{_SHELL_WORD_LOOSE_ATOM})++"""
_SHELL_WORD_BOUNDARY = r"(?=$|\s|[;&|<>()])"

# ``curl -u user:password`` (also glued ``-u``, ``--user[=]``, ``--proxy-user``)
# keeps the option and user name; only the password half is replaced. A quoted
# value keeps its quotes, joined shell-word pieces are redacted as one value,
# and escaped characters stay part of the shell word. The option must start a
# shell token, so a URL path like ``/foo-user:latest`` is untouched.
_CLI_USERINFO_PASSWORD_PATTERN: Pattern[str] = re.compile(
    r"(?<![\w./-])"
    r"(?P<prefix>(?:-u\s*|--user(?:=|\s+)|--proxy-user(?:=|\s+)))"
    rf"(?P<value>{_SHELL_WORD})"
)
# ``wget --password=...``, ``--http-password=...``, ``--proxy-password=...``:
# the value is the password itself.
_CLI_PASSWORD_FLAG_PATTERN: Pattern[str] = re.compile(
    r"(?<![\w./-])(?P<prefix>(?:--password|--http-password|--proxy-password)(?:=|\s+))"
    r"(?:"
    rf"""(?P<quote>['"])(?P<quoted_password>(?:\\[\s\S]|(?!(?P=quote))[^\\])++)(?P=quote){_SHELL_WORD_BOUNDARY}"""
    rf"""|(?P<password>{_SHELL_WORD})"""
    r")"
)
# ``scheme://user:password@host`` for any scheme: scheme, user and host stay.
# A password may contain a quote when the URL is not wrapped in quotes, but a
# quoted URL stops at its closing quote, so compact JSON fields cannot merge.
_URL_USERINFO_PASSWORD_PATTERN: Pattern[str] = re.compile(
    r"""(?<![A-Za-z0-9+.-])(?<!["'])(?P<scheme>[A-Za-z][A-Za-z0-9+.-]*://)"""
    r"""(?P<user>[^\s:@/?#]*):"""
    r"""(?P<password>(?:\\[\s\S]|[^\s@/?#"'\\]|["'](?![,:\]\}]))++)@"""
)
_URL_USERINFO_PASSWORD_DOUBLE_QUOTED_PATTERN: Pattern[str] = re.compile(
    r"""(?<=")(?P<scheme>[A-Za-z][A-Za-z0-9+.-]*://)"""
    r"""(?P<user>(?:\\[\s\S]|[^\s:@/?#"])*+):(?P<password>(?:\\[\s\S]|[^\s@/?#"])++)@"""
)
_URL_USERINFO_PASSWORD_SINGLE_QUOTED_PATTERN: Pattern[str] = re.compile(
    r"""(?<=')(?P<scheme>[A-Za-z][A-Za-z0-9+.-]*://)"""
    r"""(?P<user>(?:\\[\s\S]|[^\s:@/?#'])*+):(?P<password>(?:\\[\s\S]|[^\s@/?#'])++)@"""
)
# The two user names git remotes use; a URL userinfo value that is one of these
# stays readable, and the whole URL stays outside the entropy pass.
_KEPT_URL_USERS: frozenset[str] = frozenset({"git", "x-access-token"})
_KEPT_URL_USERINFO_RE: Pattern[str] = re.compile(
    r"""(?<![A-Za-z0-9+.-])[A-Za-z][A-Za-z0-9+.-]*://(?:"""
    + "|".join(re.escape(user) for user in sorted(_KEPT_URL_USERS))
    + r""")@"""
)
# ``Authorization: Basic …`` and ``Authorization: Bearer …`` in a header, a JSON
# string or an assignment: the value is a credential whatever it looks like.
_AUTHORIZATION_VALUE_PATTERN: Pattern[str] = re.compile(
    r"""(?i)(?P<prefix>\b(?:proxy-)?authorization\\?["']?\]?[ \t]*(?::|=>?)[ \t]*"""
    r"""\\?["']?(?:basic|bearer)[ \t]+\\?["']?)"""
    r"""(?P<value>(?:[^\s'"<>\\]|\\(?!["']))+)"""
)
# A lone user value before ``@`` in a URL is redacted whatever its entropy,
# except the two user names that git remotes use.
_LONE_URL_USERINFO_PATTERN: Pattern[str] = re.compile(
    r"""(?<![A-Za-z0-9+.-])(?P<scheme>[A-Za-z][A-Za-z0-9+.-]*://)"""
    r"""(?P<user>[^\s:@/?#"'<>]+)@"""
    r"""(?P<host>[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?)"""
)

_SECRET_PATTERNS: tuple[Pattern[str], ...] = (
    re.compile(r"\bsk-[A-Za-z0-9_-]{8,}\b"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9_]{20,}\b"),
    # Fine-grained GitHub PATs (``github_pat_<22>_<59>``) are not ``gh?_`` shaped.
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}"),
    # PyPI API tokens are ``pypi-`` plus a base64url macaroon whose serialised
    # header always encodes to ``AgE``; anchoring on it keeps ``pypi-publish-…``
    # workflow slugs readable.
    re.compile(r"\bpypi-AgE[A-Za-z0-9_-]{20,}"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\b(?:xox[baprs]-)[A-Za-z0-9-]{10,}\b"),
    re.compile(r"\bnpm_[A-Za-z0-9]{36}\b"),
    # Slack incoming webhooks: the whole path after ``/services/`` is the credential.
    re.compile(r"https://hooks\.slack\.com/services/[A-Za-z0-9/_-]+"),
    _CLI_USERINFO_PASSWORD_PATTERN,
    _CLI_PASSWORD_FLAG_PATTERN,
    _AUTHORIZATION_VALUE_PATTERN,
    _URL_USERINFO_PASSWORD_PATTERN,
    _URL_USERINFO_PASSWORD_DOUBLE_QUOTED_PATTERN,
    _URL_USERINFO_PASSWORD_SINGLE_QUOTED_PATTERN,
    _LONE_URL_USERINFO_PATTERN,
    _ASSIGNMENT_SECRET_PATTERN,
    _PASSWORD_ASSIGNMENT_PATTERN,
    re.compile(r"Basic [A-Za-z0-9+/=]{16,}"),
)

# ``Authorization: Bearer <token>`` -- the scheme word is kept so the operator
# still sees which auth shape failed; only the credential is replaced.
_BEARER_TOKEN_PATTERN: Pattern[str] = re.compile(
    r"(?P<scheme>\b[Bb]earer\s+)[A-Za-z0-9._~+/=-]{16,}"
)

_MIN_ENTROPY_LENGTH = 16
_ENTROPY_RATIO = 0.85
# Absolute per-character ceiling on the entropy threshold. The length-relative
# ``0.85 * log2(len)`` keeps growing with length while random base-62/base-64
# credentials plateau around 5.2-5.9 bits/char, so from ~64 chars random tokens
# increasingly fell *under* the threshold and, by ~120, all leaked (#1232). The
# ratio already reaches 4.5 bits at ~39 chars; capping there leaves short-token
# behaviour unchanged. Hex (<= 4 bits/char) stays below the ceiling.
_ENTROPY_ABSOLUTE_CEILING = 4.5
# The unique-symbol ratio only decides tokens shorter than this. Past it the
# capped entropy threshold carries detection (random base-62 at 64 chars sits
# well above 4.5 bits/char), while the ratio would also blank long repo paths
# and code lines that carry no secret.
_DENSE_TOKEN_MAX_LENGTH = 64
_ENTROPY_TOKEN_RE = re.compile(r"[A-Za-z0-9+/=_-]{16,}")
_REPO_PATH_TOKEN_RE = re.compile(r"^/?[\w.-]+(?:/[\w.-]+)+$")

_BENIGN_HEX_40_RE = re.compile(r"^[a-f0-9]{40}$")
_BENIGN_HEX_64_RE = re.compile(r"^[a-f0-9]{64}$")
_BENIGN_PURE_HEX_RE = re.compile(r"^[a-f0-9]+$")
# Catalog identifiers only: snake_case, SCREAMING_SNAKE, and lowercase kebab.
# Mixed-case alphanumeric blobs (e.g. ``AbCdEfGh…``) are not identifiers and
# must fall through to the entropy pass. Plain lowercase/uppercase runs without
# ``_`` or ``-`` separators are not identifiers either. ``sk-…`` / ``ghp_…``
# still match ``_SECRET_PATTERNS`` first.
_BENIGN_IDENTIFIER_RE = re.compile(
    r"^(?:_[a-z][a-z0-9_]*|[a-z][a-z0-9]*_[a-z0-9_]+"
    r"|[a-z][a-z0-9]*(?:-[a-z0-9]+)+|[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+"
    r"|[A-Z][A-Z0-9]*(?:-[A-Z0-9]+)+)$"  # RUSTSEC-2024-0001
)
# camelCase SARIF keys (``ruleId``, ``physicalLocation``, ``partialFingerprints``,
# ``originalUriBaseIds``): a lowercase head word followed by capitalised words,
# each a capital plus lowercase letters, or a short acronym (``getHTTPResponse``,
# ``timeoutS``). The old ``[a-z][a-z0-9]*(?:[A-Z][a-z0-9]*)+`` shape admitted any
# alphanumeric blob that started lowercase and held a capital -- most random
# base-62 credentials (#1232).
_CAMEL_CASE_HUMP = r"(?:[A-Z][a-z]+|[A-Z]{2,4}(?=[A-Z][a-z])|[A-Z]{1,4}(?=[0-9]*$))"
_CAMEL_CASE_IDENTIFIER_RE = re.compile(rf"^[a-z]{{2,}}[0-9]*(?:{_CAMEL_CASE_HUMP}[0-9]*)+$")
_CAMEL_CASE_HUMP_RE = re.compile(_CAMEL_CASE_HUMP)
# Credential-length keys are made of real words: several characters per word,
# at most one digit run (``sha256Digest``) and one acronym run, and roughly
# English vowel density. Random letters that happen to fit the shape start a
# hump every ~3 characters, scatter digits and capital runs, and run ~23% vowels.
_CAMEL_CASE_MIN_CHARS_PER_WORD = 4
_CAMEL_CASE_MIN_VOWEL_SHARE = 0.25
_VOWELS = frozenset("aeiouy")
_DIGIT_RUN_RE = re.compile(r"[0-9]+")
_UPPER_RUN_RE = re.compile(r"[A-Z]{2,}")
_BENIGN_FILENAME_RE = re.compile(
    r"^[\w.-]+\.(?:txt|json|yaml|yml|sh|py|js|ts|md|toml|lock|html|proto)$"
)
# Any other lowercase extension (``.go``, ``.java``, ``.swift``, ``.hpp``) is a
# filename only when every stem part is a word: a random stem stays redactable.
_ANY_EXTENSION_FILENAME_RE = re.compile(r"^(?P<stem>[\w.-]+)\.[a-z][a-z0-9]{0,7}$")
_NAME_PART_SPLIT_RE = re.compile(r"[._-]+")
_WORD_PART_RE = re.compile(r"[a-z]+[0-9]*|[0-9]+|[A-Z]{1,6}[0-9]{1,6}")
# PascalCase type and file names (``UserProfileService``, ``HTTPServer``) held
# to the same wordiness rules as camelCase keys.
_PASCAL_CASE_IDENTIFIER_RE = re.compile(
    rf"^(?:[A-Z][a-z]+|[A-Z]{{2,4}}(?=[A-Z][a-z]))[0-9]*(?:{_CAMEL_CASE_HUMP}[0-9]*)*$"
)
# Migration-style names: a timestamp run, then snake_case words.
_TIMESTAMPED_SNAKE_RE = re.compile(r"^[0-9]{6,14}_[a-z][a-z0-9_]*$")
_BENIGN_ISO_TIMESTAMP_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,9})?(?:Z|[+-]\d{2}:\d{2})?$"
)
# GitHub advisory ids use a fixed 4x3 alphabet without vowels or ambiguous digits.
_GHSA_ID_RE = re.compile(r"^GHSA(?:-[23456789cfghjmpqrvwx]{4}){3}$")
# Structural analyzer tokens (``python.lang.security.audit.eval-detected``,
# ``B101:assert_used``, ``tests/test_x.py::test_foo``, ``pkg:pypi/requests@2.31.0``):
# separator-joined parts that are each a word, a number or a short rule code.
_STRUCTURAL_SPLIT_RE = re.compile(r"[.:/@#]+")
_MAX_STRUCTURAL_TOKEN_CHARS = 512
# ``user:pass@host`` (no ``/`` between the ``:`` and the ``@``) is userinfo,
# never a structural id; ``pkg:pypi/requests@2.31.0`` has one.
_VERSION_AT_RE = re.compile(r"@(?:v?[0-9]|sha256:)")
_USERINFO_SHAPE_RE = re.compile(r"(?:^|//)[^/@\s]*:[^/@\s]*@")
_SCP_REMOTE_RE = re.compile(
    r"^[A-Za-z0-9._-]+@(?:[A-Za-z0-9-]+\.)+[A-Za-z]{2,}"
    r":[A-Za-z0-9._-]+(?:/[A-Za-z0-9._-]+)*$"
)
_EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+-]+@(?:[A-Za-z0-9-]+\.)+[A-Za-z]{2,}$")
_URI_WITHOUT_PASSWORD_RE = re.compile(
    r"^[A-Za-z][A-Za-z0-9+.-]*://(?:[A-Za-z0-9._~-]+@)?[A-Za-z0-9.-]+"
    r"(?::\d{1,5})?(?:/[\w./~%+-]*)?$"
)
_URL_SCHEME_ASSIGNMENT_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]*=[A-Za-z][A-Za-z0-9+.-]*$")
_CLI_OPTION_TOKEN_RE = re.compile(r"^--[a-z][a-z0-9-]*=$")
# macOS per-user temp roots (``/private/var/folders/2p/<hash>/T``): the hash
# segment is random by construction, and ``$TMPDIR`` checkouts live under it.
_MACOS_TEMP_ROOT_RE = re.compile(
    r"(?:/private)?/var/folders/[A-Za-z0-9_+-]{2}/[A-Za-z0-9_+-]{1,64}/[A-Z](?=/|$|[^\w/.-])"
)
# Generic http(s) links, host and path only: the query and fragment never join
# the match and stay subject to the normal passes. Userinfo (``user:pw@``) and
# Slack webhooks never match: the host class has no ``@`` and the pattern pass
# blanks webhooks first.
_HTTP_LINK_RE = re.compile(
    r"(?<![\w.+/-])https?://"
    r"(?P<host>[A-Za-z0-9-]{1,63}(?:\.[A-Za-z0-9-]{1,63})+)(?::[0-9]{1,5})?(?![\w-])"
    r"(?P<path>(?:/[\w.~%+-]{0,200}(?![\w.~%+-])){0,32})"
)
# A filename suffix after a path token (the entropy alphabet excludes dots).
# Compiled once and matched *at* a position: slicing the remaining text per
# token made redaction quadratic in the input size.
_PATH_SUFFIX_RE = re.compile(r"\.[a-z][a-z0-9]{0,7}(?![\w.])")
_BENIGN_HTTP_URL_RE = re.compile(r"^https?://[\w.-]+(?::\d+)?(?:/[\w./#:?=&%+-]*)?$")
_LOWERCASE_SLUG_RE = re.compile(r"^[a-z]{12,24}$")
_SLUG_ENTROPY_SLACK = 0.12
# Analyzer metadata assignments (``catalog=unavailable``, ``status=skipped``) —
# exempt before the dense-token pass so glanceable catalog rows survive redaction.
_METADATA_ASSIGNMENT_RE = re.compile(r"^(?P<key>[a-z][a-z0-9_]*)=(?P<value>[a-z][a-z0-9_-]*)$")
_SIMPLE_METADATA_TOKEN_RE = re.compile(r"^[a-z][a-z0-9_-]*$")
# Numeric metadata assignments (``input_tokens=120``, ``output_tokens=4096``, #877).
# A usage count is a handful of digits under a snake_case key; both bounds matter.
# The value is capped at ten digits so a long numeric run (a card or account number)
# is never blanket-exempt, and a key that names a credential keeps the entropy
# pass: ``token`` / ``key`` / ``secret`` as a whole word, never the plural
# ``tokens`` that counts them.
_METADATA_NUMERIC_ASSIGNMENT_RE = re.compile(
    r"^(?P<key>[a-z][a-z0-9]*(?:_[a-z0-9]+)+)=(?P<value>[0-9]{1,10})$"
)
_CREDENTIAL_KEY_WORD_RE = re.compile(
    r"(?:^|_)(?:secret|passwd|password|passphrase|pwd|token|key|apikey|credential|auth|salt|otp"
    r"|pin|cvv|ssn|card)(?:$|_)"
)
# Exact operator-remedy literals that are known-safe and must survive the dense
# entropy pass so a fail-closed message stays actionable. R7-F4: the
# CDP-unavailable remedy names ``--remote-debugging-port``, which is otherwise
# redacted as a secret-shaped hyphenated run. This is an exact-match allowlist:
# no token shaping the pattern space is exempted, so secret redaction is
# unchanged for every value that is not literally one of these strings.
_KNOWN_SAFE_LITERALS: frozenset[str] = frozenset({"--remote-debugging-port"})

# Docker/OCI image references (``ghcr.io/owner/app:v1.2.3``, ``repo@sha256:…``).
# A reference is public build metadata; only the shapes below are exempt, and
# every host label, path segment and tag must pass the same ordinary-word rules
# the path exemption uses, so a credential pasted into a reference stays redacted.
_IMAGE_REF_RE = re.compile(
    r"^(?P<host>[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?"
    r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?)+)"
    r"(?P<path>(?:/[A-Za-z0-9_][A-Za-z0-9._-]*)+)"
    r"(?::(?P<tag>[A-Za-z0-9][A-Za-z0-9._-]{0,31}))?"
    r"(?:@(?P<digest>sha256:[a-f0-9]{64}))?$"
)
# Version strings (SemVer 2.0 with an optional ``v``/PEP 440 short suffix, and
# their image-tag variants such as ``3.12-slim``). The release core needs at
# least two numeric parts, and every dot/hyphen/plus-separated identifier is
# bounded, so a long build blob never rides in on a version.
_VERSION_TOKEN_RE = re.compile(
    r"^v?(?P<release>[0-9]+(?:\.[0-9]+)+)"
    r"(?P<pep440>[a-z][0-9]*)?"
    r"(?P<prerelease>-(?:[0-9A-Za-z-]+)(?:\.[0-9A-Za-z-]+)*)?"
    r"(?P<build>\+(?:[0-9A-Za-z-]+)(?:\.[0-9A-Za-z-]+)*)?$"
)
_MAX_VERSION_TOKEN_CHARS = 48
_MAX_VERSION_IDENTIFIER_CHARS = 16
_MAX_VERSIONED_STEM_CHARS = 48
# A path segment with more than this many digit runs is a random-looking run
# (``e405ee00d36e8e0``), not a name with a version suffix (``x86_64``).
_MAX_PATH_SEGMENT_DIGIT_RUNS = 2

# GitHub permalinks (#1281). With an embedded 40/64-hex SHA or run id, a link
# scores ~4.5-4.6 bits/char once the entropy pass sees ``com/<owner>/<repo>/…``
# as one token, and every one of them rendered as ``<redacted>``. Only these
# exact shapes are exempt, and only when the owner, repo and every path segment
# would survive redaction on their own, so a token pasted into the path still
# blanks the link. Query strings and fragments are never part of the match:
# they stay subject to the normal passes.
_GITHUB_PERMALINK_RE = re.compile(
    r"(?<![\w.+/-])https://github\.com/"
    r"(?P<owner>[A-Za-z0-9](?:[A-Za-z0-9-]{0,38}))/"
    r"(?P<repo>[\w.-]{1,100})/"
    r"(?:"
    r"(?:blob|tree|commit)/(?:[a-f0-9]{64}|[a-f0-9]{40})(?![\w-])"
    r"(?P<path>(?:/[\w.-]+)+)?"
    r"|actions/runs/[0-9]{1,20}(?:/job/[0-9]{1,20})?(?![\w-])"
    r"|(?:pull|issues)/[0-9]{1,10}(?![\w-])"
    r")"
)


def _shannon_entropy(value: str) -> float:
    if not value:
        return 0.0
    counts: dict[str, int] = {}
    for char in value:
        counts[char] = counts.get(char, 0) + 1
    length = len(value)
    entropy = 0.0
    for count in counts.values():
        probability = count / length
        entropy -= probability * math.log2(probability)
    return entropy


def _entropy_threshold(length: int) -> float:
    """Length-relative threshold, capped at an absolute bits-per-character ceiling."""
    return min(_ENTROPY_RATIO * math.log2(length), _ENTROPY_ABSOLUTE_CEILING)


def _has_vowel(word: str) -> bool:
    return any(char in _VOWELS for char in word.lower())


def _is_benign_camel_case(token: str) -> bool:
    """Wordy camelCase keys only -- random mixed-case blobs do not qualify (#1232)."""
    if _CAMEL_CASE_IDENTIFIER_RE.match(token) is None:
        return False
    if len(token) < _MIN_ENTROPY_LENGTH:
        return True
    if len(_DIGIT_RUN_RE.findall(token)) > 1 or len(_UPPER_RUN_RE.findall(token)) > 1:
        return False
    humps = _CAMEL_CASE_HUMP_RE.findall(token)
    if len(token) < _CAMEL_CASE_MIN_CHARS_PER_WORD * (1 + len(humps)):
        return False
    # Two-letter words (``Id``, ``By``, ``To``, ``Of``) carry a vowel; ``Qp`` does not.
    if any(len(hump) == 2 and hump[1].islower() and not _has_vowel(hump) for hump in humps):
        return False
    letters = [char for char in token.lower() if char.isalpha()]
    vowels = sum(1 for char in letters if char in _VOWELS)
    return vowels >= _CAMEL_CASE_MIN_VOWEL_SHARE * len(letters)


def _is_benign_pascal_case(token: str) -> bool:
    """Wordy PascalCase type names; random mixed-case blobs do not qualify."""
    if _PASCAL_CASE_IDENTIFIER_RE.match(token) is None:
        return False
    if len(token) < _MIN_ENTROPY_LENGTH:
        return True
    if len(_DIGIT_RUN_RE.findall(token)) > 1 or len(_UPPER_RUN_RE.findall(token)) > 1:
        return False
    humps = _CAMEL_CASE_HUMP_RE.findall(token)
    if len(token) < _CAMEL_CASE_MIN_CHARS_PER_WORD * len(humps):
        return False
    if any(len(hump) == 2 and hump[1].islower() and not _has_vowel(hump) for hump in humps):
        return False
    letters = [char for char in token.lower() if char.isalpha()]
    vowels = sum(1 for char in letters if char in _VOWELS)
    return vowels >= _CAMEL_CASE_MIN_VOWEL_SHARE * len(letters)


def _is_benign_identifier(token: str) -> bool:
    """Catalog identifiers: snake/kebab/SCREAMING case and wordy camel/PascalCase names."""
    return (
        _BENIGN_IDENTIFIER_RE.match(token) is not None
        or _TIMESTAMPED_SNAKE_RE.match(token) is not None
        or _is_benign_camel_case(token)
        or _is_benign_pascal_case(token)
    )


def _is_word_part(part: str) -> bool:
    """One separator-free part of a name: a word, a number, a rule code or an identifier."""
    return _WORD_PART_RE.fullmatch(part) is not None or _is_benign_identifier(part)


def _is_benign_filename(token: str) -> bool:
    """Common repo-relative filenames that are not credential material."""
    if _BENIGN_FILENAME_RE.fullmatch(token) is not None:
        return True
    match = _ANY_EXTENSION_FILENAME_RE.fullmatch(token)
    if match is None:
        return False
    parts = [part for part in _NAME_PART_SPLIT_RE.split(match.group("stem")) if part]
    return bool(parts) and all(_is_word_part(part) for part in parts)


def _is_benign_structural_token(token: str) -> bool:
    """Rule ids, advisory ids, node ids and ``path:line`` values from analyzer reports."""
    if _GHSA_ID_RE.fullmatch(token) is not None:
        return True
    if len(token) > _MAX_STRUCTURAL_TOKEN_CHARS or _STRUCTURAL_SPLIT_RE.search(token) is None:
        return False
    if _USERINFO_SHAPE_RE.search(token) is not None:
        return False
    # ``@`` only joins a version or digest (``requests@2.31.0``, ``image@sha256:…``);
    # an address-shaped ``name@host`` keeps the dense-token rule.
    if "@" in token and _VERSION_AT_RE.search(token) is None:
        return False
    parts = [part for part in _STRUCTURAL_SPLIT_RE.split(token) if part]
    if len(parts) < 2:
        return False
    for part in parts:
        if _GHSA_ID_RE.fullmatch(part) is not None:
            continue
        words = [word for word in re.split(r"[_-]+", part) if word]
        if not words or not (
            _is_benign_identifier(part) or all(_is_word_part(word) for word in words)
        ):
            return False
    return True


def _is_benign_iso_timestamp(token: str) -> bool:
    """ISO-8601 UTC timestamps from analyzer reports (W6 #537 sweep)."""
    return _BENIGN_ISO_TIMESTAMP_RE.fullmatch(token) is not None


def _is_benign_http_url(token: str) -> bool:
    """Published http(s) links in analyzer output — not credential material."""
    return _BENIGN_HTTP_URL_RE.fullmatch(token) is not None


def _is_benign_lowercase_slug(token: str) -> bool:
    """Lowercase analyzer slugs without separators (W6 #537 sweep: ``psscriptanalyzer``)."""
    if _LOWERCASE_SLUG_RE.fullmatch(token) is None:
        return False
    threshold = _entropy_threshold(len(token)) + _SLUG_ENTROPY_SLACK
    return _shannon_entropy(token) <= threshold


def _is_benign_entropy_token(token: str) -> bool:
    if _BENIGN_PURE_HEX_RE.match(token):
        return _shannon_entropy(token) < _entropy_threshold(len(token))
    if _is_benign_identifier(token):
        return True
    if _is_benign_filename(token):
        return True
    if _is_benign_iso_timestamp(token):
        return True
    if _is_benign_http_url(token):
        return True
    return _is_benign_lowercase_slug(token)


def _is_simple_metadata_token(token: str) -> bool:
    """Low-entropy catalog/status tokens in ``key=value`` metadata assignments."""
    if _is_benign_identifier(token):
        return True
    if _SIMPLE_METADATA_TOKEN_RE.fullmatch(token) is None:
        return False
    if len(token) < _MIN_ENTROPY_LENGTH:
        return True
    if "_" in token or "-" in token:
        return True
    return _shannon_entropy(token) < _entropy_threshold(len(token))


def _is_numeric_metadata_assignment(token: str) -> bool:
    """``snake_case_key=<digits>`` where the key does not name a credential (#877)."""
    match = _METADATA_NUMERIC_ASSIGNMENT_RE.match(token)
    if match is None:
        return False
    return _CREDENTIAL_KEY_WORD_RE.search(match.group("key")) is None


def _is_benign_metadata_assignment(token: str) -> bool:
    """``key=value`` analyzer metadata where both sides are low-entropy identifiers."""
    if _is_numeric_metadata_assignment(token):
        return True
    match = _METADATA_ASSIGNMENT_RE.match(token)
    if match is None:
        return False
    key = match.group("key")
    value = match.group("value")
    return _is_simple_metadata_token(key) and _is_simple_metadata_token(value)


def _should_force_redact_dense_token(token: str) -> bool:
    unique = len(set(token))
    if unique < 8 or len(token) >= _DENSE_TOKEN_MAX_LENGTH:
        return False
    return unique / len(token) > 0.25


def _looks_like_repo_path_token(token: str) -> bool:
    """Repo-relative, absolute and ``name=/path`` paths are not secrets.

    A token is kept when it carries a filename suffix on its last segment, or
    when **every** segment is a bounded ordinary word (``src/mergecraft/cli``,
    ``/root/.cache/mergecraft/analyzers``, ``python=/usr/bin/python3.12``). A
    single dense segment makes the whole token ineligible, so a credential
    pasted into a path stays redacted.
    """
    candidate = token
    if "=" in token:
        key, _, value = token.partition("=")
        if _SIMPLE_METADATA_TOKEN_RE.fullmatch(key) is None:
            return False
        if _CREDENTIAL_KEY_WORD_RE.search(key) is not None:
            return False
        candidate = value
    if "/" not in candidate or _REPO_PATH_TOKEN_RE.match(candidate) is None:
        return False
    segments = [segment for segment in candidate.split("/") if segment]
    if not segments or not all(re.search(r"[A-Za-z]", segment) for segment in segments):
        return False
    last = segments[-1]
    if "." in last or _is_benign_filename(candidate):
        return True
    return _is_benign_path_prefix(segments)


def _is_benign_path_prefix(segments: list[str]) -> bool:
    """Every segment is an ordinary word; a dotted version may end the path."""
    for index, segment in enumerate(segments):
        if _is_ordinary_path_segment(segment):
            continue
        if index == len(segments) - 1 and _is_benign_versioned_stem(segment):
            continue
        return False
    return True


def _is_ordinary_path_segment(segment: str) -> bool:
    """A segment that is a bounded ordinary word, not a random-looking run."""
    candidate = segment.removeprefix(".")
    if not _is_benign_path_stem_segment(candidate):
        return False
    # A random hex/base32 run alternates letters and digits many times, and its
    # digit runs are long. A name with a version or architecture suffix
    # (``python3``, ``sha256``, ``x86_64``) has at most two short ones.
    digit_runs = _DIGIT_RUN_RE.findall(candidate)
    if len(digit_runs) > _MAX_PATH_SEGMENT_DIGIT_RUNS:
        return False
    return len(digit_runs) < 2 or all(len(run) <= 2 for run in digit_runs)


def _is_benign_versioned_stem(segment: str) -> bool:
    """A benign stem plus a dotted numeric/identifier tail (``python3.12``)."""
    candidate = segment.removeprefix(".")
    if len(candidate) > _MAX_VERSIONED_STEM_CHARS or "." not in candidate:
        return False
    head, *tail = candidate.split(".")
    if not head or not tail or not _is_benign_path_stem_segment(head):
        return False
    return all(part.isdigit() or _is_benign_identifier(part) for part in tail)


def _looks_like_version_token(token: str) -> bool:
    """A bounded version string is public build metadata, not a secret."""
    if len(token) > _MAX_VERSION_TOKEN_CHARS or _VERSION_TOKEN_RE.match(token) is None:
        return False
    identifiers = [part for part in re.split(r"[.+-]", token.removeprefix("v")) if part]
    return all(len(part) <= _MAX_VERSION_IDENTIFIER_CHARS for part in identifiers)


def _looks_like_image_ref_token(token: str) -> bool:
    """A container image reference is public build metadata, not a secret."""
    match = _IMAGE_REF_RE.match(token)
    if match is None:
        return False
    host_labels = match.group("host").split(".")
    segments = [segment for segment in match.group("path").split("/") if segment]
    tag = match.group("tag")
    return (
        all(_is_benign_path_stem_segment(label) for label in host_labels)
        and bool(segments)
        and _is_benign_path_prefix(segments)
        and (tag is None or _is_benign_image_tag(tag))
    )


def _is_benign_image_tag(tag: str) -> bool:
    """A tag is a version or one bounded ordinary word (``latest``, ``3.12-slim``)."""
    return _looks_like_version_token(tag) or _is_ordinary_path_segment(tag)


def _is_benign_email(token: str) -> bool:
    """An ordinary email address is public metadata, not credential material."""
    if _EMAIL_RE.fullmatch(token) is None:
        return False
    local = token.split("@", 1)[0]
    if len(local) > 32:
        return False
    return all(_is_word_part(part) for part in re.split(r"[._%+-]+", local) if part)


def _is_benign_scp_remote(token: str) -> bool:
    """``git@host:org/repo.git`` is a git remote, not a credential."""
    return _SCP_REMOTE_RE.fullmatch(token) is not None


def _is_benign_uri_without_password(token: str) -> bool:
    """A URI whose userinfo has no password (``ssh://git@host:22/x``)."""
    return _URI_WITHOUT_PASSWORD_RE.fullmatch(token) is not None


def _is_exempt_public_token(token: str) -> bool:
    """Public build metadata kept verbatim: paths, remotes, emails, URIs, images and versions."""
    if token == "--password-stdin" or _looks_like_repo_path_token(token):
        return True
    if (
        _is_benign_scp_remote(token)
        or _is_benign_email(token)
        or _is_benign_uri_without_password(token)
    ):
        return True
    # An image reference and a version string both contain a dot, and the
    # entropy token alphabet has none: only the whole-token check can see them.
    if "." not in token:
        return False
    return _looks_like_image_ref_token(token) or _looks_like_version_token(token)


def _is_benign_path_stem_segment(segment: str) -> bool:
    """Recognize bounded ordinary path segments before a filename suffix."""
    if re.fullmatch(r"[a-z_][a-z0-9_-]{0,14}", segment):
        return True
    if len(segment) > 32 or not _is_benign_identifier(segment):
        return False
    # SCREAMING_SNAKE, or an ordinary word/camelCase directory name (``mergeCraft``)
    # with only a few capitals; a mixed-case random blob has many (#1255).
    return segment == segment.upper() or sum(char.isupper() for char in segment) <= 3


def _is_ordinary_permalink_segment(segment: str) -> bool:
    """A permalink owner/repo/path segment that would survive redaction on its own."""
    if not segment or segment in {".", ".."}:
        return False
    return _entropy_redact(segment) == segment and (
        _maybe_redact_entire_string(segment, segment) == segment
    )


def _is_exempt_github_permalink(match: re.Match[str]) -> bool:
    segments = [match.group("owner"), match.group("repo")]
    path = match.group("path")
    if path:
        segments.extend(path.removeprefix("/").split("/"))
    return all(_is_ordinary_permalink_segment(segment) for segment in segments)


def _is_ordinary_link_segment(segment: str) -> bool:
    """A link host label or path segment made of words that survives redaction alone."""
    if _GHSA_ID_RE.fullmatch(segment) is not None:
        return True
    parts = [part for part in re.split(r"[._~%+-]+", segment) if part]
    return all(_is_word_part(part) for part in parts) and _is_ordinary_permalink_segment(segment)


def _is_exempt_http_link(match: re.Match[str]) -> bool:
    """A documentation or advisory link (``https://avd.aquasec.com/nvd/cve-2024-35195``)."""
    labels = match.group("host").split(".")
    segments = [segment for segment in match.group("path").split("/") if segment]
    return all(_is_ordinary_link_segment(part) for part in [*labels, *segments])


def _exempt_spans(text: str) -> list[tuple[int, int]]:
    """Spans the entropy pass must not see: ordinary links and macOS temp roots.

    Each span is structural by construction (an exempt GitHub permalink, a link
    whose host and path are ordinary words, or a ``/var/folders/<hash>/T`` temp
    root) and is kept verbatim; everything around it is redacted as usual.
    """
    spans: list[tuple[int, int]] = [
        match.span()
        for match in _GITHUB_PERMALINK_RE.finditer(text)
        if _is_exempt_github_permalink(match)
    ]
    if "/var/folders/" in text:
        spans.extend(match.span() for match in _MACOS_TEMP_ROOT_RE.finditer(text))
    if "://" in text:
        spans.extend(match.span() for match in _KEPT_URL_USERINFO_RE.finditer(text))
        spans.extend(
            match.span()
            for match in _HTTP_LINK_RE.finditer(text)
            if match.group("path") and _is_exempt_http_link(match)
        )
    if len(spans) < 2:
        return spans
    merged: list[tuple[int, int]] = []
    for start, end in sorted(spans):
        if merged and start < merged[-1][1]:
            merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
        else:
            merged.append((start, end))
    return merged


def _strip_exempt_spans(text: str) -> str:
    spans = _exempt_spans(text)
    if not spans:
        return text
    parts: list[str] = []
    cursor = 0
    for start, end in spans:
        parts.append(text[cursor:start])
        cursor = end
    parts.append(text[cursor:])
    return "".join(parts)


def _entropy_redact_outside_exempt_spans(text: str) -> str:
    """Run the entropy pass on everything except exempt links and temp roots (#1281)."""
    spans = _exempt_spans(text)
    if not spans:
        return _entropy_redact(text)
    parts: list[str] = []
    cursor = 0
    for start, end in spans:
        parts.append(_entropy_redact(text[cursor:start]))
        parts.append(text[start:end])
        cursor = end
    parts.append(_entropy_redact(text[cursor:]))
    return "".join(parts)


def _entropy_redact(text: str) -> str:
    def replacer(match: re.Match[str]) -> str:
        token = match.group(0)
        if token in _KNOWN_SAFE_LITERALS:
            return token
        if _CLI_OPTION_TOKEN_RE.match(token):
            return token
        if text.startswith("://", match.end()) and _URL_SCHEME_ASSIGNMENT_RE.match(token):
            return token
        if "/" in token:
            # The entropy alphabet excludes dots, so inspect a bounded filename
            # suffix before classifying a normal path prefix as a dense token.
            # An absolute directory path needs no suffix. A leading "/" yields
            # one empty segment (#1255); every real segment must still be an
            # ordinary, bounded word.
            absolute = token.startswith("/") and token.count("/") >= 2
            if absolute or _PATH_SUFFIX_RE.match(text, match.end()) is not None:
                segments = token.removeprefix("/").split("/")
                if _is_benign_path_prefix(segments):
                    return token
        if _is_exempt_public_token(token):
            return token
        if len(token) < _MIN_ENTROPY_LENGTH:
            return token
        if _BENIGN_HEX_40_RE.match(token) or _BENIGN_HEX_64_RE.match(token):
            return token
        if _is_benign_identifier(token):
            return token
        if _GHSA_ID_RE.fullmatch(token) is not None:
            return token
        if _is_benign_filename(token):
            return token
        if _is_benign_iso_timestamp(token):
            return token
        if _is_benign_http_url(token):
            return token
        if _is_benign_lowercase_slug(token):
            return token
        if _is_benign_metadata_assignment(token):
            return token
        if _should_force_redact_dense_token(token):
            return REDACTION_SENTINEL
        if _is_benign_entropy_token(token):
            return token
        if _shannon_entropy(token) >= _entropy_threshold(len(token)):
            return REDACTION_SENTINEL
        return token

    return _ENTROPY_TOKEN_RE.sub(replacer, text)


def _redact_assignment(match: re.Match[str]) -> str:
    """Preserve trailing delimiters after matching the complete assignment value."""
    value = match.group("unquoted") or ""
    suffix_start = len(value.rstrip("]})"))
    return REDACTION_SENTINEL + value[suffix_start:]


def _redact_bearer(match: re.Match[str]) -> str:
    return match.group("scheme") + REDACTION_SENTINEL


_ShellChar = tuple[str, int, int]
_ShellComponent = tuple[str, int, int, tuple[_ShellChar, ...]]


def _shell_word_components(raw: str) -> list[_ShellComponent]:
    """Split a shell word into quoted and unquoted components with raw spans."""
    components: list[_ShellComponent] = []
    i = 0
    length = len(raw)
    while i < length:
        char = raw[i]
        if char in "'\"":
            start = i
            i += 1
            chars: list[_ShellChar] = []
            closed = False
            while i < length:
                current = raw[i]
                if current == "\\":
                    if i + 1 < length:
                        chars.append((raw[i + 1], i, i + 2))
                        i += 2
                        continue
                    chars.append(("\\", i, i + 1))
                    i += 1
                    continue
                if current == char:
                    i += 1
                    closed = True
                    break
                chars.append((current, i, i + 1))
                i += 1
            if closed:
                components.append((char, start, i, tuple(chars)))
                continue
            components.append(("u", start, start + 1, ((char, start, start + 1),)))
            i = start + 1
            continue
        start = i
        chars = []
        while i < length and raw[i] not in "'\"":
            current = raw[i]
            if current == "\\":
                if i + 1 < length:
                    chars.append((raw[i + 1], i, i + 2))
                    i += 2
                else:
                    chars.append(("\\", i, i + 1))
                    i += 1
            else:
                chars.append((current, i, i + 1))
                i += 1
        components.append(("u", start, i, tuple(chars)))
    return components


def _redact_cli_userinfo_value(value: str) -> str:
    """Redact the password half of a shell userinfo word, keeping its quoting."""
    if not value or REDACTION_SENTINEL in value:
        return value
    components = _shell_word_components(value)
    colon: tuple[int, int, int] | None = None
    for component_index, (_kind, _start, _end, chars) in enumerate(components):
        for char_index, (char, raw_start, _raw_end) in enumerate(chars):
            if char == ":":
                colon = (component_index, char_index, raw_start)
                break
        if colon is not None:
            break
    if colon is None:
        return value
    component_index, char_index, colon_start = colon
    kind, component_start, component_end, chars = components[component_index]
    password_has_characters = bool(chars[char_index + 1 :]) or any(
        later_chars for _kind, _start, _end, later_chars in components[component_index + 1 :]
    )
    if not password_has_characters:
        return value
    if kind != "u":
        if char_index > 0:
            return f"{value[:colon_start]}:{REDACTION_SENTINEL}{kind}"
        return f"{value[:component_start]}:{REDACTION_SENTINEL}"
    user_raw = value[:colon_start]
    if chars[char_index + 1 :]:
        return f"{user_raw}:{REDACTION_SENTINEL}"
    after = components[component_index + 1 :]
    if (
        len(after) == 1
        and after[0][0] != "u"
        and after[0][1] == component_end
        and after[0][2] == len(value)
    ):
        quote = after[0][0]
        return f"{user_raw}:{quote}{REDACTION_SENTINEL}{quote}"
    return f"{user_raw}:{REDACTION_SENTINEL}"


def _redact_cli_userinfo_password(match: re.Match[str]) -> str:
    return f"{match.group('prefix')}{_redact_cli_userinfo_value(match.group('value'))}"


def _redact_cli_flag_password(match: re.Match[str]) -> str:
    quote = match.group("quote")
    if quote:
        return f"{match.group('prefix')}{quote}{REDACTION_SENTINEL}{quote}"
    raw_password = match.group("password")
    if raw_password and all(
        not chars for _kind, _start, _end, chars in _shell_word_components(raw_password)
    ):
        return match.group(0)
    return f"{match.group('prefix')}{REDACTION_SENTINEL}"


def _redact_url_userinfo_password(match: re.Match[str]) -> str:
    return f"{match.group('scheme')}{match.group('user')}:{REDACTION_SENTINEL}@"


def _redact_authorization_value(match: re.Match[str]) -> str:
    return f"{match.group('prefix')}{REDACTION_SENTINEL}"


def _redact_option_token(raw: str) -> str:
    """Redact one option value token, keeping a matching outer quote pair."""
    if REDACTION_SENTINEL in raw:
        return raw
    if len(raw) >= 2 and raw[0] in "'\"" and raw[-1] == raw[0]:
        return f"{raw[0]}{REDACTION_SENTINEL}{raw[0]}"
    return REDACTION_SENTINEL


def _redact_lone_url_userinfo(match: re.Match[str]) -> str:
    if match.group("user") in _KEPT_URL_USERS:
        return match.group(0)
    return f"{match.group('scheme')}{REDACTION_SENTINEL}@{match.group('host')}"


_PATTERN_REDACTORS: dict[Pattern[str], Callable[[re.Match[str]], str]] = {
    _CLI_USERINFO_PASSWORD_PATTERN: _redact_cli_userinfo_password,
    _CLI_PASSWORD_FLAG_PATTERN: _redact_cli_flag_password,
    _AUTHORIZATION_VALUE_PATTERN: _redact_authorization_value,
    _URL_USERINFO_PASSWORD_PATTERN: _redact_url_userinfo_password,
    _URL_USERINFO_PASSWORD_DOUBLE_QUOTED_PATTERN: _redact_url_userinfo_password,
    _URL_USERINFO_PASSWORD_SINGLE_QUOTED_PATTERN: _redact_url_userinfo_password,
    _LONE_URL_USERINFO_PATTERN: _redact_lone_url_userinfo,
}

_ShellToken = tuple[str, str, int, int]
_CONTROL_OPERATORS: frozenset[str] = frozenset({";", "&", "&&", "||", "|", "|&", "(", ")"})


class _CommandRule(NamedTuple):
    """Where one family of commands takes a password argument."""

    # The start of the command name; a client of the family may add a suffix.
    name: str
    # Subcommand words that must be present, or empty.
    subcommand: tuple[str, ...]
    flags: tuple[str, ...]
    # The value may be the next word (``-p value``), not only glued (``-pvalue``).
    separate: bool


# One row per family, not per tool: a new client of a family needs no new row.
# ``--password`` is covered for every command by ``_CLI_PASSWORD_FLAG_PATTERN``.
# The PostgreSQL clients have no row because their ``-p`` is the port.
_COMMAND_RULES: tuple[_CommandRule, ...] = (
    _CommandRule(r"(?:mycli|cqlsh|twine|7z(?:a|z)?|rabbitmqadmin)(?![\w-])", (), ("-p",), True),
    _CommandRule(r"(?:cosign|cf)(?![\w-])", ("login",), ("-p",), True),
    _CommandRule(r"(?:sqlcmd|zip|unzip)(?![\w-])", (), ("-P",), True),
    _CommandRule(r"ldapsearch(?![\w-])", (), ("-w",), True),
    _CommandRule(r"influx(?![\w-])", (), ("-password",), True),
    _CommandRule(r"openssl(?![\w-])", (), ("-passin", "-passout", "-pass", "-k"), True),
    _CommandRule(r"keytool(?![\w-])", (), ("-storepass", "-keypass"), True),
    _CommandRule(r"mysql|mariadb", (), ("-p",), False),
    _CommandRule(r"mongo", (), ("-p",), True),
    _CommandRule(r"(?:redis|valkey)-cli", (), ("-a", "--pass"), True),
    _CommandRule(
        r"(?:docker|podman|buildah|skopeo|nerdctl|finch|oras|oc)(?![\w-])|podman-remote",
        ("login",),
        ("-p",),
        True,
    ),
    _CommandRule(r"(?:helm|regctl)(?![\w-])", ("registry", "login"), ("-p",), True),
    _CommandRule(r"crane(?![\w-])", ("auth", "login"), ("-p",), True),
    _CommandRule(r"az(?![\w-])", ("login",), ("-p",), True),
    _CommandRule(r"sshpass(?![\w-])", (), ("-p",), True),
    _CommandRule(r"smbclient(?![\w-])", (), ("-U",), True),
)
# The rest of a client's name: ``mysqldump``, ``mariadb-dump``, ``mysql-8.4``, ``mysql.exe``.
# A file name such as ``mongo.yml`` is not a client.
_COMMAND_SUFFIX = r"(?:[\w-]|\.(?=\d))*(?:\.exe)?"
_COMMAND_NAME_RES: tuple[Pattern[str], ...] = tuple(
    re.compile(rf"(?:{rule.name}){_COMMAND_SUFFIX}") for rule in _COMMAND_RULES
)
_ANY_COMMAND_NAME = "|".join(["curl", "htpasswd", "vault", *(rule.name for rule in _COMMAND_RULES)])
_ANY_COMMAND_NAME_RE: Pattern[str] = re.compile(rf"(?:{_ANY_COMMAND_NAME}){_COMMAND_SUFFIX}")
_COMMAND_MENTION_RE: Pattern[str] = re.compile(rf"(?<![\w.-])(?:{_ANY_COMMAND_NAME})")

# Commands whose ``-p`` is a port or a directory switch. They matter when a family
# name is their operand (``ssh mongo1 -p 2222``) or stands earlier on the line.
_PORT_COMMAND_RE: Pattern[str] = re.compile(r"ssh|sftp|nc|ncat|psql|pg_\w+|(?:redis|valkey)-cli")
_PORT_RE: Pattern[str] = re.compile(r"\d{1,5}")
_PORT_MAPPING_RE: Pattern[str] = re.compile(
    r"(?:\d{1,3}(?:\.\d{1,3}){3}:)?\d{1,5}(?:-\d{1,5})?:\d{1,5}(?:-\d{1,5})?(?:/(?:tcp|udp))?"
)
_CONTAINER_START_WORDS: frozenset[str] = frozenset({"run", "create"})
_HOST_OPTIONS: frozenset[str] = frozenset({"-h", "--host", "--hostname"})

# A quoted argument list: ``["docker", "login", "-p", "…"]``.
_QUOTED_ARGUMENT = r"""(?:"(?:\\[^\n]|[^"\\\n])*+"|'(?:\\[^\n]|[^'\\\n])*+')"""
_ARGUMENT_LIST_RE: Pattern[str] = re.compile(
    rf"(?<!\\){_QUOTED_ARGUMENT}(?:(?:\s*+,\s*+{_QUOTED_ARGUMENT})++|(?=\s*+[,\]]))"
)
_QUOTED_ARGUMENT_RE: Pattern[str] = re.compile(_QUOTED_ARGUMENT)
# ``sh -c "…"`` inside a quoted string inside a quoted string.
_MAX_NESTED_COMMANDS = 3
_CODE_SPAN_END_RE: Pattern[str] = re.compile(r"$|[\s.,;:!?)\]}'\"|]")
_ENV_ASSIGNMENT_RE: Pattern[str] = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")


def _shell_tokens(line: str) -> list[_ShellToken]:
    """Tokenize one shell line into words and operators with source spans."""
    tokens: list[_ShellToken] = []
    index = 0
    length = len(line)
    in_code_span = False
    while index < length:
        char = line[index]
        if char.isspace():
            index += 1
            continue
        if char == "`":
            tokens.append(("op", char, index, index + 1))
            in_code_span = not in_code_span
            index += 1
            continue
        if line.startswith(REDACTION_SENTINEL, index):
            stop = index + len(REDACTION_SENTINEL)
            tokens.append(("word", REDACTION_SENTINEL, index, stop))
            index = stop
            continue
        if char in ";&|()<>":
            start = index
            index += 1
            while index < length and line[index] in ";&|<>":
                index += 1
            tokens.append(("op", line[start:index], start, index))
            continue
        start = index
        while index < length:
            char = line[index]
            if char.isspace() or char in ";&|()<>":
                break
            # A backtick ends a code span only where a word can end, so one
            # inside a value stays part of that value.
            if char == "`" and in_code_span and _CODE_SPAN_END_RE.match(line, index + 1):
                break
            if char == "\\":
                index += 2 if index + 1 < length else 1
                continue
            if char in "'\"":
                quote = char
                index += 1
                while index < length:
                    if line[index] == "\\" and quote == '"':
                        index += 2
                        continue
                    if line[index] == quote:
                        index += 1
                        break
                    index += 1
                continue
            index += 1
        if index == start:
            index += 1
        tokens.append(("word", line[start:index], start, index))
    return tokens


def _split_segments(tokens: list[_ShellToken]) -> list[tuple[list[_ShellToken], str | None]]:
    segments: list[tuple[list[_ShellToken], str | None]] = []
    current: list[_ShellToken] = []
    before_op: str | None = None
    for token in tokens:
        if token[0] == "op" and token[1] in _CONTROL_OPERATORS:
            if current:
                segments.append((current, before_op))
                current = []
            before_op = token[1]
        else:
            current.append(token)
    if current:
        segments.append((current, before_op))
    return segments


def _shell_spelling(text: str) -> str:
    """Compare shell words after quote removal, retaining raw tokens for edits."""
    if "'" not in text and '"' not in text and "\\" not in text:
        return text
    return "".join(char for _, _, _, chars in _shell_word_components(text) for char, _, _ in chars)


def _add_password_suffix(
    token: _ShellToken, offset: int, edits: list[tuple[int, int, str]]
) -> None:
    """Map a password offset in the decoded word to the original source."""
    _, text, start, end = token
    for kind, _, _, chars in _shell_word_components(text):
        if offset < len(chars):
            # Replace through the end of the word, including any joined pieces.
            # Close the quote that was active when the password began.
            closing = "" if kind == "u" else kind
            edits.append((start + chars[offset][1], end, REDACTION_SENTINEL + closing))
            return
        offset -= len(chars)


def _command_name(spelling: str) -> str:
    """The base name a word would run as a command, or "" for an assignment."""
    return "" if _ENV_ASSIGNMENT_RE.match(spelling) else spelling.rsplit("/", 1)[-1]


class _CommandWords(NamedTuple):
    """The words of one command segment, read once for every rule."""

    words: list[_ShellToken]
    spellings: list[str]
    names: list[str]
    # Indexes of words that name a command of any family.
    commands: list[int]
    # Indexes of words that follow a backtick, which end an option before them.
    after_backtick: frozenset[int]
    # The first ``run``/``create`` word and the first command whose ``-p`` is a port.
    container_start: int
    port_command: int


def _command_words(tokens: list[_ShellToken]) -> _CommandWords:
    words: list[_ShellToken] = []
    after_backtick: set[int] = set()
    for kind, text, start, end in tokens:
        if kind == "word":
            words.append((kind, text, start, end))
        elif text == "`":
            after_backtick.add(len(words))
    spellings = [_shell_spelling(word[1]) for word in words]
    names = [_command_name(spelling) for spelling in spellings]
    indexes = range(len(names))
    return _CommandWords(
        words=words,
        spellings=spellings,
        names=names,
        commands=[i for i in indexes if _ANY_COMMAND_NAME_RE.fullmatch(names[i])],
        after_backtick=frozenset(after_backtick),
        container_start=next(
            (i for i in indexes if i and names[i] in _CONTAINER_START_WORDS), len(names)
        ),
        port_command=next((i for i in indexes if _PORT_COMMAND_RE.fullmatch(names[i])), len(names)),
    )


def _is_port_or_directory(line: _CommandWords, command: int, flag: int, value: str) -> bool:
    """True when the ``-p`` at ``flag`` belongs to a port or directory command.

    ``command`` is the family name before it, which is then only an operand
    (``ssh mongo1 -p 2222``, ``docker run --name mongodb -p 27017:27017``).
    """
    names = line.names
    if line.container_start < flag and _PORT_MAPPING_RE.fullmatch(value):
        return True
    owners = [names[command - 1]] if command else []
    if flag - 1 > command and not names[flag - 2].startswith("-"):
        owners.append(names[flag - 1])
    if "mkdir" in owners and line.spellings[flag] == "-p":
        return True
    if _PORT_RE.fullmatch(value) is None:
        return False
    if command and names[command - 1] in _HOST_OPTIONS and line.port_command < command:
        return True
    return any(_PORT_COMMAND_RE.fullmatch(owner) for owner in owners)


def _flag_value(
    line: _CommandWords, index: int, rule: _CommandRule
) -> tuple[str, _ShellToken, int] | None:
    """The flag at ``index``, the word that holds its value and where the value starts."""
    spelling = line.spellings[index]
    flag = next((flag for flag in rule.flags if spelling.startswith(flag)), None)
    if flag is None:
        return None
    if spelling != flag:
        return flag, line.words[index], len(flag)
    following = index + 1
    if (
        not rule.separate
        or following >= len(line.words)
        or following in line.after_backtick
        or line.words[following][1].startswith("-")
    ):
        return None
    return flag, line.words[following], 0


def _add_rule_edits(
    rule: _CommandRule,
    name_re: Pattern[str],
    line: _CommandWords,
    edits: list[tuple[int, int, str]],
) -> bool:
    """Redact one family's password arguments; True when one is read from stdin."""
    starts = [index for index in line.commands if name_re.fullmatch(line.names[index])]
    if not starts:
        return False
    if rule.subcommand:
        # ``docker login -u docker -p …``: an option's value starts no command.
        starts[1:] = [i for i in starts[1:] if not line.spellings[i - 1].startswith("-")]
    reads_stdin = False
    for start, stop in zip(starts, [*starts[1:], len(line.words)], strict=True):
        arguments = line.spellings[start + 1 : stop]
        if not _has_subcommand(arguments, rule.subcommand):
            continue
        reads_stdin |= bool(rule.subcommand) and "--password-stdin" in arguments
        for index in range(start + 1, stop):
            found = _flag_value(line, index, rule)
            if found is None:
                continue
            flag, token, offset = found
            value = _shell_spelling(token[1])[offset:]
            if flag == "-p" and _is_port_or_directory(line, start, index, value):
                continue
            _add_password_suffix(token, offset, edits)
    return reads_stdin


def _add_curl_edits(
    args: list[_ShellToken],
    edits: list[tuple[int, int, str]],
) -> None:
    for index, token in enumerate(args):
        spelling = _shell_spelling(token[1])
        bundle = re.match(r"-[a-zA-Z0-9]*?[uU]", spelling)
        if bundle is None:
            continue
        value_start = bundle.end()
        if value_start == len(spelling):
            if index + 1 >= len(args):
                continue
            token = args[index + 1]
            spelling = _shell_spelling(token[1])
            value_start = 0
        colon = spelling.find(":", value_start)
        if colon >= 0:
            _add_password_suffix(token, colon + 1, edits)


def _add_echo_or_printf_edits(
    base: str,
    command_index: int,
    words: list[_ShellToken],
    edits: list[tuple[int, int, str]],
) -> None:
    args = words[command_index + 1 :]
    if base == "echo":
        for _kind, text, start, end in args:
            if text.startswith("-") and len(text) > 1:
                continue
            edits.append((start, end, _redact_option_token(text)))
        return
    if not args:
        return
    first = args[0][1]
    start_index = 0 if "%" not in first and not first.startswith("-") else 1
    for _kind, text, start, end in args[start_index:]:
        if text.startswith("-") and len(text) > 1:
            continue
        edits.append((start, end, _redact_option_token(text)))


def _has_subcommand(texts: list[str], required: tuple[str, ...]) -> bool:
    if not required:
        return True
    width = len(required)
    return any(
        tuple(texts[index : index + width]) == required for index in range(len(texts) - width + 1)
    )


_SENSITIVE_OPTION = re.compile(
    r"password|passwd|passphrase|secret|token|api[-_]?key|creds|credentials|storepass|keypass",
    re.I,
)
_STDIN_CLIENTS = frozenset(
    {
        "docker",
        "podman",
        "buildah",
        "skopeo",
        "nerdctl",
        "finch",
        "oras",
        "helm",
        "crane",
        "cosign",
        "podman-remote",
        "oc",
    }
)


def _literal_edits(line: _CommandWords, edits: list[tuple[int, int, str]]) -> None:
    """Match credential options independently of the executable's name."""
    stdin_login = "login" in line.names and not _STDIN_CLIENTS.isdisjoint(line.names)
    for i, word in enumerate(line.spellings):
        # A quoted argv entry was already handled as a list. A second shell
        # edit here would also remove its closing bracket or the next comma.
        raw = line.words[i][1]
        entry = _QUOTED_ARGUMENT_RE.match(raw)
        if entry and raw[entry.end() : entry.end() + 1] in (",", "]"):
            continue
        if not word.startswith("--"):
            continue
        name, sep, _ = word.partition("=")
        if not _SENSITIVE_OPTION.search(name):
            continue
        if sep:
            _add_password_suffix(line.words[i], len(name) + 1, edits)
        elif (
            not (stdin_login and name == "--password-stdin")
            and i + 1 < len(line.words)
            and i + 1 not in line.after_backtick
        ):
            _add_password_suffix(line.words[i + 1], 0, edits)

    for i in line.commands:
        command = line.names[i].removesuffix(".exe")
        if command == "vault" and line.spellings[i + 1 : i + 2] == ["login"]:
            index = i + 2
            while index < len(line.words):
                option = line.spellings[index]
                if not option.startswith("-"):
                    _add_password_suffix(line.words[index], 0, edits)
                    break
                index += (
                    2 if option in {"-method", "-path", "-address", "-namespace", "-format"} else 1
                )
        if command == "htpasswd":
            # Batch mode places the password after [file] user. -n omits file.
            flags: set[str] = set()
            index = i + 1
            while index < len(line.words):
                option = line.spellings[index]
                if not option.startswith("-"):
                    target = index + (1 if "n" in flags else 2)
                    if "b" in flags and target < len(line.words):
                        _add_password_suffix(line.words[target], 0, edits)
                    break
                flags.update(option[1:])
                index += 2 if option.endswith(("C", "r")) else 1


def _command_segment_edits(
    tokens: list[_ShellToken],
    edits: list[tuple[int, int, str]],
) -> bool:
    """Collect one command's password edits; True when it reads one from stdin."""
    line = _command_words(tokens)
    _literal_edits(line, edits)
    if not line.commands:
        return False
    if "curl" in line.names:
        _add_curl_edits(line.words[line.names.index("curl") + 1 :], edits)
    reads_stdin = False
    for rule, name_re in zip(_COMMAND_RULES, _COMMAND_NAME_RES, strict=True):
        reads_stdin |= _add_rule_edits(rule, name_re, line, edits)
    return reads_stdin


def _nested_commands(text: str) -> Iterable[tuple[int, int]]:
    """Spans inside a shell word that can hold a command line of their own."""
    for kind, start, end, chars in _shell_word_components(text):
        if kind != "u":
            yield start + 1, end - 1
        elif end - start == 1 and chars[0][0] in "'\"":
            # An apostrophe that opens no string (``don't run …``).
            yield end, len(text)
            return


def _command_line_edits(line: str, depth: int = 0) -> list[tuple[int, int, str]]:
    """Password edits for one shell line, in source order and without overlaps."""
    segments = _split_segments(_shell_tokens(line))
    edits: list[tuple[int, int, str]] = []
    for index, (segment_tokens, before_op) in enumerate(segments):
        if not _command_segment_edits(segment_tokens, edits):
            continue
        for token_index, token in enumerate(segment_tokens[:-1]):
            if token[0] == "op" and token[1] == "<<<":
                later = segment_tokens[token_index + 1]
                if later[0] == "word":
                    edits.append((later[2], later[3], _redact_option_token(later[1])))
        if index > 0 and before_op in {"|", "|&"}:
            prev_tokens, _prev_op = segments[index - 1]
            prev_words = [token for token in prev_tokens if token[0] == "word"]
            for prev_index in range(len(prev_words) - 1, -1, -1):
                prev_base = _command_name(_shell_spelling(prev_words[prev_index][1]))
                if prev_base in {"echo", "printf"}:
                    _add_echo_or_printf_edits(prev_base, prev_index, prev_words, edits)
                    break
    if depth < _MAX_NESTED_COMMANDS:
        edited = {start for start, _end, _text in edits}
        for segment_tokens, _before_op in segments:
            for _kind, text, start, end in segment_tokens:
                if (
                    not any(char.isspace() for char in text)
                    or ("--" not in text and _COMMAND_MENTION_RE.search(text) is None)
                    or any(position in edited for position in range(start, end))
                ):
                    continue
                for inner_start, inner_end in _nested_commands(text):
                    edits.extend(
                        (start + inner_start + left, start + inner_start + right, replacement)
                        for left, right, replacement in _command_line_edits(
                            text[inner_start:inner_end], depth + 1
                        )
                    )
    edits.sort(key=lambda edit: edit[0])
    kept: list[tuple[int, int, str]] = []
    for edit in edits:
        if not kept or edit[0] >= kept[-1][1]:
            kept.append(edit)
    return kept


def _redact_command_line(line: str) -> str:
    # Only odd backslash runs can contain a newline inside a logical line.
    # Shell continuations disappear before word splitting. Map token offsets
    # back to the original so untouched text retains its physical line breaks.
    original = line
    offsets: list[int] = []
    if "\\\n" in line or "\\\r\n" in line:
        offsets = [m.start() for m in re.finditer(r"\\\r?\n|.", line) if len(m[0]) == 1]
        line = "".join(original[i] for i in offsets)
    parts: list[str] = []
    cursor = 0
    for start, end, replacement in _command_line_edits(line):
        if offsets:
            left, right = offsets[start], offsets[end - 1] + 1
            parts.append(original[offsets[cursor - 1] + 1 if cursor else 0 : left])
            replacement += "".join(re.findall(r"\\\r?\n", original[left:right]))
        else:
            parts.append(line[cursor:start])
        parts.append(replacement)
        cursor = end
    parts.append(original[offsets[cursor - 1] + 1 :] if offsets and cursor else original[cursor:])
    return "".join(parts)


def _redact_argument_list(match: re.Match[str]) -> str:
    """Redact the password argument in a quoted argument list."""
    text = match.group(0)
    if "--" not in text and _COMMAND_MENTION_RE.search(text) is None:
        return text
    arguments: list[_ShellToken] = [
        ("word", item.group(0)[1:-1], item.start() + 1, item.end() - 1)
        for item in _QUOTED_ARGUMENT_RE.finditer(text)
    ]
    edits: list[tuple[int, int, str]] = []
    _command_segment_edits(arguments, edits)
    for start, end, replacement in sorted(set(edits), reverse=True):
        text = text[:start] + replacement + text[end:]
    return text


def _logical_lines(text: str) -> Iterable[str]:
    """Consume escaped pairs before recognizing a backslash-newline."""
    start = 0
    for match in re.finditer(r"\\\\|\\\r?\n|\n", text):
        if match[0] == "\n":
            yield text[start : match.end()]
            start = match.end()
    if start < len(text):
        yield text[start:]


def _redact_command_credentials(text: str) -> str:
    """Redact command-aware password options and piped stdin passwords linearly."""
    text = _ARGUMENT_LIST_RE.sub(_redact_argument_list, text)
    parts: list[str] = []
    for line in _logical_lines(text):
        if (
            "--" not in line
            and _COMMAND_MENTION_RE.search(line) is None
            and not ("-" in line and ("'" in line or '"' in line or "\\" in line))
        ):
            parts.append(line)
            continue
        if line.endswith("\n"):
            parts.append(_redact_command_line(line[:-1]))
            parts.append("\n")
        else:
            parts.append(_redact_command_line(line))
    return "".join(parts)


def _pattern_redact(text: str) -> str:
    redacted = text
    for pattern in _SECRET_PATTERNS:
        custom = _PATTERN_REDACTORS.get(pattern)
        if custom is not None:
            redacted = pattern.sub(custom, redacted)
            continue
        replacement = _redact_assignment if pattern in _ASSIGNMENT_PATTERNS else REDACTION_SENTINEL
        redacted = pattern.sub(replacement, redacted)
    redacted = _BEARER_TOKEN_PATTERN.sub(_redact_bearer, redacted)
    return _redact_command_credentials(redacted)


def _maybe_redact_entire_string(text: str, redacted: str) -> str:
    """Redact credential-shaped single tokens that fall outside the ASCII entropy regex."""
    if redacted != text:
        return redacted
    if text in _KNOWN_SAFE_LITERALS:
        return redacted
    if len(text) < _MIN_ENTROPY_LENGTH or any(char.isspace() for char in text):
        return redacted
    residual = _strip_exempt_spans(text)
    if residual != text:
        # ``(https://github.com/o/r/pull/1).``: only what surrounds the exempt
        # span decides; the span itself already passed its own checks.
        if residual and _maybe_redact_entire_string(residual, residual) == REDACTION_SENTINEL:
            return REDACTION_SENTINEL
        return redacted
    if _BENIGN_HEX_40_RE.match(text) or _BENIGN_HEX_64_RE.match(text):
        return redacted
    if _is_exempt_public_token(text):
        return redacted
    if _is_benign_identifier(text):
        return redacted
    if _is_benign_filename(text):
        return redacted
    if _is_benign_iso_timestamp(text):
        return redacted
    if _is_benign_http_url(text):
        return redacted
    if _is_benign_lowercase_slug(text):
        return redacted
    if _is_benign_metadata_assignment(text):
        return redacted
    if _is_benign_structural_token(text.removeprefix("file://")):
        return redacted
    if _should_force_redact_dense_token(text):
        return REDACTION_SENTINEL
    if _is_benign_entropy_token(text):
        return redacted
    if len(set(text)) >= 8 and _shannon_entropy(text) >= _entropy_threshold(len(text)):
        return REDACTION_SENTINEL
    return redacted


def redact_known_secret_patterns(text: str) -> str:
    """Redact only the explicit secret shapes (``sk-…``, ``ghp_…``, ``AKIA…``, assignments).

    For values that are identifiers by construction — model slugs, hex run ids —
    where the entropy heuristic in :func:`redact_secrets` would mask the value
    itself (``deepseek-v4.1-flash`` reads as a dense token).
    """
    return _pattern_redact(text) if text else text


def _redact_argv(argv: list[str]) -> list[str]:
    """Apply command rules to whole arguments without splitting values on spaces."""
    words: list[_ShellToken] = []
    items: dict[int, int] = {}
    start = 0
    for i, arg in enumerate(argv):
        # Escape shell syntax in an already decoded argument. Offsets in the
        # edited token are converted back through the same shell decoder.
        raw = re.sub(r"""(['"\\])""", r"\\\1", arg)
        end = start + len(raw)
        words.append(("word", raw, start, end))
        items[end] = i
        start = end + 1
    edits: list[tuple[int, int, str]] = []
    _command_segment_edits(words, edits)
    result = argv.copy()
    for left, right, replacement in sorted(edits, reverse=True):
        index = items[right]
        _, raw, start, _ = words[index]
        result[index] = _shell_spelling(raw[: left - start]) + replacement
    return [
        item
        if re.fullmatch(r"--[a-z][a-z_-]*", item) and _SENSITIVE_OPTION.search(item)
        else _redact_plain(item)
        for item in result
    ]


def _redact_plain(text: str) -> str:
    redacted = _entropy_redact_outside_exempt_spans(_pattern_redact(text))
    return _maybe_redact_entire_string(text, redacted)


def redact_secrets(text: str) -> str:
    """Redact secret-like values from arbitrary text by pattern and entropy."""
    if not text:
        return text
    if text.lstrip().startswith("[") and text.rstrip().endswith("]"):
        try:
            values = json.loads(text)
        except _JSON_DECODE_ERRORS:
            pass
        else:
            if isinstance(values, list) and all(isinstance(item, str) for item in values):
                cleaned = _redact_argv(values)
                return text if cleaned == values else json.dumps(cleaned, ensure_ascii=False)
    return _redact_plain(text)


_UNTRUSTED_URL_RE = re.compile(r"https?://[^\s'\"]+")


def _safe_url_origin(match: re.Match[str]) -> str:
    """Keep only a safe origin class: URL userinfo can carry a password."""
    try:
        parsed = urlparse(match.group(0).rstrip(".,);]"))
    except ValueError:
        return "<redacted-url>"
    if parsed.hostname == "github.com" and "/releases/" in parsed.path:
        return "<github-release-url>"
    return "<redacted-url>"


def redacted_diagnostic_text(text: str, *, limit: int, first_line_only: bool = False) -> str:
    """Redact secrets and URL origins in untrusted diagnostic text, then bound it.

    Exception text can echo a file the tool read. ``redact_secrets`` covers the
    named credential shapes, but a password in a URL's userinfo is not one of
    them, so every URL is reduced to an origin class first. ``first_line_only``
    keeps a multi-line exception to its first line; ``limit`` caps the result so
    a runaway message cannot grow a row, a log line or a trace.
    """
    raw = text.strip() or "unspecified error"
    without_urls = _UNTRUSTED_URL_RE.sub(_safe_url_origin, raw)
    if first_line_only:
        without_urls = without_urls.split("\n", 1)[0]
    redacted = " ".join(redact_secrets(without_urls).split()) or "unspecified error"
    return redacted[:limit]


def _redact_json_value(value: Any) -> Any:
    return redact_structured_value(value, redact_string=redact_secrets, redact_argv=_redact_argv)


def _json_dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)


# Errors a JSON decode of untrusted output can raise: deep nesting overflows
# the decoder's recursion guard rather than failing as a ``JSONDecodeError``.
_JSON_DECODE_ERRORS = (json.JSONDecodeError, RecursionError, ValueError)
# Failed ``raw_decode`` attempts tolerated before the rest of the text is
# redacted as plain text. Each failed attempt can scan to the end of the input,
# so an unbounded loop over every brace was quadratic (``"[" * 32000``).
_MAX_FAILED_JSON_DECODES = 64


def _looks_like_jsonl(raw: str) -> bool:
    lines = [line for line in raw.splitlines() if line.strip()]
    if not lines:
        return False
    for line in lines:
        try:
            json.loads(line)
        except _JSON_DECODE_ERRORS:
            return False
    return True


def _redact_jsonl(raw: str) -> str:
    out_lines: list[str] = []
    for line in raw.splitlines():
        stripped = line.strip()
        if not stripped:
            out_lines.append(line)
            continue
        try:
            payload = json.loads(line)
        except _JSON_DECODE_ERRORS:
            out_lines.append(redact_secrets(line))
        else:
            out_lines.append(_json_dumps(_redact_json_value(payload)))
    suffix = "\n" if raw.endswith("\n") else ""
    return "\n".join(out_lines) + suffix


def _redact_json_text(raw: str) -> str | None:
    stripped = raw.strip()
    if not stripped:
        return raw
    try:
        payload = json.loads(stripped)
    except _JSON_DECODE_ERRORS:
        pass
    else:
        if isinstance(payload, (dict, list)):
            prefix = raw[: len(raw) - len(raw.lstrip())]
            suffix = raw[len(raw.rstrip()) :]
            return prefix + _json_dumps(_redact_json_value(payload)) + suffix

    decoder = json.JSONDecoder()
    index = 0
    length = len(raw)
    parts: list[str] = []
    # Text between JSON documents is a secret carrier like any other. It used
    # to be copied through verbatim, so output that *began* with valid JSON --
    # which is what routes here at all -- returned its plaintext tail
    # unredacted: ``{"a":1} token=ghp_...`` leaked the token. Literal runs are
    # buffered and redacted as a unit rather than per slice, so a brace that
    # splits one run cannot split a secret out of the pattern's reach.
    literal: list[str] = []
    found_json = False
    failed_decodes = 0

    def _flush_literal() -> None:
        if literal:
            parts.append(redact_secrets("".join(literal)))
            literal.clear()

    while index < length:
        char = raw[index]
        if char not in "{[":
            next_json = index
            while next_json < length and raw[next_json] not in "{[":
                next_json += 1
            literal.append(raw[index:next_json])
            index = next_json
            continue
        if failed_decodes >= _MAX_FAILED_JSON_DECODES:
            literal.append(raw[index:])
            break
        try:
            payload, end = decoder.raw_decode(raw, index)
        except _JSON_DECODE_ERRORS:
            failed_decodes += 1
            literal.append(raw[index])
            index += 1
            continue
        found_json = True
        _flush_literal()
        parts.append(_json_dumps(_redact_json_value(payload)))
        index = end if end > index else index + 1
    _flush_literal()
    if not found_json:
        return None
    return "".join(parts)


def redact_analyzer_output(raw: str, *, tool_id: str) -> str:
    """Redact analyzer stdout/stderr before any downstream consumer. Never raises.

    Output that nests too deeply to walk structurally is redacted as plain text.
    """
    _ = tool_id
    if not raw:
        return raw
    stripped = raw.lstrip()
    if not stripped.startswith(("{", "[")):
        return redact_secrets(raw)
    try:
        if _looks_like_jsonl(raw):
            return _redact_jsonl(raw)
        redacted = _redact_json_text(raw)
    except RecursionError:
        return redact_secrets(raw)
    if redacted is not None:
        return redacted
    return redact_secrets(raw)


def redact_for_fingerprint(body: str, *, tool_id: str) -> str:
    """Redact text that feeds finding fingerprint inputs."""
    _ = tool_id
    return redact_secrets(body)


def cache_key_fragment(material: str, *, tool_id: str) -> str:
    """Return a cache-key fragment with secrets removed."""
    _ = tool_id
    return hashlib.sha256(redact_secrets(material).encode()).hexdigest()


def redact_log_message(message: str) -> str:
    """Filter hook for loguru sinks."""
    if isinstance(message, str):
        return redact_secrets(message)
    return str(message)


def install_loguru_redaction_filter() -> None:
    """Register the message redactor on the composed loguru patcher.

    Fills ``utils.log``'s redactor slot with :func:`redact_log_message` and
    reinstalls the same composed patcher there, so every installed patcher both
    carries bound run context and strips secret values from ``record["message"]``
    — in either install order. ``utils.log`` never imports this module (CR-D3).
    """
    from mergecraft.utils.log import set_message_redactor

    set_message_redactor(redact_log_message)


def _looks_like_secret_shape(token: str) -> bool:
    """True when ``token`` matches a known credential prefix or dense secret shape."""
    for pattern in _SECRET_PATTERNS:
        if pattern.search(token):
            return True
    if len(token) < _MIN_ENTROPY_LENGTH:
        return False
    if _looks_like_repo_path_token(token) or _is_benign_filename(token):
        return False
    if (
        _is_benign_identifier(token)
        or _is_benign_lowercase_slug(token)
        or _is_benign_iso_timestamp(token)
        or _is_benign_http_url(token)
    ):
        return False
    if _BENIGN_HEX_40_RE.match(token) or _BENIGN_HEX_64_RE.match(token):
        return False
    if _is_benign_metadata_assignment(token):
        return False
    unique = len(set(token))
    if unique >= 8 and _shannon_entropy(token) >= _entropy_threshold(len(token)):
        return True
    return _should_force_redact_dense_token(token)


def _looks_like_benign_harmful_shape(token: str) -> bool:
    """True for analyzer-output tokens the W6 sweep proved lose operator signal when redacted."""
    if _looks_like_secret_shape(token):
        return False
    return (
        _is_benign_identifier(token)
        or _looks_like_repo_path_token(token)
        or _is_benign_filename(token)
        or _is_benign_iso_timestamp(token)
        or _is_benign_http_url(token)
        or _is_benign_lowercase_slug(token)
    )


def classify_entropy_redaction_hits(hits: Iterable[Any]) -> dict[str, list[dict[str, str]]]:
    """Classify entropy-sweep hits for operator review (wave 15 W6 / D13)."""
    secret_confirmed: list[dict[str, str]] = []
    benign_candidates: list[dict[str, str]] = []
    for hit in hits:
        token = str(getattr(hit, "token", ""))
        record = {
            "analyzer_id": str(getattr(hit, "analyzer_id", "")),
            "token": token,
            "context": str(getattr(hit, "context", "")),
        }
        if _looks_like_secret_shape(token):
            secret_confirmed.append(record)
        elif _looks_like_benign_harmful_shape(token):
            benign_candidates.append({**record, "classification": "benign_harmful_to_redact"})
    return {
        "benign_candidates": benign_candidates,
        "secret_confirmed": secret_confirmed,
    }


__all__ = [
    "cache_key_fragment",
    "classify_entropy_redaction_hits",
    "install_loguru_redaction_filter",
    "redact_analyzer_output",
    "redact_for_fingerprint",
    "redact_known_secret_patterns",
    "redact_log_message",
    "redact_secrets",
    "redacted_diagnostic_text",
]
