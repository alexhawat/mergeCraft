"""The page shell: relative references, no inline code, no injection sinks."""

from __future__ import annotations

import re
from pathlib import Path

NEW_MODULES = ("store.js", "graph.js", "inspector.js", "diff.js", "extensions.js")
STAGE_MODULES = ("doc.js", "forms.js", "stages.js")
EDITABLE_STAGES = ("trust", "gates", "analyzers", "verdict", "publish")
MUTATION_FILES = ("pages/pipeline.js", "inspector.js", "graph.js")
AGENTS_ASSIGN = re.compile(r"\.agents\s*\[[^\]]*\]\s*=")
AGENTS_DELETE = re.compile(r"\bdelete\s+[\w.$]*\.agents\b")
MODEL_CHAIN_MUTATE = re.compile(
    r"(?:\.modelChain\.(?:push|splice)\s*\(|\[[\"']modelChain[\"']\]\.(?:push|splice)\s*\()"
)

# The SVG XML namespace identifier, required by `document.createElementNS`. It is a
# name, not a network location, so the cross-origin scan below permits this literal.
SVG_NAMESPACE = "http://www.w3.org/2000/svg"
EXTERNAL_URL = re.compile(r"https?://|//cdn")
URL_ATTR = re.compile(r'(?:src|href)="([^"]*)"', re.IGNORECASE)
INLINE_SCRIPT = re.compile(r"<script(?![^>]*\bsrc=)[^>]*>", re.IGNORECASE)
STYLE_ATTR = re.compile(r"\bstyle\s*=", re.IGNORECASE)
EVENT_ATTR = re.compile(r"\son[a-z]+\s*=", re.IGNORECASE)


def _loads_from_another_origin(text: str) -> bool:
    """Return whether `text` names a cross-origin URL other than the SVG namespace."""
    return EXTERNAL_URL.search(text.replace(SVG_NAMESPACE, "")) is not None


def test_index_references_only_relative_urls(served_assets: Path) -> None:
    html = (served_assets / "index.html").read_text(encoding="utf-8")
    urls = URL_ATTR.findall(html)
    assert urls
    absolute = [url for url in urls if url.startswith(("http:", "https:", "//"))]
    assert absolute == []


def test_no_inline_script_or_style(served_assets: Path) -> None:
    html = (served_assets / "index.html").read_text(encoding="utf-8")
    assert INLINE_SCRIPT.search(html) is None
    assert STYLE_ATTR.search(html) is None
    assert EVENT_ATTR.search(html) is None
    assert INLINE_SCRIPT.search("<SCRIPT>alert(1)</SCRIPT>") is not None
    assert EVENT_ATTR.search(' <p ONCLICK ="alert(1)">') is not None


def test_no_html_injection_sinks(served_assets: Path) -> None:
    files = [
        path
        for path in served_assets.rglob("*")
        if path.is_file() and path.suffix in {".html", ".js"}
    ]
    assert files
    violations = [
        f"{sink} in {path.name}"
        for path in files
        for sink in ("innerHTML", "insertAdjacentHTML", "document.write")
        if sink in path.read_text(encoding="utf-8")
    ]
    assert violations == []


def test_new_modules_exist_and_have_no_injection_sinks(served_assets: Path) -> None:
    missing = [name for name in NEW_MODULES if not (served_assets / name).is_file()]
    assert missing == []
    violations = [
        f"{sink} in {name}"
        for name in NEW_MODULES
        for sink in ("innerHTML", "insertAdjacentHTML", "document.write")
        if sink in (served_assets / name).read_text(encoding="utf-8")
    ]
    assert violations == []


