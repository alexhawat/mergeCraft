#!/usr/bin/env python3
"""Run the published-detection check for a release and decide what its failure means.

Usage::

    release_detection_gate.py --version <release version> \
        [--published-inputs <dir>] -- <check command ...>

The check command (``mergecraft eval gate --require-published-detection ...``)
runs first. When it passes, this script exits 0 and writes nothing of its own.

When the check refuses the result (it exits with ``REFUSAL_EXIT_CODE``, the
code ``mergecraft eval gate`` exits with when it refuses), there is no passing
published result:

* while the ``--published-inputs`` directory does not exist, a prerelease
  version (PEP 440 ``a``, ``b``, ``rc`` or ``dev``) gets a ``::warning``
  annotation and exit 0, so a prerelease can still be published; any other
  version gets an ``::error`` annotation and exit 1. A version that is not a
  PEP 440 version is treated as a final release;
* when the ``--published-inputs`` directory exists, a refusal fails every
  version, prereleases included, with an ``::error`` annotation and exit 1.

Any other non-zero exit, or a check command that cannot start, means the check
did not reach a verdict (a crash, a missing tool). That is an ``::error`` and
exit 1 for every version, prerelease included.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence

_TITLE = "Published detection result"

#: The exit code of ``mergecraft eval gate`` when it refuses the published result
#: (``mergecraft.cli.exits.CLI_CONFIGURATION_EXIT_CODE``, what ``cli_bail``
#: exits with). Kept as a literal so the script needs only the standard library;
#: a test asserts the two agree.
REFUSAL_EXIT_CODE = 30

# PEP 440's public version pattern (packaging.version.VERSION_PATTERN), kept
# here so the script needs nothing beyond the standard library.
_PEP440 = re.compile(
    r"""
    ^\s*v?
    (?:(?P<epoch>[0-9]+)!)?
    (?P<release>[0-9]+(?:\.[0-9]+)*)
    (?P<pre>[-_.]?(?:alpha|a|beta|b|preview|pre|c|rc)[-_.]?[0-9]*)?
    (?P<post>(?:-[0-9]+)|(?:[-_.]?(?:post|rev|r)[-_.]?[0-9]*))?
    (?P<dev>[-_.]?dev[-_.]?[0-9]*)?
    (?:\+[a-z0-9]+(?:[-_.][a-z0-9]+)*)?
    \s*$
    """,
    re.VERBOSE | re.IGNORECASE,
)


def is_prerelease(version: str) -> bool:
    """Whether ``version`` is a PEP 440 pre- or development release.

    An unparsable version is not a prerelease, so it gets a final release's bar.
    """
    match = _PEP440.match(version)
    if match is None:
        return False
    return match.group("pre") is not None or match.group("dev") is not None


def run_check(command: Sequence[str]) -> int:
    """Run the check command with inherited output; a command that cannot start fails."""
    try:
        return subprocess.run(list(command), check=False).returncode
    except OSError as exc:
        print(f"could not run the published-detection check: {exc}", file=sys.stderr)
        return 127


def decide(version: str, check_returncode: int, *, published_inputs_present: bool = False) -> int:
    """Print the annotation for a failed check and return this script's exit code."""
    if check_returncode == 0:
        return 0
    if check_returncode != REFUSAL_EXIT_CODE:
        print(
            f"::error title={_TITLE}::The published-detection check did not reach a verdict "
            f"(check exit {check_returncode}; a refusal exits {REFUSAL_EXIT_CODE}). "
            f"Release {version or '<no version>'} is refused until the check runs."
        )
        return 1
    if published_inputs_present:
        print(
            f"::error title={_TITLE}::No passing published detection result "
            f"(check exit {check_returncode}). Release {version or '<no version>'} is "
            "refused: a published campaign input exists, so every release needs a passing "
            "result (evals/release-criteria.md)."
        )
        return 1
    if is_prerelease(version):
        print(
            f"::warning title={_TITLE}::No passing published detection result "
            f"(check exit {check_returncode}). Prerelease {version} continues; "
            "a final release is refused until one is published "
            "(evals/release-criteria.md)."
        )
        return 0
    print(
        f"::error title={_TITLE}::No passing published detection result "
        f"(check exit {check_returncode}). Release {version or '<no version>'} is "
        "refused: a final release needs one (evals/release-criteria.md)."
    )
    return 1


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run the published-detection check; warn on a prerelease, refuse otherwise."
    )
    parser.add_argument("--version", required=True, help="The version being released.")
    parser.add_argument(
        "--published-inputs",
        type=Path,
        default=None,
        help="Published campaign inputs directory; when it exists, a refusal fails every version.",
    )
    parser.add_argument("command", nargs=argparse.REMAINDER, help="The check, after `--`.")
    args = parser.parse_args(argv)
    command = list(args.command)
    if command[:1] == ["--"]:
        command = command[1:]
    if not command:
        parser.error("give the check command after `--`")
    published_inputs_present = args.published_inputs is not None and args.published_inputs.is_dir()
    return decide(
        args.version,
        run_check(command),
        published_inputs_present=published_inputs_present,
    )


if __name__ == "__main__":
    sys.exit(main())
