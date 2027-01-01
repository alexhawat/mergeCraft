"""Opt-in Chromium tests. The extras job installs the browser and names this file."""

from __future__ import annotations

import importlib
import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest
import yaml
from tests.friend.conftest import (
    CONFIG_YAML,
    PORT,
    REGISTERED_CONFIG_YAML,
    TOKEN,
    WORKFLOW_YAML,
    build_client,
    build_state,
    write_config,
)
from tests.friend.test_save_atomicity import WIRE_CONFIG, WIRE_WORKFLOW

from mergecraft.config.io import load_config_dict
from mergecraft.friend.library import load as load_entry

ORIGIN = f"http://127.0.0.1:{PORT}"
SAVE = "Write to local clone"


@pytest.fixture(scope="module")
def browser() -> Iterator[Any]:
    with importlib.import_module("playwright.sync_api").sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=os.environ.get("FRIEND_TEST_CHROMIUM"))
        yield browser
        browser.close()


@pytest.fixture
def context(browser: Any, request: pytest.FixtureRequest) -> Iterator[Any]:
    session = browser.new_context(has_touch=getattr(request, "param", False))
    session.set_default_timeout(6000)
    errors: list[str] = []
    expected: list[tuple[str, int]] = []

    def console(message: Any) -> None:
        if message.type != "error":
            return
        for url, status in expected:
            if message.location["url"] == url and message.text.startswith(
                f"Failed to load resource: the server responded with a status of {status} "
            ):
                expected.remove((url, status))
                return
        errors.append(f"{message.location['url']}: {message.text}")

    session.on("console", console)
    session.on("weberror", lambda error: errors.append(str(error.error)))
    session.on(
        "response", lambda response: errors.append(response.url) if response.status >= 500 else None
    )
    session.expect_refusal = lambda path, status: expected.append((ORIGIN + path, status))
    yield session
    session.close()
    assert errors == []


@pytest.fixture
def editor(context: Any, friend_repo: Path) -> Iterator[Any]:
    """Route all browser requests through the real loopback ASGI app in-process."""
    config = write_config(friend_repo, REGISTERED_CONFIG_YAML)
    library = friend_repo / "library"
    state = build_state(friend_repo, library_dir=library)
    with build_client(state) as client:

        def serve(route: Any) -> None:
            request = route.request
            assert request.url.startswith(ORIGIN + "/")
            response = client.request(
                request.method,
                request.url,
                headers=request.headers,
                content=request.post_data_buffer,
            )
            route.fulfill(
                status=response.status_code, headers=dict(response.headers), body=response.content
            )

        context.route("**/*", serve)

        def new_tab() -> Any:
            page = context.new_page()
            page.goto(f"{ORIGIN}/#token={TOKEN}#/pipeline/local")
            page.get_by_text("reviewer3", exact=True).first.wait_for()
            return page

        yield new_tab, config
    assert list(friend_repo.parent.iterdir()) == [friend_repo]


def rename(page: Any, name: str) -> None:
    page.get_by_text("reviewer3", exact=True).first.click()
    page.get_by_label("New agent name").fill(name)
    page.get_by_role("button", name="Rename", exact=True).click()


def review(page: Any, name: str) -> None:
    rename(page, name)
    page.get_by_text(name, exact=True).first.wait_for()
    page.get_by_text("Review and save", exact=True).click()
    page.get_by_role("button", name=SAVE).wait_for()
    assert name in page.locator(".save-diff").inner_text()


def save(page: Any, status: int = 200) -> None:
    if status != 200:
        page.context.expect_refusal("/api/workspaces/local/save", status)
    with page.expect_response("**/local/save") as result:
        page.get_by_role("button", name=SAVE).click()
    assert result.value.status == status, result.value.text()
    message = {200: "Written to the local clone", 409: "The files changed on disk"}[status]
    page.get_by_text(message).wait_for()


@pytest.mark.parametrize("wired", [False, True])
def test_graph_and_workflow(editor: Any, wired: bool) -> None:
    tab, config = editor
    config.write_text(
        WIRE_CONFIG.replace(
            "  verifier:",
            "  reviewer3: {role: reviewer, modelChain: [deepseek/deepseek-chat]}\n  verifier:",
        )
    )
    workflow = config.parents[1] / ".github/workflows/mergecraft.yml"
    workflow.write_text(WIRE_WORKFLOW)
    page = tab()
    page.context.expect_refusal("/api/workspaces/local/pipeline/edit", 422)
    rename(page, "reviewer2")
    page.get_by_text("agent 'reviewer2' already exists").wait_for()
    review(page, "security")
    checkbox = page.get_by_label("Wire the workflow")
    if checkbox.is_checked() != wired:
        with page.expect_response("**/pipeline/preview"):
            checkbox.set_checked(wired)
    save(page)
    assert "security" in load_config_dict(config)["agents"]
    assert ("LLM_PROVIDER_2" in workflow.read_text()) is wired
    assert (workflow.read_text() != WIRE_WORKFLOW) is wired


@pytest.mark.parametrize("wired", [False, True])
def test_save_refuses_link_after_preview(editor: Any, wired: bool) -> None:
    tab, config = editor
    page = tab()
    # Keep the graph's debounced preview pending until after navigation.
    page.clock.install(time="2026-01-01T00:00:00Z")
    page.clock.pause_at("2026-01-01T00:01:00Z")
    review(page, "security")
    checkbox = page.get_by_label("Wire the workflow")
    if checkbox.is_checked() != wired:
        with page.expect_response("**/pipeline/preview"):
            checkbox.set_checked(wired)
    workflow = config.parents[1] / ".github/workflows/mergecraft.yml"
    outside = config.parents[2] / "outside"
    outside.write_bytes(workflow.read_bytes())
    try:
        workflow.unlink()
        workflow.symlink_to(outside)
        after_navigation = []
        page.on("request", lambda request: after_navigation.append(request.url))
        page.clock.fast_forward(500)
        page.context.expect_refusal("/api/workspaces/local/save", 409)
        with page.expect_response("**/local/save") as result:
            page.get_by_role("button", name=SAVE).click()
        assert result.value.status == 409
        # Response headers can arrive before the save handler has rendered the error.
        page.locator("section > .error").filter(has_text="mergecraft.yml").wait_for()
        assert ORIGIN + "/api/workspaces/local/save" in after_navigation
        assert ORIGIN + "/api/workspaces/local/pipeline/preview" not in after_navigation
        assert "mergecraft.yml" in page.locator("section > .error").inner_text()
        assert "security" in page.locator(".save-diff").inner_text()
        assert outside.read_text() == WORKFLOW_YAML
        assert config.read_text() == REGISTERED_CONFIG_YAML
    finally:
        outside.unlink()


def test_library(editor: Any) -> None:
    tab, config = editor
    page = tab()
    review(page, "security")
    page.get_by_text("Save to library", exact=True).first.click()
    field = page.get_by_label("Saved pipeline name")
    field.fill("../escape")
    button = page.get_by_role("button", name="Save to library")
    assert button.is_disabled()
    field.fill("team")
    button.click()
    page.get_by_text("Saved to your library.").wait_for()
    saved = load_entry("team", directory=config.parents[1] / "library")
    assert "security" in saved["agents"]
    assert config.read_text() == REGISTERED_CONFIG_YAML


def test_two_tabs_and_second_change(editor: Any) -> None:
    tab, config = editor
    first, second = tab(), tab()
    review(first, "first")
    review(second, "second")
    save(first)
    save(second, 409)
    assert "first" in load_config_dict(config)["agents"]
    assert second.get_by_text("Review latest files").count() == 1
    second.get_by_text("Review latest files").click()
    second.get_by_text("Use my draft").click()
    changed = config.read_text() + "# external change\n"
    config.write_text(changed)
    save(second, 409)
    assert config.read_text() == changed


def test_recover_after_delete(editor: Any) -> None:
    tab, config = editor
    page = tab()
    review(page, "security")
    config.unlink()
    page.get_by_role("link", name="Pipeline").click()
    page.get_by_role("heading", name="Pipeline", exact=True).wait_for()
    assert page.get_by_text("Recover draft").count() == 1
    assert page.get_by_text("security", exact=True).count() == 0
    page.get_by_text("Recover draft").click()
    page.get_by_text("security", exact=True).first.wait_for()
    page.get_by_text("Review and save", exact=True).click()
    save(page, 409)
    assert not config.exists()
    page.get_by_text("Review latest files").click()
    page.get_by_text("Use my draft").click()
    save(page)
    assert "security" in load_config_dict(config)["agents"]


