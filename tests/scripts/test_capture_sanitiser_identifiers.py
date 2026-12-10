"""Identifiers a capture must not carry: commit SHAs, ids under any ``*_id`` key, small ids.

The review of the recorded corpus found five gaps in the sanitiser:

1. a review body kept the scratch repository's real ``commit_id``;
2. an integer under a key it did not list (``app_id``, ``repository_id``)
   passed unchanged, and the post-check did not notice;
3. an id of one to three digits was replaced in its field and survived where
   the same number occurred in text of the same capture;
4. numeric placeholders were reserved per file, so a placeholder in one file
   could equal a real number in another file of the same capture;
5. the review permalink was rewritten to ``#review-<n>``, a form GitHub never
   sends, where the product builds ``#pullrequestreview-<id>``.

Every value below is an invented placeholder with the form of the real one.
"""

from __future__ import annotations

import json
import re
from typing import Any

import pytest
from tests.scripts.test_capture_sanitiser import _sanitiser

_SHA_A = "3c4d5e6f7a8b9c0d1e2f3a4b5c6d7e8f9a0b1c2d"
_SHA_B = "9f8e7d6c5b4a39281706f5e4d3c2b1a098765432"
_ZERO_SHA = "0" * 40
_COMMENTS = "https://api.github.com/repos/acme/demo/pulls/comments"
_HEX40 = re.compile(r"^[0-9a-f]{40}$")


def _body(value: Any) -> dict[str, Any]:
    loaded: dict[str, Any] = json.loads(_sanitiser().sanitise_capture(value).content)
    return loaded


def _rules(value: Any) -> dict[str, int]:
    result = _sanitiser().sanitise_capture(value)
    return {entry["rule"]: entry["count"] for entry in result.rules}


# --- 1. commit SHAs ------------------------------------------------------------------


def test_a_commit_sha_becomes_a_valid_placeholder_sha() -> None:
    body = _body({"commit_id": _SHA_A, "body": "capture review"})

    assert body["commit_id"] != _SHA_A
    assert _HEX40.fullmatch(body["commit_id"])


def test_one_sha_gets_one_placeholder_and_two_shas_get_two() -> None:
    body = _body(
        {
            "commit_id": _SHA_A,
            "head": {"sha": _SHA_A},
            "base": {"sha": _SHA_B},
            "message": f"head is {_SHA_A}",
        }
    )

    assert body["commit_id"] == body["head"]["sha"]
    assert body["commit_id"] != body["base"]["sha"]
    assert body["message"] == f"head is {body['commit_id']}"
    rendered = json.dumps(body)
    assert _SHA_A not in rendered
    assert _SHA_B not in rendered


def test_the_placeholders_are_deterministic() -> None:
    value = {"commit_id": _SHA_A, "base": {"sha": _SHA_B}}

    assert _body(value) == _body(value)


def test_the_all_zero_sha_stays_as_it_is() -> None:
    body = _body({"commit_id": _ZERO_SHA, "other": _SHA_A})

    assert body["commit_id"] == _ZERO_SHA
    assert body["other"] != _ZERO_SHA


def test_the_manifest_counts_the_replaced_shas() -> None:
    rules = _rules({"commit_id": _SHA_A, "base": {"sha": _SHA_B}, "again": _SHA_A})

    assert rules.get("commit_sha") == 2


def test_the_post_check_refuses_a_surviving_sha() -> None:
    module = _sanitiser()

    with pytest.raises(module.SanitisationError, match="commit_sha"):
        module.verify_clean(json.dumps({"commit_id": _SHA_A}))


def test_the_post_check_accepts_the_placeholders_and_the_zero_sha() -> None:
    module = _sanitiser()
    content = _sanitiser().sanitise_capture({"a": _SHA_A, "z": _ZERO_SHA}).content

    module.verify_clean(content)


# --- 2. integers under any id key ----------------------------------------------------


def test_every_integer_under_an_id_key_is_replaced_in_any_nesting() -> None:
    value = {
        "app_id": 123456789,
        "repository_id": 987654321,
        "organization_id": 55512345,
        "installation": {"account": [{"id": 6543210, "pull_request_review_id": 7654321}]},
        "number": 5,
    }

    body = _body(value)

    rendered = json.dumps(body)
    for real in ("123456789", "987654321", "55512345", "6543210", "7654321"):
        assert real not in rendered
    assert type(body["app_id"]) is int
    assert body["number"] == 5
    ids = {
        body["app_id"],
        body["repository_id"],
        body["organization_id"],
        body["installation"]["account"][0]["id"],
        body["installation"]["account"][0]["pull_request_review_id"],
    }
    assert len(ids) == 5


def test_a_boolean_under_an_id_key_is_not_an_id() -> None:
    assert _body({"has_id": True, "flag_id": False}) == {"has_id": True, "flag_id": False}


