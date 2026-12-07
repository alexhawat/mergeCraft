"""The taste canvas and ``app.css`` must agree, in both themes.

``scripts/check_design_tokens.py`` is a drift gate: the friend UI is plain CSS and
the canvas is its measured summary, so a token added, renamed or re-valued in one
place has to land in the other. These tests exercise each failure mode directly,
because the gate only earns its place if the message it prints points at the real
difference.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]


def _load_check() -> Any:
    path = REPO_ROOT / "scripts" / "check_design_tokens.py"
    assert path.is_file(), "scripts/check_design_tokens.py missing"
    spec = importlib.util.spec_from_file_location("check_design_tokens", path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_CHECK = _load_check()

_CSS = """\
:root {
  --ground: #fbf9f6;
  --ink: #1c1917;
  --accent: #1f6aa8;
}

@media (prefers-color-scheme: dark) {
  :root {
    --ground: #1c1917;
    --ink: #ece7e1;
    --accent: #7ab6e6;
  }
}

body { color: var(--ink); }
"""

_CANVAS = """\
<style>
  :root {
    --taste-ground: #fbf9f6;
    --taste-ink: #1c1917;
    --taste-accent: #1f6aa8;
  }
  [data-taste="dark"] {
    --taste-ground: #1c1917;
    --taste-ink: #ece7e1;
    --taste-accent: #7ab6e6;
  }
</style>
"""


def _root(tmp_path: Path, css: str = _CSS, html: str = _CANVAS) -> Path:
    (tmp_path / "src/mergecraft/friend/static").mkdir(parents=True)
    (tmp_path / "src/mergecraft/friend/static/app.css").write_text(css, encoding="utf-8")
    (tmp_path / "taste/friend").mkdir(parents=True)
    (tmp_path / "taste/friend/index.html").write_text(html, encoding="utf-8")
    return tmp_path


class TestClean:
    def test_matching_tokens_pass(self, tmp_path: Path) -> None:
        assert _CHECK.check(_root(tmp_path)) == []

    def test_repository_canvas_matches_the_ui(self) -> None:
        assert _CHECK.check(REPO_ROOT) == []


class TestDrift:
    def test_canvas_value_drift_is_reported(self, tmp_path: Path) -> None:
        html = _CANVAS.replace("--taste-accent: #1f6aa8", "--taste-accent: #1f6aa9")
        problems = _CHECK.check(_root(tmp_path, html=html))
        assert any("#1f6aa9" in problem and "--accent" in problem for problem in problems)

    def test_theme_value_drift_is_reported(self, tmp_path: Path) -> None:
        css = _CSS.replace("--accent: #1f6aa8", "--accent: #1f6aa7")
        problems = _CHECK.check(_root(tmp_path, css=css))
        assert any("--taste-accent" in problem and "#1f6aa7" in problem for problem in problems)

    def test_light_only_token_is_reported(self, tmp_path: Path) -> None:
        css = _CSS.replace("  --accent: #7ab6e6;\n", "")
        problems = _CHECK.check(_root(tmp_path, css=css))
        assert any("dark-only" in problem or "light-only" in problem for problem in problems)

    def test_canvas_missing_a_token_is_reported(self, tmp_path: Path) -> None:
        html = _CANVAS.replace("    --taste-accent: #1f6aa8;\n", "")
        problems = _CHECK.check(_root(tmp_path, html=html))
        assert any("canvas light" in problem and "--accent" in problem for problem in problems)


class TestResolution:
    def test_unresolved_var_without_fallback_is_reported(self, tmp_path: Path) -> None:
        css = _CSS.replace("color: var(--ink);", "color: var(--missing);")
        problems = _CHECK.check(_root(tmp_path, css=css))
        assert any("--missing" in problem for problem in problems)

    def test_fallback_counts_as_resolved(self, tmp_path: Path) -> None:
        css = _CSS.replace("color: var(--ink);", "color: var(--missing, #123456);")
        assert _CHECK.check(_root(tmp_path, css=css)) == []
