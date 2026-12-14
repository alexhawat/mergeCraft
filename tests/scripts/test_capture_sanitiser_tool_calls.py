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