@pytest.fixture
def hosted(context: Any, friend_repo: Path, request: pytest.FixtureRequest) -> Iterator[Any]:
    """Stand in for the embedding host. Use real framing, module loads and compute routes."""
    import json

    from fastapi.testclient import TestClient
    from tests.friend.support_my_ci import answer

    from mergecraft.friend.hosted.server import HostedSettings, create_hosted_app

    origin = "https://editor.example"
    settings = HostedSettings(TOKEN, ORIGIN, friend_repo / "socket", friend_repo / "token")
    fixture = (
        Path(__file__).parents[1] / "hosted/contract/compute/view-two-my-ci-reviewers.request.json"
    )
    view = json.loads(fixture.read_text())["body"]
    mode = getattr(request, "param", "")
    workspace = json.loads((fixture.parents[1] / "workspace.json").read_text())
    loaded = answer("repo")["body"]
    if mode in {"base", "fallback", "no-catalog"}:
        view["pipeline"] = view["pipeline"][:1] if mode == "fallback" else []
    if mode == "long":
        loaded["secretNames"] = view["effective"]["secretNames"] = []
        for chain in view["pipeline"]:
            chain[0]["model"] = "openai/" + "long-model-" * 8
    if mode == "graph":
        view["pipeline"] = [
            {
                "name": name,
                "label": chain[0]["label"],
                "chain": chain,
                "after": None,
                "required": True,
                "lens": None,
                "timeoutSeconds": None,
            }
            for name, chain in zip(("reviewer", "reviewer-2"), view["pipeline"], strict=True)
        ]
    loaded = {k: loaded[k] for k in ("secretNames", "revision", "base")}
    loaded.update(
        baseText=(friend_repo / ".mergecraft/config.yaml").read_text(),
        pipeline=view["pipeline"],
        settings=view["settings"],
    )
    if mode == "no-catalog":
        loaded["baseText"] = REGISTERED_CONFIG_YAML
    if mode == "mixed-presets":
        loaded["baseText"] += """
analyzers:
  enabled: false
  overrides:
    actionlint:
      enabled: false
      ignore: [example.yml]
    bandit:
      enabled: true
    external:
      enabled: true
"""
    with TestClient(
        create_hosted_app(settings), headers={"Authorization": "Bearer " + TOKEN}
    ) as client:

        def serve(route: Any) -> None:
            url = route.request.url
            if url == ORIGIN + "/":
                route.fulfill(
                    content_type="text/html",
                    body="""<script>
                window.messages=[];
                window.addEventListener("message",async event=>{
                    const frame=document.querySelector("iframe");
                    if(event.source!==frame.contentWindow || event.origin!=="null") return;
                    const {id,type,payload}=event.data;
                    if (type==="workspace" && (!messages.some(m=>m.type==="ready") ||
                        !Number.isSafeInteger(id) || id<1)) return;
                    messages.push({type,payload});
                    const result=await host(type,payload);
                    if (window.holdPreview && type==="preview" && payload.pull===7) {
                        await new Promise(resolve=>{window.releasePreview=resolve;});
                    }
                    if (window.holdView && type==="compute" && payload.name==="view") {
                        window.holdView=false;
                        await new Promise(resolve=>{window.resumeView=resolve;});
                    }
                    event.source.postMessage({friend:1,id,...result},"*");
                });
                </script><button>Search repositories</button><br><iframe sandbox="allow-scripts" width="1160" height="780"
                    src="https://editor.example/hosted.html"></iframe>""",
                )
                return
            assert url.startswith(origin + "/")
            response = client.get(urlsplit(url).path)
            route.fulfill(
                status=response.status_code, headers=dict(response.headers), body=response.content
            )

        catalogs = []

        def host(kind: str, payload: dict[str, Any]) -> dict[str, Any]:
            reply: Any = {}
            if kind == "ready":
                reply = {
                    "contract": 2,
                    "readOnly": mode == "readonly-presets",
                    "repo": "o/r",
                    "theme": "dark" if mode == "preview-dark" else "light",
                }
            elif kind == "workspace":
                if mode == "legacy":
                    return {"ok": False, "error": workspace["refusal"]["error"]}
                if payload not in [item["payload"] for item in workspace["requests"]]:
                    raise ValueError("Invalid workspace action")
                reply = workspace["success"]["payload"]
            elif kind == "load":
                reply = loaded
                if mode == "moved" and catalogs:
                    reply = {**loaded, "revision": "new-version"}
            elif kind == "effective":
                reply = view["effective"]
                agents = {}
                for i, item in enumerate(payload["pipeline"]):
                    if isinstance(item, list):
                        name = "reviewer" if i == 0 else f"reviewer-{i + 1}"
                        chain = item
                    else:
                        name = item["name"]
                        chain = item["chain"]
                    agents[name] = {
                        "role": "reviewer",
                        "modelChain": [slot["model"] for slot in chain],
                    }
                    if mode == "graph" and isinstance(item, dict) and item.get("after"):
                        agents[name]["after"] = item["after"]
                reply["origins"]["agents"] = {name: "my-ci" for name in agents}
                if mode in {"preview-light", "preview-dark"}:
                    reply["blockers"] = [
                        {
                            "code": "missing-credential",
                            "agent": "reviewer-2",
                            "slot": 1,
                            "message": "Missing review credential TEAM_B_API_KEY",
                        }
                    ]
                if mode in {"long", "preview-light", "preview-dark"}:
                    agents["verifier"] = {"role": "verifier", "modelChain": ["openai/gpt-5"]}
                    reply["origins"]["agents"]["verifier"] = "base"
                reply["config"]["agents"] = agents
                base = yaml.safe_load(payload["baseText"])
                if mode in {"base", "fallback", "no-catalog"} and not payload["pipeline"]:
                    reply["config"] = base
                    reply["origins"]["agents"] = dict.fromkeys(base["agents"], "base")
                reply["config"].pop("analyzers", None)
                if "analyzers" in base:
                    reply["config"]["analyzers"] = base["analyzers"]
            elif kind == "compute":
                path = payload["name"].replace("stage-", "stages/")
                if mode == "no-catalog" and path == "catalog":
                    return {"ok": False, "error": workspace["refusal"]["error"]}
                if mode == "reject-preset" and path == "edit":
                    payload["body"]["operations"][-1]["path"] = "unknown.stage"
                response = client.post("/api/hosted/" + path, json=payload["body"])
                if mode in {"reject-preset", "no-catalog"} and path == "edit" and response.is_error:
                    return {"ok": False, "error": response.json()["error"]}
                if path == "stages/parse" and response.status_code == 422:
                    return {"ok": False, "error": response.json()["error"]}
                response.raise_for_status()
                reply = response.json()
                if mode == "old-guidance" and path == "stages/schema":
                    rows = reply["schema"]["properties"]["analyzers"]["x-analyzers"]
                    rows[0].pop("purpose", None)
                    rows[0]["example"] = "error → Major"
                if mode == "translated" and path == "catalog":
                    reply["lenses"] = [
                        {"id": "future", "title": "陌生" * 100},
                        {
                            "id": "sample",
                            "title": "Sample",
                            "purpose": "<b>説明</b>" * 80,
                            "example": "Beispiel",
                        },
                    ]
                if mode in {"registration", "moved"} and path == "catalog":
                    catalogs.append(path)
                    if len(catalogs) > 1:
                        reply["providers"].append(
                            {"label": "studio", "harness": "opencode", "models": ["studio/Mixed-2"]}
                        )
            elif kind == "set-key":
                reply = {"stored": False}
            elif kind == "preview":
                if mode in {"preview-light", "preview-dark"}:
                    skip = {"code": "skip-paths-undetermined", "message": "Awaiting changed paths"}
                    if payload["pull"] == 7:
                        skip = {"code": "review-off", "message": "Stale PR result"}
                    return {
                        "ok": True,
                        "payload": {
                            "pulls": [
                                {
                                    "number": n,
                                    "title": f"Change {n}",
                                    "author": "team",
                                    "labels": [],
                                }
                                for n in (7, 8)
                            ],
                            "skip": skip if payload["pull"] else None,
                            "pull": {"author": "team", "labels": [], "bot": False}
                            if payload["pull"]
                            else None,
                        },
                    }
                if payload["pull"] == 8:
                    return {
                        "ok": False,
                        "error": {"code": "missing", "message": "Pull request closed"},
                    }
                reply = {
                    "pulls": [
                        {"number": 7, "author": "team", "title": "Test", "labels": []},
                        {"number": 8, "title": "Closed", "author": "team", "labels": []},
                    ],
                    "skip": None,
                    "pull": {"author": "team", "labels": [], "bot": False}
                    if payload["pull"]
                    else None,
                }
            return {"ok": True, "payload": reply}

        context.route("**/*", serve)
        page = context.new_page()
        page.expose_function("host", host)
        page.goto(ORIGIN)
        frame = page.frame_locator("iframe")
        frame.get_by_text(
            "Analyzers" if mode in {"readonly-presets", "no-catalog"} else "Templates", exact=True
        ).wait_for()
        yield page, frame
        assert (friend_repo / ".mergecraft/config.yaml").read_text() == CONFIG_YAML
        assert list(friend_repo.parent.iterdir()) == [friend_repo]


def test_guided_template(hosted: Any) -> None:
    page, frame = hosted
    frame.get_by_text("Templates").click()
    frame.get_by_label("Starter template").select_option("single-reviewer")
    button = frame.get_by_role("button", name="Apply template")
    credential = frame.get_by_label("Credential for Primary")
    credential.fill("bad")
    credential.press("Tab")
    assert button.is_disabled()
    credential.fill("TEAM_API_KEY")
    credential.press("Tab")
    button.click()
    frame.get_by_text("key missing: TEAM_API_KEY").wait_for()
    assert (
        len(page.evaluate("messages.filter(m=>m.type==='effective').at(-1).payload.pipeline")) == 1
    )


