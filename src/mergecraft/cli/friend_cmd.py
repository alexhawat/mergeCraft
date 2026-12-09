"""``mergecraft friend`` — serve the local pipeline editor on loopback (spec §2).

With ``--hosted`` it serves the stateless compute API for a host such as my-ci
over one Unix socket instead, and never touches the laptop path.
"""

from __future__ import annotations

import os
import secrets
import signal
import socket
import stat
import webbrowser
from pathlib import Path
from typing import Any

import typer
import uvicorn

from mergecraft.cli.consoles import err_console as console
from mergecraft.cli.consoles import out_console
from mergecraft.cli.exits import CLI_CONFIGURATION_EXIT_CODE
from mergecraft.friend.clones import scan_clones
from mergecraft.friend.hosted.server import (
    HostedSettings,
    contract_line,
    create_hosted_app,
    parse_frame_ancestor,
)
from mergecraft.friend.library import default_library_dir
from mergecraft.friend.server import create_friend_app
from mergecraft.friend.state import FriendState
from mergecraft.friend.workspaces import Workspace, local_workspace
from mergecraft.mcp.ports import select_port

_LOOPBACK = "127.0.0.1"


def run(
    ctx: typer.Context,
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
    hosted: bool = typer.Option(
        False, "--hosted", help="Serve the compute API for a host such as my-ci."
    ),
    socket_path: Path | None = typer.Option(
        None, "--socket", help="Unix socket to serve in hosted mode."
    ),
    token_file: Path | None = typer.Option(
        None, "--token-file", help="File to write the hosted bearer token to."
    ),
    frame_ancestor: str | None = typer.Option(
        None, "--frame-ancestor", help="The one origin allowed to frame the page."
    ),
    print_contract: bool = typer.Option(
        False, "--print-contract", help="With --hosted, print the contract number and exit."
    ),
) -> None:
    """Open the local visual editor for review pipelines."""
    if hosted:
        _run_hosted(
            ctx,
            socket_path=socket_path,
            token_file=token_file,
            frame_ancestor=frame_ancestor,
            print_contract=print_contract,
        )
        return

    for name, option in _HOSTED_ONLY_OPTIONS:
        if _given(ctx, name):
            raise typer.BadParameter(f"{option} requires --hosted", param_hint=option)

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


#: Hosted-only options, in the order the refusal names them.
_HOSTED_ONLY_OPTIONS: tuple[tuple[str, str], ...] = (
    ("socket_path", "--socket"),
    ("token_file", "--token-file"),
    ("frame_ancestor", "--frame-ancestor"),
    ("print_contract", "--print-contract"),
)

#: Laptop-only options ``--hosted`` refuses when they were given explicitly.
_LAPTOP_ONLY_OPTIONS: tuple[tuple[str, str], ...] = (
    ("port", "--port"),
    ("cwd", "--cwd"),
    ("repos_dir", "--repos-dir"),
    ("library_dir", "--library-dir"),
)


def _given(ctx: typer.Context, name: str) -> bool:
    """Return True when the command line set *name*, even to its default value.

    Typer vendors its own click, so the source is compared by name rather than
    by identity with ``click.core.ParameterSource``.
    """
    source = ctx.get_parameter_source(name)
    return source is not None and getattr(source, "name", "") == "COMMANDLINE"


def _run_hosted(
    ctx: typer.Context,
    *,
    socket_path: Path | None,
    token_file: Path | None,
    frame_ancestor: str | None,
    print_contract: bool,
) -> None:
    """Serve the hosted app on *socket_path* until a stop signal arrives."""
    if print_contract:
        out_console.print(contract_line(), markup=False, highlight=False, soft_wrap=True)
        return
    for name, option in _LAPTOP_ONLY_OPTIONS:
        if _given(ctx, name):
            raise typer.BadParameter(f"{option} cannot be used with --hosted", param_hint=option)
    if socket_path is None:
        raise typer.BadParameter("--socket is required with --hosted", param_hint="--socket")
    if token_file is None:
        raise typer.BadParameter(
            "--token-file is required with --hosted", param_hint="--token-file"
        )
    if frame_ancestor is None:
        raise typer.BadParameter(
            "--frame-ancestor is required with --hosted", param_hint="--frame-ancestor"
        )
    try:
        origin = parse_frame_ancestor(frame_ancestor)
    except ValueError as exc:
        raise typer.BadParameter(str(exc), param_hint="--frame-ancestor") from None

    directory = socket_path.parent
    if not directory.is_dir() or not os.access(directory, os.W_OK):
        raise typer.BadParameter(
            "--socket parent directory must exist and be writable", param_hint="--socket"
        )
    if socket_path.exists():
        if not stat.S_ISSOCK(socket_path.stat().st_mode):
            raise typer.BadParameter(
                "--socket path exists and is not a socket", param_hint="--socket"
            )
        socket_path.unlink()
    if not token_file.parent.is_dir() or not os.access(token_file.parent, os.W_OK):
        raise typer.BadParameter(
            "--token-file parent directory must exist and be writable",
            param_hint="--token-file",
        )

    token = secrets.token_urlsafe(32)
    _write_token(token_file, token)
    _bind_placeholder(socket_path)
    settings = HostedSettings(
        token=token,
        frame_ancestor=origin,
        socket_path=socket_path,
        token_path=token_file,
    )
    config = uvicorn.Config(
        create_hosted_app(settings),
        uds=str(socket_path),
        log_level="warning",
        access_log=False,
    )
    previous_handlers = {
        signum: signal.signal(signum, _stop_on_signal) for signum in (signal.SIGTERM, signal.SIGINT)
    }
    try:
        uvicorn.Server(config).run()
    finally:
        for signum, handler in previous_handlers.items():
            signal.signal(signum, handler)


def _stop_on_signal(_signum: int, _frame: Any) -> None:
    """Stop the hosted process with exit code 0 on SIGTERM or SIGINT."""
    raise SystemExit(0)


def _write_token(path: Path, token: str) -> None:
    """Write *token* to *path* with mode ``0640``, replacing any previous content."""
    for _attempt in range(10):
        candidate = path.parent / f".{path.name}.{secrets.token_hex(8)}"
        try:
            descriptor = os.open(
                candidate,
                os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_WRONLY,
                0o640,
            )
        except FileExistsError:
            continue
        break
    else:  # pragma: no cover - a random name collided ten times
        raise typer.BadParameter("could not create the token file", param_hint="--token-file")
    try:
        os.fchmod(descriptor, 0o640)
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(token)
        os.replace(candidate, path)
    except BaseException:
        candidate.unlink(missing_ok=True)
        raise


def _bind_placeholder(socket_path: Path) -> None:
    """Bind a ``0660`` socket at *socket_path* so uvicorn keeps that mode.

    A Unix socket is created as ``0777 & ~umask``, so ``0o117`` gives ``0660``;
    uvicorn reads that mode from the existing path and re-applies it after its
    own bind. The umask applies only while the placeholder is bound: holding it
    for the whole process would strip the owner's execute bit from every
    directory a compute request creates in its temporary workspace (``0o117``
    removes ``0o100``), and nothing could be written there.
    """
    previous = os.umask(0o117)
    try:
        placeholder = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            placeholder.bind(str(socket_path))
        finally:
            placeholder.close()
    finally:
        os.umask(previous)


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
