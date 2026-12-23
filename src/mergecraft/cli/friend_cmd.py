"""``mergecraft friend`` — serve the local pipeline editor on loopback (spec §2)."""

from __future__ import annotations

import secrets
import webbrowser
from pathlib import Path
from typing import Any

import typer
import uvicorn

from mergecraft.cli.consoles import err_console as console
from mergecraft.cli.exits import CLI_CONFIGURATION_EXIT_CODE
from mergecraft.friend.clones import scan_clones
from mergecraft.friend.library import default_library_dir
from mergecraft.friend.server import create_friend_app
from mergecraft.friend.state import FriendState
from mergecraft.friend.workspaces import Workspace, local_workspace
from mergecraft.mcp.ports import select_port

_LOOPBACK = "127.0.0.1"


def run(
    port: int = typer.Option(0, "--port", help="Loopback port; 0 picks a free one."),
    no_open: bool = typer.Option(False, "--no-open", help="Print the address only."),
    cwd: Path = typer.Option(Path("."), "--cwd", help="Checkout to open as the local workspace."),
    repos_dir: list[Path] = typer.Option(
        [],
        "--repos-dir",
        help="Directory whose direct children are local clones (repeatable).",
    ),
    library_dir: Path = typer.Option(
        default_library_dir(),
        "--library-dir",
        help="Where saved pipelines are kept.",
    ),
) -> None:
    """Open the local visual editor for review pipelines."""
    if not 0 <= port <= 65535:
        raise typer.BadParameter("--port must be between 0 and 65535", param_hint="--port")
    if not cwd.is_dir():
        console.print(
            f"--cwd is not a directory: {cwd}",
            markup=False,
            highlight=False,
            soft_wrap=True,
        )
        raise typer.Exit(CLI_CONFIGURATION_EXIT_CODE)

    for directory in repos_dir:
        if not directory.is_dir():
            console.print(
                f"--repos-dir is not a directory: {directory}",
                markup=False,
                highlight=False,
                soft_wrap=True,
            )
            raise typer.Exit(CLI_CONFIGURATION_EXIT_CODE)

    if library_dir.exists() and not library_dir.is_dir():
        console.print(
            f"--library-dir is not a directory: {library_dir}",
            markup=False,
            highlight=False,
            soft_wrap=True,
        )
        raise typer.Exit(CLI_CONFIGURATION_EXIT_CODE)

    resolved_port = port if port else select_port()
    workspace = local_workspace(cwd)
    clones: dict[str, Workspace] = {}
    extra: list[Workspace] = []
    for candidate in scan_clones(cwd, repos_dir):
        if candidate.repo is None:
            continue
        if workspace is not None and candidate.root == workspace.root:
            clones[candidate.repo.lower()] = workspace
        else:
            clones[candidate.repo.lower()] = candidate
            extra.append(candidate)
    found: list[Workspace] = list(extra)
    workspaces: tuple[Workspace, ...] = (
        (workspace, *found) if workspace is not None else tuple(found)
    )
    token = secrets.token_urlsafe(32)
    state = FriendState(
        token=token,
        port=resolved_port,
        workspaces=workspaces,
        clones=clones,
        library_dir=library_dir,
    )
    address = f"http://{_LOOPBACK}:{resolved_port}/#token={token}"

    console.print(
        f"mergecraft friend listening on {address}",
        markup=False,
        highlight=False,
        soft_wrap=True,
    )
    if not no_open:
        _open_browser(address)

    config = uvicorn.Config(
        create_friend_app(state),
        host=_LOOPBACK,
        port=resolved_port,
        log_level="warning",
        access_log=False,
    )
    uvicorn.Server(config).run()


def _open_browser(address: str) -> None:
    """Open *address*; a failure leaves the server running and says so."""
    try:
        opened: Any = webbrowser.open(address)
    except Exception:
        opened = False
    if not opened:
        console.print(
            "could not open a browser; open the address above",
            markup=False,
            highlight=False,
            soft_wrap=True,
        )


__all__ = ["run"]
