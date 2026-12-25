"""Catalog documentation enforcement and ANALYZERS.md generation (C6)."""

from __future__ import annotations

import re
from pathlib import Path
from typing import TYPE_CHECKING

from mergecraft.analyzers.manifest import (
    AnalyzerManifest,
    ManagedProvisioning,
    ManifestValidationError,
    load_manifest_file,
    managed_provisioning,
    validate_manifest,
)
from mergecraft.analyzers.registry import load_catalog

if TYPE_CHECKING:
    from collections.abc import Iterable

_REPO_ROOT = Path(__file__).resolve().parents[3]
_DEFAULT_FIXTURE_ROOT = _REPO_ROOT / "tests" / "analyzers" / "fixtures"
_DEFAULT_DOC_PATH = _REPO_ROOT / "docs" / "ANALYZERS.md"
_TABLE_ROW_RE = re.compile(r"^\|\s*`([^`]+)`\s*\|")


class CatalogIntegrityError(ValueError):
    """Raised when a manifest fails the ship gate (fixture, doc row, severity_map)."""


def parse_analyzers_doc(path: Path) -> set[str]:
    """Return analyzer ids declared in ``docs/ANALYZERS.md`` table rows."""
    if not path.is_file():
        return set()
    ids: set[str] = set()
    for line in path.read_text(encoding="utf-8").splitlines():
        match = _TABLE_ROW_RE.match(line.strip())
        if match is not None:
            ids.add(match.group(1))
    return ids


def _fixture_candidates(manifest: AnalyzerManifest, *, fixture_root: Path) -> tuple[Path, ...]:
    """Fixture paths of the kind ``manifest.parser`` reads: SARIF or native output."""
    if manifest.parser == "sarif":
        return (fixture_root / "sarif" / f"{manifest.id}-minimal.sarif.json",)
    return (
        fixture_root / "native" / f"{manifest.id}-minimal.json",
        fixture_root / "native" / f"{manifest.id}-minimal.jsonl",
        fixture_root / "native" / f"{manifest.id}-minimal.txt",
    )


def _parser_fixture(manifest: AnalyzerManifest, *, fixture_root: Path) -> Path | None:
    for path in _fixture_candidates(manifest, fixture_root=fixture_root):
        if path.is_file():
            return path
    return None


def manifest_has_fixture(
    manifest: AnalyzerManifest,
    *,
    fixture_root: Path | None = None,
) -> bool:
    """Return whether a fixture of the kind the wired parser reads exists for ``manifest``."""
    from mergecraft.analyzers.trust import IN_PROCESS_ANALYZER_IDS

    root = fixture_root or _DEFAULT_FIXTURE_ROOT
    if manifest.id in IN_PROCESS_ANALYZER_IDS:
        return (root / manifest.id / f"{manifest.id}-minimal.yaml").is_file()
    return _parser_fixture(manifest, fixture_root=root) is not None


def fixture_parse_error(
    manifest: AnalyzerManifest,
    *,
    fixture_root: Path | None = None,
) -> str | None:
    """Run the wired parser on the manifest's fixture; return why it fails, else ``None``.

    The fixture must parse to at least one finding, each with a non-empty path
    and a line that is absent (file-level, e.g. a lockfile) or ``>= 1``. This
    is what catches a manifest wired to a parser for another tool's format.
    """
    from mergecraft.analyzers.parsers import get_parser
    from mergecraft.analyzers.trust import IN_PROCESS_ANALYZER_IDS

    if manifest.id in IN_PROCESS_ANALYZER_IDS:
        return None
    root = fixture_root or _DEFAULT_FIXTURE_ROOT
    fixture = _parser_fixture(manifest, fixture_root=root)
    if fixture is None:
        return f"{manifest.id} missing test fixture under {root}"
    try:
        parser = get_parser(manifest.parser)
        findings = parser(
            fixture.read_text(encoding="utf-8"), manifest=manifest, repo_root=fixture.parent
        )
    except (KeyError, ValueError) as exc:
        return f"{manifest.id} parser {manifest.parser!r} cannot read {fixture.name}: {exc}"
    if not findings:
        return f"{manifest.id} parser {manifest.parser!r} found nothing in {fixture.name}"
    for finding in findings:
        if not finding.path or (finding.start_line is not None and finding.start_line < 1):
            return (
                f"{manifest.id} parser {manifest.parser!r} produced an unanchored finding "
                f"from {fixture.name} (path={finding.path!r}, line={finding.start_line!r})"
            )
    return None


def severity_map_complete(manifest: AnalyzerManifest) -> bool:
    """Return whether ``manifest.severity_map`` covers every native parser level."""
    try:
        validate_manifest(manifest, strict_severity_map=True, check_provenance=False)
    except ManifestValidationError:
        return False
    return True