def test_analyzer_search_and_override(hosted: Any) -> None:
    page, frame = hosted
    frame.get_by_text("Analyzers", exact=True).click()
    search = frame.get_by_placeholder("Search analyzers")
    search.fill("missing-analyzer")
    frame.get_by_text("0 shown ·", exact=False).first.wait_for()
    search.fill("bandit")
    frame.get_by_text("bandit · auto · inherited").click()
    frame.get_by_role("button", name="bandit On", exact=True).click()
    page.wait_for_function("messages.filter(m=>m.type==='effective').length===2")
    draft = page.evaluate("messages.filter(m=>m.type==='effective').at(-1).payload.baseText")
    assert yaml.safe_load(draft)["analyzers"]["overrides"]["bandit"]["enabled"] is True


def test_picker_and_preview(hosted: Any) -> None:
    page, frame = hosted
    frame.get_by_text("reviewer", exact=True).first.click()
    manual = frame.get_by_label("Other model", exact=True).first
    manual.fill("invalid")
    manual.press("Tab")
    frame.get_by_text("Enter a provider/model ID of at most 180 characters.").first.wait_for()
    frame.get_by_label("Find provider or model").first.fill("gpt-mini")
    frame.locator(".model-picker").first.get_by_label("Model", exact=True).select_option(
        "openai/gpt-mini"
    )
    frame.get_by_text("Primary openai/gpt-mini").first.wait_for()
    frame.get_by_text("Review and save", exact=True).click()
    select = frame.get_by_label("Pull request", exact=True)
    select.select_option("7")
    results = frame.locator(".preview-results")
    results.get_by_text("reviewer · Primary openai/gpt-mini", exact=False).wait_for()
    assert "openai/gpt-5" not in results.inner_text()
    select.select_option("8")
    results.get_by_text("Preview unavailable. Pull request closed").wait_for()
    assert results.locator(".plan-levels").count() == 0
    assert "gpt-mini" in page.evaluate(
        "JSON.stringify(messages.filter(m=>m.type==='preview').at(-1).payload.pipeline)"
    )


def test_clean_return(hosted: Any) -> None:
    _, frame = hosted
    review_link = frame.get_by_role("link", name="Review and save")
    review_link.click()
    frame.get_by_role("button", name="Back to editor").click()
    assert review_link.evaluate("link => link === document.activeElement")


@pytest.mark.parametrize("traverse", [False, True])
def test_review_return_keeps_chain(hosted: Any, traverse: bool) -> None:
    page, frame = hosted
    frame.locator('[data-node="reviewer-2"]').click()
    models = frame.locator('.slot-row select[aria-label="Model"]')
    original = ["anthropic/claude-sonnet", "anthropic/claude-haiku"]

    def order() -> list[str]:
        models.first.wait_for()
        return models.evaluate_all("fields => fields.map(field => field.value)")

    assert order() == original
    frame.locator('.slot-row[data-slot="1"]').get_by_role(
        "button", name="Move up", exact=True
    ).click()
    frame.get_by_text("Primary anthropic/claude-haiku").first.wait_for()
    assert order() == original[::-1]
    pane = frame.locator(".inspector-pane")
    scroll = pane.evaluate("el => el.scrollTop = 100")
    review_link = frame.get_by_role("link", name="Review and save")
    review_link.evaluate("el => window.originalDocument = document")
    review_link.click()
    heading = frame.get_by_role("heading", name="Review and save")
    heading.wait_for()

    def traverse_history() -> None:
        length = page.evaluate("history.length")

        # Playwright page.go_back waits for a main-frame navigation. Traverse
        # the same joint history and wait for the child view instead.
        def round_trip() -> None:
            page.evaluate("history.back()")
            assert order() == original[::-1]
            page.evaluate("history.forward()")
            heading.wait_for()

        round_trip()
        round_trip()
        assert page.evaluate("history.length") == length
        assert heading.evaluate("() => history.state?.route") == "save"
        frame.get_by_role("button", name="Back to editor").click()
        review_link.wait_for()
        assert page.evaluate("history.length") == length
        assert review_link.evaluate("() => history.state?.route") == "pipeline"

    if traverse:
        traverse_history()
    else:
        frame.get_by_role("button", name="Back to editor").click()
    assert order() == original[::-1]
    assert pane.evaluate("el => el.scrollTop") == scroll
    assert review_link.evaluate(
        "el => document === window.originalDocument && el === document.activeElement"
    )
    assert "session ended" not in frame.locator("body").inner_text().lower()
    frame.get_by_text("Undo", exact=True).click()
    frame.get_by_text("Primary anthropic/claude-sonnet").first.wait_for()
    assert order() == original
    assert not page.evaluate("messages.filter(m=>m.type==='dirty').at(-1).payload.dirty")
    types = page.evaluate("messages.map(m=>m.type)")
    assert types.count("ready") == types.count("load") == 1
    assert not {"save-base", "save-my-ci", "try", "set-key"}.intersection(types)


def test_analyzer_net_changes(hosted: Any) -> None:
    page, frame = hosted
    frame.get_by_text("Analyzers", exact=True).click()
    frame.get_by_placeholder("Search analyzers").fill("actionlint")
    library = frame.locator(".analyzer-library")

    def count(n: int) -> None:
        library.get_by_text(f"1 shown · {n} of 70 on.", exact=False).wait_for()

    def dirty() -> bool:
        return page.evaluate("messages.filter(m=>m.type==='dirty').at(-1).payload.dirty")

    count(3)
    library.get_by_text("actionlint · auto · inherited").click()
    library.get_by_role("button", name="actionlint On", exact=True).click()
    count(4)
    assert dirty()
    library.get_by_role("button", name="actionlint Reset").click()
    count(3)
    frame.get_by_role("link", name="Review and save").click()
    frame.get_by_text("Nothing has changed yet.").wait_for()
    assert frame.locator(".base-diff, .save-button").count() == 0
    assert not dirty()
    frame.get_by_role("button", name="Back to editor").click()
    frame.get_by_text("Undo", exact=True).click()
    count(4)
    assert dirty()
    frame.get_by_text("Redo", exact=True).click()
    count(3)
    assert not dirty()
    assert not page.evaluate("messages.some(m=>m.type.startsWith('save-'))")


def test_unregistered_model_stays_unresolved(hosted: Any) -> None:
    page, frame = hosted
    frame.locator('[data-node="reviewer"]').click()
    field = frame.get_by_label("Other model", exact=True).first
    field.fill("unregistered/my-model")
    field.press("Tab")
    message = "Register provider unregistered in the trusted base configuration first."
    frame.locator(".model-picker").get_by_text(message).wait_for()
    assert message in frame.locator(".issues").inner_text()
    assert page.evaluate("messages.filter(m=>m.type==='dirty').at(-1).payload.dirty")
    frame.get_by_role("link", name="Review and save").click()
    frame.get_by_role("heading", name="Review and save").wait_for()
    assert "Nothing has changed yet." not in frame.locator("body").inner_text()
    frame.get_by_role("button", name="Back to editor").click()
    assert field.input_value() == "unregistered/my-model"
    field.fill("openai/gpt-5")
    field.press("Tab")
    page.wait_for_function("messages.filter(m=>m.type==='dirty').at(-1).payload.dirty===false")
    assert message not in frame.locator("body").inner_text()


def test_rejected_setting_in_issues(hosted: Any) -> None:
    page, frame = hosted
    frame.locator('[data-node="my-ci"]').click()
    field = frame.locator('[data-field="timeoutSeconds"]')
    timeout = field.locator("input")
    timeout.fill("3000")
    timeout.press("Tab")
    page.wait_for_function(
        "messages.filter(m=>m.type==='effective').at(-1).payload.settings.timeoutSeconds===3000"
    )
    frame.get_by_text("3000 s", exact=False).first.wait_for()
    timeout.fill("3060")
    timeout.press("Tab")
    field.locator('[aria-invalid="true"]').wait_for()
    assert timeout.input_value() == "3060"
    assert "The draft keeps 3000." in field.inner_text()
    assert "The draft keeps 3000." in frame.locator(".issues").inner_text()
    assert (
        page.evaluate(
            "messages.filter(m=>m.type==='effective').at(-1).payload.settings.timeoutSeconds"
        )
        == 3000
    )
    frame.get_by_role("link", name="Review and save").click()
    assert frame.get_by_role("button", name="Save in my-ci").is_disabled()
    frame.get_by_role("button", name="Review unresolved my-ci settings", exact=True).click()
    assert timeout.input_value() == "3060"
    timeout.fill("600")
    timeout.press("Tab")
    page.wait_for_function("messages.filter(m=>m.type==='dirty').at(-1).payload.dirty===false")
    assert "The draft keeps" not in frame.locator("body").inner_text()


def _fits_frame(frame: Any) -> None:
    assert frame.locator("html").evaluate("""root => {
        const field = document.activeElement.getBoundingClientRect();
        return root.scrollWidth <= root.clientWidth + 1 &&
            field.left >= -1 && field.right <= innerWidth + 1 &&
            field.top >= -1 && field.bottom <= innerHeight + 1 &&
            [...document.querySelectorAll('.toolbar, .graph-tools, .inspector-pane, .catalog-tools, .slot-row')]
                .every(el => el.scrollWidth <= el.clientWidth + 1);
    }""")


