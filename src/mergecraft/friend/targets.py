"""Save targets: a pull request, a commit to the default branch, a local clone.

The registry is append-only; a later plan adds ``library`` without touching
these entries. Every GitHub step is one function that takes the client, and the
sequence stops at the first failed call, reporting its status and message.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

import yaml

from mergecraft.config.yaml_unique import YamlLimitError, safe_load_unique
from mergecraft.friend.document import (
    DocumentHasErrors,
    DocumentWriteFailed,
    StaleDocument,
    WorkspaceNotWritable,
    file_hashes,
    save,
)
from mergecraft.friend.github import branch_head, contents_entry, repo_path
from mergecraft.friend.safe_files import (
    PipelineWriteFailed,
    UnsafePath,
    read_confined_bytes,
    write_pipeline_files,
)
from mergecraft.friend.workspaces import (
    CONFIG_RELATIVE_PATH,
    WORKFLOW_RELATIVE_PATH,
    remote_is_stale,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from mergecraft.friend.state import FriendState
    from mergecraft.friend.workspaces import Workspace

#: A clone save whose workspace copy could not follow: the clone itself is written.
CACHE_FAILED_AFTER_CLONE = (
    "the clone was written, but the workspace copy could not be updated; reload the page"
)
#: A GitHub save whose local cache could not be refreshed: the GitHub change is made.
CACHE_FAILED_AFTER_GITHUB = (
    "the GitHub change was made, but the workspace copy could not be updated; reload the page"
)
#: The title every pull request this plan opens carries (spec §8).
PULL_REQUEST_TITLE = "chore(mergecraft): update review pipeline"
COMMIT_MESSAGE = PULL_REQUEST_TITLE
PR_BODY_ENDING = "Opened from mergecraft friend."


class TargetError(Exception):
    """A save target refused; ``status`` and ``code`` decide the answer."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


