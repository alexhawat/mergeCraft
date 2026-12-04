"""An in-memory ``GitHubClient`` for the friend tests (D1, D3, D4, D6, D10-D14).

The fake imports no product module: ``tests/friend/conftest.py`` builds it during
the RED wave, before ``mergecraft.friend.github`` exists. It implements exactly
the paths W0.6 records, records every call, can force a failure for one path and
can advance a branch the way a second person pushing would.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
from dataclasses import dataclass, field
from typing import Any

API_ROOT = "https://api.github.com"

CONFIG_PATH = ".mergecraft/config.yaml"
WORKFLOW_PATH = ".github/workflows/mergecraft.yml"

#: A small, valid pipeline: two reviewers (one after the other) and a verifier.
CONFIG_TEXT = """\
agents:
  reviewer:
    role: reviewer
    modelChain:
      - anthropic/claude-sonnet
  reviewer2:
    role: reviewer
    after: reviewer
    modelChain:
      - anthropic/claude-sonnet
  verifier:
    role: verifier
    modelChain:
      - anthropic/claude-sonnet
review:
  rosterRequired: all
"""

WORKFLOW_TEXT = """\
name: mergecraft
on:
  pull_request:
jobs:
  review:
    runs-on: ubuntu-latest
    steps:
      - uses: alexhawat/mergeCraft@v1
"""


def _digest(*parts: str) -> str:
    h = hashlib.sha256()
    for part in parts:
        h.update(part.encode("utf-8"))
        h.update(b"\x00")
    return h.hexdigest()


@dataclass
class FakeRepo:
    """One repository the fake serves, with its objects and its refs."""

    owner: str
    name: str
    default_branch: str = "main"
    private: bool = False
    archived: bool = False
    can_push: bool = True
    rules: list[dict[str, Any]] | None = field(default_factory=list)
    rules_status: int = 200
    blobs: dict[str, str] = field(default_factory=dict)
    trees: dict[str, dict[str, dict[str, Any]]] = field(default_factory=dict)
    commits: dict[str, dict[str, Any]] = field(default_factory=dict)
    refs: dict[str, str] = field(default_factory=dict)
    pulls: list[dict[str, Any]] = field(default_factory=list)
    tree_requests: list[dict[str, Any]] = field(default_factory=list)
    ref_updates: list[dict[str, Any]] = field(default_factory=list)
    ref_creates: list[dict[str, Any]] = field(default_factory=list)

    @property
    def full_name(self) -> str:
        """``owner/name`` as the API spells it."""
        return f"{self.owner}/{self.name}"

    def head(self) -> str:
        """The commit SHA the default branch points at."""
        return self.refs[self.default_branch]

    def row(self) -> dict[str, Any]:
        """The repository list/detail shape the routes read."""
        return {
            "name": self.name,
            "full_name": self.full_name,
            "owner": {"login": self.owner},
            "private": self.private,
            "archived": self.archived,
            "default_branch": self.default_branch,
            "permissions": {"push": self.can_push},
        }

    def files_at(self, commit_sha: str) -> dict[str, str]:
        """Return ``path -> text`` for the tree of *commit_sha*."""
        tree = self.trees[self.commits[commit_sha]["tree"]["sha"]]
        return {path: self.blobs[entry["sha"]] for path, entry in tree.items()}

    def file_sha_at(self, commit_sha: str, path: str) -> str | None:
        """Return the blob SHA of *path* in *commit_sha*'s tree, or ``None``."""
        tree = self.trees[self.commits[commit_sha]["tree"]["sha"]]
        entry = tree.get(path)
        return None if entry is None else str(entry["sha"])

    def commits_on(self) -> int:
        """How many commits the fake holds."""
        return len(self.commits)

    def branch_refs(self, prefix: str = "") -> dict[str, str]:
        """The refs whose branch name starts with *prefix*."""
        return {
            name: sha
            for name, sha in self.refs.items()
            if name != self.default_branch and name.startswith(prefix)
        }


