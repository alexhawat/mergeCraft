#!/usr/bin/env python3
"""Regenerate CLI, Action, workflow and configuration references.

Module: scripts.gen_reference_docs
Depends: argparse, difflib, inspect, re, sys, typing, pathlib, yaml,
    mergecraft.cli.app

Derives action-input/output tables from ``action.yml`` and the CLI command
table from the live Typer ``app`` object, splicing them into
``docs/action-reference.md`` and ``docs/cli.md`` between HTML sentinel
comments. The landing ``README.md`` keeps pointer links only (RD1).

Exports:
    main — regenerate (default) or ``--check`` the reference doc pages.
"""

from __future__ import annotations

import argparse
import difflib
import fnmatch
import inspect
import json
import re
import sys
import typing
from pathlib import Path
from typing import Any

import typer
import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
ACTION_YML_PATH = REPO_ROOT / "action.yml"
README_PATH = REPO_ROOT / "README.md"
CLI_DOC_PATH = REPO_ROOT / "docs" / "cli.md"
ACTION_DOC_PATH = REPO_ROOT / "docs" / "action-reference.md"

_ACTION_INPUTS_BEGIN = "<!-- BEGIN:action-inputs -->"
_ACTION_INPUTS_END = "<!-- END:action-inputs -->"
_ACTION_OUTPUTS_BEGIN = "<!-- BEGIN:action-outputs -->"
_ACTION_OUTPUTS_END = "<!-- END:action-outputs -->"
_CLI_COMMANDS_BEGIN = "<!-- BEGIN:cli-commands -->"
_CLI_COMMANDS_END = "<!-- END:cli-commands -->"

CommandPath = tuple[str, ...]

# ---------------------------------------------------------------------------
# shared text helpers
# ---------------------------------------------------------------------------


def _first_paragraph(text: str) -> str:
    """Return the first blank-line-delimited paragraph of ``text``, collapsed to one line."""
    paragraph = text.strip().split("\n\n", 1)[0]
    return " ".join(paragraph.split())


_DOC_ROOT_PREFIX = re.compile(r"(?<![A-Za-z0-9_/])docs/(?=[A-Za-z0-9_./-]+\.md(?:[#)`|\s]|$))")


def _rewrite_doc_paths_for_docs_dir(text: str) -> str:
    """Rewrite repo-root ``docs/…`` paths when the page itself lives under ``docs/``."""
    return _DOC_ROOT_PREFIX.sub("", text)


def _md_cell(text: str) -> str:
    """Make ``text`` safe as one markdown table cell: single backticks, no bare pipes."""
    collapsed = _first_paragraph(text).replace("``", "`")
    sanitized = collapsed.replace("|", "\\|")
    return _rewrite_doc_paths_for_docs_dir(sanitized)


# ---------------------------------------------------------------------------
# action.yml -> action-inputs / action-outputs tables
# ---------------------------------------------------------------------------


