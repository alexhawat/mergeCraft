"""Exercise a built wheel and its CLI using only its declared runtime dependencies."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path


def main() -> None:
    """Install into a fresh venv and run offline acceptance outside the checkout."""
    wheel = Path(sys.argv[1]).resolve()
    uv = os.environ.get("UV", "uv")
    with tempfile.TemporaryDirectory(prefix="mergecraft-wheel-") as temporary:
        root = Path(temporary)
        environment = root / "venv"
        env = {
            key: value
            for key, value in os.environ.items()
            if key not in {"PYTHONPATH", "PYTHONHOME", "VIRTUAL_ENV", "UV_PROJECT_ENVIRONMENT"}
            and not key.startswith(("MERGECRAFT_", "INPUT_", "GITHUB_"))
        }
        env["HOME"] = str(root)
        subprocess.run(
            [uv, "venv", "--python", sys.executable, str(environment)],
            cwd=root,
            env=env,
            check=True,
        )
        binary_dir = environment / ("Scripts" if os.name == "nt" else "bin")
        python = binary_dir / ("python.exe" if os.name == "nt" else "python")
        cli = binary_dir / ("mergecraft.exe" if os.name == "nt" else "mergecraft")
        # Resolve only the wheel's metadata: no dev extras, editable checkout or
        # --no-deps shortcut that could hide a missing dependency declaration.
        subprocess.run(
            [uv, "pip", "install", "--python", str(python), str(wheel)],
            cwd=root,
            env=env,
            check=True,
        )
        code = """import importlib, importlib.util, sys
from pathlib import Path
import mergecraft
assert Path(mergecraft.__file__).is_relative_to(Path(sys.prefix))
assert importlib.util.find_spec('pytest') is None
for module in ('mergecraft.cli.eval_cmd', 'mergecraft.cli.eval_gate_cmd',
               'mergecraft.analyzers.catalog_docs', 'mergecraft.evals.scoring',
               'mergecraft.evals.convergence_benchmark', 'mergecraft.findings.precision_corpus'):
    assert importlib.util.find_spec(module) is None, f'wheel ships {module}'
for module in ('mergecraft.evals.eval_metadata', 'mergecraft.evals.faithfulness',
               'mergecraft.evals.store', 'mergecraft.data'):
    importlib.import_module(module)
print('installed wheel import closure passed')
"""
        subprocess.run([str(python), "-I", "-c", code], cwd=root, env=env, check=True)
        for args in (
            ["--help"],
            ["review", "--help"],
            ["findings", "--help"],
            ["config", "validate"],
            ["--version"],
        ):
            subprocess.run([str(cli), *args], cwd=root, env=env, check=True)
        for args in (["eval", "--help"], ["pipeline", "--help"], ["analyzers", "--help"]):
            unavailable = subprocess.run(
                [str(cli), *args], cwd=root, env=env, text=True, capture_output=True, check=False
            )
            assert unavailable.returncode == 2, unavailable.stdout + unavailable.stderr
            assert "No such command" in unavailable.stdout + unavailable.stderr
        result = subprocess.run(
            [str(cli), "--format", "json", "version"],
            cwd=root,
            env=env,
            check=True,
            text=True,
            capture_output=True,
        )
        payload = json.loads(result.stdout)
        assert payload["schema_version"], payload
        assert payload["version"], payload
        print("installed wheel CLI acceptance passed")


if __name__ == "__main__":
    main()