def validate_manifest_ship_gate(
    manifest_path: Path,
    *,
    fixture_root: Path | None = None,
    doc_path: Path | None = None,
) -> None:
    """Validate one manifest satisfies fixture, doc row, and severity_map requirements.

    The fixture is not only required to exist: the wired parser must read it.
    """
    try:
        manifest = load_manifest_file(
            manifest_path, strict_severity_map=False, check_provenance=True
        )
    except ManifestValidationError as exc:
        raise CatalogIntegrityError(str(exc)) from exc
    root = fixture_root or _DEFAULT_FIXTURE_ROOT
    if not manifest_has_fixture(manifest, fixture_root=root):
        msg = f"{manifest.id} missing test fixture under {root}"
        raise CatalogIntegrityError(msg)
    parse_error = fixture_parse_error(manifest, fixture_root=root)
    if parse_error is not None:
        raise CatalogIntegrityError(parse_error)
    if not severity_map_complete(manifest):
        msg = f"{manifest.id} severity_map incomplete for parser {manifest.parser!r}"
        raise CatalogIntegrityError(msg)
    docs = doc_path or _DEFAULT_DOC_PATH
    if docs.is_file():
        doc_ids = parse_analyzers_doc(docs)
        if manifest.id not in doc_ids:
            msg = f"{manifest.id} missing docs/ANALYZERS.md row"
            raise CatalogIntegrityError(msg)


def validate_catalog(
    *,
    fixture_root: Path | None = None,
    doc_path: Path | None = None,
) -> None:
    """Validate every shipped catalog manifest (CI gate)."""
    docs = doc_path or _DEFAULT_DOC_PATH
    root = fixture_root or _DEFAULT_FIXTURE_ROOT
    if not docs.is_file():
        msg = "docs/ANALYZERS.md must exist"
        raise CatalogIntegrityError(msg)
    doc_ids = parse_analyzers_doc(docs)
    catalog_dir = Path(__file__).resolve().parent / "catalog"
    for path in sorted(catalog_dir.glob("*.yaml")):
        validate_manifest_ship_gate(
            path,
            fixture_root=root,
            doc_path=docs,
        )
    catalog_ids = {m.id for m in load_catalog()}
    orphan_docs = sorted(doc_ids - catalog_ids)
    if orphan_docs:
        msg = f"docs/ANALYZERS.md lists unknown ids: {orphan_docs}"
        raise CatalogIntegrityError(msg)


def _default_enabled_label(value: bool | str) -> str:
    if value is True:
        return "enabled"
    if value is False:
        return "disabled"
    return "auto"


