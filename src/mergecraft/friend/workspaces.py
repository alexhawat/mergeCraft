"""One local checkout the editor can read and write (plan 0001: the local one)."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from mergecraft.utils.workspace import git_repo_root

#: The committed pipeline file, relative to a workspace root.
CONFIG_RELATIVE_PATH = Path(".mergecraft") / "config.yaml"
#: The consumer workflow file, relative to a workspace root.
WORKFLOW_RELATIVE_PATH = Path(".github") / "workflows" / "mergecraft.yml"


@dataclass(frozen=True, slots=True)
class Workspace:
    """A checkout the server resolved itself; the browser only holds its id."""

    id: str
    kind: str
    root: Path
    repo: str | None
    label: str
    writable: bool

    @property
    def config_path(self) -> Path:
        """The committed pipeline document inside this workspace."""
        return self.root / CONFIG_RELATIVE_PATH

    @property
    def workflow_path(self) -> Path:
        """The consumer workflow inside this workspace."""
        return self.root / WORKFLOW_RELATIVE_PATH


def local_workspace(root: Path) -> Workspace | None:
    """Return the local workspace for *root*, or ``None`` outside a git checkout."""
    resolved = root.resolve()
    if git_repo_root(str(resolved)) is None:
        return None
    return Workspace(
        id="local",
        kind="local",
        root=resolved,
        repo=None,
        label=resolved.name or str(resolved),
        writable=True,
    )


__all__ = [
    "CONFIG_RELATIVE_PATH",
    "WORKFLOW_RELATIVE_PATH",
    "Workspace",
    "local_workspace",
]
