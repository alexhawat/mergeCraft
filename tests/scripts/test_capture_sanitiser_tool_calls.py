"""A Claude Code run that calls a tool keeps its links and loses its paths and ids.

The first recording of a tool call showed two defects. The tool-use id came out
in three forms in one capture (an account placeholder under ``id``,
``<redacted>`` under ``tool_use_id``, and the real id as a dictionary key), so
the call no longer led to its result and a provider id survived. And the
working directory was redacted whole by the secret rule before the path rule
saw it (``"<redacted>"``, ``"<redacted>.txt"``), because the temporary
directory's random suffix looks like a secret. The stream below has the shape
of that recording; every id, path and value is an invented placeholder.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from tests.scripts.test_capture_sanitiser import _ANTHROPIC_TOKEN, _sanitiser

_WORKDIR = "/tmp/mergecraft-capture-k3x9_q2a/workdir"
_NOTE = _WORKDIR + "/capture-note.txt"
_TOOL_ID = "toolu_01AbCdEfGhIjKlMnOpQrStUv"
_MESSAGE_ID = "msg_01XyZaBcDeFgHiJkLmNoPqRs"
_SOCKET = "/tmp/claude-1001/messaging.sock"


def _live_shape() -> list[dict[str, Any]]:
    return [
        {
            "type": "system",
            "subtype": "init",
            "cwd": _WORKDIR,
            "original_cwd": _WORKDIR,
            "messaging_socket_path": _SOCKET,
        },
        {
            "type": "assistant",
            "message": {
                "id": _MESSAGE_ID,
                "content": [
                    {
                        "type": "tool_use",
                        "id": _TOOL_ID,
                        "name": "Read",
                        "input": {"file_path": _NOTE},
                    }
                ],
            },
            "wire_tool_inputs": {_TOOL_ID: {"file_path": _NOTE}},
            "tool_result_meta": [{"id": _TOOL_ID}],
        },
        {
            "type": "user",
            "message": {
                "content": [{"type": "tool_result", "tool_use_id": _TOOL_ID, "content": "1\tnote"}]
            },
            "tool_use_result": {"file": {"filePath": _NOTE}},
            "api_message_id": _MESSAGE_ID,
        },
    ]


def _sanitised(*, workdirs: tuple[str, ...] = (_WORKDIR,)) -> tuple[list[dict[str, Any]], str]:
    text = "".join(json.dumps(event) + "\n" for event in _live_shape())
    result = _sanitiser().sanitise_files(
        {"stream.ndjson": text, "stderr.txt": ""}, workdirs=workdirs
    )
    content = result["stream.ndjson"].content
    return [json.loads(line) for line in content.splitlines() if line], content


def test_one_tool_use_id_gets_one_placeholder_everywhere() -> None:
    (_, call, answer), content = _sanitised()

    block_id = call["message"]["content"][0]["id"]
    assert block_id.startswith("toolu-placeholder-")
    assert answer["message"]["content"][0]["tool_use_id"] == block_id
    assert list(call["wire_tool_inputs"]) == [block_id]
    assert call["tool_result_meta"] == [{"id": block_id}]
    assert "toolu_" not in content


def test_one_message_id_gets_one_placeholder_under_any_key() -> None:
    (_, call, answer), content = _sanitised()

    assert call["message"]["id"].startswith("msg-placeholder-")
    assert answer["api_message_id"] == call["message"]["id"]
    assert _MESSAGE_ID not in content


def test_the_working_directory_becomes_workdir_wherever_it_occurs() -> None:
    (init, call, answer), content = _sanitised()

    assert init["cwd"] == init["original_cwd"] == "<WORKDIR>"
    assert call["message"]["content"][0]["input"]["file_path"] == "<WORKDIR>/capture-note.txt"
    assert call["wire_tool_inputs"][call["message"]["content"][0]["id"]] == {
        "file_path": "<WORKDIR>/capture-note.txt"
    }
    assert answer["tool_use_result"]["file"]["filePath"] == "<WORKDIR>/capture-note.txt"
    assert "/tmp" not in content
    assert "<redacted>" not in content


def test_another_temporary_path_keeps_its_file_name_under_a_stable_placeholder() -> None:
    (init, _, _), _content = _sanitised()

    socket = init["messaging_socket_path"]
    assert socket.startswith("<PATH-")
    assert socket.endswith("/messaging.sock")
    again = _sanitiser().sanitise_capture(f"{_SOCKET} and {_SOCKET.rsplit('/', 1)[0]}/other.log")
    first, second = again.content.split(" and ")
    assert first.split("/")[0] == second.split("/")[0]


def test_a_path_without_a_registered_workdir_is_still_removed() -> None:
    (init, call, _), content = _sanitised(workdirs=())

    assert "/tmp" not in content
    assert init["cwd"].startswith("<PATH-")
    assert call["message"]["content"][0]["input"]["file_path"].endswith("/capture-note.txt")


def test_a_secret_in_a_kept_file_name_is_still_redacted() -> None:
    content = _sanitiser().sanitise_capture(f"read /tmp/abc/{_ANTHROPIC_TOKEN}.txt").content

    assert _ANTHROPIC_TOKEN not in content
    assert "/tmp" not in content


@pytest.mark.parametrize(
    "document",
    [
        {"wire_tool_inputs": {_TOOL_ID: {}}},
        {"tool_use_id": _TOOL_ID},
        {"note": f"see {_TOOL_ID}"},
    ],
    ids=["key", "value", "text"],
)
def test_the_post_check_refuses_a_surviving_tool_use_id(document: dict[str, Any]) -> None:
    module = _sanitiser()

    with pytest.raises(module.SanitisationError):
        module.verify_clean(json.dumps(document))


def test_re_sanitising_a_sanitised_capture_changes_nothing() -> None:
    _, content = _sanitised()

    again = _sanitiser().sanitise_files({"stream.ndjson": content, "stderr.txt": ""})

    assert again["stream.ndjson"].content == content


# --- What the path rule keeps carries no secret -------------------------------------
#
# The path rule keeps a file name and everything after ``<WORKDIR>``. Each kept
# segment gets the whole-string secret judgement plus a long-hex rule, and the
# post-check refuses a kept segment or a key that still holds a secret shape.
# Every value below is random filler in the form of the real credential.

_RANDOM = "q7Rk2mXv9TzL4nWp8BcY3sHd6GfJ1uVa5eNi0oKt"
_KEPT_SECRETS = {
    "hex32": "9f2c4e6a8b1d3f5a7c9e0b2d4f6a8c1e",
    "hex64": "9f2c4e6a8b1d3f5a7c9e0b2d4f6a8c1e" * 2,
    "aws_key_id": "AKIA" + "QX7RK2MV9TZL4NWP",
    "aws_secret": _RANDOM,
    "npm": "npm_" + _RANDOM[:36],
    "gitlab": "glpat-" + _RANDOM[:20],
    "stripe": "sk_live_" + _RANDOM[:24],
    "huggingface": "hf_" + _RANDOM[:34],
    # Assembled from parts so that no credential-shaped literal stands in this file.
    "slack": "-".join(("xo" + "xb", "1234" * 3, "1234" * 3, _RANDOM[:24])),
    "openai_project": "sk-proj-" + _RANDOM,
    "alnum40": _RANDOM,
    "base64url": _RANDOM[:20] + "-" + _RANDOM[20:] + "_x",
}
_POSITIONS = {
    "file_name": "/tmp/run-x/{secret}.json",
    "middle_after_workdir": _WORKDIR + "/{secret}/a.txt",
    "last_after_workdir": _WORKDIR + "/{secret}",
}


@pytest.mark.parametrize("position", sorted(_POSITIONS))
@pytest.mark.parametrize("shape", sorted(_KEPT_SECRETS))
def test_a_secret_in_a_kept_path_segment_is_removed(shape: str, position: str) -> None:
    secret = _KEPT_SECRETS[shape]
    text = _POSITIONS[position].format(secret=secret)

    content = _sanitiser().sanitise_capture(json.dumps({"text": text}), workdirs=[_WORKDIR]).content

    assert secret not in content
    assert secret[-12:] not in content


@pytest.mark.parametrize("shape", sorted(_KEPT_SECRETS))
def test_a_secret_in_a_path_shaped_key_is_removed(shape: str) -> None:
    secret = _KEPT_SECRETS[shape]
    document = {"inputs": {f"/tmp/x/{secret}.txt": 1, _WORKDIR + f"/{secret}": 2}}

    content = _sanitiser().sanitise_capture(json.dumps(document), workdirs=[_WORKDIR]).content

    assert secret not in content
    assert len(json.loads(content)["inputs"]) == 2


def test_a_private_key_body_in_a_path_shaped_key_is_removed() -> None:
    body = "-----BEGIN PRIVATE KEY-----MIIEv" + _RANDOM + "-----END PRIVATE KEY-----"

    content = (
        _sanitiser().sanitise_capture(json.dumps({"inputs": {f"/tmp/x/{body}.txt": 1}})).content
    )

    assert _RANDOM not in content
    assert "PRIVATE KEY" not in content


@pytest.mark.parametrize("shape", ["aws_key_id", "hex64", "slack", "openai_project", "alnum40"])
def test_a_secret_used_as_a_plain_key_is_removed(shape: str) -> None:
    secret = _KEPT_SECRETS[shape]

    content = _sanitiser().sanitise_capture(json.dumps({"inputs": {secret: 1}})).content

    assert secret not in content


@pytest.mark.parametrize(
    "key",
    [
        "user_view_type",
        "cacheCreationEphemeral5mInputTokens",
        "gemini-3.1-pro-preview-customtools",
        "cache_creation_input_tokens",
    ],
)
def test_ordinary_keys_are_kept(key: str) -> None:
    content = _sanitiser().sanitise_capture(json.dumps({"inputs": {key: 1}})).content

    assert json.loads(content) == {"inputs": {key: 1}}


def test_a_plain_kept_file_name_stays_readable() -> None:
    text = _WORKDIR + "/scripts/capture_external_shapes.py and /tmp/run-x/capture-note.txt"

    content = _sanitiser().sanitise_capture(text, workdirs=[_WORKDIR]).content

    assert content.startswith("<WORKDIR>/scripts/capture_external_shapes.py and <PATH-")
    assert content.endswith("/capture-note.txt")


@pytest.mark.parametrize(
    "content",
    [
        "<WORKDIR>/" + _KEPT_SECRETS["hex64"] + "/a.txt",
        "<PATH-1>/" + _RANDOM + ".json",
        json.dumps({"inputs": {"<PATH-1>/" + _KEPT_SECRETS["aws_key_id"] + ".txt": 1}}),
        json.dumps({"inputs": {_KEPT_SECRETS["hex64"]: 1}}),
    ],
    ids=["workdir-hex", "path-dense", "key-aws", "key-hex"],
)
def test_the_post_check_refuses_a_secret_in_a_kept_segment_or_a_key(content: str) -> None:
    module = _sanitiser()

    with pytest.raises(module.SanitisationError):
        module.verify_clean(content)