@pytest.mark.parametrize("width", [286, 474, 844])
@pytest.mark.parametrize("zoom", [1, 2])
def test_hosted_reflow(hosted: Any, width: int, zoom: int) -> None:
    page, frame = hosted
    page.set_default_timeout(4000)
    page.set_viewport_size({"width": {286: 320, 474: 768, 844: 1280}[width], "height": 740})
    page.locator("iframe").evaluate("(el,w)=>{el.width=w; el.height=690}", width)
    page.evaluate("""() => document.querySelector("iframe").contentWindow.postMessage(
        {friend:1, type:"theme", payload:{theme:"dark"}}, "*")""")
    frame.locator("html.theme-dark").wait_for()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    frame.locator("html").evaluate("(el,z)=>el.style.zoom=z", zoom)
    frame.get_by_text("Add lens", exact=True).click()
    frame.get_by_label("Search lenses").fill("security")
    _fits_frame(frame)
    frame.get_by_text("+ Reviewer", exact=True).click()
    frame.get_by_text("Add reviewer", exact=True).focus()
    _fits_frame(frame)
    card = frame.locator('[data-node="reviewer-2"]')
    card.click()
    assert frame.locator(".inspector-pane").evaluate(
        "el=>el.matches(':modal')===(el.parentElement.clientWidth<=760)"
    )
    field = frame.locator('.slot-row[data-slot="1"]').get_by_label("Other model", exact=True)
    field.fill("invalid")
    field.press("Tab")
    frame.get_by_text("Enter a provider/model ID of at most 180 characters.").first.wait_for()
    field.focus()
    _fits_frame(frame)
    frame.get_by_text("Back to graph", exact=True).click()
    assert card.evaluate("el=>el===document.activeElement")
    frame.get_by_role("link", name="Review and save").click()
    frame.get_by_role("button", name="Back to editor").focus()
    _fits_frame(frame)


@pytest.mark.parametrize("context", [True], indirect=True)
@pytest.mark.parametrize("hosted", ["long"], indirect=True)
def test_graph_bounds(hosted: Any) -> None:
    page, frame = hosted
    page.set_default_timeout(5000)
    page.emulate_media(reduced_motion="reduce")
    frame.locator(".graph-tool-fit").tap()
    frame.locator('[data-node="verifier"]').wait_for()
    frame.locator('[data-node="publish"]').wait_for()
    frame.locator('[data-node="verdict"]').wait_for()
    assert frame.locator(".graph-tools").evaluate("""tools => {
        const rect = tools.getBoundingClientRect();
        return [...document.querySelectorAll('.graph-node')].every(node => {
            const box = node.getBoundingClientRect();
            return (box.top >= rect.bottom || box.bottom <= rect.top) &&
                parseFloat(getComputedStyle(node).fontSize)*box.width/node.offsetWidth >= 10;
        });
    }""")
    assert frame.locator(".graph-viewport").evaluate("""pane =>
        [pane.scrollWidth - pane.clientWidth, pane.scrollHeight - pane.clientHeight]
    """) == [0, 0]
    frame.locator(".graph-tool-reset").click()
    warning = frame.locator(".graph-node .node-line").filter(has_text="key missing")
    assert warning.count() >= 2
    assert warning.evaluate_all("""lines => lines.every(line => {
        line.scrollIntoView({block:"center",inline:"center"});
        const box = line.getBoundingClientRect();
        const pane = line.closest('.graph-viewport').getBoundingClientRect();
        return box.width > 0 && box.height > 0 && box.top >= pane.top &&
            box.bottom <= pane.bottom && box.left >= pane.left && box.right <= pane.right;
    })""")
    assert frame.locator(".graph-edges").evaluate("""svg => {
        const paths = [...svg.querySelectorAll('path[data-edge]')];
        return paths.length && paths.every(path => {
            const id = path.dataset.edge.split('|')[1];
            const box = document.querySelector('[data-node="'+id+'"]').getBoundingClientRect();
            const p = path.getPointAtLength(path.getTotalLength()).matrixTransform(path.getScreenCTM());
            return p.x >= box.left-2 && p.x <= box.right+2 &&
                p.y >= box.top-2 && p.y <= box.bottom+2 &&
                Math.min(Math.abs(p.x-box.left), Math.abs(p.x-box.right),
                         Math.abs(p.y-box.top)) < 2;
        });
    }""")
    frame.locator('[data-node="reviewer-2"]').click()
    field = frame.get_by_label("Other model", exact=True).first
    field.fill("openai/draft")
    page.locator("iframe").evaluate("el=>{el.width=474; el.height=920}")
    frame.locator(".inspector-pane:modal").wait_for()
    assert field.input_value() == "openai/draft"
    assert field.evaluate("el=>el===document.activeElement")
    page.locator("iframe").evaluate("el=>{el.width=1160; el.height=740}")
    frame.locator(".inspector-pane:not(:modal)").wait_for()
    assert field.input_value() == "openai/draft"
    assert field.evaluate("el=>el===document.activeElement")
    page.locator("iframe").evaluate("el=>{el.width=474; el.height=920}")
    frame.locator(".inspector-pane:modal").wait_for()
    assert not page.evaluate("messages.some(m=>m.type==='dirty' && m.payload.dirty)")
    field.press("Escape")
    frame.get_by_text("Primary openai/draft", exact=True).wait_for()
    assert frame.locator('[data-node="reviewer-2"]').evaluate("el=>el===document.activeElement")


def _exercise_workspace(hosted: Any) -> None:
    page, frame = hosted
    page.set_default_timeout(4000)
    expand = frame.get_by_text("Expand graph", exact=True)
    expand.press("Control+k")
    page.wait_for_function("messages.some(m=>m.type==='workspace')")
    expand.click()
    frame.locator(".graph-full").wait_for()
    page.keyboard.press("Escape")
    assert expand.evaluate("el=>el===document.activeElement")


@pytest.mark.parametrize("hosted", ["legacy"], indirect=True)
def test_workspace_legacy(hosted: Any) -> None:
    page, frame = hosted
    _exercise_workspace(hosted)
    frame.get_by_text("Search repositories outside the editor", exact=False).wait_for()
    page.get_by_text("Search repositories", exact=True).wait_for()


def test_workspace(hosted: Any) -> None:
    page, frame = hosted
    _exercise_workspace(hosted)
    page.wait_for_function("messages.filter(m=>m.type==='workspace').length===3")
    assert page.evaluate("messages.filter(m=>m.type==='workspace').map(m=>m.payload)") == [
        {"action": "search"},
        {"action": "expand"},
        {"action": "restore"},
    ]
    frame.get_by_text("Expand graph", exact=True).press("Meta+k")
    page.wait_for_function("messages.filter(m=>m.type==='workspace').length===4")
    assert page.evaluate("messages.filter(m=>m.type==='workspace').at(-1).payload") == {
        "action": "search"
    }


def _check_guidance(frame: Any) -> None:
    missing = frame.locator(".hosted-shell").evaluate("""root =>
        [...root.querySelectorAll('button, a[href], input, select, option, textarea, summary')]
        .filter(el => !el.closest('.control-help, .field-help') &&
            !(el.dataset.helpId && (el.getAttribute('aria-description') || el.title)))
        .map(el => el.getAttribute('aria-label') || el.id || el.textContent.slice(0, 60))""")
    assert missing == []


def test_control_inventory(hosted: Any) -> None:
    _, frame = hosted
    frame.get_by_text("Templates", exact=True).click()
    frame.get_by_label("Starter template").select_option("single-reviewer")
    frame.get_by_text("Apply template", exact=True).wait_for()
    _check_guidance(frame)
    frame.get_by_text("Add lens", exact=True).click()
    assert frame.locator('[aria-label="New lens agent lens"] option').count() == 21
    _check_guidance(frame)
    frame.get_by_text("+ Reviewer", exact=True).click()
    frame.locator('[data-node="reviewer-2"]').click()
    frame.locator(".slot-row").first.wait_for()
    _check_guidance(frame)
    frame.locator('[data-node="my-ci"]').click()
    frame.locator('[data-field="failureThreshold"]').wait_for()
    _check_guidance(frame)
    frame.locator('[data-node="analyzers"]').click()
    frame.get_by_placeholder("Search analyzers").wait_for()
    _check_guidance(frame)
    frame.get_by_role("link", name="Review and save").click()
    frame.get_by_label("Pull request", exact=True).select_option("7")
    frame.locator(".preview-results").wait_for()
    _check_guidance(frame)


