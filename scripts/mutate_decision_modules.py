#!/usr/bin/env python3
"""Mutation harness for core decision modules (evaluation §2.6 / D15).

Applies one tokenize-safe semantic mutation at a time, runs the mapped test
directory, and reports escape rate (mutants that leave the suite green).

Usage:
    uv run python scripts/mutate_decision_modules.py
    uv run python scripts/mutate_decision_modules.py --module policy/scoping.py
    uv run python scripts/mutate_decision_modules.py --threshold 35

Survivors are always listed (module, line, mutation) and, under GitHub Actions,
written to the job summary. ``[thresholds]`` in ``mutation_modules.toml`` sets a
per-module maximum escape rate that fails the run independently of the overall
threshold, so a strong module cannot average away a weak one.
"""

from __future__ import annotations

import argparse
import io
import os
import random
import shutil
import subprocess
import sys
import tempfile
import tokenize
import tomllib
import zlib
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

REPO = Path(__file__).resolve().parents[1]
_MUTATION_MODULES_PATH = Path(__file__).with_name("mutation_modules.toml")


def _load_module_thresholds() -> dict[str, float]:
    """Load the per-module maximum escape rate (percent) from ``mutation_modules.toml``."""
    data = tomllib.loads(_MUTATION_MODULES_PATH.read_text(encoding="utf-8"))
    return {module: float(limit) for module, limit in data.get("thresholds", {}).items()}


def _load_module_test_dirs() -> dict[str, tuple[str, ...]]:
    """Load module → pytest target map from ``mutation_modules.toml``."""
    data = tomllib.loads(_MUTATION_MODULES_PATH.read_text(encoding="utf-8"))
    modules = data.get("modules", {})
    return {module: tuple(tests) for module, tests in modules.items()}


@lru_cache(maxsize=1)
def _module_test_dirs() -> dict[str, tuple[str, ...]]:
    """Return the module → pytest target map (lazy, cached)."""
    return _load_module_test_dirs()


DEFAULT_MAX_MUTANTS = 12
DEFAULT_SEED = 42
DEFAULT_THRESHOLD_PCT = 30.0


def _resolve_threshold(cli_threshold: float | None) -> float:
    """Return CLI threshold, else ``MUTATION_ESCAPE_THRESHOLD_PCT``, else default."""
    if cli_threshold is not None:
        return cli_threshold
    env_raw = os.environ.get("MUTATION_ESCAPE_THRESHOLD_PCT")
    if env_raw:
        return float(env_raw)
    return DEFAULT_THRESHOLD_PCT


# One replacement per mutant (single-line, first match on that line).
_LINE_MUTATORS: tuple[tuple[str, str], ...] = (
    ("==", "!="),
    ("!=", "=="),
    (">=", ">"),
    ("<=", "<"),
    ("True", "False"),
    ("False", "True"),
    (" and ", " or "),
    (" or ", " and "),
    (" not in ", " in "),
)


@dataclass(frozen=True)
class Mutant:
    """One single-line semantic mutation."""

    line_no: int
    before: str
    after: str
    label: str


@dataclass(frozen=True)
class ModuleResult:
    """Mutation summary for one module."""

    module: str
    test_dirs: tuple[str, ...]
    mutants: int
    survived: int
    killed: int
    errors: int
    survivors: tuple[Mutant, ...] = ()

    @property
    def escape_rate_pct(self) -> float:
        """Return percent of mutants that survived (suite stayed green)."""
        if self.mutants == 0:
            return 0.0
        return 100.0 * self.survived / self.mutants


class BaselineFailure(RuntimeError):
    """The unmodified test selection did not pass and cannot score mutants."""


def resolve_module_path(module: str, *, repo_root: Path = REPO) -> Path:
    """Return the on-disk path for a repo-relative module key."""
    if module.startswith("scripts/"):
        return repo_root / module
    return repo_root / "src" / "mergecraft" / module


