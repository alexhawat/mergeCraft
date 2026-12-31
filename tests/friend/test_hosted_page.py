"""The hosted page's files: no network of its own, their closure and headers.

The server tests live beside the hosted app under ``tests/friend/hosted/``;
this module reads the browser files and drives the app plan 0001 built. Every
test that needs a file plan 0002 adds is marked for the wave that adds it.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

FRAME_ANCESTOR = "http://localhost:8787"
TOKEN = "hosted-test-token"

#: The modules the hosted page must never reach (hosted mode has no laptop shell).
LAPTOP_ONLY = {
    "app.js",
    "transport.js",
    "token.js",
    "routes.js",
    "extensions.js",
    "credentials.js",
    "repos.js",
    "library.js",
    "stream.js",
    "pages/pipeline.js",
    "pages/save.js",
    "pages/repos.js",
    "pages/library.js",
    "pages/dryrun.js",
}

NETWORK_NAMES = ("fetch", "XMLHttpRequest", "WebSocket", "EventSource", "sendBeacon")
BLOCK_COMMENT = re.compile(r"/\*.*?\*/", re.DOTALL)
LINE_COMMENT = re.compile(r"//[^\n]*")
IMPORT_FROM = re.compile(r"""(?:import|export)\b[^"']*?\bfrom\s*["']([^"']+)["']""")
SIDE_EFFECT_IMPORT = re.compile(r"""\bimport\s*["']([^"']+)["']""")
DYNAMIC_IMPORT = re.compile(r"\bimport\s*\(")
COLOUR = re.compile(r"#[0-9A-Fa-f]{3,8}\b|\brgba?\(|\bhsla?\(")
CSS_BLOCK = re.compile(r"([^{}]+)\{([^}]*)\}")
CSS_VALUE = re.compile(r"(--[A-Za-z0-9-]+)\s*:\s*([^;]+);")


def _strip_comments(text: str) -> str:
    """Return *text* without block and line comments."""
    return LINE_COMMENT.sub("", BLOCK_COMMENT.sub("", text))


def _imports(source: str) -> list[str]:
    """Return every static module specifier a source file names."""
    found = IMPORT_FROM.findall(source)
    found.extend(SIDE_EFFECT_IMPORT.findall(source))
    return found


def _closure(root: Path) -> dict[Path, str]:
    """Return the static import closure of ``hosted.js`` as ``{path: source}``."""
    entry = root / "hosted.js"
    assert entry.is_file(), "hosted.js must exist"
    pending = [entry]
    seen: dict[Path, str] = {}
    while pending:
        path = pending.pop()
        if path in seen or not path.is_file():
            continue
        source = path.read_text(encoding="utf-8")
        seen[path] = source
        for specifier in _imports(source):
            if not specifier.startswith("."):
                continue
            target = (path.parent / specifier).resolve()
            if target.is_file():
                pending.append(target)
    assert "host-origin.js" not in {path.name for path in seen}
    return seen


def _parse_theme_blocks(css: str) -> dict[str, dict[str, str]]:
    """Return the custom properties of every block, keyed by its selector."""
    blocks: dict[str, dict[str, str]] = {}
    for selector, body in CSS_BLOCK.findall(css):
        values = {name: value.strip() for name, value in CSS_VALUE.findall(body)}
        if values:
            blocks[selector.strip()] = values
    return blocks


def test_no_module_names_a_network_api(served_assets: Path) -> None:
    files = sorted(served_assets.rglob("*.js"))
    assert files
    offenders: list[str] = []
    for path in files:
        stripped = _strip_comments(path.read_text(encoding="utf-8"))
        for name in NETWORK_NAMES:
            if name not in stripped:
                continue
            if path.name == "transport.js" and name == "fetch":
                continue
            offenders.append(f"{name} in {path.relative_to(served_assets)}")
    assert offenders == []
    assert (served_assets / "transport.js").is_file()


def test_only_the_bridge_posts_messages_and_never_to_star(served_assets: Path) -> None:
    bridge = served_assets / "bridge.js"
    assert bridge.is_file(), "bridge.js must exist"
    posters = [
        path.name
        for path in sorted(served_assets.rglob("*.js"))
        if "postMessage" in _strip_comments(path.read_text(encoding="utf-8"))
    ]
    assert posters == ["bridge.js"]
    assert '"*"' not in _strip_comments(bridge.read_text(encoding="utf-8"))


def test_hosted_import_closure_excludes_the_laptop_only_modules(served_assets: Path) -> None:
    closure = _closure(served_assets)
    names = {path.relative_to(served_assets).as_posix() for path in closure}
    assert names & LAPTOP_ONLY == set()
    assert "pages/hosted-pipeline.js" in names
    assert "pages/hosted-save.js" in names
    dynamic = [
        path.name
        for path, source in closure.items()
        if DYNAMIC_IMPORT.search(_strip_comments(source))
    ]
    assert dynamic == []


def test_hosted_closure_uses_no_storage_cookie_top_or_opener(served_assets: Path) -> None:
    forbidden = ("localStorage", "sessionStorage", "document.cookie", "window.top", ".opener")
    offenders = [
        f"{word} in {path.relative_to(served_assets)}"
        for path, source in _closure(served_assets).items()
        for word in forbidden
        if word in _strip_comments(source)
    ]
    assert offenders == []


def test_hosted_html_has_relative_urls_no_inline_code_and_loads_three_files(
    served_assets: Path,
) -> None:
    page = served_assets / "hosted.html"
    assert page.is_file(), "hosted.html must exist"
    html = page.read_text(encoding="utf-8")
    references = re.findall(r'(?:src|href)="([^"]*)"', html, re.IGNORECASE)
    assert references == ["app.css", "hosted.css", "hosted.js"]
    assert not any(url.startswith(("http:", "https:", "//")) for url in references)
    assert re.search(r"<script(?![^>]*\bsrc=)[^>]*>", html, re.IGNORECASE) is None
    assert re.search(r"\bstyle\s*=", html, re.IGNORECASE) is None
    assert 'src="hosted.js"' in html
    assert 'type="module"' in html
    assert "<link" in html


