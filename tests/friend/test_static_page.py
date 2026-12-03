"""The page shell: relative references, no inline code, no injection sinks."""

from __future__ import annotations

import re
from pathlib import Path

STATIC = Path(__file__).resolve().parents[2] / "src" / "mergecraft" / "friend" / "static"

URL_ATTR = re.compile(r'(?:src|href)="([^"]*)"', re.IGNORECASE)
INLINE_SCRIPT = re.compile(r"<script(?![^>]*\bsrc=)[^>]*>", re.IGNORECASE)
STYLE_ATTR = re.compile(r"\bstyle\s*=", re.IGNORECASE)
EVENT_ATTR = re.compile(r"\son[a-z]+\s*=", re.IGNORECASE)


def test_index_references_only_relative_urls() -> None:
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    urls = URL_ATTR.findall(html)
    assert urls
    absolute = [url for url in urls if url.startswith(("http:", "https:", "//"))]
    assert absolute == []


def test_no_inline_script_or_style() -> None:
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    assert INLINE_SCRIPT.search(html) is None
    assert STYLE_ATTR.search(html) is None
    assert EVENT_ATTR.search(html) is None
    assert INLINE_SCRIPT.search("<SCRIPT>alert(1)</SCRIPT>") is not None
    assert EVENT_ATTR.search(' <p ONCLICK ="alert(1)">') is not None


def test_no_html_injection_sinks() -> None:
    files = [
        path for path in STATIC.rglob("*") if path.is_file() and path.suffix in {".html", ".js"}
    ]
    assert files
    violations = [
        f"{sink} in {path.name}"
        for path in files
        for sink in ("innerHTML", "insertAdjacentHTML", "document.write")
        if sink in path.read_text(encoding="utf-8")
    ]
    assert violations == []


def test_routes_registry_lists_the_pipeline_page() -> None:
    routes = (STATIC / "routes.js").read_text(encoding="utf-8")
    assert "pages/pipeline.js" in routes
    assert "/pipeline/" in routes


def test_stylesheet_defines_the_colour_properties() -> None:
    css = (STATIC / "app.css").read_text(encoding="utf-8")
    expected = {
        "--ground": "#fbf9f6",
        "--surface": "#ffffff",
        "--ink": "#1c1917",
        "--muted": "#57504a",
        "--border": "#ddd5c9",
        "--accent": "#1f6aa8",
        "--danger": "#a3360f",
        "--success": "#1e6b3a",
        "--warning": "#8a4b00",
        "--code-ground": "#1c1917",
        "--code-ink": "#ece7e1",
    }
    missing = [name for name, value in expected.items() if f"{name}: {value};" not in css]
    assert missing == []