def _shell_trust_matrix_lines() -> list[str]:
    """Render the runtime x shell x trust x mode matrix from the live predicates.

    Every cell is computed by calling the predicates the pipeline itself calls
    (`evaluate_manifest_for_shell`, `evaluate_manifest_for_tier`,
    `evaluate_manifest_for_mode`) over the real catalog, so the published matrix
    cannot drift away from the code that enforces it (#35 D5, #38 D8/D9).
    """
    from mergecraft.analyzers.trust import (
        IN_PROCESS_ANALYZER_IDS,
        SHELL_DISABLED_ELIGIBLE_RUNTIMES,
        evaluate_manifest_for_mode,
        evaluate_manifest_for_shell,
        evaluate_manifest_for_tier,
        resolve_effective_analyzers_mode,
        resolve_selection_tier,
    )

    manifests = sorted(load_catalog(), key=lambda m: m.id)

    def _selected(*, tier: str, mode: str, shell: str) -> list[str]:
        """Replay the pipeline's own skip chain for one cell."""
        effective = resolve_effective_analyzers_mode(mode=mode, tier=tier)  # type: ignore[arg-type]  # — mode/tier are str loop vars; callee expects Literal narrowings
        selection_tier = resolve_selection_tier(mode=effective, tier=tier)  # type: ignore[arg-type]  # — effective/tier are str; callee expects Literal narrowings
        chosen: list[str] = []
        for manifest in manifests:
            if evaluate_manifest_for_tier(manifest=manifest, tier=selection_tier).skipped:
                continue
            if evaluate_manifest_for_shell(manifest=manifest, shell=shell).skipped:
                continue
            if evaluate_manifest_for_mode(manifest=manifest, mode=effective).skipped:
                continue
            chosen.append(manifest.id)
        return chosen

    total = len(manifests)
    counts: dict[tuple[str, str], int] = {}
    for manifest in manifests:
        key = (manifest.runtime, manifest.trust)
        counts[key] = counts.get(key, 0) + 1

    lines = [
        "",
        "## Runtime x shell x trust x mode",
        "",
        "Which analyzers run is decided on four independent axes. Each can skip a",
        "manifest with a named reason — a skip is an outcome, never a failure, and it",
        "appears as an `unavailable` row in the Analyzers pre-merge summary.",
        "",
        "- **shell** (`shell:` in the workflow) — may mergeCraft execute anything the",
        "  PR could have written? Enforced by `evaluate_manifest_for_shell()`.",
        "- **trust** (derived from the event) — `pull_request_target` and fork-head PRs",
        "  are `untrusted`. Enforced by `evaluate_manifest_for_tier()`.",
        "- **egress** (declared ``network_allowlist``) — on untrusted events",
        "  (`pull_request_target` or a fork-head PR), an analyzer that declares a",
        "  non-empty allowlist is skipped with a named *egress policy* reason rather",
        "  than granted host networking or left to fail as `unavailable`. Trusted",
        "  events (`workflow_dispatch`, same-repo `pull_request`) keep today's",
        "  behaviour: a declared allowlist drops network isolation so",
        "  `osv-scanner`, `trivy`, `govulncheck`, and `bundler-audit` can reach",
        "  their upstreams. On runners where `ip netns`, veth, and iptables are",
        "  available, an operator may opt into the host FORWARD backend only in",
        "  a disposable credential-free isolated runtime by setting",
        "  `MERGECRAFT_FILTERED_EGRESS_ISOLATED_RUNTIME=1` in its parent environment.",
        "  It is not a repo config field or an Action input. The GitHub Action",
        "  image typically lacks `CAP_NET_ADMIN` / `CAP_SYS_ADMIN` for that host",
        "  path, so it falls back to a userspace backend (user+net namespace plus a",
        "  parent TCP relay). That backend is refused when mergeCraft runs as root,",
        "  because its user namespace maps root to root and the analyzer's",
        "  privilege drop could not take effect (`build_analyzer_sandbox_argv_for_run()`",
        "  raises, and the analyzer ends as `unavailable`). The Action image runs",
        "  mergeCraft as root, so **in the Action container allowlisted network",
        "  analyzers such as `osv-scanner` and `trivy` do not run on untrusted",
        "  pull requests**; they run on trusted events, and on a non-root runner",
        "  where the userspace backend is available.",
        "  The host-FORWARD opt-in asserts external filesystem isolation; the",
        "  network backend does not provide host filesystem confidentiality.",
        "  Within either backend, untrusted allowlisted analyzers are confined to",
        "  the *IP addresses* the declared hosts resolved to at setup time",
        "  (sandbox enforcement, not `HTTP_PROXY`) — not the hostnames themselves.",
        "  Enforcement is by IP, so a CDN-hosted allowlist entry admits every",
        "  other domain that shares its IP, and setup-time resolution can drift",
        "  from what the analyzer resolves inside the netns for a load-balanced",
        "  upstream. A loopback CONNECT proxy in",
        "  `tests/analyzers/support_allowlist_proxy.py` encodes the same hostname",
        "  allowlist for unit tests. Enforced by",
        "  `evaluate_analyzer_egress_policy()`, `filtered_egress_available()`,",
        "  and `build_analyzer_sandbox_argv_for_run()`.",
        "  Analyzer capabilities are dropped after mount setup, preventing",
        "  namespace switching or enabling IPv6 again; on a root orchestrator the",
        "  analyzers drop capabilities **and** UID. The isolated runtime must",
        "  use direct `unshare`; sudo-based backends are refused because sudo",
        "  cannot safely carry the private payload-environment descriptor.",
        "  Namespace helpers receive a minimal trusted environment. Payload",
        "  environment values travel through a private descriptor and are",
        "  restored only after capabilities are dropped, never in process argv.",
        "  Analyzer timeouts kill the namespace init process and its descendants.",
        "  The runtime must provision tools and libraries readable without DAC override; private",
        "  installs owned by another user are intentionally inaccessible.",
        "  Host INPUT destinations",
        "  are always denied, IPv6 is disabled, and",
        "  allowed IPv4 destinations admit every port/protocol. DNS permits",
        "  arbitrary query names to configured external IPv4 resolvers (TCP/UDP",
        "  port 53); DNS tunneling and shared-IP domains remain limitations.",
        "  Loopback-only host resolvers cannot serve a namespace; configure an",
        "  external resolver explicitly. Sessions require operator-enabled IPv4",
        "  forwarding and never change the host's forwarding setting. Cleanup",
        "  only removes owned state; forced termination may require operator",
        "  cleanup of named resources, rather than a sweep of other sessions.",
        "- **mode** (`analyzers:` in the workflow) — `off | auto | full |",
        "  untrusted-only`. Enforced by `evaluate_manifest_for_mode()` plus",
        "  `resolve_selection_tier()`.",
        "",
        "### What untrusted and trusted runs get",
        "",
        "- **Untrusted tier** (fork heads, `pull_request_target`): analyzers run in a",
        "  pid + net + mount namespace with the source read-only, a private tmpfs,",
        "  capabilities dropped, memory and process limits, and a timeout that kills",
        "  the whole namespace. If the runner cannot provide that isolation, the",
        "  analyzer does not run: it is a named skip, or an `unavailable` row.",
        "  Binaries come only from mergeCraft's pinned managed cache or a container;",
        "  nothing under the checkout is probed or executed (`resolve_analyzer()`).",
        "  Scanners read rules and configuration from mergeCraft's bundled files or",
        "  the base revision, never from the PR head, and a PR that changes a scanner",
        "  config, ignore or plugin file produces a `scanner-config-changed` finding",
        "  (`scanner_config_change_findings()`).",
        "  Analyzer selection and settings (`analyzers.*`, including",
        "  `analyzers.pattern.backend` and the `sgconfig.yml` that enables ast-grep)",
        "  come from the run's pinned settings, the base revision or built-in",
        "  defaults; a change to `.mergecraft/config.yaml` or",
        "  `.mergecraft/config.local.yaml` is reported as `scanner-config-changed` too.",
        "  `osv-scanner` and `trivy` compare each dependency manifest with its copy in",
        "  the base revision; companion `*.base.*` files in the tree are a baseline on",
        "  the trusted tier only. Impact extraction pins ast-grep's root config.",
        "  The withdrawn-findings list comes from the run's pinned learnings copy or,",
        "  without one, from the base revision.",
        "- **Trusted tier** (`workflow_dispatch`, same-repo `pull_request`): analyzers",
        "  run in the orchestrator's trust domain, with no namespace, no network",
        "  isolation and no resource limits (on a root orchestrator the payload still",
        "  drops to the agent user with capabilities cleared), and may execute",
        "  repo-authored tool configuration (for example linter plugins). The tier is a statement that",
        "  the head is trusted, not a sandbox. Namespace wrapping and limits apply to",
        "  a trusted run only when a filtered-egress session is in use.",
        "",
        "On both tiers `osv-scanner` and `trivy` report the advisories a change",
        "introduces. A dependency manifest that is new in the change is compared with",
        "an empty baseline; one whose baseline cannot be read is still scanned and its",
        "advisories are reported with novelty unknown; a manifest the change removes",
        "leaves nothing to scan.",
        "",
        "On macOS, `sandbox-exec` is the MCP-shell backend (reads limited to the",
        "workspace, system paths and common toolchain directories, with the rest",
        "of `$HOME` denied; workspace-only writes,",
        "`.git` write denied, network denied). It is not an analyzer isolation",
        "backend: Linux capability probes are skipped, untrusted analyzers are",
        "refused before launch, and trusted analyzer argv is not wrapped.",
        "Trusted local `--shell enabled` is an explicit execution permission, not",
        "an isolation guarantee; incomplete isolation produces a warning.",
        "Use `MERGECRAFT_DISPOSABLE_LINUX=1 make test-filtered-egress` as root",
        "only on a disposable Linux runner to exercise the real kernel boundary.",
        "This test cannot prove the standard Docker Action supports that boundary.",
        "",
        "Under `shell: disabled`, eligible runtimes are "
        + " and ".join(
            f"`{value}`" for value in sorted(SHELL_DISABLED_ELIGIBLE_RUNTIMES, reverse=True)
        )
        + ".",
        "Their argv is copied verbatim out of a manifest mergeCraft ships, and a binary",
        "the repo provides may not stand in for the pinned one, so nothing the PR",
        "authored is executed. `runtime: repo-native` stays withheld because it exists",
        "to run the *repo's* tool against the *repo's* config.",
        "",
        "| runtime | trust | `shell: disabled` | `shell: restricted` / `enabled` |",
        "|---------|-------|-------------------|----------------------------------|",
    ]
    for runtime in ("repo-native", "managed", "container"):
        for trust in ("trusted", "untrusted"):
            count = counts.get((runtime, trust), 0)
            if not count:
                continue
            eligible = runtime in SHELL_DISABLED_ELIGIBLE_RUNTIMES
            if not eligible:
                disabled_cell = "withheld — `runtime` needs repo-provided tooling"
            elif trust == "trusted":
                disabled_cell = "runs on trusted events; skipped with a reason on untrusted ones"
            else:
                disabled_cell = "**runs** (pinned binary only)"
            other_cell = (
                "runs" if trust == "untrusted" else "runs on trusted events; skipped on untrusted"
            )
            lines.append(f"| `{runtime}` ({count}) | `{trust}` | {disabled_cell} | {other_cell} |")

    if IN_PROCESS_ANALYZER_IDS:
        exception_ids = ", ".join(f"`{value}`" for value in sorted(IN_PROCESS_ANALYZER_IDS))
        lines.extend(
            [
                "",
                f"One documented exception to the runtime row: {exception_ids}. They declare",
                "`runtime: repo-native` but `resolve_analyzer()` special-cases them before the",
                "repo-binary preference is consulted and `run_adapter()` executes them",
                "in-process — no subprocess, no argv, nothing the PR authored is run. The",
                "runtime axis asks whether PR content could steer what executes; for these",
                "the answer is no, so they stay eligible (#38).",
                "",
                "`antislop` is `trust: trusted` and `default_enabled: false`. Enabling it via",
                "`analyzers.overrides` on untrusted fork runs still no-ops when the trust axis",
                "skips trusted-only analyzers — opt in only on trusted events.",
            ]
        )

    lines.extend(
        [
            "",
            "### The `analyzers:` mode axis",
            "",
            "`untrusted-only` runs only analyzers that need no secrets, no network and no",
            "PR-authored command construction: manifest selection is evaluated at the",
            "`untrusted` tier *and* the repo-tooling gate applies whatever the shell is.",
            "On `pull_request_target` and fork-head pull requests, `auto` resolves to it",
            "— a narrowing default, so a hardened workflow gets mechanical signal without",
            "loosening `shell:`. An unrecognised `analyzers:` value resolves there too,",
            "with a warning, rather than silently widening to `auto`.",
            "",
            "`full` requests more provisioning; it is never a trust override, and cannot",
            "re-admit a manifest the tier axis skipped.",
            "",
            f"Counts below are analyzers passing selection, out of {total} shipped, with",
            "`shell: restricted` (the shell axis inert) so the mode axis is isolated.",
            "",
            "| mode | trusted event | untrusted event (`pull_request_target`, fork) |",
            "|------|---------------|-----------------------------------------------|",
        ]
    )
    for mode in ("off", "auto", "full", "untrusted-only"):
        cells: list[str] = []
        for tier in ("trusted", "untrusted"):
            if mode == "off":
                cells.append("surface not registered")
                continue
            selected = _selected(tier=tier, mode=mode, shell="restricted")
            note = ""
            if mode == "auto" and tier == "untrusted":
                note = " — `auto` ⇒ `untrusted-only`"
            cells.append(f"{len(selected)} of {total}{note}")
        # Bolded so `parse_analyzers_doc()` does not read a mode name as an
        # analyzer id — it scrapes rows whose first cell is a bare code span.
        lines.append(f"| **`{mode}`** | {cells[0]} | {cells[1]} |")

    lines.extend(
        [
            "",
            "Passing these axes is necessary, not sufficient: a `container` manifest",
            "is eligible but still reports `unavailable` wherever no container runtime is",
            "present, and the "
            f"{sum(1 for m in manifests if m.declared_unavailable)} `declared_unavailable` "
            "manifests keep their own skip reason. In the shipped Action image that leaves "
            "the `pinned download` and `pinned PyPI version` rows as the analyzers a "
            "`shell: disabled` run actually executes.",
            "",
            "Repo-declared `staticChecks` are a third thing and are **always** withheld",
            "under `shell: disabled`, on every event: they run command strings the PR",
            "author controls. They report `declared-but-cannot-run` rather than vanishing.",
            "No `analyzers:` value re-enables them.",
        ]
    )
    return lines