def test_new_modules_load_nothing_from_another_origin(served_assets: Path) -> None:
    # The allowance is exact: the namespace name is permitted, a real URL is not.
    assert not _loads_from_another_origin(f'createElementNS("{SVG_NAMESPACE}", "svg")')
    assert _loads_from_another_origin('import "https://cdn.example/chart.js";')
    assert _loads_from_another_origin('<img src="//cdn.example/logo.png">')
    missing = [name for name in NEW_MODULES if not (served_assets / name).is_file()]
    assert missing == []
    offenders = [
        name
        for name in NEW_MODULES
        if _loads_from_another_origin((served_assets / name).read_text(encoding="utf-8"))
    ]
    assert offenders == []


def test_pipeline_page_has_no_roster_mutation(served_assets: Path) -> None:
    missing = [name for name in MUTATION_FILES if not (served_assets / name).is_file()]
    assert missing == []
    violations: list[str] = []
    for name in MUTATION_FILES:
        text = (served_assets / name).read_text(encoding="utf-8")
        if AGENTS_ASSIGN.search(text):
            violations.append(f"assigns an agents path in {name}")
        if AGENTS_DELETE.search(text):
            violations.append(f"deletes an agents path in {name}")
        if MODEL_CHAIN_MUTATE.search(text):
            violations.append(f"mutates a modelChain in {name}")
    assert violations == []


def test_every_control_is_a_native_element(served_assets: Path) -> None:
    missing = [name for name in MUTATION_FILES if not (served_assets / name).is_file()]
    assert missing == []
    files = [
        path
        for path in served_assets.rglob("*")
        if path.is_file() and path.suffix in {".html", ".js"}
    ]
    offenders = [
        path.name for path in files if 'role="button"' in path.read_text(encoding="utf-8").lower()
    ]
    assert offenders == []


def test_extensions_module_exports_the_three_arrays(served_assets: Path) -> None:
    assert (served_assets / "extensions.js").is_file()
    text = (served_assets / "extensions.js").read_text(encoding="utf-8")
    for name in ("toolbar", "inspectorSections", "stagePanels"):
        assert f"export const {name}" in text


def test_extensions_registers_a_panel_for_each_editable_stage(served_assets: Path) -> None:
    assert (served_assets / "stages.js").is_file()
    extensions = (served_assets / "extensions.js").read_text(encoding="utf-8")
    stages = (served_assets / "stages.js").read_text(encoding="utf-8")
    missing = [stage for stage in EDITABLE_STAGES if f'"{stage}"' not in stages]
    assert "stagePanelEntries" in extensions
    assert missing == []


def test_forms_carries_no_literal_settings_default_or_bound(served_assets: Path) -> None:
    assert (served_assets / "forms.js").is_file()
    text = (served_assets / "forms.js").read_text(encoding="utf-8")
    offenders = [
        name
        for name in ("maxReviewRounds", "fastPath", "selfReview", "agentSandbox")
        if name in text
    ]
    assert offenders == []


def test_stage_modules_have_no_injection_sinks(served_assets: Path) -> None:
    missing = [name for name in STAGE_MODULES if not (served_assets / name).is_file()]
    assert missing == []
    violations = [
        f"{sink} in {name}"
        for name in STAGE_MODULES
        for sink in ("innerHTML", "insertAdjacentHTML", "document.write")
        if sink in (served_assets / name).read_text(encoding="utf-8")
    ]
    assert violations == []


def test_stylesheet_defines_the_colour_properties(served_assets: Path) -> None:
    css = (served_assets / "app.css").read_text(encoding="utf-8")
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


W4_MODULES = ("repos.js", "pages/repos.js", "pages/save.js")


def test_pipeline_page_has_no_save_dialog(served_assets: Path) -> None:
    path = served_assets / "pages" / "pipeline.js"
    assert path.is_file(), "pages/pipeline.js must exist"
    text = path.read_text(encoding="utf-8")
    assert "save-dialog" not in text
    assert "Save to this checkout" not in text


def test_toolbar_links_to_the_save_page(served_assets: Path) -> None:
    text = (served_assets / "extensions.js").read_text(encoding="utf-8")
    assert "#/save/" in text
    assert "Review and save" in text