@pytest.mark.parametrize("key", ["app_id", "repository_id", "organization_id", "id"])
def test_the_post_check_refuses_a_large_integer_under_any_id_key(key: str) -> None:
    module = _sanitiser()

    with pytest.raises(module.SanitisationError, match="account_id"):
        module.verify_clean(json.dumps({"nested": [{key: 123456789}]}))


# --- 3. small ids in free text -------------------------------------------------------


def test_a_small_id_in_a_url_path_gets_the_fields_placeholder() -> None:
    url = "https://api.github.com/repos/acme/demo/pulls/comments/42"

    before = _body({"url": url, "id": 42})
    after = _body({"id": 42, "url": url})

    for body in (before, after):
        assert body["url"] == f"https://api.github.com/repos/acme/demo/pulls/comments/{body['id']}"
        assert body["id"] != 42


def test_a_small_id_in_a_url_fragment_gets_the_fields_placeholder() -> None:
    body = _body({"id": 42, "html_url": "https://github.com/acme/demo/pull/7#issuecomment-42"})

    assert body["html_url"] == f"https://github.com/acme/demo/pull/7#issuecomment-{body['id']}"


@pytest.mark.parametrize(
    "text",
    ["account 77 is suspended", "installation 77 of the app", "(77)", "id=77."],
)
def test_a_small_id_left_in_prose_refuses_the_capture(text: str) -> None:
    module = _sanitiser()

    with pytest.raises(module.SanitisationError, match="account_id"):
        module.sanitise_capture({"user": {"id": 77}, "message": text})


def test_a_small_id_in_another_file_of_the_capture_refuses_it() -> None:
    module = _sanitiser()

    with pytest.raises(module.SanitisationError, match="account_id"):
        module.sanitise_files(
            {"stream.ndjson": '{"user_id": 77}\n', "stderr.txt": "account 77 is suspended\n"}
        )


def test_a_number_the_capture_legitimately_holds_is_kept() -> None:
    value = {
        "id": 7,
        "pull_request_url": "https://api.github.com/repos/acme/demo/pulls/7",
        "line": 7,
        "body": "see line 7 of pull 7",
    }

    body = _body(value)

    assert body["id"] != 7
    assert body["pull_request_url"].endswith("/pulls/7")
    assert body["line"] == 7
    assert body["body"] == "see line 7 of pull 7"


def test_a_small_id_inside_a_timestamp_or_version_is_not_residue() -> None:
    body = _body(
        {"id": 19, "submitted_at": "2026-12-10T19:40:19Z", "version": "1.19.0", "x": "v19"}
    )

    assert body["submitted_at"] == "2026-12-10T19:40:19Z"
    assert body["version"] == "1.19.0"


# --- 4. placeholders reserved per capture --------------------------------------------


def test_a_placeholder_never_equals_a_number_in_another_file() -> None:
    module = _sanitiser()

    files = module.sanitise_files(
        {"stream.ndjson": '{"id": 9999999}\n', "stderr.txt": "run 1 failed for pull 2\n"}
    )

    placeholder = json.loads(files["stream.ndjson"].content.splitlines()[0])["id"]
    assert placeholder not in {1, 2}
    assert files["stderr.txt"].content == "run 1 failed for pull 2\n"


def test_the_files_share_placeholders_and_rule_counts() -> None:
    module = _sanitiser()

    files = module.sanitise_files(
        {
            "stream.ndjson": '{"commit_id": "' + _SHA_A + '", "id": 9999999}\n',
            "stderr.txt": f"head {_SHA_A} review {_COMMENTS}/9999999\n",
        }
    )

    stream = json.loads(files["stream.ndjson"].content.splitlines()[0])
    expected = f"head {stream['commit_id']} review {_COMMENTS}/{stream['id']}\n"
    assert files["stderr.txt"].content == expected
    assert files["stream.ndjson"].rules == files["stderr.txt"].rules


def test_a_shared_state_refuses_a_later_file_that_holds_a_given_placeholder() -> None:
    module = _sanitiser()
    state = module.CaptureState()
    first = json.loads(module.sanitise_capture('{"id": 9999999}', state=state).content)

    with pytest.raises(module.SanitisationError, match="placeholder"):
        module.sanitise_capture(f"run {first['id']} failed", state=state)


# --- 5. the review permalink ---------------------------------------------------------


def test_the_review_permalink_keeps_githubs_form_with_the_placeholder_id() -> None:
    html = "https://github.com/octo-org/secret-name/pull/7#pullrequestreview-2876543210"

    body = _body({"id": 2876543210, "html_url": html, "_links": {"html": {"href": html}}})

    assert body["html_url"] == f"https://github.com/acme/demo/pull/7#pullrequestreview-{body['id']}"
    assert body["_links"]["html"]["href"] == body["html_url"]
    assert "2876543210" not in json.dumps(body)


def test_the_post_check_refuses_a_real_review_id_in_the_permalink() -> None:
    module = _sanitiser()

    with pytest.raises(module.SanitisationError, match="account_id"):
        module.verify_clean('"https://github.com/acme/demo/pull/7#pullrequestreview-2876543210"')