def _related_providers_lines() -> list[str]:
    """Render the related-providers cross-reference note.

    Lives in the generator rather than in the markdown because
    ``docs/ANALYZERS.md`` is written wholesale by ``make catalog-check`` — a
    hand-written section there is erased on the next run (#57).
    """
    return [
        "",
        "> **Provider configuration (catalog slugs, credential detection, "
        "`mergecraft auth <provider>`) is documented in "
        "[Authentication](../docs/authentication.md).** "
        "This page is the *analyzer* catalog — the rows below are "
        "deterministic, manifest-driven tools (`actionlint`, `zizmor`, "
        "`ShellCheck`, `Hadolint`, …) the reviewer runs mechanically. Model "
        "providers are not analyzers; they live in the "
        "[Authentication table](../docs/authentication.md).",
    ]


def _noise_budget_lines() -> list[str]:
    """Render the inline/deferred placement section (D14, W1)."""
    return [
        "",
        "## Noise budget",
        "",
        "Inline review comments from analyzers and the reviewing agent share a single "
        "cap of **8** slots (measured; configurable via `analyzers.inlineBudget`). "
        "Placement is deterministic:",
        "",
        "- **Inline** — highest-priority findings up to the cap. Agent findings win "
        "tie-breaks over analyzer findings at the same severity and path.",
        "- **Mechanical overflow** — `source: analyzer` / `source: ci` findings that did "
        "not earn an inline slot render as a compact `### 🔧 Mechanical findings` table "
        "(tool, rule id, path:line). mergeCraft appends this section server-side at "
        "publish time.",
        "- **Deferred overflow** — `source: agent` findings that did not earn an inline "
        "slot render in `### 🗂 Deferred findings` with severity, path, line, and the "
        "**full finding body**. This lane is non-blocking (no inline anchor) and is also "
        "server-appended at publish time so overflow reasoning is never discarded.",
        "- **Nitpicks** — `Trivial` severity or `Low value` effort never occupy inline "
        "or deferred slots; they belong in the Nitpicks section.",
    ]