def test_new_page_modules_have_no_injection_sinks(served_assets: Path) -> None:
    missing = [name for name in W4_MODULES if not (served_assets / name).is_file()]
    assert missing == []
    violations = [
        f"{sink} in {name}"
        for name in W4_MODULES
        for sink in ("innerHTML", "insertAdjacentHTML", "document.write")
        if sink in (served_assets / name).read_text(encoding="utf-8")
    ]
    assert violations == []


def test_save_page_keeps_the_stale_behaviour_of_the_dialog(served_assets: Path) -> None:
    logic = served_assets / "repos.js"
    page = served_assets / "pages" / "save.js"
    assert logic.is_file(), "static/repos.js must exist"
    assert page.is_file(), "pages/save.js must exist"
    text = logic.read_text(encoding="utf-8") + page.read_text(encoding="utf-8")
    assert "The files changed on disk" in text
    assert "Keep my version open" in text
    assert "Reload from GitHub" in text


DRYRUN_MODULES = ("stream.js", "pages/dryrun.js")


def test_extensions_registers_the_dry_run_toolbar_entry(served_assets: Path) -> None:
    extensions = (served_assets / "extensions.js").read_text(encoding="utf-8")
    assert '"Dry-run"' in extensions
    assert "#/dryrun/" in extensions


def test_dry_run_page_never_puts_the_token_in_a_url(served_assets: Path) -> None:
    page = served_assets / "pages" / "dryrun.js"
    assert page.is_file(), "pages/dryrun.js must exist"
    text = page.read_text(encoding="utf-8")
    assert "EventSource" not in text
    assert "token=" not in text


def test_dry_run_modules_have_no_injection_sinks(served_assets: Path) -> None:
    missing = [name for name in DRYRUN_MODULES if not (served_assets / name).is_file()]
    assert missing == []
    violations = [
        f"{sink} in {name}"
        for name in DRYRUN_MODULES
        for sink in ("innerHTML", "insertAdjacentHTML", "document.write")
        if sink in (served_assets / name).read_text(encoding="utf-8")
    ]
    assert violations == []


CREDENTIALS_MODULE = "credentials.js"


def test_credentials_module_is_a_plain_browser_module(served_assets: Path) -> None:
    path = served_assets / CREDENTIALS_MODULE
    assert path.is_file(), "static/credentials.js must exist"
    text = path.read_text(encoding="utf-8")
    assert "export function summarise" in text
    assert "export function cardLine" in text
    assert "export function saveButtonLabel" in text
    for forbidden in ("localStorage", "sessionStorage", "console.", "location"):
        assert forbidden not in text


def test_extensions_registers_one_inspector_and_one_save_section(served_assets: Path) -> None:
    extensions = (served_assets / "extensions.js").read_text(encoding="utf-8")
    credentials = (served_assets / CREDENTIALS_MODULE).read_text(encoding="utf-8")
    assert "./credentials.js" in extensions
    assert "credentialsInspectorSection" in extensions
    assert "credentialsSaveSection" in extensions
    assert "export const credentialsInspectorSection" in credentials
    assert "export const credentialsSaveSection" in credentials


def test_credentials_module_has_no_injection_sinks(served_assets: Path) -> None:
    path = served_assets / CREDENTIALS_MODULE
    assert path.is_file(), "static/credentials.js must exist"
    text = path.read_text(encoding="utf-8")
    assert [
        sink for sink in ("innerHTML", "insertAdjacentHTML", "document.write") if sink in text
    ] == []


LIBRARY_MODULES = ("library.js", "pages/library.js")


def test_library_modules_have_no_injection_sinks(served_assets: Path) -> None:
    missing = [name for name in LIBRARY_MODULES if not (served_assets / name).is_file()]
    assert missing == []
    violations = [
        f"{sink} in {name}"
        for name in LIBRARY_MODULES
        for sink in ("innerHTML", "insertAdjacentHTML", "document.write")
        if sink in (served_assets / name).read_text(encoding="utf-8")
    ]
    assert violations == []


