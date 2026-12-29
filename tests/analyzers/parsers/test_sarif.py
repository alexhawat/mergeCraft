"""SARIF 2.1.0 ingest and export (D3)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from tests.analyzers.support import FIXTURES_DIR

if TYPE_CHECKING:
    from mergecraft.analyzers.finding import Finding
    from mergecraft.analyzers.manifest import AnalyzerManifest


@pytest.mark.parametrize(
    "fixture_name",
    [
        "sarif/actionlint-minimal.sarif.json",
        "sarif/zizmor-minimal.sarif.json",
        "sarif/hadolint-minimal.sarif.json",
    ],
)
def test_ingest_recorded_sarif_fixtures(fixture_name: str) -> None:
    import mergecraft.analyzers.manifest as manifest
    import mergecraft.analyzers.parsers.sarif as sarif

    raw = (FIXTURES_DIR / fixture_name).read_text(encoding="utf-8")
    tool = fixture_name.split("/")[1].split("-")[0]
    m = manifest.load_manifest_file(Path(f"src/mergecraft/analyzers/catalog/{tool}.yaml"))
    findings = sarif.parse_sarif(raw, manifest=m, repo_root=Path("."))
    assert len(findings) >= 1
    assert all(f.source == "analyzer" for f in findings)


def test_sarif_level_maps_to_taxonomy_severity() -> None:
    import mergecraft.analyzers.manifest as manifest
    import mergecraft.analyzers.parsers.sarif as sarif

    raw = (FIXTURES_DIR / "sarif/actionlint-minimal.sarif.json").read_text(encoding="utf-8")
    m = manifest.load_manifest_file(
        Path("tests/analyzers/fixtures/manifests/valid-actionlint.yaml")
    )
    findings = sarif.parse_sarif(raw, manifest=m, repo_root=Path("."))
    assert findings[0].severity == "Major"


def test_artifact_location_resolves_to_repo_relative_path() -> None:
    import mergecraft.analyzers.manifest as manifest
    import mergecraft.analyzers.parsers.sarif as sarif

    raw = (FIXTURES_DIR / "sarif/hadolint-minimal.sarif.json").read_text(encoding="utf-8")
    m = manifest.load_manifest_file(
        Path("tests/analyzers/fixtures/manifests/valid-actionlint.yaml")
    )
    findings = sarif.parse_sarif(raw, manifest=m, repo_root=Path("."))
    assert findings[0].path == "Dockerfile"


def test_export_round_trips_to_valid_sarif() -> None:
    import mergecraft.analyzers.finding as finding_mod
    import mergecraft.analyzers.sarif as sarif_mod

    sample = finding_mod.make_finding(
        tool="actionlint",
        rule_id="syntax-check",
        category="Maintainability & Code Quality",
        severity="Major",
        confidence="certain",
        message="broken workflow",
        path=".github/workflows/broken.yml",
        start_line=2,
        end_line=2,
        source="analyzer",
    )
    exported = sarif_mod.export_sarif([sample])
    sarif_mod.validate_sarif_document(exported)
    assert exported["runs"][0]["results"][0]["ruleId"] == "syntax-check"


# --------------------------------------------------------------------------- #
# A URI that cannot be mapped into the repo must be labelled as such, never
# shortened into a plausible-looking file that happens to exist at the root.
# --------------------------------------------------------------------------- #

_OUTSIDE_LABEL = "outside repository root"
_ACTIONLINT_MANIFEST = Path("tests/analyzers/fixtures/manifests/valid-actionlint.yaml")


def _sarif_document(uri: str, *, uri_base_id: str | None = None) -> str:
    artifact: dict[str, str] = {"uri": uri}
    if uri_base_id is not None:
        artifact["uriBaseId"] = uri_base_id
    return json.dumps(
        {
            "version": "2.1.0",
            "runs": [
                {
                    "tool": {"driver": {"name": "actionlint"}},
                    "results": [
                        {
                            "ruleId": "syntax-check",
                            "level": "warning",
                            "message": {"text": "outside-root fixture"},
                            "locations": [
                                {
                                    "physicalLocation": {
                                        "artifactLocation": artifact,
                                        "region": {"startLine": 3},
                                    }
                                }
                            ],
                        }
                    ],
                }
            ],
        }
    )


def _actionlint_manifest() -> AnalyzerManifest:
    import mergecraft.analyzers.manifest as manifest

    return manifest.load_manifest_file(_ACTIONLINT_MANIFEST)


def test_result_without_locations_keeps_the_rest_of_the_report(tmp_path: Path) -> None:
    """A locationless SARIF result is body-only, not a report-wide parse error."""
    import mergecraft.analyzers.parsers as parsers
    from mergecraft.analyzers.parsers._common import NO_LOCATION_PATH
    from mergecraft.analyzers.registry import get_manifest

    raw = json.dumps(
        {
            "version": "2.1.0",
            "runs": [
                {
                    "tool": {"driver": {"name": "actionlint"}},
                    "results": [
                        {
                            "ruleId": "locationless",
                            "level": "warning",
                            "message": {"text": "no location"},
                        },
                        {
                            "ruleId": "located",
                            "level": "error",
                            "message": {"text": "located"},
                            "locations": [
                                {
                                    "physicalLocation": {
                                        "artifactLocation": {"uri": "src/app.py"},
                                        "region": {"startLine": 3},
                                    }
                                }
                            ],
                        },
                    ],
                }
            ],
        }
    )

    findings = parsers.parse_output(raw, manifest=get_manifest("actionlint"), repo_root=tmp_path)

    assert [finding.rule_id for finding in findings] == ["locationless", "located"]
    assert findings[0].path == NO_LOCATION_PATH
    assert findings[0].start_line is None
    assert findings[0].end_line is None
    assert findings[1].path == "src/app.py"


def test_file_uri_outside_the_root_is_not_shortened_to_a_basename(tmp_path: Path) -> None:
    """The basename of an out-of-root ``file://`` can be a real, unrelated file."""
    import mergecraft.analyzers.parsers.sarif as sarif

    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    (repo_root / "README").write_text("a real file at the repo root\n", encoding="utf-8")

    findings = sarif.parse_sarif(
        _sarif_document("file:///etc/README"),
        manifest=_actionlint_manifest(),
        repo_root=repo_root,
    )

    assert findings[0].path != "README"
    assert any(_OUTSIDE_LABEL in line for line in findings[0].evidence)


