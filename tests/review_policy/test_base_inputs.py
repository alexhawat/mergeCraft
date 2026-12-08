"""Operator-owned inputs are read from the base commit, never from the PR checkout.

The resolver is the one place an Action-path run reads ``.mergecraft/`` inputs the
operator owns: on a pull-request event the base commit wins, on an operator-owned
run or a non-PR event the run-start tree wins, and with no base sha the run reads
nothing rather than falling back to the pull request's own copy.
"""

from __future__ import annotations

import base64
from typing import TYPE_CHECKING, Any, cast

import httpx
import pytest

if TYPE_CHECKING:
    from pathlib import Path

    from mergecraft.scm.protocol import ScmProvider

INPUT_FILES = (
    "learnings.md",
    "xrepo-learnings.md",
    "xrepo-brief.md",
    "memory.json",
    "feedback.json",
)
BASE_SHA = "b" * 40
HEAD_TEXT = "HEAD_ONLY_NOTE"

_RED = pytest.mark.xfail(reason="green after W2", strict=True)


class _Scm:
    """A contents endpoint that answers per repository-relative path."""

    def __init__(
        self,
        *,
        files: dict[str, Any] | None = None,
        default: Any = None,
        error: Exception | None = None,
    ) -> None:
        self.files = files or {}
        self.default = default
        self.error = error
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def get(self, path: str, **kwargs: Any) -> Any:
        self.calls.append((path, kwargs.get("params") or {}))
        if self.error is not None:
            raise self.error
        for name, payload in self.files.items():
            if path.endswith(f"/contents/.mergecraft/{name}"):
                return payload
        return self.default


def _as_scm(stub: object) -> ScmProvider:
    return cast("ScmProvider", stub)


def _file_payload(text: str) -> dict[str, Any]:
    return {
        "type": "file",
        "encoding": "base64",
        "content": base64.b64encode(text.encode()).decode(),
    }


def _status_error(status: int) -> httpx.HTTPStatusError:
    request = httpx.Request("GET", "https://api.github.test/x")
    return httpx.HTTPStatusError(
        str(status), request=request, response=httpx.Response(status, request=request)
    )


def _pr_event(base_sha: str | None = BASE_SHA) -> dict[str, Any]:
    base: dict[str, Any] = {"ref": "main"}
    if base_sha is not None:
        base["sha"] = base_sha
    return {"pull_request": {"number": 7, "base": base}}


def _run_root(tmp_path: Path, marker: str = HEAD_TEXT) -> Path:
    root = tmp_path / "checkout"
    mergecraft = root / ".mergecraft"
    mergecraft.mkdir(parents=True)
    for name in INPUT_FILES:
        (mergecraft / name).write_text(f"{marker} in {name}\n", encoding="utf-8")
    return root


def _dest(tmp_path: Path) -> Path:
    return tmp_path / "operator-inputs"


def _read_dest(dest: Path, name: str) -> str:
    return (dest / ".mergecraft" / name).read_text(encoding="utf-8")


@_RED
async def test_pull_request_reads_learnings_from_base(tmp_path: Path) -> None:
    from mergecraft.review_policy.base_inputs import resolve_operator_inputs

    run_root = _run_root(tmp_path)
    scm = _Scm(files={"learnings.md": _file_payload("BASE_NOTE\n")})
    dest = _dest(tmp_path)

    inputs = await resolve_operator_inputs(
        _as_scm(scm),
        "acme",
        "demo",
        event=_pr_event(),
        operator_owned=False,
        run_start_root=run_root,
        dest=dest,
    )

    assert inputs.source == "base_sha"
    assert inputs.files["learnings.md"].status == "present"
    assert inputs.files["learnings.md"].text == "BASE_NOTE\n"
    assert _read_dest(dest, "learnings.md") == "BASE_NOTE\n"
    assert HEAD_TEXT not in _read_dest(dest, "learnings.md")


@_RED
async def test_base_without_file_yields_empty_not_head(tmp_path: Path) -> None:
    from mergecraft.review_policy.base_inputs import resolve_operator_inputs

    run_root = _run_root(tmp_path)
    scm = _Scm(error=_status_error(404))
    dest = _dest(tmp_path)

    inputs = await resolve_operator_inputs(
        _as_scm(scm),
        "acme",
        "demo",
        event=_pr_event(),
        operator_owned=False,
        run_start_root=run_root,
        dest=dest,
    )

    assert inputs.source == "base_sha"
    assert inputs.files["learnings.md"].status == "absent"
    assert inputs.files["learnings.md"].text == ""
    assert _read_dest(dest, "learnings.md") == ""
    written = [path.read_text(encoding="utf-8") for path in dest.rglob("*") if path.is_file()]
    assert all(HEAD_TEXT not in text for text in written)