def test_index_html_does_not_load_hosted_files(served_assets: Path) -> None:
    html = (served_assets / "index.html").read_text(encoding="utf-8")
    for name in ("hosted.js", "hosted.css", "bridge.js"):
        assert name not in html


def test_laptop_route_table_has_no_hosted_page(served_assets: Path) -> None:
    routes = (served_assets / "routes.js").read_text(encoding="utf-8")
    assert "hosted" not in routes.lower()


# ── the laptop page connected to my-ci ─────────────────────────────────────

MY_CI_LAPTOP_MODULES = ("my-ci-laptop.js", "pages/my-ci.js")
NETWORK_APIS = ("fetch(", "XMLHttpRequest", "WebSocket", "EventSource", "sendBeacon", "postMessage")


def test_the_my_ci_laptop_modules_exist_and_have_no_injection_sinks(served_assets: Path) -> None:
    missing = [name for name in MY_CI_LAPTOP_MODULES if not (served_assets / name).is_file()]
    assert missing == []
    violations = [
        f"{sink} in {name}"
        for name in MY_CI_LAPTOP_MODULES
        for sink in ("innerHTML", "insertAdjacentHTML", "document.write")
        if sink in (served_assets / name).read_text(encoding="utf-8")
    ]
    assert violations == []


def test_the_my_ci_laptop_modules_hold_no_storage_console_or_literal_url(
    served_assets: Path,
) -> None:
    missing = [name for name in MY_CI_LAPTOP_MODULES if not (served_assets / name).is_file()]
    assert missing == []
    leaks = [
        f"{banned} in {name}"
        for name in MY_CI_LAPTOP_MODULES
        for banned in ("localStorage", "sessionStorage", "console.")
        if banned in (served_assets / name).read_text(encoding="utf-8")
    ]
    assert leaks == []
    external = [
        name
        for name in MY_CI_LAPTOP_MODULES
        if EXTERNAL_URL.search(
            (served_assets / name).read_text(encoding="utf-8").replace(SVG_NAMESPACE, "")
        )
    ]
    assert external == []


def test_the_my_ci_laptop_modules_name_no_network_api(served_assets: Path) -> None:
    missing = [name for name in MY_CI_LAPTOP_MODULES if not (served_assets / name).is_file()]
    assert missing == []
    leaks = [
        f"{api} in {name}"
        for name in MY_CI_LAPTOP_MODULES
        for api in NETWORK_APIS
        if api in (served_assets / name).read_text(encoding="utf-8")
    ]
    assert leaks == []


def test_routes_registry_lists_the_my_ci_page(served_assets: Path) -> None:
    routes = (served_assets / "routes.js").read_text(encoding="utf-8")
    assert "pages/my-ci.js" in routes
    assert "/my-ci/:owner/:name" in routes


def test_hosted_entry_does_not_import_the_laptop_page(served_assets: Path) -> None:
    assert (served_assets / "my-ci-laptop.js").is_file()
    assert (served_assets / "pages" / "my-ci.js").is_file()
    hosted = (served_assets / "hosted.js").read_text(encoding="utf-8")
    assert "my-ci-laptop" not in hosted
    assert "pages/my-ci" not in hosted
    for name in ("pages/hosted-pipeline.js", "pages/hosted-save.js", "hosted-model.js"):
        text = (served_assets / name).read_text(encoding="utf-8")
        assert "my-ci-laptop" not in text, name
        assert "pages/my-ci" not in text, name


def test_every_my_ci_control_is_a_native_element_with_a_label(served_assets: Path) -> None:
    text = (served_assets / "pages" / "repos.js").read_text(encoding="utf-8")
    assert 'role="button"' not in text.lower()
    assert "runs on my-ci" in text.lower()
    assert "Edit my-ci pipeline" in text
