"""Find a repository's clean and defective campaign candidates by rule.

Implements the "Case selection protocol" of ``docs/eval-methodology.md`` on a
local clone plus GitHub's record of merged pull requests and linked issues. A
pull request that fits neither class is not a candidate.

*Defective*: within 180 days a later change reverted the pull request, or a
merged pull request that closes a newer bug issue replaced source lines, at least
half of which ``git blame`` attributes to it. *Clean*: after 180 days every
source line it added is still attributed to it, with nothing inserted between
them, and nothing reverted it.

Module: evals.campaign_selection
Depends: mergecraft.utils.git_hardening

Exports:
    Constants:
        CLASSES — The two case classes.
        REPAIR_DAYS — How long after the merge a repair counts.
    Classes:
        GitHub — The GitHub requests selection needs, through ``gh``.
        Candidate — One pull request that fits a class.
        RepositorySelection — One repository's candidates and how they were found.
        SelectionError — GitHub or git did not answer.
    Functions:
        select_repository — Classify one repository's merged pull requests.
        write_context — Write the files of one commit as a case's ``repo/``.
        git — Run one hardened git command.
        github_clone_url — Where a public repository is cloned from.
"""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
import time
from collections import Counter
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from functools import cached_property
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any, Literal

from mergecraft.classify.blast_radius import _is_doc_path, _is_test_path
from mergecraft.evals.campaign import ALLOWED_CASE_LICENCES
from mergecraft.review_policy.manifest_names import LOCKFILE_NAMES
from mergecraft.utils.git_hardening import hardened_git_command

if TYPE_CHECKING:
    from collections.abc import Callable

CaseClass = Literal["clean", "defective"]
CLASSES: tuple[CaseClass, CaseClass] = ("clean", "defective")
REPAIR_DAYS = 180
MIN_CHANGED_LINES, MAX_CHANGED_LINES, MAX_CHANGED_FILES = 5, 400, 10