def test_hosted_html_has_no_repositories_or_library_link(served_assets: Path) -> None:
    page = served_assets / "hosted.html"
    assert page.is_file(), "hosted.html must exist"
    html = page.read_text(encoding="utf-8")
    for forbidden in ("#/repos", "#/library", "Repositories", "Library"):
        assert forbidden not in html


def test_hosted_files_are_served_with_the_hosted_headers(tmp_path: Path) -> None:
    from fastapi.testclient import TestClient

    from mergecraft.friend.hosted.server import HostedSettings, create_hosted_app

    settings = HostedSettings(
        token=TOKEN,
        frame_ancestor=FRAME_ANCESTOR,
        socket_path=tmp_path / "friend.sock",
        token_path=tmp_path / "token",
    )
    with TestClient(create_hosted_app(settings), base_url="http://editor") as client:
        for name in ("hosted.html", "hosted.js", "bridge.js", "host-origin.js"):
            response = client.get(f"/{name}")
            assert response.status_code == 200, name
            assert response.headers["x-content-type-options"] == "nosniff", name
            assert response.headers["cache-control"] == "no-store", name
            assert response.headers["access-control-allow-origin"] == "*", name
            assert FRAME_ANCESTOR in response.headers["content-security-policy"], name


def test_hosted_css_theme_blocks_equal_the_app_css_values(served_assets: Path) -> None:
    app_css = _parse_theme_blocks((served_assets / "app.css").read_text(encoding="utf-8"))
    light = app_css[":root"]
    dark_selector = next(
        selector for selector in app_css if "prefers-color-scheme: dark" in selector
    )
    dark = app_css[dark_selector]

    hosted = served_assets / "hosted.css"
    assert hosted.is_file(), "hosted.css must exist"
    hosted_blocks = _parse_theme_blocks(hosted.read_text(encoding="utf-8"))
    hosted_light = next(
        values for selector, values in hosted_blocks.items() if selector == ":root.theme-light"
    )
    hosted_dark = next(
        values for selector, values in hosted_blocks.items() if selector == ":root.theme-dark"
    )
    assert hosted_light == light
    assert hosted_dark == dark


def test_hosted_css_uses_no_colour_literal_outside_the_theme_blocks(served_assets: Path) -> None:
    hosted = served_assets / "hosted.css"
    assert hosted.is_file(), "hosted.css must exist"
    css = hosted.read_text(encoding="utf-8")
    remainder = css
    for selector in (":root.theme-light", ":root.theme-dark"):
        pattern = re.compile(re.escape(selector) + r"\s*\{[^}]*\}")
        remainder = pattern.sub("", remainder)
    assert COLOUR.search(remainder) is None, COLOUR.findall(remainder)


def test_pipeline_limits_match_plan_0001_models(served_assets: Path) -> None:
    from pydantic import ValidationError

    from mergecraft.friend.hosted.models import MyCiPipeline, MyCiSlot

    model = served_assets / "hosted-model.js"
    assert model.is_file(), "hosted-model.js must exist"
    source = model.read_text(encoding="utf-8")
    match = re.search(
        r"PIPELINE_LIMITS\s*=\s*\{[^}]*reviewers\s*:\s*(\d+)[^}]*slots\s*:\s*(\d+)",
        source,
        re.DOTALL,
    )
    assert match is not None, "PIPELINE_LIMITS must be a literal object"
    reviewers = int(match.group(1))
    slots = int(match.group(2))
    slot = MyCiSlot.model_validate(
        {"label": "Primary", "model": "openai/gpt-5", "credential": "OPENAI_API_KEY"}
    )
    assert reviewers == 16
    assert slots == 3
    assert len(MyCiPipeline.model_validate([[slot] for _ in range(reviewers)]).root) == reviewers
    with pytest.raises(ValidationError):
        MyCiPipeline.model_validate([[slot] for _ in range(reviewers + 1)])
    chain = MyCiPipeline.model_validate([[slot] * slots]).root[0]
    assert isinstance(chain, list)
    assert len(chain) == slots
    with pytest.raises(ValidationError):
        MyCiPipeline.model_validate([[slot] * (slots + 1)])


def _closure_from(root: Path, entry: str) -> dict[Path, str]:
    """Return the static import closure of *entry* under *root*."""
    pending = [root / entry]
    seen: dict[Path, str] = {}
    while pending:
        path = pending.pop()
        if path in seen or not path.is_file():
            continue
        source = path.read_text(encoding="utf-8")
        seen[path] = source
        for specifier in _imports(source):
            if not specifier.startswith("."):
                continue
            target = (path.parent / specifier).resolve()
            if target.is_file():
                pending.append(target)
    return seen


def test_the_preview_module_is_pure_and_only_the_hosted_page_reaches_it(
    served_assets: Path,
) -> None:
    preview = served_assets / "preview.js"
    assert preview.is_file(), "preview.js must exist"
    assert "preview.js" in {
        path.relative_to(served_assets).as_posix() for path in _closure(served_assets)
    }, "the hosted page imports the preview logic"
    laptop = _closure_from(served_assets, "app.js")
    assert "preview.js" not in {path.name for path in laptop}
    source = _strip_comments(preview.read_text(encoding="utf-8"))
    offenders = [name for name in (*NETWORK_NAMES, "document.", "innerHTML") if name in source]
    assert offenders == []