def _verification_gate_lines() -> list[str]:
    """Render the verifier dispatch budget section (D11, RC3 / D2)."""
    return [
        "",
        "## Verification gate",
        "",
        "`Critical` and `Major` findings are hypotheses until the read-only "
        "`mergecraft-verifier` subagent reads the cited code. That gate applies to "
        "analyzer, CI, and agent-authored findings.",
        "",
        "Verification depth is **independent** of inline placement "
        "(`analyzers.inlineBudget`, default 8). The verifier dispatch cap is "
        "`review.verificationBudget` (default **24**), **scaled per round by "
        "`review.roundBudgets`**. Set it to **`0`** to verify every "
        "eligible finding with no cap. Three filters run in order: severity (skip "
        "`Minor`/`Trivial`), withdrawn memory (skip fingerprints already refuted under "
        "`## Withdrawn review findings`), then the verification budget — so pre-budget "
        "skips never consume slots. Over-budget fingerprints surface in "
        "`skippedOverBudget` for the open-PR ledger.",
    ]


def _sarif_upload_lines() -> list[str]:
    """Render the code-scanning upload section (#39, D13/D14).

    Lives in the generator rather than in the markdown because
    ``docs/ANALYZERS.md`` is written wholesale by ``make catalog-check`` — a
    hand-written section there is erased on the next run.
    """
    from mergecraft.analyzers.sarif_upload import UPLOADABLE_SOURCE

    return [
        "",
        "## SARIF upload to code scanning",
        "",
        "Opt-in, off by default. When enabled, mergeCraft exports the analyzer "
        "findings of a pull-request run as SARIF 2.1.0 and uploads them to GitHub "
        "code scanning, so mechanical findings stay readable when the review "
        "narrative is thin or when findings overflowed the inline comment budget.",
        "",
        "```yaml",
        "# .github/workflows/mergecraft.yml",
        "permissions:",
        "  contents: read",
        "  pull-requests: write",
        "  # Required for the upload. Without it GitHub answers 403 and mergeCraft",
        "  # logs a warning — the review still completes.",
        "  security-events: write",
        "",
        "jobs:",
        "  review:",
        "    steps:",
        "      - uses: alexhawat/mergeCraft@<sha>",
        "        with:",
        "          sarif_upload: enabled",
        "```",
        "",
        "Or in `.mergecraft/config.yaml` (the action input wins when it is set):",
        "",
        "```yaml",
        "analyzers:",
        "  sarifUpload: true",
        "```",
        "",
        "What is and is not uploaded:",
        "",
        f"- **Catalog analyzers only.** Only `source: {UPLOADABLE_SOURCE}` findings are "
        "eligible. `source: ci` findings carry truncated pipeline log excerpts and "
        "`source: agent` findings carry narrative; neither is uploaded, and raw logs "
        "never leave the process.",
        "- **The clustered, placed set.** The upload reuses the findings the pipeline "
        "already clustered and placed, not the raw analyzer output, so identical "
        "findings arrive as one alert. It is *not* truncated at the inline "
        "comment budget — the overflow is exactly what this surface exists to show.",
        "- **Trust-gated.** Each finding's analyzer must still pass this run's "
        "`trust` x `shell` x `analyzers:` selection chain — the same predicates the "
        "pipeline calls, re-evaluated at upload time. A finding from a tool with no "
        "catalog manifest cannot be gated, so it is refused.",
        "- **Redacted before serialization.** `message`, `evidence`, `remediation` "
        "and `autofix` pass through `analyzers/redact.py` while still typed "
        "`Finding`s, before SARIF is built. `path` is left intact: it becomes "
        "`artifactLocation.uri`, and mangling it would detach the alert from its "
        "file.",
        "- **Never a gate.** A rejected upload — missing permission, code scanning "
        "unavailable, transport error — is logged at `warning` and the run continues.",
        "",
        "Check-run annotations are the documented alternative surface and are not "
        "implemented: they need `checks: write` instead, cap at 50 annotations per "
        "request, and largely repeat the inline review comments mergeCraft already "
        "posts.",
    ]