def _load_action_yml() -> dict[str, Any]:
    data = yaml.safe_load(ACTION_YML_PATH.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        msg = f"{ACTION_YML_PATH}: did not parse as a mapping"
        raise TypeError(msg)
    return data


def _render_default_cell(spec: dict[str, Any]) -> str:
    """Render the literal ``action.yml`` ``default:`` value, not any behavioural default.

    ``_(unset)_`` means the input has no ``default:`` key at all (required prose
    default lives only in the description, if anywhere). ``_(empty)_`` means an
    explicit ``default: ""`` — distinct from having no default key.
    """
    if "default" not in spec:
        return "_(unset)_"
    default = str(spec["default"])
    if default == "":
        return "_(empty)_"
    return f"`{default}`"


def _render_action_inputs(inputs: dict[str, dict[str, Any]]) -> str:
    lines = [
        "The full input list:",
        "",
        "| Input | Default | Description |",
        "|-------|---------|-------------|",
    ]
    for name in sorted(inputs):
        spec = inputs[name] or {}
        default_cell = _render_default_cell(spec)
        description = _md_cell(str(spec.get("description", "")))
        lines.append(f"| `{name}` | {default_cell} | {description} |")
    lines.append("")
    return "\n".join(lines)


def _render_action_outputs(outputs: dict[str, dict[str, Any]]) -> str:
    lines = [
        "| Output | Description |",
        "|--------|-------------|",
    ]
    for name in sorted(outputs):
        spec = outputs[name] or {}
        description = _md_cell(str(spec.get("description", "")))
        lines.append(f"| `{name}` | {description} |")
    lines.append("")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# live Typer app -> CLI command table
# ---------------------------------------------------------------------------


def _root_tier(name: str) -> str:
    """Return the catalog tier of a root command; a missing entry is an error."""
    from mergecraft.cli.command_catalog import COMMAND_TIERS

    return COMMAND_TIERS[name]


def _walk_typer_commands(
    app: typer.Typer, prefix: CommandPath = ()
) -> list[tuple[CommandPath, Any]]:
    """Collect leaf callbacks through Click's lazy-command resolution API.

    At the root the catalog tier decides what is public: ``core`` and
    ``experimental`` commands are collected, ``internal`` ones are not, and
    only a subcommand's own ``hidden`` flag filters deeper levels.
    """
    from typer import _click
    from typer.core import TyperGroup
    from typer.main import get_group

    def walk(group: TyperGroup, path: CommandPath) -> list[tuple[CommandPath, Any]]:
        commands: list[tuple[CommandPath, Any]] = []
        context = _click.Context(group)
        for name in group.list_commands(context):
            command = group.get_command(context, name)
            if command is None:
                continue
            if not path and _root_tier(name) == "internal":
                continue
            if path and command.hidden:
                continue
            if isinstance(command, TyperGroup):
                commands.extend(walk(command, (*path, name)))
            else:
                commands.append(((*path, name), inspect.unwrap(command.callback)))
        return commands

    return walk(get_group(app), prefix)


def _typer_info(param: inspect.Parameter, hint: Any) -> Any:
    """Return the ``ArgumentInfo``/``OptionInfo`` behind a Typer parameter.

    Handles both the legacy ``name: T = typer.Option(...)`` style (the info
    object *is* the parameter default) and the modern
    ``name: Annotated[T, typer.Option(...)]`` style (the info object is
    embedded in the annotation's metadata instead — ``hint`` is the
    *resolved* annotation from ``typing.get_type_hints``, since
    ``from __future__ import annotations`` leaves ``param.annotation`` as an
    unresolved string in some, but not all, observed cases).
    """
    if isinstance(param.default, (typer.models.ArgumentInfo, typer.models.OptionInfo)):
        return param.default
    for arg in typing.get_args(hint):
        if isinstance(arg, (typer.models.ArgumentInfo, typer.models.OptionInfo)):
            return arg
    return None


def _is_required(param: inspect.Parameter, info: Any) -> bool:
    if param.default is inspect.Parameter.empty:
        return True
    return bool(
        isinstance(info, (typer.models.ArgumentInfo, typer.models.OptionInfo))
        and info.default is ...
    )


def _invocation_suffix(callback: Any) -> str:
    """Best-effort trailing placeholder tokens for a command's required params.

    Only ever appends a token pattern the README test's parser
    (``_parse_cli_invocation``) can strip back off cleanly: a run of required
    positional ``<placeholder>`` tokens, or a single ``--flag PLACEHOLDER``
    when there is exactly one required option and no required positional
    argument. Commands with several required options (e.g. ``eval add``) are
    documented bare — the parser only strips *one* trailing flag+value pair,
    so chaining several would leave a bogus token stuck to the command path.
    """
    sig = inspect.signature(callback)
    try:
        hints = typing.get_type_hints(callback, include_extras=True)
    except Exception:  # pragma: no cover - defensive; every real command resolves cleanly
        hints = {}
    arg_placeholders: list[str] = []
    required_options: list[tuple[Any, inspect.Parameter, Any]] = []
    for name, param in sig.parameters.items():
        hint = hints.get(name, param.annotation)
        info = _typer_info(param, hint)
        if info is None or not _is_required(param, info):
            continue
        if isinstance(info, typer.models.ArgumentInfo):
            arg_placeholders.append(f"<{name.replace('_', '-')}>")
        else:
            required_options.append((info, param, hint))
    if arg_placeholders:
        return " " + " ".join(arg_placeholders)
    if len(required_options) == 1:
        info, param, hint = required_options[0]
        flag = info.param_decls[0] if info.param_decls else f"--{param.name.replace('_', '-')}"
        placeholder = "N" if "int" in str(hint) else param.name.upper()
        return f" {flag} {placeholder}"
    return ""


def _cli_row(path: CommandPath, callback: Any, *, description_prefix: str = "") -> str:
    invocation = "mergecraft " + " ".join(path) + _invocation_suffix(callback)
    summary = _md_cell(callback.__doc__ or "") if callback is not None else ""
    return f"| `{invocation}` | {description_prefix}{summary} |"


def _render_cli_table(
    commands: list[tuple[CommandPath, Any]], *, description_prefix: str = ""
) -> str:
    lines = ["| Command | Description |", "|---------|-------------|"]
    for path, callback in sorted(commands, key=lambda item: item[0]):
        lines.append(_cli_row(path, callback, description_prefix=description_prefix))
    lines.append("")
    return "\n".join(lines)


def _render_cli_section(commands: list[tuple[CommandPath, Any]]) -> str:
    """Render the core table, then the experimental table, from one catalog."""
    core = [item for item in commands if _root_tier(item[0][0]) == "core"]
    experimental = [item for item in commands if _root_tier(item[0][0]) == "experimental"]
    lines = [_render_cli_table(core), "### Experimental commands", ""]
    lines.append(_render_cli_table(experimental, description_prefix="Experimental. "))
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# sentinel splicing
# ---------------------------------------------------------------------------


def _splice(text: str, begin: str, end: str, content: str, *, doc_path: Path) -> str:
    """Replace the text between a ``<!-- BEGIN:x -->`` / ``<!-- END:x -->`` pair.

    Every sentinel pair is mandatory: a removed pair must fail the generator
    loudly (``--check`` as well as default/write mode), not silently leave a
    now-unmanaged table in place.
    """
    pattern = re.compile(re.escape(begin) + r"\n.*?" + re.escape(end), re.DOTALL)
    if not pattern.search(text):
        msg = f"{doc_path}: sentinel pair not found: {begin} / {end}"
        raise SystemExit(msg)
    replacement = f"{begin}\n{content}{end}"
    return pattern.sub(lambda _match: replacement, text, count=1)


def _generate_reference_docs(
    action_data: dict[str, Any],
    action_doc_text: str,
    cli_doc_text: str,
    commands: list[tuple[CommandPath, Any]],
) -> tuple[str, str]:
    inputs = dict(action_data.get("inputs") or {})
    outputs = dict(action_data.get("outputs") or {})
    action_doc = _splice(
        action_doc_text,
        _ACTION_INPUTS_BEGIN,
        _ACTION_INPUTS_END,
        _render_action_inputs(inputs),
        doc_path=ACTION_DOC_PATH,
    )
    action_doc = _splice(
        action_doc,
        _ACTION_OUTPUTS_BEGIN,
        _ACTION_OUTPUTS_END,
        _render_action_outputs(outputs),
        doc_path=ACTION_DOC_PATH,
    )
    cli_doc = _splice(
        cli_doc_text,
        _CLI_COMMANDS_BEGIN,
        _CLI_COMMANDS_END,
        _render_cli_section(commands),
        doc_path=CLI_DOC_PATH,
    )
    return action_doc, cli_doc


def _selects_test(trigger: dict[str, Any]) -> bool:
    selected = "branches" not in trigger
    for pattern in trigger.get("branches", []):
        if fnmatch.fnmatchcase("test", pattern.removeprefix("!")):
            selected = not pattern.startswith("!")
    return selected and not any(
        fnmatch.fnmatchcase("test", pattern) for pattern in trigger.get("branches-ignore", [])
    )


_EXIT_ROWS = (
    (
        "CLI_SUCCESS_EXIT_CODE",
        "",
        "Command completed successfully (including `--version`, successful auth writes, empty config validation).",
    ),
    (
        "CLI_AUDIT_VERIFY_FAILED_EXIT_CODE",
        "",
        "A verification found a problem: `opencode doctor --strict` (a failed check).",
    ),
    (
        "CLI_USAGE_EXIT_CODE",
        "",
        "Invalid CLI flags or arguments (Typer usage errors, unknown `--scope`, bad `--format`, malformed input, a `--diff` file that is not a unified diff, a revision (`--base`, `--head`, `--range`) that starts with `-`, `review --dry-run` with an output that needs findings), an unknown id (`agent show`, `eval replay`, `config show`, `config explain`), and root `--format json` on a command with no JSON output.",
    ),
    ("CLI_SUCCESS_EXIT_CODE", "passed", "Clean pass — no blocking findings."),
    (
        "CLI_FINDINGS_EXIT_CODE",
        "failed",
        "Non-blocking findings on an otherwise successful review.",
    ),
    ("CLI_BLOCKED_EXIT_CODE", "failed", "Blocking-severity findings — merge gate should fail."),
    ("CLI_FAILED_EXIT_CODE", "failed", "Review failed without classified findings."),
    (
        "CLI_INCONCLUSIVE_EXIT_CODE",
        "inconclusive",
        "Review could not reach a verdict, including a run whose model chain ended without a usable review (for example, the model selected no mode), or the review could not be published as decided (no reviewed commit was bound to the run, or GitHub changed the review event), or the published review is incomplete (some recorded findings were only demoted into the body, `publicationIncomplete`).",
    ),
    (
        "CLI_CONFIGURATION_EXIT_CODE",
        "configuration_error",
        "Invalid repo config, missing required paths, or other setup errors.",
    ),
    (
        "CLI_INFRA_EXIT_CODE",
        "infra_error",
        "Provider / credential / runtime infrastructure failure, or a failure to write the findings file.",
    ),
    ("CLI_TIMEOUT_EXIT_CODE", "timed_out", "Run exceeded its budget or wall-clock timeout."),
)


def render_exits() -> dict[str, str]:
    """Pair human descriptions with the complete public CLI and run outcome mappings."""
    from mergecraft.cli import exits

    names = {
        name for name in vars(exits) if name.startswith("CLI_") and name.endswith("_EXIT_CODE")
    }
    documented = {name for name, _, _ in _EXIT_ROWS}
    if names != documented:
        raise ValueError(f"Undocumented or stale CLI exit codes: {sorted(names ^ documented)}")
    general = ["| Code | Constant | When |", "|------|----------|------|"]
    review = [
        "| Code | Constant / helper | `RunOutcome` | When |",
        "|------|-------------------|--------------|------|",
    ]
    refinements = {
        "CLI_FINDINGS_EXIT_CODE": " (findings only)",
        "CLI_BLOCKED_EXIT_CODE": " (blocked)",
    }
    outcomes = set()
    for name, outcome, description in _EXIT_ROWS:
        code = getattr(exits, name)
        if not outcome:
            general.append(f"| `{code}` | `{name}` | {description} |")
            continue
        key = exits.RunOutcome(outcome)
        if name not in refinements:
            outcomes.add(key)
            if code != exits.RUN_OUTCOME_EXIT_CODE[key]:
                raise ValueError(f"{name} disagrees with {outcome}")
        label = "exit_code_for_outcome(passed)" if key is exits.RunOutcome.passed else name
        review.append(
            f"| `{code}` | `{label}` | `{outcome}`{refinements.get(name, '')} | {description} |"
        )
    if outcomes != set(exits.RunOutcome) or outcomes != set(exits.RUN_OUTCOME_EXIT_CODE):
        raise ValueError("Missing or stale review outcome")
    return {"general-exits": "\n".join(general) + "\n", "review-exits": "\n".join(review) + "\n"}


def _redaction_family_names(pattern: str) -> tuple[str, ...]:
    """Expand the finite command alternatives. Never publish raw regular expressions."""
    # The boundary assertion separates exact commands from command prefixes.
    literal = pattern.replace(r"(?![\w-])", "").replace("7z(?:a|z)?", "7z|7za|7zz")
    literal = re.sub(
        r"\(\?:([a-z0-9|-]+)\)([a-z0-9-]*)",
        lambda m: "|".join(base + m[2] for base in m[1].split("|")),
        literal,
    )
    if not re.fullmatch(r"[a-z0-9-]+(?:\|[a-z0-9-]+)*", literal):
        raise ValueError(f"Unrecognized command family in the redaction table: {pattern}")
    return tuple(literal.split("|"))


def redaction_families_markdown() -> str:
    """List command families and protected argument kinds without example values."""
    from mergecraft.analyzers import redact as rules

    lines = [
        "| Command family | Option or argument | What is masked |",
        "|---|---|---|",
    ]
    for rule in rules._COMMAND_RULES:
        commands = ", ".join(
            f"`{' '.join((name, *rule.subcommand))}`" for name in _redaction_family_names(rule.name)
        )
        flags = ", ".join(f"`{flag}`" for flag in rule.flags)
        form = "Attached or separate" if rule.separate else "Attached"
        kind = "credentials" if rule.flags == ("-U",) else "password"
        lines.append(f"| {commands} | {flags} | {form} {kind} |")

    long_names = rules._SENSITIVE_OPTION.pattern.replace("api[-_]?key", "apikey|api-key|api_key")
    if not re.fullmatch(r"[a-z_-]+(?:\|[a-z_-]+)*", long_names):
        raise ValueError("Unrecognized credential option pattern")
    terms = ", ".join(f"`{name}`" for name in long_names.split("|"))
    clients = ", ".join(f"`{client}`" for client in sorted(rules._STDIN_CLIENTS))
    user_flags = ", ".join(
        f"`{flag}`"
        for flag in re.findall(
            r"(?<![\w-])--?[a-z][a-z-]*",
            rules._CLI_USERINFO_PASSWORD_PATTERN.pattern.partition("(?P<value>")[0],
        )
    )
    lines.extend(
        (
            f"| All commands | Long options containing {terms} | Value after `=` or in the next argument, including in argument lists |",
            f"| All commands | {user_flags} | Password after the username |",
            f"| Login commands for {clients} | `--password-stdin` | Password from a pipe or here-string |",
            "| `curl` | `-u`, `-U`, including bundled options | Password after the username |",
            "| `htpasswd` | Batch mode (`-b`) | Positional password |",
            "| `vault login` | Positional argument | Login token |",
            "| Authorization headers | Basic or Bearer | Credential in a header, JSON string or assignment |",
        )
    )
    return "\n".join(lines)


def render_ci_jobs(directory: Path) -> str:
    """List job IDs with their display names before matrix expansion."""
    rows = ["| Workflow | Job ID | Name |", "|---|---|---|"]
    for filename in ("ci-test.yml", "ci.yml"):
        workflow = yaml.safe_load((directory / filename).read_text(encoding="utf-8"))
        for key, job in workflow["jobs"].items():
            name = _md_cell(job.get("name", key))
            rows.append(f"| `{filename}` | `{key}` | `{name}` |")
    return "\n".join(rows) + "\n"


def render_test_workflows(directory: Path) -> str:
    """List matching triggers, even when jobs carry additional conditions."""
    rows = ["| Workflow | Event | Activity types | Changed paths |", "|---|---|---|---|"]
    for path in sorted(directory.iterdir()):
        if path.suffix not in {".yml", ".yaml"}:
            continue
        doc = yaml.safe_load(path.read_text(encoding="utf-8"))
        triggers = doc.get("on", doc.get(True, {}))
        if isinstance(triggers, str):
            triggers = [triggers]
        if isinstance(triggers, list):
            triggers = dict.fromkeys(triggers)
        for event in ("pull_request", "pull_request_target"):
            if event not in triggers:
                continue
            block = triggers[event] or {}
            if not _selects_test(block):
                continue
            types = ", ".join(block.get("types", ["opened", "synchronize", "reopened"]))
            paths = ", ".join(block.get("paths", [])) or "any"
            if "paths-ignore" in block:
                paths = "except " + ", ".join(block["paths-ignore"])
            rows.append(f"| `{path.name}` | `{event}` | {types} | {_md_cell(paths)} |")
    return "\n".join(rows) + "\n"


def _type_label(field: dict[str, Any]) -> str:
    if "anyOf" in field:
        return " or ".join(_type_label(option) for option in field["anyOf"])
    if "enum" in field:
        return " / ".join(map(str, field["enum"]))
    if "$ref" in field:
        return "object"
    if "items" in field:
        return "list of " + _type_label(field["items"])
    return str(field.get("type", "any"))


def _defaults(model: str) -> dict[str, Any]:
    """Include values from default_factory, which JSON Schema omits."""
    from pydantic import BaseModel

    from mergecraft.config import settings

    cls = getattr(settings, model, None)
    if isinstance(cls, type) and issubclass(cls, BaseModel):
        return cls.model_construct().model_dump(mode="json", by_alias=True)
    return {}


def render_config(schema: dict[str, Any]) -> str:
    """Expand referenced models at their YAML paths, including arrays and maps."""
    public: list[str] = []
    internal: list[str] = []

    def visit(model: str, definition: dict[str, Any], prefix: str, *, hidden: bool = False) -> None:
        defaults = _defaults(model)
        for key, field in definition.get("properties", {}).items():
            path = prefix + key
            if not field.get("description", "").strip():
                msg = f"Missing configuration description for {path}"
                raise ValueError(msg)
            is_internal = hidden or field.get("internal", False)
            rows = internal if is_internal else public
            default = "required" if key in definition.get("required", []) else "omitted"
            if key in defaults or "default" in field:
                value = defaults.get(key, field.get("default"))
                default = (
                    "see below"
                    if isinstance(value, dict) and "$ref" in field
                    else json.dumps(value, ensure_ascii=False)
                )
            rows.append(
                f"| `{path}` | {_md_cell(_type_label(field))} | `{_md_cell(default)}` | {_md_cell(field['description'])} |"
            )
            for option in field.get("anyOf", [field]):
                child = option
                suffix = ""
                if "items" in option:
                    child = option["items"]
                    suffix = "[]"
                elif isinstance(option.get("additionalProperties"), dict):
                    child = option["additionalProperties"]
                    suffix = ".*"
                if "$ref" in child:
                    name = child["$ref"].split("/")[-1]
                    visit(name, schema["$defs"][name], path + suffix + ".", hidden=is_internal)

    visit("RepoSettings", schema, "")
    headings = ["| Key | Type or choices | Default | Description |", "|---|---|---|---|"]
    return "\n".join(
        [
            "# Repository configuration reference",
            "",
            "Generated from the configuration schema by `make docs`. In `.mergecraft/config.yaml`, use nested mappings for dotted paths. "
            "`[]` denotes a list item and `*` a name you supply. Defaults apply inside each configured object.",
            "",
            "A surviving mutant is evidence of a weak test. Finding zero survivors is not proof of correct behavior.",
            "",
            *headings,
            *public,
            "",
            "## Internal keys",
            "",
            "mergeCraft maintains these values. Leave them unchanged.",
            "",
            *headings,
            *internal,
            "",
        ]
    )


def _display_path(path: Path) -> str:
    try:
        return str(path.relative_to(REPO_ROOT))
    except ValueError:
        return str(path)


def _emit_check_diff(path: Path, current: str, generated: str) -> None:
    diff = difflib.unified_diff(
        current.splitlines(keepends=True),
        generated.splitlines(keepends=True),
        fromfile=str(path),
        tofile=f"{path} (generated)",
    )
    sys.stdout.writelines(diff)


# ---------------------------------------------------------------------------
# CLI entrypoint
# ---------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    """Regenerate (default) or ``--check`` the action/CLI reference doc pages."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check",
        action="store_true",
        help=(
            "Exit non-zero (with a unified diff) when reference pages drift from "
            "action.yml / the live CLI."
        ),
    )
    args = parser.parse_args(argv)

    from mergecraft.cli.app import app as root_app
    from mergecraft.config.settings import RepoSettings

    action_data = _load_action_yml()
    commands = _walk_typer_commands(root_app)
    action_doc_text = ACTION_DOC_PATH.read_text(encoding="utf-8")
    cli_doc_text = CLI_DOC_PATH.read_text(encoding="utf-8")
    generated_action, generated_cli = _generate_reference_docs(
        action_data, action_doc_text, cli_doc_text, commands
    )

    workflow_path = REPO_ROOT / "docs/workflows.md"
    workflow_text = workflow_path.read_text(encoding="utf-8")
    config_path = REPO_ROOT / "docs/config-reference.md"
    pages = {
        workflow_path: _splice(
            workflow_text,
            "<!-- BEGIN:test-workflows -->",
            "<!-- END:test-workflows -->",
            render_test_workflows(REPO_ROOT / ".github/workflows"),
            doc_path=workflow_path,
        ),
        config_path: render_config(RepoSettings.model_json_schema()),
    }
    exit_page = REPO_ROOT / "docs/EXIT-CODES.md"
    content = exit_page.read_text(encoding="utf-8")
    for marker, table in render_exits().items():
        content = _splice(
            content, f"<!-- BEGIN:{marker} -->", f"<!-- END:{marker} -->", table, doc_path=exit_page
        )
    pages[exit_page] = content
    from mergecraft.utils.credential_files import credential_patterns_markdown

    review_page = REPO_ROOT / "docs/REVIEW-CHECKS.md"
    content = _splice(
        review_page.read_text(encoding="utf-8"),
        "<!-- credential-patterns:start -->",
        "<!-- credential-patterns:end -->",
        credential_patterns_markdown() + "\n",
        doc_path=review_page,
    )
    pages[review_page] = _splice(
        content,
        "<!-- BEGIN:redaction-options -->",
        "<!-- END:redaction-options -->",
        redaction_families_markdown() + "\n",
        doc_path=review_page,
    )
    jobs = render_ci_jobs(REPO_ROOT / ".github/workflows")
    for relative in ("docs/ci-tiers.md", ".github/CONTRIBUTING.md"):
        page = REPO_ROOT / relative
        pages[page] = _splice(
            page.read_text(encoding="utf-8"),
            "<!-- BEGIN:ci-jobs -->",
            "<!-- END:ci-jobs -->",
            jobs,
            doc_path=page,
        )
    if args.check:
        drifted = False
        for path, generated in pages.items():
            current = path.read_text(encoding="utf-8") if path.exists() else ""
            if current != generated:
                _emit_check_diff(path, current, generated)
                drifted = True
        if generated_action != action_doc_text:
            _emit_check_diff(ACTION_DOC_PATH, action_doc_text, generated_action)
            drifted = True
        if generated_cli != cli_doc_text:
            _emit_check_diff(CLI_DOC_PATH, cli_doc_text, generated_cli)
            drifted = True
        if drifted:
            print(
                "reference docs drifted from action.yml / the live CLI (run: make docs)",
                file=sys.stderr,
            )
            return 1
        print("reference docs match action.yml / the live CLI")
        return 0

    for path, generated in pages.items():
        path.write_text(generated, encoding="utf-8")
    ACTION_DOC_PATH.write_text(generated_action, encoding="utf-8")
    CLI_DOC_PATH.write_text(generated_cli, encoding="utf-8")
    print(f"wrote {_display_path(ACTION_DOC_PATH)}")
    print(f"wrote {_display_path(CLI_DOC_PATH)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