@pytest.mark.parametrize("context", [True], indirect=True)
def test_browse_lens_help(hosted: Any) -> None:
    page, frame = hosted
    frame.get_by_text("Add lens", exact=True).click()
    search = frame.get_by_label("Search lenses", exact=True)
    search.focus()
    lens = frame.get_by_label("New lens agent lens", exact=True)
    search.press("Tab")
    page.keyboard.press("Tab")
    assert lens.evaluate("el=>el===document.activeElement")
    hint = frame.locator(".help-hint:visible")
    assert "review" in hint.inner_text().lower()
    about = frame.locator('[data-about="lens"] summary')
    lens.press("Tab")
    assert about.evaluate("el=>el===document.activeElement")
    about.press("Enter")
    security = frame.locator('[data-about="lens"] [data-choice="security"]')
    assert "injection" in security.inner_text()
    assert "tenant" in security.inner_text()
    assert "Runs after" not in security.inner_text()
    about.press("Escape")
    assert about.evaluate("el=>el===document.activeElement")
    assert not security.is_visible()
    about.tap()
    assert security.is_visible()
    about.tap()
    assert lens.input_value() == ""
    assert not page.evaluate("messages.some(m=>m.type==='dirty' && m.payload.dirty)")
    lens.select_option("security")
    selected = frame.locator('[data-selected-help="lens"]')
    assert "injection" in selected.inner_text()
    assert "tenant" in selected.inner_text()
    assert not frame.locator("label details, button details, summary button, button button").count()
    assert not page.evaluate("messages.some(m=>m.type.startsWith('save'))")


@pytest.mark.parametrize("hosted", ["translated"], indirect=True)
def test_unknown_and_translated_help(hosted: Any) -> None:
    page, frame = hosted
    page.locator("iframe").evaluate("el=>el.width=286")
    frame.get_by_text("Add lens", exact=True).click()
    lens = frame.get_by_label("New lens agent lens", exact=True)
    lens.hover()
    frame.locator(".help-hint:visible").wait_for()
    frame.locator('[data-about="lens"] summary').click()
    panel = frame.locator('[data-about="lens"]')
    assert "no description" in panel.inner_text().lower()
    assert "<b>説明</b>" in panel.inner_text()
    assert panel.locator("b").count() == 0
    assert panel.evaluate("el=>el.scrollWidth <= el.clientWidth + 1")
    assert lens.input_value() == ""


def test_workspace_shortcut_guards(hosted: Any) -> None:
    page, frame = hosted
    expand = frame.get_by_text("Expand graph", exact=True)
    consumed = expand.evaluate("""button => {
        const consumed = [];
        function probe(name, target, overrides = {}) {
            target.focus();
            const event = new KeyboardEvent("keydown", {
                key: "k", ctrlKey: true, bubbles: true, cancelable: true, ...overrides
            });
            if (name === "prevented") event.preventDefault();
            target.dispatchEvent(event);
            if (event.defaultPrevented && name !== "prevented") consumed.push(name);
        }
        probe("composition", button, {isComposing: true});
        probe("IME 229", button, {keyCode: 229});
        probe("mixed", button, {metaKey: true});
        probe("alt", button, {altKey: true});
        probe("shift", button, {shiftKey: true});
        probe("plain", button, {ctrlKey: false});
        probe("repeat", button, {repeat: true});
        probe("prevented", button);
        probe("other", button, {key: "x"});
        probe("input", document.querySelector(".graph-tool-find"));
        for (const tag of ["textarea", "select", "div"]) {
            const field = document.createElement(tag);
            if (tag === "div") field.contentEditable = "true";
            document.body.appendChild(field);
            probe(tag, field);
            field.remove();
        }
        return consumed;
    }""")
    # The next workspace action fences earlier postMessages from this frame.
    expand.click()
    page.wait_for_function("messages.some(m=>m.type==='workspace' && m.payload.action==='expand')")
    actions = "messages.filter(m=>m.type==='workspace').map(m=>m.payload.action)"
    assert (consumed, page.evaluate(actions)) == ([], ["expand"])


def test_workspace_escape_guards(hosted: Any) -> None:
    page, frame = hosted
    actions = "messages.filter(m=>m.type==='workspace').map(m=>m.payload.action)"
    frame.get_by_text("Expand graph", exact=True).click()
    frame.get_by_text("Exit expanded graph", exact=True).evaluate("""button => {
        for (const overrides of [{isComposing:true}, {ctrlKey:true}, {shiftKey:true}, {altKey:true},
                                 {metaKey:true}, {repeat:true}, {prevented:true}]) {
            const event = new KeyboardEvent("keydown", {
                key:"Escape", bubbles:true, cancelable:true, ...overrides
            });
            if (overrides.prevented) event.preventDefault();
            button.dispatchEvent(event);
        }
    }""")
    assert frame.locator(".graph-full").count() == 1
    frame.locator(".graph-tool-find").press("Escape")
    assert frame.locator(".graph-full").count() == 1
    frame.get_by_text("Exit expanded graph", exact=True).press("Escape")
    frame.get_by_role("button", name="Search repositories", exact=True).click()
    page.wait_for_function("messages.some(m=>m.type==='workspace' && m.payload.action==='search')")
    assert page.evaluate(actions) == ["expand", "restore", "search"]


def test_provider_discovery(hosted: Any) -> None:
    page, frame = hosted
    page.set_default_timeout(4000)
    frame.locator('[data-node="reviewer-2"]').click()
    row = frame.locator('.slot-row[data-slot="1"]')
    row.wait_for()
    search = row.get_by_label("Search providers", exact=True)
    assert search.count() == 1
    search.fill("openai")
    provider = row.get_by_label("Provider", exact=True)
    provider.select_option("openai")
    search.fill("")
    provider.select_option("")
    model = row.get_by_label("Model", exact=True)
    assert model.input_value() == "anthropic/claude-haiku"
    provider.select_option("*")
    row.get_by_label("Provider label", exact=True).fill("studio")
    row.get_by_label("Harness", exact=True).select_option("opencode")
    row.get_by_label("Model ID", exact=True).fill("Mixed-2")
    assert "studio/Mixed-2" in row.inner_text()
    _check_guidance(frame)
    assert not page.evaluate("messages.some(m=>m.type==='dirty' && m.payload.dirty)")


@pytest.mark.parametrize("hosted", ["registration"], indirect=True)
def test_registration_refresh(hosted: Any) -> None:
    page, frame = hosted
    page.set_default_timeout(4000)
    frame.locator('[data-node="reviewer-2"]').click()
    row = frame.locator('.slot-row[data-slot="1"]')
    row.get_by_label("Provider", exact=True).select_option("*")
    label = row.get_by_label("Provider label", exact=True)
    assert label.count() == 1
    label.fill("studio")
    row.get_by_label("Model ID", exact=True).fill("Mixed-2")
    row.get_by_label("Provider URL", exact=True).fill("https://models.example/v1")
    assert (
        "mergecraft provider add --label studio --harness opencode --url https://models.example/v1"
        in row.inner_text()
    )
    assert "Model registration is experimental." in row.inner_text()
    assert "mergecraft model add Mixed-2 --provider studio" in row.inner_text()
    row.get_by_role("button", name="Refresh catalog").click()
    model = row.get_by_label("Model", exact=True)
    model.locator('option[value="studio/Mixed-2"]').wait_for(state="attached")
    assert model.input_value() == "anthropic/claude-haiku"
    model.select_option("studio/Mixed-2")
    frame.get_by_text("Backup 1 studio/Mixed-2", exact=False).first.wait_for()
    row.get_by_role("button", name="Move up", exact=True).click()
    frame.get_by_text("Primary studio/Mixed-2", exact=False).first.wait_for()
    frame.get_by_text("Undo", exact=True).click()
    frame.get_by_text("Backup 1 studio/Mixed-2", exact=False).first.wait_for()
    assert model.input_value() == "studio/Mixed-2"
    assert not page.evaluate("messages.some(m=>JSON.stringify(m).includes('models.example'))")


def test_credential_refusal_and_cancel(hosted: Any) -> None:
    page, frame = hosted
    page.set_default_timeout(4000)
    frame.get_by_text("+ Reviewer", exact=True).click()
    form = frame.locator(".add-slot").first
    label = form.get_by_label("Label", exact=True)
    model = form.get_by_label("Model", exact=True)
    credential = form.get_by_label("Credential", exact=True)
    label.fill("Audit")
    model.fill("openai/Custom-V1")
    credential.fill("UI_AUDIT_MISSING")
    add = form.get_by_text("Add reviewer", exact=True)
    add.click()
    assert credential.get_attribute("aria-invalid") == "true"
    assert "_API_KEY" in credential.evaluate(
        "el=>document.getElementById(el.getAttribute('aria-describedby')).textContent"
    )
    assert label.input_value() == "Audit"
    assert model.input_value() == "openai/Custom-V1"
    assert credential.input_value() == "UI_AUDIT_MISSING"
    credential.fill("UI_AUDIT_API_KEY")
    add.click()
    frame.locator('[data-node="reviewer-3"]').click()
    slot = frame.locator(".slot-row").first
    slot.get_by_text("key missing: UI_AUDIT_API_KEY", exact=True).wait_for()
    slot.get_by_role("button", name="Set key", exact=True).click()
    page.wait_for_function("messages.some(m=>m.type==='set-key')")
    assert page.evaluate("messages.filter(m=>m.type==='set-key').at(-1).payload") == {
        "name": "UI_AUDIT_API_KEY"
    }
    assert slot.get_by_label("Credential", exact=True).input_value() == "UI_AUDIT_API_KEY"
    assert slot.get_by_label("Model", exact=True).input_value() == "openai/Custom-V1"
    assert "key missing" in slot.inner_text()
    assert not page.evaluate("messages.some(m=>m.type.startsWith('save-'))")