@dataclass(frozen=True, slots=True)
class SaveOutcome:
    """What a target did: a URL, a path and the workspace's new hashes."""

    target: str
    url: str | None = None
    path: str | None = None
    hashes: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class TargetOptions:
    """The optional body fields a save may carry."""

    branch: str | None = None
    title: str | None = None
    hashes: dict[str, str] = field(default_factory=dict)
    name: str | None = None
    overwrite: bool = False
    document: dict[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class Target:
    """One registry entry: a name, a probe and a save."""

    name: str
    probe: Callable[[Workspace, FriendState], tuple[bool, str | None]]
    save: Callable[[Workspace, FriendState, list[dict[str, Any]], TargetOptions], SaveOutcome]


def probe_pull_request(workspace: Workspace, state: FriendState) -> tuple[bool, str | None]:
    """Return whether a pull-request save can work, with the reason it cannot."""
    return _github_probe(workspace, state)


def probe_commit(workspace: Workspace, state: FriendState) -> tuple[bool, str | None]:
    """Return whether a commit to the default branch can work."""
    available, reason = _github_probe(workspace, state)
    if not available:
        return available, reason
    owner, name = _split(workspace)
    branch = workspace.default_branch or "main"
    status, rules = state.github.api("GET", repo_path(owner, name, f"rules/branches/{branch}"))
    if status == 200 and isinstance(rules, list):
        if any(isinstance(rule, dict) and rule.get("type") == "pull_request" for rule in rules):
            return False, "this branch requires a pull request"
        return True, None
    return True, "may be refused by branch rules"


def probe_clone(workspace: Workspace, state: FriendState) -> tuple[bool, str | None]:
    """Return whether a local clone of this workspace's repository is known."""
    if workspace.kind == "local":
        return True, None
    if state.clone_for(workspace.repo) is None:
        return False, "no local clone of this repository was found"
    return True, None


def _github_probe(workspace: Workspace, state: FriendState) -> tuple[bool, str | None]:
    if not state.github.available():
        return False, "GitHub is not connected. Run `gh auth login`."
    if workspace.repo is None:
        return False, "this workspace has no GitHub repository"
    if workspace.default_branch is None:
        return False, "save to this workspace's local clone instead"
    owner, name = _split(workspace)
    status, repository = state.github.api("GET", repo_path(owner, name))
    if status == 200 and isinstance(repository, dict):
        if repository.get("archived"):
            return False, "this repository is archived"
        permissions = repository.get("permissions")
        push = permissions.get("push") if isinstance(permissions, dict) else None
        if push is False:
            return False, "you do not have push access to this repository"
        return True, None
    if workspace.writable:
        return True, None
    return False, "you do not have push access to this repository"


def _split(workspace: Workspace) -> tuple[str, str]:
    owner, name = str(workspace.repo).split("/", 1)
    return owner, name


def _changed(files: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [entry for entry in files if entry.get("before") != entry.get("after")]


def _branch_name(files: list[dict[str, Any]]) -> str:
    digest = hashlib.sha256()
    for entry in sorted(files, key=lambda item: str(item.get("path"))):
        digest.update(str(entry.get("path")).encode("utf-8"))
        digest.update(b"\x00")
        digest.update(str(entry.get("after") or "").encode("utf-8"))
        digest.update(b"\x00")
    return f"mergecraft/friend-{digest.hexdigest()[:8]}"


def _message(payload: Any) -> str:
    if isinstance(payload, dict) and payload.get("message"):
        return str(payload["message"])
    return "GitHub refused the request"


def _pr_body(files: list[dict[str, Any]]) -> str:
    changed = _changed(files)
    listed = "\n".join(f"- {entry['path']}" for entry in changed) or "- (no file changed)"
    roster = "the roster is unchanged"
    for entry in files:
        if entry.get("path") == CONFIG_RELATIVE_PATH.as_posix() and entry.get("after"):
            try:
                document = safe_load_unique(str(entry["after"])) or {}
            except YamlLimitError:
                raise
            except yaml.YAMLError:
                document = {}
            agents = document.get("agents") if isinstance(document, dict) else None
            if isinstance(agents, dict) and agents:
                roster = f"roster: {', '.join(str(name) for name in agents)}"
    return (
        f"Updates the review pipeline.\n\nChanged files:\n{listed}\n\n{roster}\n\n{PR_BODY_ENDING}"
    )


def _git_data(
    workspace: Workspace,
    state: FriendState,
    files: list[dict[str, Any]],
    *,
    base_commit: str,
) -> str:
    """Create the blobs and the tree; return the tree SHA."""
    client = state.github
    owner, name = _split(workspace)
    changed = _changed(files)
    if not changed:
        status, commit = client.api("GET", repo_path(owner, name, f"git/commits/{base_commit}"))
        if status != 200 or not isinstance(commit, dict):
            raise TargetError(502, "github-error", _message(commit))
        tree = commit.get("tree")
        return str(tree.get("sha") if isinstance(tree, dict) else "")

    entries: list[dict[str, Any]] = []
    for entry in changed:
        status, blob = client.api(
            "POST",
            repo_path(owner, name, "git/blobs"),
            body={"content": entry.get("after") or "", "encoding": "utf-8"},
        )
        if status not in {200, 201} or not isinstance(blob, dict):
            raise TargetError(502, "github-error", _message(blob))
        entries.append(
            {
                "path": entry["path"],
                "mode": "100644",
                "type": "blob",
                "sha": blob.get("sha"),
            }
        )
    status, commit = client.api("GET", repo_path(owner, name, f"git/commits/{base_commit}"))
    if status != 200 or not isinstance(commit, dict):
        raise TargetError(502, "github-error", _message(commit))
    tree = commit.get("tree")
    base_tree = str(tree.get("sha") if isinstance(tree, dict) else "")
    status, created = client.api(
        "POST",
        repo_path(owner, name, "git/trees"),
        body={"base_tree": base_tree, "tree": entries},
    )
    if status not in {200, 201} or not isinstance(created, dict):
        raise TargetError(502, "github-error", _message(created))
    return str(created.get("sha", ""))


def _create_commit(
    workspace: Workspace,
    state: FriendState,
    tree_sha: str,
    base_commit: str,
) -> dict[str, Any]:
    owner, name = _split(workspace)
    status, commit = state.github.api(
        "POST",
        repo_path(owner, name, "git/commits"),
        body={
            "message": COMMIT_MESSAGE,
            "tree": tree_sha,
            "parents": [base_commit],
        },
    )
    if status not in {200, 201} or not isinstance(commit, dict):
        raise TargetError(502, "github-error", _message(commit))
    return commit


def _existing_tree(
    workspace: Workspace, state: FriendState, branch: str
) -> tuple[str | None, str | None]:
    """Return ``(commit_sha, tree_sha)`` for *branch*, or ``(None, None)``."""
    owner, name = _split(workspace)
    status, reference = state.github.api("GET", repo_path(owner, name, f"git/ref/heads/{branch}"))
    if status == 404:
        return None, None
    if status != 200 or not isinstance(reference, dict):
        raise TargetError(502, "github-error", _message(reference))
    sha = str(reference.get("object", {}).get("sha", ""))
    status, commit = state.github.api("GET", repo_path(owner, name, f"git/commits/{sha}"))
    if status != 200 or not isinstance(commit, dict):
        raise TargetError(502, "github-error", _message(commit))
    tree = commit.get("tree")
    return sha, str(tree.get("sha") if isinstance(tree, dict) else "")


def _resolve_branch(
    workspace: Workspace,
    state: FriendState,
    files: list[dict[str, Any]],
    tree_sha: str,
    base_commit: str,
) -> str:
    base = _branch_name(files)
    for suffix in range(1, 10):
        candidate = base if suffix == 1 else f"{base}-{suffix}"
        existing_commit, existing_tree = _existing_tree(workspace, state, candidate)
        if existing_commit is None:
            commit = _create_commit(workspace, state, tree_sha, base_commit)
            owner, name = _split(workspace)
            status, _reference = state.github.api(
                "POST",
                repo_path(owner, name, "git/refs"),
                body={"ref": f"refs/heads/{candidate}", "sha": commit.get("sha")},
            )
            if status not in {200, 201}:
                raise TargetError(502, "github-error", "the branch could not be created")
            return candidate
        if existing_tree == tree_sha:
            return candidate
    raise TargetError(502, "branch-name-exhausted", "every branch name for this change is taken")


def _open_pull(
    workspace: Workspace, state: FriendState, owner: str, branch: str
) -> dict[str, Any] | None:
    """Return the open pull request for *branch*, or ``None``."""
    owner_and_name = _split(workspace)
    status, pulls = state.github.api(
        "GET",
        repo_path(
            owner_and_name[0],
            owner_and_name[1],
            f"pulls?head={owner}:{branch}&state=open",
        ),
    )
    if status != 200 or not isinstance(pulls, list):
        return None
    for pull in pulls:
        if isinstance(pull, dict) and pull.get("html_url"):
            return pull
    return None


def save_pull_request(
    workspace: Workspace,
    state: FriendState,
    files: list[dict[str, Any]],
    options: TargetOptions,
) -> SaveOutcome:
    """Create one commit on one new branch and open one pull request."""
    stale, new_head = remote_is_stale(workspace, state.github)
    if stale is not None:
        raise TargetError(409, "stale", "a pipeline file changed on GitHub since it was opened")
    if new_head is None:
        raise TargetError(409, "no-repository", "this workspace has no GitHub repository")
    if not _changed(files):
        raise TargetError(409, "no-changes", "nothing changed since the last save")
    body = _pr_body(files)
    tree_sha = _git_data(workspace, state, files, base_commit=new_head)
    branch = _resolve_branch(workspace, state, files, tree_sha, new_head)
    owner, name = _split(workspace)
    pull = _open_pull(workspace, state, owner, branch)
    if pull is None:
        status, pull = state.github.api(
            "POST",
            repo_path(owner, name, "pulls"),
            body={
                "title": options.title or PULL_REQUEST_TITLE,
                "head": branch,
                "base": workspace.default_branch or "main",
                "body": body,
            },
        )
        if status not in {200, 201} or not isinstance(pull, dict):
            raise TargetError(
                502,
                "pull-request-failed",
                f"branch {branch} was created but the pull request failed: {_message(pull)}",
            )
    _refresh_remote(workspace, state, files)
    return SaveOutcome(
        target="pull-request",
        url=str(pull.get("html_url") or ""),
        hashes=file_hashes(workspace),
    )


def save_commit(
    workspace: Workspace,
    state: FriendState,
    files: list[dict[str, Any]],
    options: TargetOptions,
) -> SaveOutcome:
    """Create the same single commit and update the default branch without force."""
    del options
    stale, new_head = remote_is_stale(workspace, state.github)
    if stale is not None:
        raise TargetError(409, "stale", "a pipeline file changed on GitHub since it was opened")
    if new_head is None:
        raise TargetError(409, "no-repository", "this workspace has no GitHub repository")
    if not _changed(files):
        raise TargetError(409, "no-changes", "nothing changed since the last save")
    tree_sha = _git_data(workspace, state, files, base_commit=new_head)
    commit = _create_commit(workspace, state, tree_sha, new_head)
    owner, name = _split(workspace)
    branch = workspace.default_branch or "main"
    status, reference = state.github.api(
        "PATCH",
        repo_path(owner, name, f"git/refs/heads/{branch}"),
        body={"sha": commit.get("sha"), "force": False},
    )
    if status not in {200, 201}:
        raise TargetError(409, "refused", _message(reference))
    _refresh_remote(workspace, state, files)
    return SaveOutcome(
        target="commit",
        url=str(commit.get("html_url") or ""),
        hashes=file_hashes(workspace),
    )


def save_clone(
    workspace: Workspace,
    state: FriendState,
    files: list[dict[str, Any]],
    options: TargetOptions,
) -> SaveOutcome:
    """Write the working tree of a known clone; no commit, no push."""
    clone = workspace if workspace.kind == "local" else state.clone_for(workspace.repo)
    if clone is None:
        raise TargetError(409, "no-clone", "no local clone of this repository was found")
    if workspace.kind != "local":
        for key, relative in (
            ("config", workspace.config_relative_path),
            ("workflow", workspace.workflow_relative_path),
        ):
            local = read_confined_bytes(clone.root, relative.as_posix())
            fetched = read_confined_bytes(workspace.root, relative.as_posix())
            if local != fetched:
                raise TargetError(
                    409,
                    "clone-differs",
                    f"the local clone's {key} file differs from the one fetched from GitHub",
                )
    if workspace.kind != "local" and not _changed(files):
        raise TargetError(409, "no-changes", "nothing changed since the last save")
    document = _document_from(files)
    hashes = dict(options.hashes) if workspace.kind == "local" else file_hashes(clone)
    workflow = next(
        (entry for entry in files if str(entry.get("path")) == WORKFLOW_RELATIVE_PATH.as_posix()),
        None,
    )
    workflow_text: str | None = None
    if workflow is not None and _changed([workflow]):
        workflow_text = str(workflow.get("after") or "")
    try:
        written_versions = save(clone, document, hashes, workflow_text=workflow_text)
    except UnsafePath as exc:
        raise TargetError(409, "unsafe-path", str(exc)) from None
    except (PipelineWriteFailed, DocumentWriteFailed) as exc:
        raise TargetError(500, "write-failed", str(exc)) from None
    except StaleDocument as exc:
        raise TargetError(409, "stale", str(exc)) from None
    except (DocumentHasErrors, WorkspaceNotWritable, ValueError, OSError) as exc:
        raise TargetError(409, "clone-refused", str(exc)) from None
    if workspace.kind != "local":
        try:
            _write_workspace_files(workspace, files)
        except (PipelineWriteFailed, UnsafePath) as exc:
            raise TargetError(500, "write-failed", CACHE_FAILED_AFTER_CLONE) from exc
    workspace.overlay.clear()
    return SaveOutcome(
        target="clone",
        path=str(clone.root),
        hashes=written_versions,
    )


def probe_library(workspace: Workspace, state: FriendState) -> tuple[bool, str | None]:
    """A library save needs no repository, so it is always available."""
    return True, None


def save_library(
    workspace: Workspace,
    state: FriendState,
    files: list[dict[str, Any]],
    options: TargetOptions,
) -> SaveOutcome:
    """Store the document's roster keys under a name in the library directory."""
    del workspace
    from mergecraft.friend.library import LibraryError, save_with_version, valid_name

    name = options.name
    if not name:
        raise TargetError(400, "name-required", "a library entry needs a name")
    if not valid_name(name):
        raise TargetError(400, "invalid-name", f"invalid pipeline name {name!r}")
    directory = state.library_dir
    path = directory / f"{name}.yaml"
    if (path.is_file() or path.is_symlink()) and not options.overwrite:
        raise TargetError(409, "exists", f"a saved pipeline named {name!r} already exists")
    document = options.document if options.document is not None else _document_from(files)
    try:
        written, version = save_with_version(
            name,
            document,
            directory=directory,
            expected_version=options.hashes.get("library") if options.overwrite else "",
            conditional=True,
        )
    except LibraryError as exc:
        raise TargetError(exc.status, exc.code, exc.message) from None
    return SaveOutcome(target="library", path=str(written), hashes={"library": version})


def _document_from(files: list[dict[str, Any]]) -> dict[str, Any]:
    for entry in files:
        if str(entry.get("path")) == CONFIG_RELATIVE_PATH.as_posix():
            loaded = safe_load_unique(str(entry.get("after") or "")) or {}
            if isinstance(loaded, dict):
                return loaded
    return {}


def _paths() -> tuple[str, str]:
    return CONFIG_RELATIVE_PATH.as_posix(), WORKFLOW_RELATIVE_PATH.as_posix()


def _write_workspace_files(workspace: Workspace, files: list[dict[str, Any]]) -> None:
    """Make a workspace's copy match what the save just wrote, through the confined writer."""
    wanted = {
        str(entry.get("path")): str(entry.get("after") or "")
        for entry in files
        if str(entry.get("path")) in _paths()
    }
    if wanted:
        write_pipeline_files(workspace.root, wanted)


def _refresh_remote(workspace: Workspace, state: FriendState, files: list[dict[str, Any]]) -> None:
    """Make the workspace match the saved document and re-read the SHAs."""
    try:
        _write_workspace_files(workspace, files)
    except (PipelineWriteFailed, UnsafePath) as exc:
        raise TargetError(500, "write-failed", CACHE_FAILED_AFTER_GITHUB) from exc
    workspace.overlay.clear()
    if workspace.repo is None or workspace.default_branch is None:
        return
    owner, name = _split(workspace)
    _status, head = branch_head(state.github, owner, name, workspace.default_branch)
    if head is None:
        return
    object.__setattr__(workspace, "base_commit", head)
    for relative in _paths():
        status, payload = contents_entry(state.github, owner, name, relative, head)
        if status == 200 and payload is not None:
            workspace.blob_shas[relative] = str(payload.get("sha") or "") or None


TARGETS: tuple[Target, ...] = (
    Target("pull-request", probe_pull_request, save_pull_request),
    Target("commit", probe_commit, save_commit),
    Target("clone", probe_clone, save_clone),
    Target("library", probe_library, save_library),
)


def target_named(name: str) -> Target | None:
    """Return the registry entry called *name*."""
    for target in TARGETS:
        if target.name == name:
            return target
    return None


__all__ = [
    "CACHE_FAILED_AFTER_CLONE",
    "CACHE_FAILED_AFTER_GITHUB",
    "COMMIT_MESSAGE",
    "PR_BODY_ENDING",
    "PULL_REQUEST_TITLE",
    "TARGETS",
    "SaveOutcome",
    "Target",
    "TargetError",
    "TargetOptions",
    "probe_library",
    "save_clone",
    "save_commit",
    "save_library",
    "save_pull_request",
    "target_named",
]