class FakeGitHub:
    """A deterministic stand-in for ``GhCliClient`` (protocol ``GitHubClient``)."""

    def __init__(self, *, login: str = "octocat") -> None:
        self.login_name = login
        self.repos: dict[str, FakeRepo] = {}
        self.calls: list[tuple[str, str]] = []
        self._failures: list[tuple[str, str, int, Any]] = []

    # -- construction -----------------------------------------------------
    def add_repo(
        self,
        full_name: str,
        *,
        files: dict[str, str] | None = None,
        default_branch: str = "main",
        private: bool = False,
        archived: bool = False,
        can_push: bool = True,
        rules: list[dict[str, Any]] | None = None,
        rules_status: int = 200,
    ) -> FakeRepo:
        """Add a repository whose default branch holds *files*."""
        owner, name = full_name.split("/", 1)
        repo = FakeRepo(
            owner=owner,
            name=name,
            default_branch=default_branch,
            private=private,
            archived=archived,
            can_push=can_push,
            rules=rules,
            rules_status=rules_status,
        )
        self.repos[full_name.lower()] = repo
        initial = (
            {CONFIG_PATH: CONFIG_TEXT, WORKFLOW_PATH: WORKFLOW_TEXT}
            if files is None
            else dict(files)
        )
        self._write_commit(repo, initial, parents=[], message="initial")
        return repo

    def pipeline_repo(self, full_name: str = "alex/sample", **kwargs: Any) -> FakeRepo:
        """Add a repository that already carries both pipeline files."""
        return self.add_repo(full_name, **kwargs)

    def empty_repo(self, full_name: str = "alex/fresh", **kwargs: Any) -> FakeRepo:
        """Add a repository with neither pipeline file."""
        return self.add_repo(full_name, files={}, **kwargs)

    def repo(self, full_name: str) -> FakeRepo:
        """Return the fake repository for *full_name*."""
        return self.repos[full_name.lower()]

    def advance(self, full_name: str, path: str, text: str) -> str:
        """Commit *text* to *path* on the default branch; return the new head."""
        repo = self.repo(full_name)
        files = repo.files_at(repo.head())
        files[path] = text
        return self._write_commit(repo, files, parents=[repo.head()], message="someone else pushed")

    def fail(self, method: str, path: str, status: int, payload: Any = None) -> None:
        """Answer *method* *path* with *status*; *path* may be a prefix or a regex."""
        self._failures.append((method.upper(), path, status, payload))

    # -- protocol ---------------------------------------------------------
    def available(self) -> bool:
        """The fake is always signed in unless a test replaced it."""
        return True

    def login(self) -> str | None:
        """The fake's account name."""
        return self.login_name

    def api(
        self,
        method: str,
        path: str,
        *,
        fields: dict[str, Any] | None = None,
        body: dict[str, Any] | None = None,
    ) -> tuple[int, Any]:
        """Serve one REST call and record it."""
        method = method.upper()
        clean = path.split("?", 1)[0].lstrip("/")
        query = _query(path)
        payload = body if body is not None else fields
        self.calls.append((method, clean))
        for fail_method, pattern, status, answer in self._failures:
            if fail_method == method and _matches(pattern, clean):
                return status, answer if answer is not None else {"message": "forced failure"}
        return self._dispatch(method, clean, query, payload)

    # -- request handling -------------------------------------------------
    def _dispatch(
        self, method: str, path: str, query: dict[str, str], body: Any
    ) -> tuple[int, Any]:
        parts = path.split("/")
        if path == "user" and method == "GET":
            return 200, {"login": self.login_name}
        if path == "user/repos" and method == "GET":
            return 200, self._list_repos(query)
        if len(parts) >= 3 and parts[0] == "repos":
            repo = self.repos.get(f"{parts[1]}/{parts[2]}".lower())
            if repo is None:
                return 404, {"message": "Not Found"}
            rest = parts[3:]
            return self._repo_call(repo, method, rest, query, body)
        return 404, {"message": "Not Found"}

    def _list_repos(self, query: dict[str, str]) -> list[dict[str, Any]]:
        per_page = int(query.get("per_page", "50"))
        page = int(query.get("page", "1"))
        rows = [repo.row() for repo in sorted(self.repos.values(), key=lambda r: r.full_name)]
        start = (page - 1) * per_page
        return rows[start : start + per_page]

    def _repo_call(
        self,
        repo: FakeRepo,
        method: str,
        rest: list[str],
        query: dict[str, str],
        body: Any,
    ) -> tuple[int, Any]:
        if rest == [] and method == "GET":
            return 200, repo.row()
        if rest and rest[0] == "contents":
            return self._contents(repo, "/".join(rest[1:]), query)
        if rest[:2] == ["git", "ref"] and method == "GET":
            branch = "/".join(rest[2:]).removeprefix("heads/")
            sha = repo.refs.get(branch)
            if sha is None:
                return 404, {"message": "Not Found"}
            return 200, {"ref": f"refs/heads/{branch}", "object": {"sha": sha, "type": "commit"}}
        if rest[:2] == ["git", "refs"]:
            return self._refs(repo, method, rest[2:], body)
        if rest[:2] == ["git", "blobs"]:
            return self._blobs(repo, method, rest[2:], body)
        if rest[:2] == ["git", "trees"] and method == "POST":
            return self._create_tree(repo, body)
        if rest[:2] == ["git", "commits"]:
            return self._commits(repo, method, rest[2:], body)
        if rest == ["pulls"] and method == "POST":
            return self._create_pull(repo, body)
        if rest == ["pulls"] and method == "GET":
            head = query.get("head", "")
            branch = head.split(":", 1)[1] if ":" in head else head
            return 200, [pull for pull in repo.pulls if pull["head"]["ref"] == branch]
        if rest and rest[0] == "rules" and rest[1] == "branches" and method == "GET":
            if repo.rules_status != 200:
                return repo.rules_status, {"message": "rules unavailable"}
            return 200, list(repo.rules or [])
        return 404, {"message": "Not Found"}

    def _contents(self, repo: FakeRepo, path: str, query: dict[str, str]) -> tuple[int, Any]:
        ref = query.get("ref")
        commit = ref or repo.head()
        if commit not in repo.commits:
            return 404, {"message": "No commit found for the ref"}
        files = repo.files_at(commit)
        if path not in files:
            return 404, {"message": "Not Found"}
        text = files[path]
        blob_sha = repo.file_sha_at(commit, path)
        size = len(text.encode("utf-8"))
        if size > 1024 * 1024:
            return 200, {
                "type": "file",
                "name": path.rsplit("/", 1)[-1],
                "path": path,
                "sha": blob_sha,
                "size": size,
                "encoding": "none",
                "content": "",
            }
        return 200, {
            "type": "file",
            "name": path.rsplit("/", 1)[-1],
            "path": path,
            "sha": blob_sha,
            "size": size,
            "encoding": "base64",
            "content": base64.b64encode(text.encode("utf-8")).decode("ascii"),
        }

    def _refs(self, repo: FakeRepo, method: str, rest: list[str], body: Any) -> tuple[int, Any]:
        if method == "POST":
            ref = str(body["ref"])
            branch = ref.removeprefix("refs/heads/")
            if branch in repo.refs:
                return 422, {"message": "Reference already exists"}
            repo.refs[branch] = str(body["sha"])
            repo.ref_creates.append(dict(body))
            return 201, {"ref": ref, "object": {"sha": body["sha"], "type": "commit"}}
        if method == "PATCH":
            branch = "/".join(rest).removeprefix("heads/")
            if branch not in repo.refs:
                return 422, {"message": "Reference does not exist"}
            repo.ref_updates.append(dict(body))
            repo.refs[branch] = str(body["sha"])
            return 200, {"ref": f"refs/heads/{branch}", "object": {"sha": body["sha"]}}
        return 404, {"message": "Not Found"}

    def _blobs(self, repo: FakeRepo, method: str, rest: list[str], body: Any) -> tuple[int, Any]:
        if method == "POST":
            text = str(body.get("content", ""))
            if body.get("encoding") == "base64":
                text = base64.b64decode(text).decode("utf-8")
            sha = _digest("blob", text)
            repo.blobs[sha] = text
            return 201, {"sha": sha}
        if method == "GET" and rest:
            sha = rest[0]
            if sha not in repo.blobs:
                return 404, {"message": "Not Found"}
            text = repo.blobs[sha]
            return 200, {
                "sha": sha,
                "encoding": "base64",
                "content": base64.b64encode(text.encode("utf-8")).decode("ascii"),
            }
        return 404, {"message": "Not Found"}

    def _create_tree(self, repo: FakeRepo, body: Any) -> tuple[int, Any]:
        repo.tree_requests.append(dict(body))
        base = str(body.get("base_tree", ""))
        entries = dict(repo.trees.get(base, {}))
        for item in body.get("tree", []):
            entries[str(item["path"])] = {
                "sha": str(item["sha"]),
                "mode": str(item.get("mode", "100644")),
                "type": str(item.get("type", "blob")),
            }
        sha = _digest("tree", json.dumps(entries, sort_keys=True))
        repo.trees[sha] = entries
        return 201, {"sha": sha}

    def _commits(self, repo: FakeRepo, method: str, rest: list[str], body: Any) -> tuple[int, Any]:
        if method == "POST":
            parent = str(body["parents"][0])
            message = str(body.get("message", ""))
            tree = str(body["tree"])
            sha = _digest("commit", tree, parent, message)
            repo.commits[sha] = {
                "sha": sha,
                "tree": {"sha": tree},
                "parents": [{"sha": parent}],
                "message": message,
                "html_url": f"{API_ROOT}/repos/{repo.full_name}/commits/{sha}",
            }
            return 201, repo.commits[sha]
        if method == "GET" and rest:
            commit = repo.commits.get(rest[0])
            if commit is None:
                return 404, {"message": "Not Found"}
            return 200, commit
        return 404, {"message": "Not Found"}

    def _create_pull(self, repo: FakeRepo, body: Any) -> tuple[int, Any]:
        number = len(repo.pulls) + 1
        pull = {
            "number": number,
            "title": str(body.get("title", "")),
            "body": str(body.get("body", "")),
            "head": {"ref": str(body.get("head", ""))},
            "base": {"ref": str(body.get("base", ""))},
            "html_url": f"https://github.com/{repo.full_name}/pull/{number}",
        }
        repo.pulls.append(pull)
        return 201, pull

    # -- internals --------------------------------------------------------
    def _write_commit(
        self,
        repo: FakeRepo,
        files: dict[str, str],
        *,
        parents: list[str],
        message: str,
    ) -> str:
        entries: dict[str, dict[str, Any]] = {}
        for path, text in files.items():
            sha = _digest("blob", text)
            repo.blobs[sha] = text
            entries[path] = {"sha": sha, "mode": "100644", "type": "blob"}
        tree = _digest("tree", json.dumps(entries, sort_keys=True))
        repo.trees[tree] = entries
        parent = parents[0] if parents else None
        sha = _digest("commit", tree, parent or "", message)
        repo.commits[sha] = {
            "sha": sha,
            "tree": {"sha": tree},
            "parents": [{"sha": item} for item in parents],
            "message": message,
            "html_url": f"{API_ROOT}/repos/{repo.full_name}/commits/{sha}",
        }
        repo.refs[repo.default_branch] = sha
        return sha