@pytest.mark.parametrize("hosted", ["moved"], indirect=True)
def test_registration_changed_revision(hosted: Any) -> None:
    page, frame = hosted
    page.set_default_timeout(4000)
    frame.locator('[data-node="reviewer"]').click()
    row = frame.locator(".slot-row").first
    row.get_by_label("Provider", exact=True).select_option("*")
    row.get_by_label("Provider label", exact=True).fill("studio")
    row.get_by_label("Model ID", exact=True).fill("Mixed-2")
    url = row.get_by_label("Provider URL", exact=True)
    url.fill("https://models.example/v1?token=forbidden")
    assert row.locator(".registration code").count() == 0
    assert "models.example" not in " ".join(row.locator("code").all_text_contents())
    url.fill("https://models.example/v1")
    row.get_by_role("button", name="Refresh catalog").click()
    row.get_by_text("The repository changed.", exact=False).wait_for()
    assert url.input_value() == "https://models.example/v1"
    assert not page.evaluate("messages.some(m=>JSON.stringify(m).includes('models.example'))")
    assert not page.evaluate("messages.some(m=>m.type==='dirty' && m.payload.dirty)")


def test_credential_edit_stays_local_until_valid(hosted: Any) -> None:
    page, frame = hosted
    page.set_default_timeout(4000)
    frame.locator('[data-node="reviewer"]').click()
    slot = frame.locator(".slot-row").first
    field = slot.get_by_label("Credential", exact=True)
    field.fill("UI_AUDIT_MISSING")
    field.press("Tab")
    assert field.get_attribute("aria-invalid") == "true"
    frame.get_by_role("link", name="Review and save").click()
    frame.get_by_role("button", name="Back to editor").click()
    assert field.input_value() == "UI_AUDIT_MISSING"
    assert not page.evaluate("messages.some(m=>JSON.stringify(m).includes('UI_AUDIT_MISSING'))")
    field.fill("UI_AUDIT_API_KEY")
    field.press("Tab")
    slot.get_by_text("key missing: UI_AUDIT_API_KEY", exact=True).wait_for()
    assert slot.get_by_label("Model", exact=True).input_value() == "openai/gpt-5"


@pytest.mark.parametrize("context", [True], indirect=True)
def test_graph_actions(hosted: Any) -> None:
    page, frame = hosted
    page.set_default_timeout(4000)
    card = frame.locator('[data-node="reviewer"]')
    card.click()
    frame.locator(".reviewer-form").wait_for()
    assert not frame.locator(".inspector-pane").evaluate("el=>el.matches(':modal')")
    card.click(button="right")
    menu = frame.get_by_role("menu")
    menu.wait_for()
    _check_guidance(frame)
    titles = menu.get_by_role("menuitem").all_text_contents()
    page.keyboard.press("Escape")
    assert card.evaluate("el=>el===document.activeElement")
    card.press("Shift+F10")
    assert menu.get_by_role("menuitem").all_text_contents() == titles
    page.keyboard.press("Escape")
    card.dblclick()
    frame.locator(".expanded-editor:modal").wait_for()
    page.keyboard.press("Escape")
    assert card.evaluate("el=>el===document.activeElement")
    frame.locator('[data-actions-for="reviewer"]').tap()
    assert menu.get_by_role("menuitem").all_text_contents() == titles
    menu.get_by_text("Duplicate after", exact=True).tap()
    frame.locator('[data-node="reviewer-3"]').wait_for()
    frame.get_by_text("Undo", exact=True).click()
    frame.locator('[data-node="reviewer-3"]').wait_for(state="detached")
    assert not page.evaluate("messages.filter(m=>m.type==='dirty').at(-1).payload.dirty")
    card.press("Shift+F10")
    menu.get_by_text("Rename", exact=True).click()
    frame.get_by_label("Reviewer label", exact=True).fill("Security review")
    frame.get_by_text("Rename", exact=True).click()
    card.get_by_text("Security review", exact=True).wait_for()
    frame.get_by_text("Undo", exact=True).click()
    card.get_by_text("Security review", exact=True).wait_for(state="detached")


def _drag_card(page: Any, source: Any, target: Any) -> None:
    a = source.bounding_box()
    b = target.bounding_box()
    page.mouse.move(a["x"] + a["width"] / 2, a["y"] + a["height"] / 2)
    page.mouse.down()
    page.mouse.move(b["x"] + b["width"] / 2, b["y"] + b["height"] / 2, steps=12)
    page.mouse.up()


@pytest.mark.parametrize("hosted", ["graph"], indirect=True)
@pytest.mark.parametrize("context", [True], indirect=True)
def test_graph_dependencies(hosted: Any) -> None:
    page, frame = hosted
    page.set_default_timeout(5000)
    first = frame.locator('[data-node="reviewer"]')
    second = frame.locator('[data-node="reviewer-2"]')
    edge = frame.locator(".edge-hit-after")
    pipeline = "messages.filter(m=>m.type==='effective').at(-1).payload.pipeline"
    frame.locator(".graph-tool-fit").click()
    first.scroll_into_view_if_needed()
    _drag_card(page, frame.locator('[data-handle-for="reviewer-2"]'), first)
    frame.locator(".edge-after").wait_for()
    dragged = page.evaluate(pipeline)
    assert dragged[1]["after"] == "reviewer"
    edge.wait_for()
    first.hover()
    frame.locator(".edge-after.path-downstream").wait_for()
    second.focus()
    frame.locator(".edge-after.path-upstream").wait_for()
    _drag_card(page, frame.locator('[data-handle-for="reviewer"]'), second)
    frame.get_by_text("Choose an earlier my-ci reviewer.", exact=False).wait_for()
    assert page.evaluate(pipeline) == dragged
    edge.tap()
    menu = frame.get_by_role("menu")
    menu.get_by_text("reviewer-2 runs after reviewer", exact=True).wait_for()
    _check_guidance(frame)
    menu.get_by_text("Disconnect", exact=True).click()
    edge.wait_for(state="detached")
    assert page.evaluate(pipeline)[1]["after"] is None
    frame.get_by_text("Undo", exact=True).click()
    edge.wait_for()
    frame.get_by_text("Redo", exact=True).click()
    edge.wait_for(state="detached")
    second.press("Enter")
    field = frame.get_by_label("Runs after", exact=True)
    field.press("ArrowDown")
    edge.wait_for()
    assert page.evaluate(pipeline) == dragged
    frame.locator(".graph-tool-dependencies").press("Enter")
    menu.get_by_text("reviewer-2 runs after reviewer", exact=True).press("Enter")
    menu.get_by_text("Insert between", exact=True).press("Enter")
    frame.locator('[data-node="reviewer-3"]').wait_for()
    inserted = page.evaluate(pipeline)
    assert [r["after"] for r in inserted] == [None, "reviewer", "reviewer-3"]
    frame.locator(".graph-tool-dependencies").press("Enter")
    menu.get_by_text("reviewer-2 runs after reviewer-3", exact=True).press("Enter")
    menu.get_by_text("Redirect", exact=True).press("Enter")
    frame.locator('select[data-help-id="dependency"]:focus').wait_for()
    assert field.evaluate("el=>el===document.activeElement")
    field.press("ArrowUp")
    edge.filter(has_text="reviewer-2 runs after reviewer-3").wait_for(state="detached")
    assert page.evaluate(pipeline)[2]["after"] == "reviewer"
    frame.get_by_text("Undo", exact=True).click()
    edge.filter(has_text="reviewer-2 runs after reviewer-3").wait_for()
    assert page.evaluate(pipeline) == inserted
    frame.get_by_text("Undo", exact=True).click()
    frame.locator('[data-node="reviewer-3"]').wait_for(state="detached")
    edge.wait_for()
    assert page.evaluate(pipeline) == dragged
    frame.get_by_text("Undo", exact=True).click()
    edge.wait_for(state="detached")
    before = first.bounding_box()
    _drag_card(page, first, second)
    assert first.bounding_box()["y"] > before["y"]
    assert page.evaluate(pipeline)[1]["after"] is None
    assert not page.evaluate("messages.filter(m=>m.type==='dirty').at(-1).payload.dirty")


@pytest.mark.parametrize("hosted", ["fallback"], indirect=True)
def test_last_managed_reviewer_reveals_base(hosted: Any) -> None:
    page, frame = hosted
    frame.locator('[data-node="reviewer"]').click()
    frame.locator("body").evaluate("""body => {
        window.sawSetup = false;
        new MutationObserver(() => {
            if (body.innerText.includes("Set up your first reviewer")) window.sawSetup = true;
        }).observe(body, {childList:true, subtree:true});
    }""")
    page.evaluate("window.holdView = true")
    frame.get_by_text("Remove reviewer", exact=True).click()
    page.wait_for_function("typeof window.resumeView === 'function'")
    page.evaluate("window.resumeView()")
    frame.locator('[data-node="reviewer2"]').wait_for()
    assert not frame.locator("body").evaluate("()=>window.sawSetup")
    assert frame.get_by_text("Set up your first reviewer", exact=True).count() == 0
    before = page.evaluate("messages.filter(m=>m.type==='effective').length")
    frame.get_by_text("Templates", exact=True).click()
    frame.get_by_label("Starter template").select_option("two-reviewers")
    frame.locator(".template-flow").wait_for()
    frame.get_by_text("Cancel setup", exact=True).click()
    assert page.evaluate("messages.filter(m=>m.type==='effective').length") == before
    assert page.evaluate("messages.filter(m=>m.type==='dirty').at(-1).payload.dirty")
    frame.get_by_text("Undo", exact=True).click()
    frame.locator('[data-node="reviewer2"]').wait_for(state="detached")
    assert not page.evaluate("messages.filter(m=>m.type==='dirty').at(-1).payload.dirty")


