"""Batch HC RED — antislop scopes wiring #423.

Pins that ``__init__.py`` and ``matcher.py`` import shared suffix constants
from ``scopes.py`` instead of maintaining duplicate local tuples. Implementation
lands in W6 (D3).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from mergecraft.analyzers.antislop import scopes
from mergecraft.analyzers.antislop.matcher import apply_rules
from mergecraft.analyzers.antislop.policy import load_native_rules

_REPO_ROOT = Path(__file__).resolve().parents[2]
_SCOPES_PATH = _REPO_ROOT / "src" / "mergecraft" / "analyzers" / "antislop" / "scopes.py"

_RULES = load_native_rules()

_SCOPED_IMPORT = "ANTISLOP_SCOPED_SUFFIXES"
_JS_IMPORT = "ANTISLOP_JS_SUFFIXES"


# --- compatibility pins (pass on baseline; guard W6 refactor) ----------------


def test_scopes_module_exports_shared_suffix_constants() -> None:
    """``scopes.py`` remains the canonical suffix definitions (#423)."""
    assert _SCOPES_PATH.is_file()
    assert scopes.ANTISLOP_SCOPED_SUFFIXES == (
        ".py",
        ".js",
        ".jsx",
        ".ts",
        ".tsx",
        ".mjs",
        ".cjs",
    )
    assert frozenset({".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx"}) == scopes.ANTISLOP_JS_SUFFIXES
    assert set(scopes.__all__) == {_SCOPED_IMPORT, _JS_IMPORT}


@pytest.mark.parametrize("suffix", scopes.ANTISLOP_SCOPED_SUFFIXES)
def test_every_scoped_suffix_is_scanned(tmp_path: Path, suffix: str) -> None:
    """Each scoped suffix must still reach ``scan_changed_files`` after wiring."""
    from mergecraft.analyzers.antislop import scan_changed_files

    rel = f"src/sample{suffix}"
    repo = tmp_path / "repo"
    target = repo / rel
    target.parent.mkdir(parents=True)
    if suffix == ".py":
        target.write_text("# Step 1: load\n", encoding="utf-8")
    else:
        target.write_text("// Step 1: load\n", encoding="utf-8")

    result = scan_changed_files(repo_root=repo, changed_files=[rel])
    assert not result.skipped, result.skip_reason


@pytest.mark.parametrize("suffix", sorted(scopes.ANTISLOP_JS_SUFFIXES))
def test_every_js_suffix_reaches_matcher(suffix: str) -> None:
    """Each JS-family suffix must still classify as a JS/TS language path."""
    source = "try {\n  load();\n} catch (e) {\n}\n"
    rel = f"src/sample{suffix}"
    matches = apply_rules(rel_path=rel, source=source, rules=_RULES)
    assert any(match.rule.rule_id == "antislop/empty-error-handler" for match in matches)
