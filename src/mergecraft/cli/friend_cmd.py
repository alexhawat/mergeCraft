"""``mergecraft friend`` — serve the local pipeline editor on loopback (spec §2).

With ``--hosted`` it serves the stateless compute API for a host such as my-ci
over one Unix socket instead, and never touches the laptop path.
"""

from __future__ import annotations

import getpass
import os
import secrets
import signal
import socket
import stat
import sys
import webbrowser
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import typer
import uvicorn
from loguru import logger
from pydantic import SecretStr

from mergecraft.cli.consoles import err_console as console
from mergecraft.cli.consoles import out_console
from mergecraft.cli.exits import CLI_CONFIGURATION_EXIT_CODE
from mergecraft.config.env import MyCiEnv
from mergecraft.friend.clones import scan_clones
from mergecraft.friend.hosted import MY_CI_CONTRACTS
from mergecraft.friend.hosted.client import MyCiClient, MyCiError
from mergecraft.friend.hosted.server import (
    HostedSettings,
    contract_line,
    create_hosted_app,
    parse_frame_ancestor,
)
from mergecraft.friend.library import default_library_dir
from mergecraft.friend.server import create_friend_app
from mergecraft.friend.state import FriendState, MyCiConnection
from mergecraft.friend.workspaces import Workspace, local_workspace
from mergecraft.mcp.ports import select_port

_LOOPBACK = "127.0.0.1"
_MY_CI_RULE = (
    "--my-ci must be https://, or http:// on loopback (127.0.0.1, ::1 or localhost); "
    "it carries no user, password, query, fragment or path"
)
_MY_CI_TOKEN_RULE = (
    f"{MyCiEnv.model_fields['my_ci_token'].validation_alias} is required with --my-ci"
)
_MY_CI_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost"})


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
    my_ci: str | None = typer.Option(
        None,
        "--my-ci",
        help="Connect to a my-ci installation at this https (or loopback http) address.",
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

    origin = _parse_my_ci(my_ci) if my_ci is not None else None
    connection = _connect_my_ci(origin, _my_ci_token()) if origin is not None else None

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
        my_ci=connection,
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
    ("my_ci", "--my-ci"),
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
    bound = _bind_socket(socket_path)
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
        uvicorn.Server(config).run(sockets=[bound])
    finally:
        for signum, handler in previous_handlers.items():
            signal.signal(signum, handler)
        # uvicorn only closes a socket handed to it; the path is removed here so
        # a normal stop never depends on the app's lifespan being cancelled.
        # The app's lifespan removes both paths too; that call is idempotent.
        bound.close()
        try:
            socket_path.unlink(missing_ok=True)
        except OSError as exc:
            logger.warning("could not remove the hosted socket: {}", type(exc).__name__)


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


def _bind_socket(socket_path: Path) -> socket.socket:
    """Bind a ``0660`` socket at *socket_path* and return it for uvicorn.

    A Unix socket is created as ``0777 & ~umask``, so ``0o117`` gives ``0660``
    at the moment the path appears; no later ``chmod`` is needed, and none is
    made, so the mode is never wider than the contract allows.
    The socket is bound here and handed to uvicorn as an open socket: when
    uvicorn creates the path itself it does so under the process umask and
    only chmods it afterwards, which leaves a window in which the socket exists
    with a wider mode. The umask applies only to the bind; holding it for the
    whole process would strip the owner's execute bit from the directories a
    compute request creates (``0o117`` removes ``0o100``) and nothing could be
    written there.
    """
    bound = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    previous = os.umask(0o117)
    try:
        bound.bind(str(socket_path))
    except BaseException:
        bound.close()
        raise
    finally:
        os.umask(previous)
    return bound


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


def _parse_my_ci(value: str) -> str:
    """Return the one origin *value* names, or refuse it without echoing it."""
    parsed = urlsplit(value)
    host = (parsed.hostname or "").lower()
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise typer.BadParameter(_MY_CI_RULE, param_hint="--my-ci")
    if parsed.path not in ("", "/"):
        raise typer.BadParameter(_MY_CI_RULE, param_hint="--my-ci")
    if parsed.scheme == "https" and host:
        return f"https://{parsed.netloc}"
    if parsed.scheme == "http" and host in _MY_CI_LOOPBACK_HOSTS:
        return f"http://{parsed.netloc}"
    raise typer.BadParameter(_MY_CI_RULE, param_hint="--my-ci")


def _my_ci_token() -> SecretStr:
    """Read the one agent token from the environment or a no-echo prompt."""
    value = MyCiEnv().my_ci_token
    if value is not None:
        token = value
    elif sys.stdin.isatty():
        entered = getpass.getpass("my-ci agent token: ").strip()
        if not entered:
            raise typer.BadParameter(_MY_CI_TOKEN_RULE, param_hint="--my-ci")
        token = SecretStr(entered)
    else:
        raise typer.BadParameter(_MY_CI_TOKEN_RULE, param_hint="--my-ci")
    os.environ.pop("MERGECRAFT_MY_CI_TOKEN", None)
    return token


def _connect_my_ci(origin: str, token: SecretStr) -> MyCiConnection:
    """Ask my-ci who it is once, and keep the answer on the connection."""
    client = MyCiClient(origin, token)
    try:
        meta = client.meta()
    except MyCiError as exc:
        state = {"not-found": "not-found", "unauthorised": "unauthorised"}.get(
            exc.code, "unreachable"
        )
        return MyCiConnection(
            origin=origin,
            client=client,
            contract=None,
            state=state,
            detail=exc.message,
            reason=exc.message,
        )
    if meta["contract"] not in MY_CI_CONTRACTS:
        accepted = ", ".join(str(value) for value in sorted(MY_CI_CONTRACTS))
        return MyCiConnection(
            origin=origin,
            client=client,
            contract=meta["contract"],
            state="contract-mismatch",
            detail=(
                f"my-ci speaks contract {meta['contract']}; "
                f"this editor accepts my-ci contracts {accepted}"
            ),
        )
    return MyCiConnection(
        origin=origin,
        client=client,
        contract=meta["contract"],
        state="ok",
    )