@pytest.mark.parametrize("hosted", ["base"], indirect=True)
def test_parallel_template_preview(hosted: Any) -> None:
    page, frame = hosted
    frame.get_by_text("Templates", exact=True).click()
    frame.get_by_label("Starter template").select_option("two-reviewers")
    frame.locator(".template-flow").wait_for()
    card = frame.locator(".catalog-tools")
    assert "reviewer2 (base)" in card.inner_text()
    assert "verifier (base)" in card.inner_text()
    assert "in parallel" in frame.locator(".template-flow").inner_text()
    assert "base file stays unchanged" in card.inner_text()
    assert card.locator("input[aria-label^='Credential for']").count() == 2
    frame.get_by_text("Cancel setup", exact=True).click()
    assert not page.evaluate("messages.some(m=>m.type==='dirty' && m.payload.dirty)")


@pytest.mark.parametrize("hosted", ["base"], indirect=True)
def test_base_security_lens(hosted: Any) -> None:
    page, frame = hosted
    frame.get_by_text("Add lens", exact=True).click()
    frame.get_by_label("New lens agent lens", exact=True).select_option("security")
    after = frame.get_by_label("New lens agent runs after", exact=True)
    assert after.locator("option").evaluate_all("opts=>opts.map(o=>o.value)") == [
        "",
        "reviewer",
        "reviewer2",
    ]
    after.select_option("reviewer2")
    frame.get_by_text("Add lens agent", exact=True).click()
    lens = frame.locator('[data-node="security"]')
    lens.wait_for()
    latest = "messages.filter(m=>m.type==='effective').at(-1).payload"
    draft = page.evaluate(latest)
    assert draft["pipeline"] == []
    entry = yaml.safe_load(draft["baseText"])["agents"]["security"]
    assert entry["lens"] == "security"
    assert entry["after"] == "reviewer2"
    assert entry["modelChain"] == []
    frame.get_by_text("No usable model for security.", exact=False).wait_for()
    lens.click()
    assert "No usable model" in frame.locator(".inspector-pane").inner_text()
    frame.get_by_text("+ Add primary model", exact=True).wait_for()
    _check_guidance(frame)
    frame.get_by_text("Undo", exact=True).click()
    lens.wait_for(state="detached")
    assert page.evaluate(latest)["baseText"] == CONFIG_YAML
    assert not page.evaluate("messages.some(m=>m.type.startsWith('save') || m.type==='set-key')")


def _filtered_library(frame: Any) -> Any:
    frame.locator('[data-node="analyzers"]').click()
    library = frame.locator(".analyzer-library")
    library.get_by_placeholder("Search analyzers").fill("actionlint")
    library.get_by_label("All categories", exact=True).select_option("ci")
    library.get_by_label("All sources", exact=True).select_option("inherited")
    library.get_by_label("All states", exact=True).select_option("auto")
    library.get_by_text("1 shown · 3 of 70 on.", exact=False).wait_for()
    return library


def _check_filters(library: Any) -> None:
    assert library.get_by_placeholder("Search analyzers").input_value() == "actionlint"
    assert library.get_by_label("All categories", exact=True).input_value() == "ci"
    assert library.get_by_label("All sources", exact=True).input_value() == "inherited"
    assert library.get_by_label("All states", exact=True).input_value() == "auto"


def test_analyzer_guidance_and_filters(hosted: Any) -> None:
    _, frame = hosted
    library = _filtered_library(frame)
    library.get_by_text("actionlint · auto · inherited").click()
    text = library.locator(".analyzer-results").inner_text()
    assert "Example:" in text
    assert "workflow" in text
    assert "Remedy:" in text
    assert "Severity: error → Major" in text
    library.get_by_role("button", name="actionlint On", exact=True).click()
    library.get_by_text("0 shown · 4 of 70 on.", exact=False).wait_for()
    _check_filters(library)
    library.get_by_label("All sources", exact=True).select_option("override")
    library.get_by_label("All states", exact=True).select_option("on")
    library.get_by_text("actionlint · on · override").click()
    library.get_by_role("button", name="actionlint Reset").click()
    library.get_by_text("0 shown · 3 of 70 on.", exact=False).wait_for()
    assert library.get_by_label("All sources", exact=True).input_value() == "override"
    assert library.get_by_label("All states", exact=True).input_value() == "on"


@pytest.mark.parametrize("hosted", ["old-guidance"], indirect=True)
def test_missing_analyzer_guidance(hosted: Any) -> None:
    _, frame = hosted
    library = _filtered_library(frame)
    library.get_by_text("actionlint · auto · inherited").click()
    assert "Guidance unavailable" in library.locator(".analyzer-results").inner_text()


def test_analyzer_preset_transaction(hosted: Any) -> None:
    page, frame = hosted
    library = _filtered_library(frame)
    latest = "messages.filter(m=>m.type==='effective').at(-1).payload.baseText"
    dirty = "messages.filter(m=>m.type==='dirty').at(-1).payload.dirty"
    initial = page.evaluate(latest)
    workflow = library.get_by_role("button", name="Preview workflow checks")
    workflow.click()
    preview = library.locator(".preset-preview")
    assert "2 changes" in preview.inner_text()
    assert "zizmor" in preview.inner_text()
    assert "actionlint" in preview.inner_text()
    _check_guidance(frame)
    preview.get_by_text("Cancel", exact=True).click()
    assert page.evaluate(latest) == initial
    assert not page.evaluate("messages.some(m=>m.type==='dirty' && m.payload.dirty)")
    workflow.click()
    preview.get_by_text("Apply preset", exact=True).click()
    library.get_by_text("0 shown · 5 of 70 on.", exact=False).wait_for()
    _check_filters(library)
    applied = page.evaluate(latest)
    assert yaml.safe_load(applied)["analyzers"]["overrides"] == {
        "actionlint": {"enabled": True},
        "zizmor": {"enabled": True},
    }
    assert page.evaluate(dirty)
    frame.get_by_text("Undo", exact=True).click()
    library.get_by_text("1 shown · 3 of 70 on.", exact=False).wait_for()
    assert page.evaluate(latest) == initial
    assert not page.evaluate(dirty)
    frame.get_by_text("Redo", exact=True).click()
    library.get_by_text("0 shown · 5 of 70 on.", exact=False).wait_for()
    library.get_by_role("button", name="Preview catalog defaults").click()
    assert preview.get_by_text("Apply preset", exact=True).is_disabled()
    preview.get_by_label("Replace explicit overrides").check()
    assert "2 changes" in preview.inner_text()
    preview.get_by_text("Apply preset", exact=True).click()
    library.get_by_text("1 shown · 3 of 70 on.", exact=False).wait_for()
    assert page.evaluate(latest) == initial
    assert not page.evaluate(dirty)
    frame.get_by_text("Undo", exact=True).click()
    library.get_by_text("0 shown · 5 of 70 on.", exact=False).wait_for()
    assert page.evaluate(latest) == applied
    assert page.evaluate(dirty)


@pytest.mark.parametrize("hosted", ["reject-preset"], indirect=True)
def test_refused_analyzer_preset(hosted: Any) -> None:
    page, frame = hosted
    library = _filtered_library(frame)
    library.get_by_role("button", name="Preview workflow checks").click()
    library.get_by_text("Apply preset", exact=True).click()
    library.get_by_text("Preset not applied", exact=False).wait_for()
    _check_filters(library)
    assert "1 shown · 3 of 70 on." in library.inner_text()
    assert (
        page.evaluate("messages.filter(m=>m.type==='effective').at(-1).payload.baseText")
        == CONFIG_YAML
    )
    assert not page.evaluate("messages.filter(m=>m.type==='dirty').at(-1).payload.dirty")


@pytest.mark.parametrize("hosted", ["readonly-presets"], indirect=True)
def test_read_only_analyzer_preset(hosted: Any) -> None:
    page, frame = hosted
    library = _filtered_library(frame)
    library.get_by_role("button", name="Preview workflow checks").click()
    preview = library.locator(".preset-preview")
    assert "0 changes" in preview.inner_text()
    assert preview.get_by_text("Apply preset", exact=True).is_disabled()
    assert preview.get_by_label("Replace explicit overrides").is_disabled()
    assert not page.evaluate("messages.some(m=>m.type==='compute' && m.payload.name==='edit')")