_PROVISIONING_LABELS: dict[ManagedProvisioning, str] = {
    "pinned-download": "pinned download",
    "pinned-pypi": "pinned PyPI version, no hash",
    "none": "not provisioned — repo install (trusted tier) or CI SARIF only",
}


def _provisioning_label(manifest: AnalyzerManifest) -> str:
    """Render who provides this analyzer's binary for the catalog table."""
    if manifest.declared_unavailable:
        return "declared unavailable"
    status = managed_provisioning(manifest)
    if status == "not-managed":
        # repo-native runs the repository's own tool; a container manifest has no
        # image shipped by mergeCraft, so it is provisioned by nobody here.
        return "repo-native" if manifest.runtime == "repo-native" else _PROVISIONING_LABELS["none"]
    return _PROVISIONING_LABELS[status]


def generate_analyzers_doc(manifests: Iterable[AnalyzerManifest] | None = None) -> str:
    """Render ``docs/ANALYZERS.md`` from catalog manifests."""
    rows = sorted(manifests or load_catalog(), key=lambda m: m.id)
    lines = [
        "# Analyzer catalog",
        "",
        "Shipped mergeCraft catalog analyzers. Rows are generated from manifests — "
        "run ``uv run python -m mergecraft.analyzers.catalog_docs`` to refresh.",
        "",
    ]
    lines.extend(_related_providers_lines())
    lines.extend(
        [
            "",
            "| id | category | languages | default | runtime | provisioning | trust "
            "| exclusive group | notes |",
            "|----|----------|-----------|---------|---------|--------------|-------"
            "|-----------------|-------|",
        ]
    )
    for manifest in rows:
        languages = ", ".join(manifest.languages) if manifest.languages else "—"
        group = manifest.exclusive_group or "—"
        notes: list[str] = []
        if manifest.declared_unavailable:
            notes.append(manifest.declared_unavailable)
        if manifest.id == "ast-grep":
            notes.append("Substrate for a future native policy engine — not built in C3.")
        if manifest.id == "sqlfluff":
            notes.append("Dialect is mandatory — skip when repo declares none.")
        if manifest.id == "presidio":
            notes.append("Container-only; high-confidence entity types only.")
        if manifest.id == "dotenv-linter":
            notes.append("Values never printed in findings.")
        if manifest.id == "trufflehog":
            notes.append("verify off by default; impossible on fork PRs (C2).")
        if manifest.id == "phpstan":
            notes.append("No phpstan.neon/neon.dist → runs at --level=0.")
        if manifest.id == "markdownlint":
            notes.append(
                "No markdownlint config → shipped fallback disables MD060 "
                "(table-column-style) only."
            )
        if manifest.id == "self-silencing":
            notes.append(
                "In-process, diff-only: reports added suppression markers and loosened "
                "analyzer/linter config; a PR's own analyzer config is never applied to its "
                "own review."
            )
        if manifest.id == "gherkin-lint":
            notes.append(
                "Syntax/structure only — never runs scenarios or step definitions. Opt-in: "
                "runs the repo's own pinned gherkin-lint (no managed npm runtime). No "
                ".gherkin-lintrc → structure-only fallback config."
            )
        if manifest.id in ("flake8", "pylint"):
            notes.append("Legacy opt-in — disabled by default; enable via config override.")
        if manifest.id in ("phpcs", "phpmd"):
            notes.append("Legacy opt-in — disabled by default; phpstan is the default PHP signal.")
        if manifest.id == "smarty-lint":
            notes.append(
                "*.tpl extension is ambiguous (Go templates, Terraform, Smarty) — "
                "enable only when .smarty-lint.json confirms Smarty intent."
            )
        note_text = " ".join(notes) if notes else "—"
        lines.append(
            f"| `{manifest.id}` | {manifest.category} | {languages} | "
            f"{_default_enabled_label(manifest.default_enabled)} | {manifest.runtime} | "
            f"{_provisioning_label(manifest)} | {manifest.trust} | {group} | {note_text} |"
        )
    lines.extend(_shell_trust_matrix_lines())
    lines.extend(
        [
            "",
            "### Captured analyzer output",
            "",
            "Analyzer stdout and stderr are read through one reader per pipe. Each reader",
            "keeps at most 32 MiB per stream and discards the rest while it keeps reading to",
            "end-of-stream, so a chatty analyzer cannot grow the reviewer's memory and never",
            "blocks on a full pipe. The limit is enforced **while the output is read** and",
            "counts bytes: a stream of multi-byte text can be cut below 32 Mi characters.",
            "The retained head is then cut on a redaction-safe boundary, redacted, and capped",
            'for display; an over-cap stream\'s outcome carries an "exceeded … per stream"',
            "notice. A stream that carries bytes which are not valid UTF-8 is drained to",
            "end-of-stream anyway and reports a separate invalid-UTF-8 notice, never the",
            "over-cap one.",
        ]
    )
    lines.extend(
        [
            "",
            "## Overrides",
            "",
            "Enable or disable tools in ``.mergecraft/config.yaml``:",
            "",
            "```yaml",
            "analyzers:",
            "  overrides:",
            "    golangci-lint:",
            "      enabled: true",
            "```",
            "",
            "See [CONTRIBUTING-ANALYZERS.md](CONTRIBUTING-ANALYZERS.md) to add a tool.",
        ]
    )
    lines.extend(_noise_budget_lines())
    lines.extend(_verification_gate_lines())
    lines.extend(
        [
            "",
            "## Execution preference",
            "",
            "For any given gate, in order — the first that can produce a verdict wins:",
            "",
            "1. **`repo-native`** — the repo's own pinned toolchain, when this "
            "environment can run it.",
            "2. **An existing CI result** — a check run the repo *declared* as proof of "
            "that gate (#36).",
            "3. **A managed pinned binary**, then **a container**.",
            "4. **Skip, with a named reason.** A skip is never a finding.",
            "",
            "## CI evidence",
            "",
            "The Action image usually lacks `make`, the repo's venv, and its pinned "
            "toolchains, so a repo-native gate reports `unavailable` even when the "
            "consumer's own CI just proved the same thing. Declaring the mapping lets "
            "that finished CI stand in:",
            "",
            "```yaml",
            "ciEvidence:",
            "  gates:",
            "    # <mergeCraft gate name>: <exact GitHub check-run name>",
            "    lint: Verify (drift gates)",
            "  sarifArtifacts:",
            "    - ruff-sarif",
            "```",
            "",
            "- **Declared only.** mergeCraft never infers that a check run *named* "
            "`lint` proves the `lint` gate — a pull request can add a workflow with "
            "any name it likes. With no `ciEvidence` block nothing is read and no "
            "extra API call is made.",
            "- **Green only substitutes.** A declared check run that passed rewrites "
            "the gate row to `satisfied-by-ci`. A declared check run that *failed* "
            "leaves the row alone and is reported as a `source: ci` finding instead.",
            "- **CI SARIF ingest on complete wait.** Declared `sarifArtifacts` are "
            "downloaded after `wait-for-ci` reaches `state=complete` (green or red "
            "CI). mergeCraft lists workflow runs for the PR head SHA and fetches "
            "matching artifacts from those runs. Wait states `timeout`, `absent`, "
            "and `skipped` skip ingest; `workflow_dispatch` does not pre-ingest "
            "because the wait job is PR-only.",
            "- **Wait outputs required.** Forward `wait-for-ci` `state` and "
            "`failed_count` into the review job as `MERGECRAFT_CI_WAIT_STATE` / "
            "`MERGECRAFT_CI_FAILED_COUNT` (or the `CI_STATE` / `CI_FAILED_COUNT` "
            "aliases). Without `state=complete` ingest is skipped.",
            "- **`actions: read` required.** The review workflow job must grant "
            "`actions: read` so artifact download succeeds. Without it GitHub "
            "answers 403 and SARIF ingest is skipped (the review still completes).",
            "- **CI SARIF catalog.** Tools that arrive via CI SARIF when declared "
            "in `ciEvidence.sarifArtifacts` and uploaded from the consumer's "
            "`ci.yml` include **ruff**, **mypy**, **bandit**, **actionlint**, "
            "**zizmor**, **semgrep**, and **trufflehog** — artifact names follow "
            "the `<tool>-sarif` pattern and must match both config and workflow "
            "upload steps. **trufflehog**'s catalog parser is JSONL; CI converts "
            "that output to SARIF so ingest stays one path. A clean scan still "
            "uploads a valid empty-results SARIF with tool metadata, never a "
            "0-byte file.",
            "- **Reported, not blamed.** Bare check-run findings start non-blocking; "
            "SARIF `error` from declared `sarifArtifacts` keeps Major/Critical. "
            "`introduced_by_pr` stays `unknown` until `ci/blame.py` / `ci/flaky.py` "
            "attribute a finding to this PR.",
            "- **Redacted.** Log excerpts are truncated and passed through "
            "`analyzers/redact.py` before they enter a finding.",
        ]
    )
    lines.extend(_sarif_upload_lines())
    return "\n".join(lines) + "\n"


def write_analyzers_doc(path: Path | None = None) -> Path:
    """Write generated catalog documentation."""
    target = path or _DEFAULT_DOC_PATH
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(generate_analyzers_doc(), encoding="utf-8")
    return target


def main() -> None:
    """CLI entry: regenerate ANALYZERS.md and validate the catalog."""
    write_analyzers_doc()
    validate_catalog()
    from loguru import logger

    logger.info("catalog OK — {} manifests", len(load_catalog()))


if __name__ == "__main__":
    main()
