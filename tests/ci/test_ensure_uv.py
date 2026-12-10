"""``make ensure-uv`` makes no network request when uv is installed, and pins it when not.

Each test runs the real ``ensure-uv`` target of the checked-in Makefile in a
scratch directory, with a ``PATH`` that holds only a recording fake ``curl``
(it appends its arguments to a log and fails) and the few tools the recipe
needs. No test reaches the network: an installer download is visible as a line
in the log.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Final

import yaml

from tests.ci.workflow_support import REPO_ROOT, read_text

_INSTALL_PAGE: Final = "https://docs.astral.sh/uv/getting-started/installation/"
_FAKE_CURL: Final = '#!/bin/sh\nprintf "%s\\n" "$*" >> "$FAKE_CURL_LOG"\nexit 7\n'
_FAKE_UV: Final = "#!/bin/sh\necho 'uv 0.0.0 (fake)'\n"
# ``:=``, not ``?=``: an environment variable must not move the pin.
_UV_VERSION: Final = re.compile(r"^UV_VERSION\s*:=\s*(\S+)\s*$", re.MULTILINE)
_UV_IMAGE: Final = re.compile(r"ghcr\.io/astral-sh/uv:([^@\s]+)@")


def _bootstrap_uv_version() -> str:
    """The ``uv-version`` default of the bootstrap action CI installs uv with."""
    action = yaml.safe_load(read_text(".github/actions/bootstrap/action.yml"))
    version = action["inputs"]["uv-version"]["default"]
    assert isinstance(version, str), "bootstrap action has no uv-version default"
    assert version, "bootstrap action has an empty uv-version default"
    return version


def _tool_dir(tmp_path: Path, *, with_uv: bool) -> Path:
    """A ``PATH`` directory: the fake ``curl``, ``sh``, and a fake ``uv`` when asked."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    curl = bin_dir / "curl"
    curl.write_text(_FAKE_CURL, encoding="utf-8")
    curl.chmod(0o755)
    real_sh = shutil.which("sh")
    assert real_sh, "a POSIX sh is required to run the recipe"
    (bin_dir / "sh").symlink_to(real_sh)
    if with_uv:
        uv = bin_dir / "uv"
        uv.write_text(_FAKE_UV, encoding="utf-8")
        uv.chmod(0o755)
    return bin_dir


def _run_ensure_uv(
    tmp_path: Path,
    *,
    with_uv: bool,
    extra_env: dict[str, str] | None = None,
    make_args: tuple[str, ...] = (),
) -> tuple[subprocess.CompletedProcess[str], list[str]]:
    """Run ``make ensure-uv`` on a copy of the Makefile; return the result and curl's calls."""
    make = shutil.which("make")
    assert make, "make is required for this test"
    work = tmp_path / "work"
    work.mkdir()
    shutil.copyfile(REPO_ROOT / "Makefile", work / "Makefile")
    home = tmp_path / "home"
    home.mkdir()
    log = tmp_path / "curl.log"
    bin_dir = _tool_dir(tmp_path, with_uv=with_uv)
    # A fresh environment: no inherited UV, MAKEFLAGS or proxy settings.
    env = {
        "PATH": str(bin_dir),
        "HOME": str(home),
        "FAKE_CURL_LOG": str(log),
        "LANG": "C.UTF-8",
        **(extra_env or {}),
    }
    result = subprocess.run(
        [make, "--no-print-directory", "-C", str(work), "ensure-uv", *make_args],
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    calls = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
    return result, calls


def test_uv_on_path_makes_no_request_and_prints_nothing(tmp_path: Path) -> None:
    result, calls = _run_ensure_uv(tmp_path, with_uv=True)
    assert calls == [], f"ensure-uv downloaded although uv is on PATH: {calls}"
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout == "", result.stdout


def test_uv_given_as_make_variable_makes_no_request(tmp_path: Path) -> None:
    """``make setup UV=/path/to/uv`` (the bootstrap action's spelling) counts as installed."""
    uv = tmp_path / "elsewhere" / "uv"
    uv.parent.mkdir()
    uv.write_text(_FAKE_UV, encoding="utf-8")
    uv.chmod(0o755)
    result, calls = _run_ensure_uv(tmp_path, with_uv=False, make_args=(f"UV={uv}",))
    assert calls == [], f"ensure-uv downloaded although UV names an executable: {calls}"
    assert result.returncode == 0, result.stdout + result.stderr


def test_missing_uv_fetches_only_the_pinned_installer(tmp_path: Path) -> None:
    version = _bootstrap_uv_version()
    result, calls = _run_ensure_uv(tmp_path, with_uv=False)
    assert len(calls) == 1, f"expected one installer download, got {calls}"
    urls = re.findall(r"https?://\S+", calls[0])
    assert urls == [f"https://astral.sh/uv/{version}/install.sh"], calls
    # The fake download fails, so the target must fail rather than report success.
    assert result.returncode != 0, result.stdout + result.stderr


def test_an_environment_variable_does_not_move_the_pin(tmp_path: Path) -> None:
    """``UV_VERSION=latest`` in the environment still fetches the pinned installer."""
    version = _bootstrap_uv_version()
    result, calls = _run_ensure_uv(tmp_path, with_uv=False, extra_env={"UV_VERSION": "latest"})
    assert len(calls) == 1, f"expected one installer download, got {calls}"
    urls = re.findall(r"https?://\S+", calls[0])
    assert urls == [f"https://astral.sh/uv/{version}/install.sh"], calls
    assert result.returncode != 0, result.stdout + result.stderr


def test_no_install_opt_out_stops_with_instructions(tmp_path: Path) -> None:
    version = _bootstrap_uv_version()
    result, calls = _run_ensure_uv(
        tmp_path, with_uv=False, extra_env={"MERGECRAFT_NO_UV_INSTALL": "1"}
    )
    assert calls == [], f"ensure-uv downloaded despite MERGECRAFT_NO_UV_INSTALL=1: {calls}"
    assert result.returncode != 0, result.stdout + result.stderr
    output = result.stdout + result.stderr
    assert version in output, output
    assert _INSTALL_PAGE in output, output


def test_makefile_uv_version_matches_the_bootstrap_action() -> None:
    """One pin: a bump of either copy fails here until the other follows."""
    match = _UV_VERSION.search(read_text("Makefile"))
    assert match is not None, "Makefile declares no UV_VERSION"
    assert match.group(1) == _bootstrap_uv_version()


def test_the_docker_images_copy_uv_at_the_same_version() -> None:
    """The images copy uv from its release image; that tag is the same pin."""
    dockerfiles = sorted((REPO_ROOT / "docker").glob("Dockerfile*"))
    tags = {path.name: _UV_IMAGE.findall(path.read_text(encoding="utf-8")) for path in dockerfiles}
    pinned = {name: set(found) for name, found in tags.items() if found}
    assert pinned, "no Dockerfile copies uv from ghcr.io/astral-sh/uv"
    version = _bootstrap_uv_version()
    assert pinned == {name: {version} for name in pinned}


def test_the_fake_curl_records_what_it_is_given(tmp_path: Path) -> None:
    """The recording fake works, so an empty log above means curl was never called."""
    bin_dir = _tool_dir(tmp_path, with_uv=False)
    log = tmp_path / "curl.log"
    result = subprocess.run(
        [str(bin_dir / "curl"), "-LsSf", "https://example.invalid/x"],
        env={"FAKE_CURL_LOG": str(log), "PATH": os.environ.get("PATH", "")},
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert result.returncode == 7
    assert log.read_text(encoding="utf-8").splitlines() == ["-LsSf https://example.invalid/x"]