def test_bare_absolute_path_outside_the_root_keeps_its_path_and_is_labelled(
    tmp_path: Path,
) -> None:
    """A runner path is kept verbatim and labelled, never stripped of its prefix."""
    import mergecraft.analyzers.parsers.sarif as sarif

    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    uri = "/home/runner/work/mergeCraft/mergeCraft/README"

    findings = sarif.parse_sarif(
        _sarif_document(uri), manifest=_actionlint_manifest(), repo_root=repo_root
    )

    assert findings[0].path == uri
    assert any(_OUTSIDE_LABEL in line for line in findings[0].evidence)


def test_srcroot_escape_error_names_the_uri(tmp_path: Path) -> None:
    """The rejection is correct; the message must say which URI caused it."""
    import mergecraft.analyzers.parsers.sarif as sarif

    repo_root = tmp_path / "repo"
    repo_root.mkdir()

    with pytest.raises(ValueError, match=r"passwd") as exc_info:
        sarif.parse_sarif(
            _sarif_document("../../etc/passwd", uri_base_id="%SRCROOT%"),
            manifest=_actionlint_manifest(),
            repo_root=repo_root,
        )

    assert "../../etc/passwd" in str(exc_info.value)


def test_file_uri_inside_the_root_still_resolves_repo_relative(tmp_path: Path) -> None:
    """A path that does map into the repo keeps resolving to its relative form."""
    import mergecraft.analyzers.parsers.sarif as sarif

    repo_root = tmp_path / "repo"
    target = repo_root / "src" / "app.py"
    target.parent.mkdir(parents=True)
    target.write_text("x = 1\n", encoding="utf-8")

    findings = sarif.parse_sarif(
        _sarif_document(f"file://{target}"),
        manifest=_actionlint_manifest(),
        repo_root=repo_root,
    )

    assert findings[0].path == "src/app.py"


def _edge_case_findings() -> dict[str, Finding]:
    import mergecraft.analyzers.parsers.sarif as sarif
    import mergecraft.analyzers.registry as registry

    raw = (FIXTURES_DIR / "sarif/parser-edge-cases.sarif.json").read_text(encoding="utf-8")
    findings = sarif.parse_sarif(
        raw, manifest=registry.get_manifest("semgrep"), repo_root=Path(".")
    )
    return {finding.rule_id: finding for finding in findings}


def test_level_none_result_does_not_discard_the_report() -> None:
    """SARIF §3.27.10 allows ``level: none``; the error next to it must survive."""
    by_rule = _edge_case_findings()
    assert by_rule["real-error"].severity == "Major"
    assert by_rule["informational-note"].severity == "Trivial"


def test_non_problem_result_kinds_are_not_findings() -> None:
    assert "passed-check" not in _edge_case_findings()


def test_percent_encoded_relative_uri_is_decoded() -> None:
    assert _edge_case_findings()["encoded-uri"].path == "src/my file.py"


def test_rule_index_and_extension_rules_resolve_id_and_level() -> None:
    by_rule = _edge_case_findings()
    assert by_rule["indexed-error"].severity == "Major"
    assert by_rule["indexed-error"].start_line == 7
    assert by_rule["pack/injection"].severity == "Major"
    assert "unknown" not in by_rule


def test_only_accepted_suppressions_hide_a_result() -> None:
    by_rule = _edge_case_findings()
    assert "rejected-suppression" in by_rule
    assert "under-review-suppression" in by_rule
    assert "accepted-suppression" not in by_rule
    assert "bare-suppression" not in by_rule


def test_edge_case_fixture_parses_to_exactly_the_expected_findings() -> None:
    assert sorted(_edge_case_findings()) == [
        "encoded-uri",
        "indexed-error",
        "informational-note",
        "pack/injection",
        "real-error",
        "rejected-suppression",
        "under-review-suppression",
    ]