_SEARCH_LIMIT = 1000  # GitHub returns no more results than this for one search.
_BUG = re.compile(r"\b(bug|regression|defect|crash)\b", re.IGNORECASE)
_REVERTS_PULL = re.compile(r"^Reverts (?:([\w.-]+/[\w.-]+))?#(\d+)\b", re.MULTILINE)
_REVERTS_COMMIT = re.compile(rb"This reverts commit ([0-9a-f]{40})")
_HUNK = re.compile(rb"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
_BLAME = re.compile(rb"^([0-9a-f]{40}) (\d+) (\d+)(?: \d+)?$")
_LINK_MODE = re.compile(
    rb"^(?:(?:new|deleted) file mode|(?:old|new) mode|index \S+) (?:120000|160000)$", re.MULTILINE
)
_THIRD_PARTY = frozenset({"vendor", "vendored", "third_party", "third-party", "node_modules"})
_GENERATED = re.compile(
    r"(?:^|/)(?:generated|__generated__|dist)/|\.min\.(?:js|css)$|_pb2(?:_grpc)?\.pyi?$"
    r"|\.pb\.(?:go|cc|h)$|\.g\.dart$|[._]generated\.\w+$|\.snap$",
    re.IGNORECASE,
)
_LANGUAGES = {
    "Python": "py pyi",
    "JavaScript": "js jsx mjs cjs",
    "TypeScript": "ts tsx mts cts",
    "Go": "go",
    "Rust": "rs",
    "Ruby": "rb",
    "Java": "java",
    "Kotlin": "kt kts",
    "C": "c h",
    "C++": "cc cpp cxx hh hpp hxx",
    "Other": "cs dart ex exs lua php pl scala sh swift zig",
}
_LANGUAGE_BY_SUFFIX = {
    f".{suffix}": language for language, text in _LANGUAGES.items() for suffix in text.split()
}
_PULLS_QUERY = """
query($search: String!, $after: String) {
  search(type: ISSUE, query: $search, first: 50, after: $after) {
    issueCount
    pageInfo { hasNextPage endCursor }
    nodes { ... on PullRequest {
      number url body mergedAt additions deletions changedFiles
      commits { totalCount }
      mergeCommit { oid }
      closingIssuesReferences(first: 10) { totalCount nodes {
        createdAt issueType { name } labels(first: 20) { totalCount nodes { name } }
      } }
    } }
  }
}
"""


class SelectionError(ValueError):
    """GitHub or git did not answer what selection needs."""


def github_clone_url(repository: str) -> str:
    """Return the public HTTPS clone address."""
    return f"https://github.com/{repository}.git"


def git(clone: Path | None, *args: str, cwd: Path | None = None, stdin: bytes = b"") -> bytes:
    """Run one hardened git command and return its raw output.

    Raises:
        SelectionError: git failed.
    """
    prefix = [f"--git-dir={clone}"] if clone is not None else []
    argv, env = hardened_git_command([*prefix, *args])
    done = subprocess.run(argv, input=stdin, cwd=cwd, env=env, capture_output=True, check=False)
    if done.returncode != 0:
        message = done.stderr.decode("utf-8", "replace").strip()
        raise SelectionError(f"git {args[0]} failed: {message}")
    return done.stdout


class GitHub:
    """The GitHub requests selection needs, made with the operator's ``gh`` login."""

    def request(self, *args: str) -> Any:
        """Return the JSON answer of one ``gh api`` call, retried when GitHub is busy."""
        for wait in (5, 30, 60, None):
            done = subprocess.run(["gh", "api", *args], capture_output=True, text=True, check=False)
            if done.returncode == 0:
                return json.loads(done.stdout)
            busy = re.search(r"HTTP 5\d\d|rate limit|timeout", done.stderr, re.IGNORECASE)
            if wait is None or busy is None:
                break
            time.sleep(wait)
        raise SelectionError(f"GitHub refused: {done.stderr.strip()}")

    def repository(self, name: str) -> dict[str, Any]:
        """Return the repository's own record."""
        return dict(self.request(f"repos/{name}"))

    def licence(self, name: str, ref: str) -> tuple[str, str]:
        """Return the SPDX id and path of the licence GitHub finds at ``ref``."""
        try:
            answer = self.request(f"repos/{name}/license?ref={ref}")
        except SelectionError as error:
            if not re.search(r"\bHTTP 404\b", str(error)):
                raise
            return "", ""
        return str((answer.get("license") or {}).get("spdx_id")), str(answer["path"])

    def merged_pulls(self, name: str, start: date, end: date) -> list[dict[str, Any]]:
        """Return every pull request merged from ``start`` through ``end``."""
        search = f"repo:{name} is:pr is:merged merged:{start}..{end} sort:created-asc"
        found: list[dict[str, Any]] = []
        after: list[str] = []
        cursors: set[str] = set()
        expected = None
        while True:
            answer = self.request(
                "graphql", "-f", f"query={_PULLS_QUERY}", "-f", f"search={search}", *after
            )
            if answer.get("errors"):
                raise SelectionError("incomplete GitHub search")
            page = answer["data"]["search"]
            if expected is not None and expected != page["issueCount"]:
                raise SelectionError("changing GitHub search")
            expected = page["issueCount"]
            if page["issueCount"] > _SEARCH_LIMIT:
                if start == end:
                    raise SelectionError(f"{name}: too many pull requests merged on {start}")
                middle = start + (end - start) // 2
                return [
                    *self.merged_pulls(name, start, middle),
                    *self.merged_pulls(name, middle + timedelta(days=1), end),
                ]
            for node in page["nodes"]:
                if not node:
                    raise SelectionError("incomplete GitHub pull request")
                issues = node.get("closingIssuesReferences")
                if issues and (
                    len(issues["nodes"]) != issues["totalCount"]
                    or any(
                        len(i["labels"]["nodes"]) != i["labels"]["totalCount"]
                        for i in issues["nodes"]
                    )
                ):
                    raise SelectionError("incomplete GitHub issue or label page")
                found.append(node)
            if page["pageInfo"]["hasNextPage"] is False:
                if len(found) != expected or len({row["number"] for row in found}) != expected:
                    raise SelectionError("incomplete GitHub pagination")
                return found
            cursor = page["pageInfo"]["endCursor"]
            if not cursor or cursor in cursors or len(found) >= expected:
                raise SelectionError("incomplete GitHub pagination")
            cursors.add(cursor)
            after = ["-f", f"after={cursor}"]


@dataclass(frozen=True)
class Candidate:
    """One pull request that fits a class, as it landed on the default branch."""

    repository: str
    pull_url: str
    case_class: CaseClass
    base_sha: str
    head_sha: str
    fix_sha: str | None
    licence_spdx: str
    licence_url: str
    language: str

    @property
    def clone_name(self) -> str:
        """The clone's directory name below the clones directory."""
        return _clone_name(self.repository)

    def patch(self, clone: Path) -> bytes:
        """Return the change as a unified diff."""
        return _diff(clone, self.base_sha, self.head_sha, context=3)


@dataclass(frozen=True)
class RepositorySelection:
    """One repository's candidates and the record of how they were found."""

    repository: str
    default_branch: str
    head_sha: str
    merged_from: date
    merged_to: date
    skipped: dict[str, int]
    candidates: list[Candidate]

    def record(self) -> dict[str, Any]:
        """Return what the campaign publishes about this repository's selection."""
        return {
            "repository": self.repository,
            "default_branch": self.default_branch,
            "head_sha": self.head_sha,
            "query": (
                f"repo:{self.repository} is:pr is:merged merged:{self.merged_from}..{self.merged_to}"
            ),
            "skipped": self.skipped,
            "candidates": {
                name: sorted(c.pull_url for c in self.candidates if c.case_class == name)
                for name in CLASSES
            },
        }


@dataclass(frozen=True)
class _Landed:
    """How a pull request reached the default branch."""

    base: str
    head: str
    commits: frozenset[bytes]


@dataclass
class _FileDiff:
    """One changed file: its paths and the changed ranges on each side."""

    old_path: str | None = None
    new_path: str | None = None
    removed: list[tuple[int, int]] = field(default_factory=list)
    added: list[tuple[int, int]] = field(default_factory=list)


@dataclass(frozen=True)
class _Pull:
    """One merged pull request as GitHub describes it."""

    raw: dict[str, Any]

    @property
    def number(self) -> int:
        return int(self.raw["number"])

    @property
    def url(self) -> str:
        return str(self.raw["url"])

    @property
    def changed_lines(self) -> int:
        return int(self.raw["additions"]) + int(self.raw["deletions"])

    @cached_property
    def merged_at(self) -> datetime:
        return _time(self.raw["mergedAt"])

    @property
    def bug_reports(self) -> list[datetime]:
        """When each bug issue this pull request closes was opened."""
        return [
            _time(issue["createdAt"])
            for issue in self.raw["closingIssuesReferences"]["nodes"]
            if any(
                _BUG.search(name)
                for name in (
                    (issue.get("issueType") or {}).get("name") or "",
                    *(label["name"] for label in issue["labels"]["nodes"]),
                )
            )
        ]


def _time(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def _clone_name(repository: str) -> str:
    return repository.replace("/", "__").casefold() + ".git"


def _diff(clone: Path, base: str, head: str, *, context: int) -> bytes:
    return git(
        clone,
        "-c",
        "core.quotePath=false",
        "diff",
        "--no-color",
        "--full-index",
        "--find-renames",
        "--src-prefix=a/",
        "--dst-prefix=b/",
        f"--unified={context}",
        base,
        head,
    )


def _side_path(line: bytes) -> str | None:
    """Return the path of a ``---``/``+++`` line, or ``None`` for ``/dev/null``."""
    text = line[4:].decode("utf-8", "replace").split("\t", 1)[0]
    return text[2:] if text.startswith(("a/", "b/")) else None


def _file_diffs(clone: Path, landed: _Landed) -> list[_FileDiff]:
    """Parse the changed line ranges of one landed change."""
    files: list[_FileDiff] = []
    in_header = False
    for line in _diff(clone, landed.base, landed.head, context=0).split(b"\n"):
        hunk = _HUNK.match(line)
        if line.startswith(b"diff --git "):
            files.append(_FileDiff())
            in_header = True
        elif in_header and line.startswith(b"--- "):
            files[-1].old_path = _side_path(line)
        elif in_header and line.startswith(b"+++ "):
            files[-1].new_path = _side_path(line)
        elif hunk:
            in_header = False
            old, new = (
                (int(hunk[start]), int(hunk[start + 1]) if hunk[start + 1] is not None else 1)
                for start in (1, 3)
            )
            if old[1]:
                files[-1].removed.append(old)
            if new[1]:
                files[-1].added.append(new)
    return files


def _is_source(path: str) -> bool:
    """Whether a path is hand-written code: no docs, lockfile, generated or vendored file."""
    pure = PurePosixPath(path)
    return (
        pure.suffix.lower() in _LANGUAGE_BY_SUFFIX
        and pure.name not in LOCKFILE_NAMES
        and not _THIRD_PARTY & {part.lower() for part in pure.parts}
        and _GENERATED.search(path) is None
        and not _is_doc_path(path)
    )


def _blame(
    clone: Path, revision: str, path: str, ranges: list[tuple[int, int]] | None = None
) -> list[tuple[bytes, int]]:
    """Return ``(commit, original line)`` for each blamed line, in file order."""
    limits = [f"-L{start},+{count}" for start, count in ranges or []]
    output = git(clone, "blame", "--porcelain", *limits, revision, "--", path)
    return [
        (match[1], int(match[2])) for line in output.split(b"\n") if (match := _BLAME.match(line))
    ]


def _blocks(lines: list[tuple[bytes, int]], commits: frozenset[bytes]) -> Counter[Any]:
    """Return the runs of neighbouring lines a set of commits wrote."""
    blocks: list[list[tuple[bytes, int]]] = [[]]
    for line in lines:
        if line[0] in commits:
            blocks[-1].append(line)
        elif blocks[-1]:
            blocks.append([])
    return Counter(tuple(block) for block in blocks if block)


def _unsafe_name(path: str) -> bool:
    """Whether a case context may not hold this path."""
    return any(
        part in {".git", ".env"} or part.startswith(".env.") for part in PurePosixPath(path).parts
    )


def _tree(clone: Path, commit: str) -> list[tuple[str, str, int, str]]:
    """Return ``(mode, blob, size, path)`` for every file entry of a commit."""
    rows = []
    for row in git(clone, "ls-tree", "-r", "-l", "-z", commit).split(b"\0"):
        if row:
            meta, path = row.split(b"\t", 1)
            mode, _, blob, size = meta.decode("ascii").split()
            rows.append((mode, blob, 0 if size == "-" else int(size), path.decode("utf-8")))
    return rows


def write_context(clone: Path, commit: str, destination: Path) -> None:
    """Write the regular files of ``commit`` below ``destination``.

    Links, submodules and dotenv files are left out: a case context may not
    hold them.
    """
    files = [
        (mode, blob, path)
        for mode, blob, _, path in _tree(clone, commit)
        if mode in {"100644", "100755"} and not _unsafe_name(path)
    ]
    request = "".join(f"{blob}\n" for _, blob, _ in files).encode("ascii")
    output = git(clone, "cat-file", "--batch", stdin=request)
    position = 0
    root = destination.resolve()
    for mode, _, path in files:
        end = output.index(b"\n", position)
        size = int(output[position:end].split()[2])
        content = output[end + 1 : end + 1 + size]
        position = end + size + 2
        target = destination / path
        target.parent.mkdir(parents=True, exist_ok=True)
        if not target.parent.resolve().is_relative_to(root):
            raise SelectionError(f"unsafe path in {commit}: {path}")
        target.write_bytes(content)
        target.chmod(0o755 if mode == "100755" else 0o644)


class _Selector:
    """Classifies the merged pull requests of one cloned repository."""

    def __init__(
        self, repository: str, clone: Path, branch: str, github: GitHub, max_context_bytes: int
    ) -> None:
        self.repository = repository
        self.clone = clone
        self.branch = f"refs/heads/{branch}"
        self.github = github
        self.max_context_bytes = max_context_bytes
        self.skipped: Counter[str] = Counter()
        self.head = git(clone, "rev-parse", self.branch).decode("ascii").strip()
        self.reachable = frozenset(git(clone, "rev-list", self.branch).split())
        self._landed: dict[int, _Landed | None] = {}
        self._head_licence: tuple[str, str] | None = None

    def _parents(self, commit: str) -> list[str]:
        row = git(self.clone, "rev-list", "--parents", "-n", "1", commit).decode("ascii")
        return row.split()[1:]

    def _size(self, base: str, head: str) -> tuple[int, int]:
        """Return added and removed line totals between two commits."""
        added = removed = 0
        for file in _file_diffs(self.clone, _Landed(base, head, frozenset())):
            added += sum(count for _, count in file.added)
            removed += sum(count for _, count in file.removed)
        return added, removed

    def landed(self, pull: _Pull) -> _Landed | None:
        """Return the commits a pull request put on the default branch, if that is certain."""
        if pull.number not in self._landed:
            self._landed[pull.number] = self._find_landed(pull)
        return self._landed[pull.number]

    def _find_landed(self, pull: _Pull) -> _Landed | None:
        merge = str((pull.raw.get("mergeCommit") or {}).get("oid") or "")
        if merge.encode("ascii") not in self.reachable:
            return None
        parents = self._parents(merge)
        if not parents:
            return None
        # A merge or a squash lands as one step. A rebase is the last commits of
        # the branch, as many as the pull request had. The line totals tell.
        expected = (int(pull.raw["additions"]), int(pull.raw["deletions"]))
        base: str | None = parents[0]
        if self._size(parents[0], merge) != expected:
            base = None
            if len(parents) == 1:
                count = int(pull.raw["commits"]["totalCount"])
                chain = git(
                    self.clone, "rev-list", "--first-parent", "-n", str(count + 1), merge
                ).split()
                if count > 1 and len(chain) == count + 1:
                    start = chain[-1].decode("ascii")
                    base = start if self._size(start, merge) == expected else None
        if base is None:
            return None
        commits = git(self.clone, "rev-list", merge, f"^{base}").split()
        return _Landed(base, merge, frozenset(commits))

    def reverts(self, pulls: list[_Pull], owners: dict[bytes, _Pull]) -> dict[int, _Repair]:
        """Return the earliest revert of each candidate pull request."""
        found: dict[int, _Repair] = {}
        targets = {pull.number: pull for pull in owners.values()}
        for pull in pulls:
            for name, number in _REVERTS_PULL.findall(pull.raw.get("body") or ""):
                target = targets.get(int(number))
                landed = self.landed(pull)
                same = not name or name.casefold() == self.repository.casefold()
                if target is not None and landed is not None and same:
                    _keep_first(found, target, _Repair(pull.merged_at, landed.head))
        log = git(
            self.clone, "log", "--format=%H %ct%n%B%x00", "--grep=This reverts commit", self.branch
        )
        for entry in log.split(b"\0"):
            header, _, body = entry.strip().partition(b"\n")
            for commit in _REVERTS_COMMIT.findall(body):
                target = owners.get(commit)
                if target is not None:
                    sha, stamp = header.split()
                    when = datetime.fromtimestamp(int(stamp), UTC)
                    _keep_first(found, target, _Repair(when, sha.decode("ascii")))
        return found

    def fixes(self, pulls: list[_Pull], owners: dict[bytes, _Pull]) -> dict[int, _Repair]:
        """Return the earliest bug fix that replaced lines of each candidate."""
        found: dict[int, _Repair] = {}
        for fix in pulls:
            reports = fix.bug_reports
            landed = self.landed(fix) if reports else None
            if landed is None:
                continue
            replaced = [
                commit
                for file in _file_diffs(self.clone, landed)
                if (path := file.old_path) is not None
                and file.removed
                and _is_source(path)
                and not _is_test_path(path)
                for commit, _ in _blame(self.clone, landed.base, path, file.removed)
            ]
            shares = Counter(owners[commit].number for commit in replaced if commit in owners)
            targets = {pull.number: pull for pull in owners.values()}
            for number, lines in shares.items():
                target = targets[number]
                # One touched line among many is not the origin of the bug, and a
                # bug reported before the merge is not this pull request's.
                if 2 * lines >= len(replaced) and max(reports) > target.merged_at:
                    _keep_first(found, target, _Repair(fix.merged_at, landed.head))
        return found

    def untouched(self, pull: _Pull, landed: _Landed) -> bool:
        """Whether every added source line survives the repair window in its original run."""
        until = pull.merged_at + timedelta(days=REPAIR_DAYS)
        later = git(
            self.clone,
            "rev-list",
            "--first-parent",
            "-n",
            "1",
            f"--before={until.isoformat()}",
            self.branch,
        )
        end = later.decode("ascii").strip()
        source = [
            file
            for file in _file_diffs(self.clone, landed)
            if _is_source(file.new_path or file.old_path or "")
        ]
        if not source:
            return True  # Nothing to compare; ``candidate`` refuses it as no source code.
        files = [file for file in source if file.added]
        if not files or not end:
            return False
        present = {path for _, _, _, path in _tree(self.clone, end)}
        for file in files:
            path = file.new_path
            if path is None or path not in present:
                return False
            before = _blocks(_blame(self.clone, landed.head, path), landed.commits)
            after = _blocks(_blame(self.clone, end, path), landed.commits)
            if before != after:
                return False
        return True

    def _licence(self, commit: str) -> tuple[str, str]:
        """Return the licence id and URL GitHub reports at a commit."""
        if self._head_licence is None:
            self._head_licence = self.github.licence(self.repository, self.head)
        spdx, path = self._head_licence
        if not path:
            return "", ""
        now, then = (
            git(self.clone, "ls-tree", revision, "--", path) for revision in (self.head, commit)
        )
        if now != then:
            spdx, path = self.github.licence(self.repository, commit)
        return spdx, f"https://github.com/{self.repository}/blob/{commit}/{path}"

    def candidate(
        self, pull: _Pull, landed: _Landed, case_class: CaseClass, fix_sha: str | None
    ) -> Candidate | str:
        """Return the candidate, or why its files cannot become a case."""
        patch = _diff(self.clone, landed.base, landed.head, context=3)
        files = _file_diffs(self.clone, landed)
        paths = [path for file in files for path in (file.old_path, file.new_path) if path]
        try:
            patch.decode("utf-8")
            tree = _tree(self.clone, landed.base)
        except UnicodeDecodeError:
            return "not UTF-8"
        if re.search(rb"^Binary files ", patch, re.MULTILINE):
            return "changes a binary file"
        if _LINK_MODE.search(patch) or any(_unsafe_name(path) for path in paths):
            return "changes a link, submodule or dotenv file"
        names = {path.casefold() for _, _, _, path in tree}
        if len(names) != len(tree):
            return "file names differ only in letter case"
        if any(path.startswith(".mergecraft/") for _, _, _, path in tree):
            return "repository uses mergeCraft"
        if sum(size for _, _, size, _ in tree) > self.max_context_bytes:
            return "files too large"
        spdx, url = self._licence(landed.base)
        if spdx not in ALLOWED_CASE_LICENCES:
            return "licence not allowed"
        languages: Counter[str] = Counter()
        for file in files:
            path = file.new_path or file.old_path
            if path is not None and _is_source(path):
                language = _LANGUAGE_BY_SUFFIX[PurePosixPath(path).suffix.lower()]
                languages[language] += sum(count for _, count in (*file.added, *file.removed))
        if not languages:
            return "no source code"
        return Candidate(
            repository=self.repository,
            pull_url=pull.url,
            case_class=case_class,
            base_sha=landed.base,
            head_sha=landed.head,
            fix_sha=fix_sha,
            licence_spdx=spdx,
            licence_url=url,
            language=min(languages, key=lambda name: (-languages[name], name)),
        )


@dataclass(frozen=True)
class _Repair:
    """A later change that repaired a pull request."""

    at: datetime
    sha: str


def _keep_first(found: dict[int, _Repair], target: _Pull, repair: _Repair) -> None:
    """Record a repair that falls in the window, keeping the earliest."""
    if target.merged_at < repair.at <= target.merged_at + timedelta(days=REPAIR_DAYS):
        known = found.get(target.number)
        if known is None or (repair.at, repair.sha) < (known.at, known.sha):
            found[target.number] = repair


def _prepare_clone(clone: Path, url: str, branch: str) -> None:
    """Clone the default branch, or bring an earlier clone up to date."""
    if clone.is_dir():
        git(
            clone, "fetch", "--quiet", "--no-tags", url, f"+refs/heads/{branch}:refs/heads/{branch}"
        )
        return
    partial = clone.with_suffix(".partial")
    if partial.exists():
        raise SelectionError(f"an earlier clone was cut off; remove {partial} and start again")
    git(None, "clone", "--quiet", "--bare", "--no-tags", "--single-branch", url, str(partial))
    partial.rename(clone)


def select_repository(
    repository: str,
    *,
    github: GitHub,
    clones: Path,
    clone_url: str,
    merged_from: date,
    merged_to: date,
    caps: dict[CaseClass, int],
    max_context_bytes: int,
    language_policy: Callable[[bytes], str] | None = None,
) -> RepositorySelection:
    """Return one repository's candidates, up to ``caps`` of each class.

    Candidates are considered in the order of their URL's SHA-256, so which ones
    fill the cap follows from the rules alone.

    Raises:
        SelectionError: The repository is not usable, or GitHub or git failed.
    """
    about = github.repository(repository)
    if about.get("private") or about.get("full_name") != repository:
        raise SelectionError(f"{repository} is not a public repository of exactly that name")
    branch = str(about["default_branch"])
    clone = clones / _clone_name(repository)
    _prepare_clone(clone, clone_url, branch)
    if language_policy and git(clone, "rev-parse", "--is-shallow-repository").strip() != b"false":
        raise SelectionError("incomplete git history")
    selector = _Selector(repository, clone, branch, github, max_context_bytes)
    pulls = [
        _Pull(raw)
        for raw in github.merged_pulls(
            repository, merged_from, merged_to + timedelta(days=REPAIR_DAYS)
        )
    ]
    if language_policy and not any(pull.bug_reports for pull in pulls):
        raise SelectionError("no linked bug reports in window")
    owners: dict[bytes, _Pull] = {}
    considered: list[tuple[_Pull, _Landed]] = []
    for pull in pulls:
        if not merged_from <= pull.merged_at.date() <= merged_to:
            continue
        if (
            not MIN_CHANGED_LINES <= pull.changed_lines <= MAX_CHANGED_LINES
            or int(pull.raw["changedFiles"]) > MAX_CHANGED_FILES
        ):
            selector.skipped["size"] += 1
            continue
        landed = selector.landed(pull)
        if landed is None:
            selector.skipped["not on the default branch as recorded"] += 1
            continue
        considered.append((pull, landed))
        owners.update(dict.fromkeys(landed.commits, pull))
    repairs = selector.fixes(pulls, owners)
    for number, repair in selector.reverts(pulls, owners).items():
        known = repairs.get(number)
        if known is None or repair.at <= known.at:
            repairs[number] = repair

    considered.sort(key=lambda item: hashlib.sha256(item[0].url.encode("utf-8")).hexdigest())
    chosen: dict[CaseClass, list[Candidate]] = {"clean": [], "defective": []}
    for pull, landed in considered:
        found = repairs.get(pull.number)
        case_class: CaseClass = "defective" if found is not None else "clean"
        if len(chosen[case_class]) >= caps[case_class]:
            continue
        if found is None and not selector.untouched(pull, landed):
            selector.skipped["changed later, no recorded bug"] += 1
            continue
        candidate = selector.candidate(pull, landed, case_class, found.sha if found else None)
        if isinstance(candidate, str):
            selector.skipped[candidate] += 1
        else:
            if language_policy:
                patch = candidate.patch(clone)
                try:
                    candidate = replace(candidate, language=language_policy(patch))
                except ValueError as exc:
                    selector.skipped[str(exc)] += 1
                    continue
            chosen[case_class].append(candidate)
    return RepositorySelection(
        repository=repository,
        default_branch=branch,
        head_sha=selector.head,
        merged_from=merged_from,
        merged_to=merged_to,
        skipped=dict(sorted(selector.skipped.items())),
        candidates=[*chosen["clean"], *chosen["defective"]],
    )
