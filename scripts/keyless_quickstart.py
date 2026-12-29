"""Validate the README as data and exercise only fixed commands in a scratch repo."""

from __future__ import annotations

import os
import re
import shlex
import subprocess
import tempfile
import tomllib
from pathlib import Path

if __package__:
    from .consumer_install_pins import documented_release
else:
    from consumer_install_pins import documented_release

ROOT = Path(__file__).resolve().parents[1]
_PROVIDERS = ("opencode", "opencode-go", "openai", "anthropic", "google")


def check_commands(readme: str, release: str) -> list[list[str]]:
    """Compare every fenced command in the three setup steps with reviewed argv."""
    section = readme.partition("\n## Quickstart\n")[2].partition("\n### ")[0]
    fences = re.findall(r"^```([^\n]*)\n(.*?)^```[ \t]*$", section, re.M | re.S)
    auth = [["provider", "auth", name, "--scope", "github"] for name in _PROVIDERS]
    expected = [
        [["uv", "tool", "install", f"mergecraft-action=={release}"], ["mergecraft", "init"]],
        [["mergecraft", *args] for args in auth],
        [["mergecraft", "doctor"]],
    ]
    blocks = []
    for language, body in fences:
        if language != "bash":
            raise ValueError("unexpected Quickstart block")
        commands = [shlex.split(line, comments=True) for line in body.splitlines()]
        blocks.append([command for command in commands if command])
    if blocks != expected or section.count("```") != 6 or "~~~" in section:
        raise ValueError("Quickstart commands or release pin have changed")
    return [[*args, "--help"] for args in auth]


def main() -> None:
    auth = check_commands(
        (ROOT / "README.md").read_text(encoding="utf-8"), documented_release(ROOT)
    )
    version = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"][
        "version"
    ]
    with tempfile.TemporaryDirectory() as work:
        root = Path(work)
        repo = root / "repo"
        home = root / "home"
        repo.mkdir()
        home.mkdir()
        subprocess.run(["uv", "build", "--wheel", "--out-dir", work], cwd=ROOT, check=True)
        (wheel,) = root.glob("*.whl")
        env_dir = root / "env"
        subprocess.run(["uv", "venv", str(env_dir)], cwd=root, check=True)
        bin_dir = env_dir / "bin"
        subprocess.run(
            ["uv", "pip", "install", "--python", str(bin_dir / "python"), str(wheel)],
            cwd=root,
            check=True,
        )
        clean = {
            "PATH": os.pathsep.join([str(bin_dir), os.defpath]),
            "HOME": str(home),
            "NO_COLOR": "1",
            "GIT_CONFIG_NOSYSTEM": "1",
        }
        subprocess.run(["git", "init", "-q"], env=clean, cwd=repo, check=True)

        def cli(*args: str) -> str:
            result = subprocess.run(
                [str(bin_dir / "mergecraft"), *args],
                cwd=repo,
                env=clean,
                text=True,
                capture_output=True,
                check=True,
                stdin=subprocess.DEVNULL,
                timeout=90,
            )
            return result.stdout + result.stderr

        if cli("--version").split()[0] != version:
            raise RuntimeError("installed wheel version mismatch")
        cli("init")
        for path in (".mergecraft/config.yaml", ".github/workflows/mergecraft.yml"):
            if not (repo / path).is_file():
                raise RuntimeError(f"init did not create {path}")
        for command in auth:
            if "--scope" not in cli(*command):
                raise RuntimeError("provider auth help is missing --scope")
        if "no provider credentials detected" not in cli("doctor"):
            raise RuntimeError("expected doctor to report an unconfigured provider")


if __name__ == "__main__":
    main()