class UnavailableGitHub:
    """A client for the no-``gh`` case (D17); every call is a programming error."""

    def available(self) -> bool:
        """No GitHub here."""
        return False

    def login(self) -> str | None:
        """There is no login when ``gh`` is absent."""
        return None

    def api(
        self,
        method: str,
        path: str,
        *,
        fields: dict[str, Any] | None = None,
        body: dict[str, Any] | None = None,
    ) -> tuple[int, Any]:
        """Refuse: a route must check ``available()`` first."""
        del fields, body
        message = f"the fake GitHub is unavailable; {method} {path} should not be called"
        raise AssertionError(message)


def _query(path: str) -> dict[str, str]:
    if "?" not in path:
        return {}
    from urllib.parse import parse_qs

    parsed = parse_qs(path.split("?", 1)[1])
    return {key: values[0] for key, values in parsed.items() if values}


def _matches(pattern: str, path: str) -> bool:
    candidate = pattern.lstrip("/")
    return path == candidate or path.startswith(candidate) or re.search(pattern, path) is not None


__all__ = [
    "CONFIG_PATH",
    "CONFIG_TEXT",
    "WORKFLOW_PATH",
    "WORKFLOW_TEXT",
    "FakeGitHub",
    "FakeRepo",
    "UnavailableGitHub",
]