def _add_git_worktree(work_dir: Path) -> None:
    """Create a detached worktree at ``work_dir`` for mutation runs."""
    proc = subprocess.run(
        ["git", "worktree", "add", "--detach", str(work_dir), "HEAD"],
        cwd=REPO,
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        msg = proc.stderr.strip() or proc.stdout.strip() or "git worktree add failed"
        raise RuntimeError(msg)


def _remove_git_worktree(work_dir: Path) -> None:
    """Remove a mutation worktree, ignoring cleanup errors."""
    subprocess.run(
        ["git", "worktree", "remove", "--force", str(work_dir)],
        cwd=REPO,
        capture_output=True,
        text=True,
        check=False,
    )


def _pytest_env(*, repo_root: Path) -> dict[str, str]:
    """Build a subprocess env whose venv resolves to ``repo_root``."""
    env = os.environ.copy()
    venv = repo_root / ".venv"
    # Sandbox uses an isolated default ``.venv``; do not inherit the dev env
    # (``UV_PROJECT_ENVIRONMENT=.venv-dev``) from the parent ``make`` process.
    env.pop("UV_PROJECT_ENVIRONMENT", None)
    env["VIRTUAL_ENV"] = str(venv)
    venv_bin = str(venv / "bin")
    env["PATH"] = f"{venv_bin}{os.pathsep}{env.get('PATH', '')}"
    return env


def _ensure_sandbox_venv(repo_root: Path) -> Path:
    """Install the editable package in ``repo_root``; return its pytest interpreter."""
    proc = subprocess.run(
        ["uv", "sync", "--extra", "dev", "--directory", str(repo_root)],
        env=_pytest_env(repo_root=repo_root),
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        msg = proc.stderr.strip() or proc.stdout.strip() or "uv sync failed"
        raise RuntimeError(msg)
    return repo_root / ".venv" / "bin" / "python"


def _build_inputs(repo_root: Path = REPO) -> tuple[str, ...]:
    """Return the repo-relative paths the sandbox mirror must contain.

    The mirror fallback is used when ``git worktree add`` fails, so it has to be
    a buildable tree: the package, its build hook, the tests, the lockfile and
    every path ``pyproject.toml`` names for the sdist/wheel. Paths are read at
    run time so a packaging change does not silently break the mirror.
    """
    data = tomllib.loads((repo_root / "pyproject.toml").read_text(encoding="utf-8"))
    targets = data.get("tool", {}).get("hatch", {}).get("build", {}).get("targets", {})
    names = ["src", "scripts", "tests", "uv.lock", "pyproject.toml", "README.md", "LICENSE"]
    names.extend(str(item) for item in targets.get("sdist", {}).get("include", []))
    names.extend(str(item) for item in targets.get("wheel", {}).get("force-include", {}))
    normalized = (name.strip("/") for name in names if name.strip("/"))
    return tuple(dict.fromkeys(normalized))


_IGNORED_MIRROR_NAMES = shutil.ignore_patterns(
    "__pycache__", "*.pyc", "node_modules", ".venv", ".venv-*", ".git"
)


def _mirror_repository(mirror: Path, *, repo_root: Path = REPO) -> None:
    """Copy every build input into ``mirror``, skipping paths already covered."""
    copied_dirs: list[str] = []
    for name in _build_inputs(repo_root):
        if any(name == copied or name.startswith(f"{copied}/") for copied in copied_dirs):
            continue
        source = repo_root / name
        if not source.exists():
            print(f"mirror: skipping missing build input {name}", file=sys.stderr)
            continue
        destination = mirror / name
        if source.is_dir():
            shutil.copytree(source, destination, symlinks=True, ignore=_IGNORED_MIRROR_NAMES)
            copied_dirs.append(name)
        else:
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, destination)


def _prepare_mutation_sandbox() -> tuple[Path, Path, Path, Callable[[], None]]:
    """Return sandbox root, repo root, pytest interpreter, and cleanup."""
    tmp = Path(tempfile.mkdtemp(prefix="mergecraft-mut-"))
    work_dir = tmp / "wt"
    try:
        _add_git_worktree(work_dir)
    except RuntimeError:
        mirror = tmp / "mirror"
        _mirror_repository(mirror, repo_root=REPO)
        work_dir = mirror

    python = _ensure_sandbox_venv(work_dir)

    def cleanup() -> None:
        if (tmp / "wt").is_dir():
            _remove_git_worktree(tmp / "wt")
        shutil.rmtree(tmp, ignore_errors=True)

    return tmp, work_dir, python, cleanup


def _string_spans(line: str) -> list[tuple[int, int]]:
    """Return string-literal column spans on ``line``, or ``[]`` if not tokenizable."""
    spans: list[tuple[int, int]] = []
    try:
        for tok in tokenize.generate_tokens(io.StringIO(line).readline):
            if tok.type == tokenize.STRING:
                spans.append((tok.start[1], tok.end[1]))
    except tokenize.TokenError:
        return []
    return spans


def _match_outside_strings(line: str, needle: str, start: int = 0) -> int | None:
    spans = _string_spans(line)
    idx = start
    while True:
        pos = line.find(needle, idx)
        if pos == -1:
            return None
        end = pos + len(needle)
        if not any(pos < s_end and end > s_start for s_start, s_end in spans):
            return pos
        idx = pos + 1


def _replace_outside_strings(line: str, old: str, new: str) -> str | None:
    pos = _match_outside_strings(line, old)
    if pos is None:
        return None
    mutated = line[:pos] + new + line[pos + len(old) :]
    if mutated == line:
        return None
    return mutated


def _code_line_numbers(source: str) -> set[int]:
    """Return 1-based line numbers that contain non-comment, non-string tokens."""
    lines: set[int] = set()
    skip_types = {
        tokenize.COMMENT,
        tokenize.NL,
        tokenize.NEWLINE,
        tokenize.ENDMARKER,
        tokenize.ENCODING,
        tokenize.INDENT,
        tokenize.DEDENT,
    }
    for tok in tokenize.generate_tokens(io.StringIO(source).readline):
        if tok.type in skip_types:
            continue
        if tok.type == tokenize.STRING:
            continue
        lines.add(tok.start[0])
    return lines


def _drop_not_mutator(line: str) -> str | None:
    """Drop one leading ``not `` inside an ``if``/``elif`` condition."""
    stripped = line.lstrip()
    prefix_len = len(line) - len(stripped)
    for keyword in ("if not ", "elif not ", "if not(", "elif not("):
        idx = stripped.find(keyword)
        if idx == -1:
            continue
        abs_idx = prefix_len + idx + len(keyword) - len("not ")
        return line[:abs_idx] + line[abs_idx + 4 :]
    if " not " in line:
        abs_idx = line.index(" not ")
        return line[: abs_idx + 1] + line[abs_idx + 5 :]
    return None


def _enumerate_line_mutants(source: str) -> list[Mutant]:
    """Collect all single-line mutants for ``source``."""
    lines = source.splitlines(keepends=True)
    code_lines = _code_line_numbers(source)
    mutants: list[Mutant] = []

    for line_no in sorted(code_lines):
        idx = line_no - 1
        if idx < 0 or idx >= len(lines):
            continue
        original = lines[idx]
        if not original.strip() or original.lstrip().startswith("#"):
            continue

        for old, new in _LINE_MUTATORS:
            if old not in original:
                continue
            if _match_outside_strings(original, old) is None:
                continue
            mutated = _replace_outside_strings(original, old, new)
            if mutated is None:
                continue
            mutants.append(
                Mutant(
                    line_no=line_no,
                    before=original.rstrip("\n"),
                    after=mutated.rstrip("\n"),
                    label=f"L{line_no}:{old!r}->{new!r}",
                )
            )

        dropped = _drop_not_mutator(original)
        if dropped is not None and dropped != original:
            mutants.append(
                Mutant(
                    line_no=line_no,
                    before=original.rstrip("\n"),
                    after=dropped.rstrip("\n"),
                    label=f"L{line_no}:drop-not",
                )
            )

    return mutants


def _apply_mutant(source: str, mutant: Mutant) -> str:
    """Return ``source`` with ``mutant`` applied on ``mutant.line_no``."""
    lines = source.splitlines(keepends=True)
    idx = mutant.line_no - 1
    line = lines[idx]
    if mutant.label.endswith(":drop-not"):
        lines[idx] = _drop_not_mutator(line) or line
    else:
        for old, new in _LINE_MUTATORS:
            token = f"{old!r}->{new!r}"
            if token in mutant.label:
                lines[idx] = _replace_outside_strings(line, old, new) or line
                break
    return "".join(lines)


def _run_pytest(
    test_targets: Sequence[str],
    *,
    repo_root: Path,
    python: Path,
) -> tuple[int, str]:
    """Run pytest on ``test_targets``; return exit code and combined output."""
    cmd = [
        str(python),
        "-m",
        "pytest",
        *test_targets,
        "-m",
        "not integration",
        "--tb=no",
        "-q",
        "-x",
        # Pytest otherwise reports collection failures and KeyboardInterrupt
        # as exit 2. Import-breaking mutants are ordinary detected failures;
        # keep actual interrupts invalid instead of counting every exit 2 as a kill.
        "--continue-on-collection-errors",
    ]
    proc = subprocess.run(
        cmd,
        cwd=repo_root,
        env=_pytest_env(repo_root=repo_root),
        capture_output=True,
        text=True,
        check=False,
    )
    return proc.returncode, proc.stdout + proc.stderr


def _mutate_module(
    module: str,
    *,
    sandbox_root: Path,
    python: Path,
    max_mutants: int,
    seed: int,
    verbose: int,
) -> ModuleResult:
    """Run up to ``max_mutants`` mutants for ``module`` in ``sandbox_root``."""
    canonical_path = resolve_module_path(module)
    test_dirs = _module_test_dirs()[module]
    original = canonical_path.read_text(encoding="utf-8")
    candidates = _enumerate_line_mutants(original)
    module_seed_offset = zlib.adler32(module.encode("utf-8"))
    rng = random.Random(seed + module_seed_offset)
    rng.shuffle(candidates)
    selected = candidates[:max_mutants]

    survived = 0
    killed = 0
    errors = 0
    survivors: list[Mutant] = []

    if verbose:
        print(f"\n{module} ({len(candidates)} eligible, running {len(selected)})")
        print(f"  tests: {', '.join(test_dirs)}")

    if not selected:
        return ModuleResult(
            module=module,
            test_dirs=test_dirs,
            mutants=0,
            survived=0,
            killed=0,
            errors=0,
        )

    mutate_path = resolve_module_path(module, repo_root=sandbox_root)
    try:
        # Score exactly the source that passed the baseline, including local edits.
        mutate_path.write_text(original, encoding="utf-8")
        code, output = _run_pytest(test_dirs, repo_root=sandbox_root, python=python)
        if code != 0:
            msg = f"{module}: unmodified baseline failed (pytest exit {code})\n{output.strip()}"
            raise BaselineFailure(msg)
        for mutant in selected:
            mutated_source = _apply_mutant(original, mutant)
            if mutated_source == original:
                errors += 1
                if verbose:
                    print(f"  SKIP {mutant.label} (no-op apply)")
                continue
            mutate_path.write_text(mutated_source, encoding="utf-8")
            try:
                code, output = _run_pytest(test_dirs, repo_root=sandbox_root, python=python)
            finally:
                mutate_path.write_text(original, encoding="utf-8")
            if code == 0:
                survived += 1
                survivors.append(mutant)
                status = "SURVIVED"
            elif code == 1:
                killed += 1
                status = "KILLED"
            else:
                errors += 1
                status = "ERROR"
                print(
                    f"{module}: {mutant.label}: pytest exit {code}\n{output.strip()}",
                    file=sys.stderr,
                )
            if verbose:
                print(f"  {status} {mutant.label}")
                if verbose >= 2 and output.strip():
                    print(output.strip().splitlines()[-1])
    finally:
        mutate_path.write_text(original, encoding="utf-8")

    return ModuleResult(
        module=module,
        test_dirs=test_dirs,
        mutants=len(selected) - errors,
        survived=survived,
        killed=killed,
        errors=errors,
        survivors=tuple(survivors),
    )


def _module_threshold_failures(
    results: Sequence[ModuleResult], limits: dict[str, float]
) -> list[str]:
    """Return one message per module whose escape rate exceeds its own limit."""
    failures: list[str] = []
    for row in results:
        limit = limits.get(row.module)
        if limit is None or row.mutants == 0:
            continue
        if row.escape_rate_pct > limit:
            failures.append(
                f"{row.module}: escape rate {row.escape_rate_pct:.1f}% "
                f"({row.survived}/{row.mutants} survived) exceeds its {limit:.0f}% limit"
            )
    return failures


def _survivor_lines(results: Sequence[ModuleResult]) -> list[str]:
    """One line per surviving mutant, so a reader can write the test that kills it."""
    return [
        f"{row.module} L{mutant.line_no}: {mutant.label.split(':', 1)[-1]}  | {mutant.before.strip()}"
        for row in results
        for mutant in row.survivors
    ]


def _write_step_summary(results: Sequence[ModuleResult], failures: Sequence[str]) -> None:
    """Append the survivor list and any per-module failures to the job summary."""
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if not path:
        return
    lines = ["### Mutation survivors (decision modules)", ""]
    survivors = _survivor_lines(results)
    if survivors:
        lines.extend(["```", *survivors, "```"])
    else:
        lines.append("No survivors.")
    if failures:
        lines.extend(["", "Per-module limits exceeded:", *(f"- {f}" for f in failures)])
    with open(path, "a", encoding="utf-8") as handle:
        handle.write("\n".join(lines) + "\n")


def _print_table(results: Sequence[ModuleResult]) -> None:
    """Print the §2.6-style summary table."""
    print("\n| module | mutants | survived | errors | escape % |")
    print("|---|---:|---:|---:|---:|")
    total_mutants = 0
    total_survived = 0
    for row in results:
        total_mutants += row.mutants
        total_survived += row.survived
        rate = f"{row.escape_rate_pct:.0f}%" if row.mutants else "—"
        print(
            f"| `{row.module}` | {row.mutants} | {row.survived} | {row.errors} | {rate} |",
        )
    if total_mutants:
        overall = 100.0 * total_survived / total_mutants
        errors = sum(row.errors for row in results)
        print(
            f"| **TOTAL** | **{total_mutants}** | **{total_survived}** | "
            f"**{errors}** | **{overall:.0f}%** |",
        )


def _parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--module",
        action="append",
        dest="modules",
        metavar="PATH",
        help="Run one module (repeatable). Default: all §2.6 modules.",
    )
    parser.add_argument(
        "--max-mutants",
        type=int,
        default=DEFAULT_MAX_MUTANTS,
        help=f"Mutants per module (default {DEFAULT_MAX_MUTANTS}).",
    )
    parser.add_argument(
        "--seed",
        type=int,
        default=DEFAULT_SEED,
        help=f"Shuffle seed (default {DEFAULT_SEED}).",
    )
    parser.add_argument(
        "--threshold",
        type=float,
        default=None,
        help=(
            "Fail when overall escape rate exceeds this percent "
            f"(default: {DEFAULT_THRESHOLD_PCT})."
        ),
    )
    parser.add_argument(
        "--no-module-thresholds",
        dest="module_thresholds",
        action="store_false",
        help="Ignore the per-module limits in mutation_modules.toml (overall threshold only).",
    )
    parser.add_argument(
        "--list-modules",
        action="store_true",
        help="Print mapped modules and exit.",
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="count",
        default=0,
        help="Print per-mutant status.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """CLI entry."""
    args = _parse_args(argv)

    if args.list_modules:
        for module, targets in sorted(_module_test_dirs().items()):
            print(f"{module}\t{','.join(targets)}")
        return 0

    module_test_dirs = _module_test_dirs()
    modules = args.modules or sorted(module_test_dirs)
    unknown = [m for m in modules if m not in module_test_dirs]
    if unknown:
        print(f"Unknown module(s): {unknown}", file=sys.stderr)
        print("Known:", ", ".join(sorted(module_test_dirs)), file=sys.stderr)
        return 2

    threshold = _resolve_threshold(args.threshold)

    results: list[ModuleResult] = []
    _tmp, sandbox_root, python, cleanup = _prepare_mutation_sandbox()
    try:
        for module in modules:
            results.append(
                _mutate_module(
                    module,
                    sandbox_root=sandbox_root,
                    python=python,
                    max_mutants=args.max_mutants,
                    seed=args.seed,
                    verbose=args.verbose,
                ),
            )
    except BaselineFailure as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    finally:
        cleanup()

    _print_table(results)
    survivor_lines = _survivor_lines(results)
    if survivor_lines:
        print("\nSurviving mutants (each needs a test that fails when the line changes):")
        for line in survivor_lines:
            print(f"  {line}")
    module_failures = _module_threshold_failures(
        results, _load_module_thresholds() if args.module_thresholds else {}
    )
    _write_step_summary(results, module_failures)

    if args.modules:
        # A blocking run names its module; a module that yields no eligible
        # mutant would otherwise report success without scoring anything.
        empty = [result.module for result in results if result.mutants == 0]
        if empty:
            print(
                "ERROR: selected module(s) produced no eligible mutants: " + ", ".join(empty),
                file=sys.stderr,
            )
            return 2

    if any(result.errors for result in results):
        print("ERROR: invalid mutation runs; escape score is incomplete.", file=sys.stderr)
        return 2

    total_mutants = sum(r.mutants for r in results)
    total_survived = sum(r.survived for r in results)
    if total_mutants == 0:
        print("\nNo eligible mutants — nothing to score.")
        return 0

    overall_pct = 100.0 * total_survived / total_mutants
    for failure in module_failures:
        print(f"FAIL: {failure}", file=sys.stderr)
    print(
        f"\nOverall escape rate: {overall_pct:.1f}% "
        f"({total_survived}/{total_mutants} survived); threshold {threshold:.0f}%",
    )

    if overall_pct > threshold:
        print(
            f"FAIL: escape rate {overall_pct:.1f}% exceeds threshold {threshold:.0f}%",
            file=sys.stderr,
        )
        return 1
    if module_failures:
        return 1

    print("PASS: escape rate within threshold.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