@pytest.mark.parametrize("hosted", ["mixed-presets"], indirect=True)
def test_mixed_analyzer_preset(hosted: Any) -> None:
    page, frame = hosted
    frame.locator('[data-node="analyzers"]').click()
    library = frame.locator(".analyzer-library")
    latest = "messages.filter(m=>m.type==='effective').at(-1).payload.baseText"
    initial = page.evaluate(latest)
    library.get_by_role("button", name="Preview workflow checks").click()
    preview = library.locator(".preset-preview")
    assert "1 change " in preview.inner_text()
    assert "Keep explicit override" in preview.inner_text()
    preview.get_by_text("Apply preset", exact=True).click()
    library.get_by_text("70 shown · 2 of 70 on.", exact=False).wait_for()
    expected = yaml.safe_load(initial)
    expected["analyzers"]["overrides"]["zizmor"] = {"enabled": True}
    assert yaml.safe_load(page.evaluate(latest)) == expected
    frame.get_by_text("Undo", exact=True).click()
    library.get_by_text("70 shown · 1 of 70 on.", exact=False).wait_for()
    assert page.evaluate(latest) == initial


def test_operator_card_and_stage_language(hosted: Any) -> None:
    page, frame = hosted
    original = page.evaluate("messages.filter(m=>m.type==='effective').at(-1).payload")
    frame.locator(".graph-tool-reset").click()
    card = frame.locator('[data-node="reviewer-2"]')
    assert "Primary anthropic/claude-sonnet" in card.inner_text()
    assert "Backup 1 anthropic/claude-haiku" in card.inner_text()
    assert "p0 " not in card.inner_text()
    card.press("Enter")
    slot = frame.locator('.slot-row[data-slot="1"]')
    slot.locator(".slot-details summary").press("Enter")
    assert "p1" in slot.locator(".slot-details").inner_text()
    assert "anthropic/claude-haiku" in slot.locator(".slot-details").inner_text()
    frame.locator('[data-node="analyzers"]').click()
    frame.locator(".stage-panel legend").first.wait_for()
    assert "AnalyzersSettings" not in frame.locator(".stage-panel").inner_text()
    frame.locator('[data-node="gates"]').click()
    frequency = frame.locator('[data-field="review.triggers.frequency"] select')
    assert frequency.locator('option[value="oncePerPr"]').inner_text() == "Once per pull request"
    assert page.evaluate("messages.filter(m=>m.type==='effective').at(-1).payload") == original
    assert not page.evaluate("messages.some(m=>m.type==='dirty' && m.payload.dirty)")


@pytest.mark.parametrize("hosted", ["preview-light", "preview-dark"], indirect=True)
def test_blocked_preview_latest_pull(hosted: Any) -> None:
    page, frame = hosted
    page.emulate_media(reduced_motion="reduce")
    page.evaluate("window.holdPreview=true")
    frame.get_by_role("link", name="Review and save").press("Enter")
    select = frame.get_by_label("Pull request", exact=True)
    select.press("ArrowDown")
    page.wait_for_function("typeof window.releasePreview==='function'")
    select.press("ArrowDown")
    results = frame.locator(".preview-results")
    results.locator(".plan-levels").wait_for()
    page.evaluate("window.releasePreview()")
    select.focus()
    assert select.input_value() == "8"
    text = results.inner_text()
    assert "Stale PR result" not in text
    assert "Awaiting changed paths" in text
    assert "Blocked" in text
    assert text.index("Blocked") < text.index("Level 1")
    assert "TEAM_B_API_KEY" in text
    assert "yes" not in text.lower().split()
    assert "not-applicable" not in text
    assert "pricing" in text
    assert "token counts" in text
    assert "$" not in text
    assert text.index("anthropic/claude-sonnet") < text.index("Backup 1 anthropic/claude-haiku")
    assert text.index("Backup 1 anthropic/claude-haiku") < text.index("Verifier, after")
    assert results.locator(".save-button").is_disabled()
    assert not page.evaluate("messages.some(m=>m.type==='try')")


def test_missing_backup_issue_without_host_blocker(hosted: Any) -> None:
    _, frame = hosted
    issues = frame.locator(".hosted-pipeline > .issues .issue").filter(has_text="TEAM_B_API_KEY")
    assert issues.count() == 1
    assert "Backup 1" in issues.inner_text()
    assert "key missing" in issues.inner_text().lower()
    issues.locator(".issue-details summary").press("Enter")
    assert "agents.reviewer-2.modelChain.1" in issues.inner_text()


@pytest.mark.parametrize("hosted", ["base"], indirect=True)
def test_base_edit_survives_managed_shadow(hosted: Any) -> None:
    page, frame = hosted
    latest = "messages.filter(m=>m.type==='effective').at(-1).payload"
    frame.locator('[data-node="reviewer"]').click()
    timeout = frame.locator(".inspector-pane input[type=number]").first
    timeout.fill("123")
    timeout.press("Tab")
    page.wait_for_function(latest + ".baseText.includes('timeoutS: 123')")
    frame.get_by_text("+ Reviewer", exact=True).click()
    form = frame.locator(".add-slot").first
    form.get_by_label("Label", exact=True).fill("Audit")
    form.get_by_label("Model", exact=True).fill("openai/gpt-5")
    form.get_by_label("Credential", exact=True).fill("API_KEY")
    form.get_by_text("Add reviewer", exact=True).click()
    frame.locator(".slot-row").first.wait_for()
    assert page.evaluate(latest)["pipeline"][0]["name"] == "reviewer"
    frame.locator('[data-node="analyzers"]').click()
    library = frame.locator(".analyzer-library")
    library.get_by_text("actionlint · auto · inherited").click()
    library.get_by_role("button", name="actionlint On", exact=True).click()
    page.wait_for_function(latest + ".baseText.includes('actionlint')")
    assert (
        yaml.safe_load(page.evaluate(latest)["baseText"])["agents"]["reviewer"]["timeoutS"] == 123
    )
    frame.get_by_text("Undo", exact=True).click()
    page.wait_for_function("!" + latest + ".baseText.includes('actionlint')")
    frame.get_by_text("Redo", exact=True).click()
    page.wait_for_function(latest + ".baseText.includes('actionlint')")
    frame.get_by_role("link", name="Review and save").click()
    assert frame.locator('[data-help-id="save.base"]').is_enabled()
    frame.locator('[data-help-id="reset.host"]').click()
    frame.locator('[data-help-id="save.host"]').wait_for(state="detached")
    assert "timeoutS: 123" in frame.locator(".base-diff").inner_text()


def test_removed_reviewer_retires_invalid_slot(hosted: Any) -> None:
    _, frame = hosted
    card = frame.locator('[data-node="reviewer-2"]')
    card.click()
    field = frame.get_by_label("Other model", exact=True).first
    field.fill("oops")
    field.press("Tab")
    frame.locator(".issues").get_by_text("Enter a provider/model", exact=False).first.wait_for()
    frame.get_by_text("Remove reviewer", exact=True).click()
    card.wait_for(state="detached")
    frame.get_by_role("link", name="Review and save").click()
    assert frame.locator('[data-help-id="save.host"]').is_enabled()


@pytest.mark.parametrize("hosted", ["no-catalog"], indirect=True)
def test_manual_base_model_requires_server_acceptance(hosted: Any) -> None:
    page, frame = hosted
    frame.locator('[data-node="reviewer"]').click()
    field = frame.locator(".chain-row").first.get_by_label("Other model", exact=True)
    latest = "messages.filter(m=>m.type==='effective').at(-1).payload.baseText"
    field.fill("anthropic/not-registered")
    field.press("Tab")
    frame.locator(".issues").get_by_text("unregistered model", exact=False).first.wait_for()
    assert page.evaluate(latest) == REGISTERED_CONFIG_YAML
    assert field.input_value() == "anthropic/not-registered"
    field.fill("anthropic/claude-opus")
    field.press("Tab")
    page.wait_for_function(
        "messages.filter(m=>m.payload.name==='edit').length===2 && "
        "messages.filter(m=>m.type==='effective').length===2"
    )
    assert yaml.safe_load(page.evaluate(latest))["agents"]["reviewer"]["modelChain"] == [
        "anthropic/claude-opus"
    ]
    frame.get_by_role("link", name="Review and save").click()
    assert frame.locator('[data-help-id="save.base"]').is_enabled()


def test_template_retires_old_credential_for_reused_name(hosted: Any) -> None:
    _, frame = hosted
    frame.locator('[data-node="reviewer"]').click()
    field = frame.locator(".slot-row").first.get_by_label("Credential", exact=True)
    field.fill("invalid")
    field.press("Tab")
    frame.locator(".issues").get_by_text("Invalid credential name", exact=False).first.wait_for()
    frame.get_by_text("Templates", exact=True).click()
    frame.get_by_label("Starter template").select_option("single-reviewer")
    credential = frame.get_by_label("Credential for Primary")
    credential.fill("TEAM_API_KEY")
    credential.press("Tab")
    frame.get_by_role("button", name="Apply template").click()
    frame.get_by_text("key missing: TEAM_API_KEY").first.wait_for()
    assert field.input_value() == "TEAM_API_KEY"
    frame.get_by_role("link", name="Review and save").click()
    assert frame.locator('[data-help-id="save.host"]').is_enabled()
