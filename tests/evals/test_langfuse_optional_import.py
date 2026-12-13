"""Langfuse stays optional — mergecraft package must not import it."""

from __future__ import annotations

import subprocess
import sys


def test_mergecraft_import_does_not_load_langfuse() -> None:
    code = """
import sys
import importlib
importlib.import_module("mergecraft")
assert "langfuse" not in sys.modules
"""
    subprocess.check_call([sys.executable, "-c", code], cwd=".")