@_RED
@pytest.mark.parametrize(
    "payload",
    [
        pytest.param("status-500", id="server-error"),
        pytest.param({"type": "dir", "encoding": "base64", "content": ""}, id="directory"),
        pytest.param(
            {
                "type": "file",
                "encoding": "base64",
                "content": base64.b64encode(b"x" * (1024 * 1024 + 1)).decode(),
            },
            id="oversized",
        ),
        pytest.param({"type": "file", "encoding": "utf-8", "content": "x"}, id="not-base64"),
    ],
)
async def test_unreadable_or_oversized_base_yields_empty(tmp_path: Path, payload: Any) -> None:
    from mergecraft.review_policy.base_inputs import resolve_operator_inputs

    run_root = _run_root(tmp_path)
    scm = _Scm(
        files={"learnings.md": payload},
        error=_status_error(500) if payload == "status-500" else None,
    )
    dest = _dest(tmp_path)

    inputs = await resolve_operator_inputs(
        _as_scm(scm),
        "acme",
        "demo",
        event=_pr_event(),
        operator_owned=False,
        run_start_root=run_root,
        dest=dest,
    )

    assert inputs.files["learnings.md"].status == "unreadable"
    assert inputs.files["learnings.md"].text == ""
    assert inputs.files["learnings.md"].detail
    assert _read_dest(dest, "learnings.md") == ""


@_RED
async def test_pr_without_base_sha_yields_empty(tmp_path: Path) -> None:
    from mergecraft.review_policy.base_inputs import resolve_operator_inputs

    run_root = _run_root(tmp_path)
    scm = _Scm(files={"learnings.md": _file_payload("BASE_NOTE\n")})
    dest = _dest(tmp_path)

    inputs = await resolve_operator_inputs(
        _as_scm(scm),
        "acme",
        "demo",
        event=_pr_event(base_sha=None),
        operator_owned=False,
        run_start_root=run_root,
        dest=dest,
    )

    assert inputs.source == "unavailable"
    assert inputs.detail
    assert [inputs.files[name].text for name in INPUT_FILES] == [""] * len(INPUT_FILES)
    assert [_read_dest(dest, name) for name in INPUT_FILES] == [""] * len(INPUT_FILES)
    assert scm.calls == []


@_RED
async def test_operator_owned_reads_run_start_tree(tmp_path: Path) -> None:
    from mergecraft.review_policy.base_inputs import resolve_operator_inputs

    run_root = _run_root(tmp_path)
    scm = _Scm(error=AssertionError("an operator-owned run must not read the base"))
    dest = _dest(tmp_path)

    inputs = await resolve_operator_inputs(
        _as_scm(scm),
        "acme",
        "demo",
        event=_pr_event(),
        operator_owned=True,
        run_start_root=run_root,
        dest=dest,
    )

    assert inputs.source == "base_snapshot"
    assert inputs.files["learnings.md"].text == f"{HEAD_TEXT} in learnings.md\n"
    assert _read_dest(dest, "learnings.md") == f"{HEAD_TEXT} in learnings.md\n"
    assert scm.calls == []


@_RED
async def test_non_pr_event_reads_run_start_tree(tmp_path: Path) -> None:
    from mergecraft.review_policy.base_inputs import resolve_operator_inputs

    run_root = _run_root(tmp_path)
    scm = _Scm(error=AssertionError("a non-PR event must not read the base"))
    dest = _dest(tmp_path)

    inputs = await resolve_operator_inputs(
        _as_scm(scm),
        "acme",
        "demo",
        event={"push": {"ref": "refs/heads/main"}},
        operator_owned=False,
        run_start_root=run_root,
        dest=dest,
    )

    assert inputs.source == "run_start_snapshot"
    assert _read_dest(dest, "learnings.md") == f"{HEAD_TEXT} in learnings.md\n"
    assert scm.calls == []


@_RED
@pytest.mark.parametrize("name", INPUT_FILES)
async def test_all_five_files_follow_the_rule(tmp_path: Path, name: str) -> None:
    from mergecraft.review_policy.base_inputs import resolve_operator_inputs

    run_root = _run_root(tmp_path)
    scm = _Scm(files={name: _file_payload(f"BASE {name}\n")})
    dest = _dest(tmp_path)

    await resolve_operator_inputs(
        _as_scm(scm),
        "acme",
        "demo",
        event=_pr_event(),
        operator_owned=False,
        run_start_root=run_root,
        dest=dest,
    )

    assert _read_dest(dest, name) == f"BASE {name}\n"


async def test_base_config_reader_unchanged() -> None:
    from mergecraft.review_policy.ignore_paths import _read_base_repo_settings

    settings, source, detail = await _read_base_repo_settings(
        _as_scm(_Scm(error=_status_error(404))), "acme", "demo", BASE_SHA
    )
    assert settings is not None
    assert source == "base_sha"
    assert detail
    assert "config.yaml" in detail

    settings, source, detail = await _read_base_repo_settings(
        _as_scm(_Scm(error=_status_error(500))), "acme", "demo", BASE_SHA
    )
    assert settings is None
    assert source == "defaults"
    assert detail
