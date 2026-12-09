"""The browser modules run under ``node --test`` (K-UI 3)."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
JS_TESTS = REPO / "tests" / "friend" / "js"


def _run(*names: str) -> None:
    node = shutil.which("node")
    assert node is not None, "node 20 or newer is required to test the browser modules"
    files = [str(JS_TESTS / name) for name in names]
    result = subprocess.run(
        [node, "--test", *files],
        cwd=REPO,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_friend_modules_under_node() -> None:
    _run(
        "app.test.js",
        "pipeline.test.js",
        "pipeline-reload.test.js",
        "token.test.js",
        "inspector.test.js",
    )


def test_repos_module_under_node() -> None:
    _run("repos.test.js")


def test_store_module_under_node() -> None:
    _run("store.test.js")


def test_graph_module_under_node() -> None:
    _run("graph.test.js")


def test_diff_module_under_node() -> None:
    _run("diff.test.js")


def test_doc_module_under_node() -> None:
    _run("doc.test.js")


def test_forms_and_stages_modules_under_node() -> None:
    _run("forms.test.js")


def test_stream_module_under_node() -> None:
    _run("stream.test.js")


def test_credentials_module_under_node() -> None:
    _run("credentials.test.js")


def test_library_module_under_node() -> None:
    _run("library.test.js")


def test_save_library_page_under_node() -> None:
    _run("save-library.test.js")


def test_laptop_requests_under_node() -> None:
    _run("app-requests.test.js")


def test_fake_host_under_node() -> None:
    _run("fake-host.test.js")


@pytest.mark.xfail(reason="green after W2", strict=True)
def test_transport_module_under_node() -> None:
    _run("transport.test.js")


@pytest.mark.xfail(reason="green after W2", strict=True)
def test_router_module_under_node() -> None:
    _run("router.test.js")


@pytest.mark.xfail(reason="green after W2", strict=True)
def test_bridge_module_under_node() -> None:
    _run("bridge.test.js")


@pytest.mark.xfail(reason="green after W2", strict=True)
def test_hosted_start_under_node() -> None:
    _run("hosted-start.test.js")


@pytest.mark.xfail(reason="green after W3", strict=True)
def test_hosted_model_under_node() -> None:
    _run("hosted-model.test.js")


@pytest.mark.xfail(reason="green after W3", strict=True)
def test_graph_origins_under_node() -> None:
    _run("graph-origins.test.js")


@pytest.mark.xfail(reason="green after W3", strict=True)
def test_forms_locked_under_node() -> None:
    _run("forms-locked.test.js")


@pytest.mark.xfail(reason="green after W3", strict=True)
def test_my_ci_panel_under_node() -> None:
    _run("my-ci-panel.test.js")


@pytest.mark.xfail(reason="green after W3", strict=True)
def test_hosted_pipeline_under_node() -> None:
    _run("hosted-pipeline.test.js")


@pytest.mark.xfail(reason="green after W4", strict=True)
def test_hosted_save_under_node() -> None:
    _run("hosted-save.test.js")
