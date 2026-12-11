"""Discover eval bank files and build Langfuse dataset items."""

from __future__ import annotations

import json
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from evals.langfuse_bank.digest import content_digest
from evals.langfuse_bank.env_block import build_env_block

_BANK_ROOT = Path("evals/cases")
_CATEGORY_RE = re.compile(r"^category:\s*(\S+)", re.MULTILINE)


@dataclass(frozen=True)
class BankCaseFile:
    """One on-disk bank file."""

    path: Path
    case_id: str
    bucket: str
    category: str | None
    kind: Literal["markdown", "json"]


class BankItemSchema(BaseModel):
    """Wire schema attached to each dataset item."""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["mergecraft-eval-bank/1"] = "mergecraft-eval-bank/1"
    case_id: str
    bucket: str
    category: str | None = None
    kind: Literal["markdown", "json"]
    relative_path: str


class BankDatasetItem(BaseModel):
    """One versioned Langfuse dataset row."""

    model_config = ConfigDict(extra="forbid")

    id: str
    input: dict[str, Any]
    expected_output: dict[str, Any] | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class BankManifest(BaseModel):
    """Full bank snapshot for upload."""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["mergecraft-eval-bank-manifest/1"] = "mergecraft-eval-bank-manifest/1"
    dataset_name: str
    items: list[BankDatasetItem]
    counts: dict[str, int]


def _repo_root() -> Path:
    here = Path(__file__).resolve()
    return here.parents[2]


def resolve_bank_root(bank_dir: Path | None) -> Path:
    """Resolve ``--bank`` (absolute or cwd-relative) to a directory."""
    if bank_dir is None:
        return (_repo_root() / _BANK_ROOT).resolve()
    return bank_dir.expanduser().resolve()


def _relative_path(path: Path, bank_root: Path) -> str:
    resolved = path.resolve()
    repo = _repo_root().resolve()
    try:
        return resolved.relative_to(repo).as_posix()
    except ValueError:
        return resolved.relative_to(bank_root).as_posix()


def _git_tree_id(path: Path) -> str | None:
    try:
        out = subprocess.check_output(
            ["git", "rev-parse", f"HEAD:{path.as_posix()}"],
            stderr=subprocess.DEVNULL,
            text=True,
        ).strip()
    except (OSError, subprocess.CalledProcessError):
        return None
    return out or None


def _case_id_from_path(path: Path, payload: dict[str, Any] | None) -> str:
    if payload is not None:
        for key in ("id", "case_id"):
            val = payload.get(key)
            if isinstance(val, str) and val:
                return val
    return path.stem


def _category_for_md(text: str) -> str | None:
    match = _CATEGORY_RE.search(text)
    return match.group(1) if match else None


def discover_bank_files(bank_root: Path | None = None) -> tuple[BankCaseFile, ...]:
    """Return every ``.md`` / ``.json`` case file under the bank (stable order)."""
    root = resolve_bank_root(bank_root)
    if not root.is_dir():
        return ()
    rows: list[BankCaseFile] = []
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        if path.suffix not in {".md", ".json"}:
            continue
        rel = path.relative_to(root)
        bucket = rel.parts[0] if len(rel.parts) > 1 else "top_level"
        payload: dict[str, Any] | None = None
        category: str | None = None
        if path.suffix == ".json":
            payload = json.loads(path.read_text(encoding="utf-8"))
            cat = payload.get("category")
            category = cat if isinstance(cat, str) else None
            kind: Literal["markdown", "json"] = "json"
        else:
            text = path.read_text(encoding="utf-8")
            category = _category_for_md(text)
            kind = "markdown"
        case_id = _case_id_from_path(path, payload)
        rows.append(
            BankCaseFile(
                path=path,
                case_id=case_id,
                bucket=bucket,
                category=category,
                kind=kind,
            )
        )
    return tuple(rows)


def _summarize_counts(files: tuple[BankCaseFile, ...]) -> dict[str, int]:
    counts: dict[str, int] = {"total": len(files), "top_level": 0}
    cats = {"missed_finding": 0, "false_positive": 0, "multi_round_convergence": 0}
    for bucket in ("adversarial", "golden", "mutation", "skill"):
        counts[bucket] = 0
    for row in files:
        if row.bucket == "top_level":
            counts["top_level"] += 1
            if row.category in cats:
                cats[row.category] += 1
        elif row.bucket in counts:
            counts[row.bucket] += 1
    counts.update(cats)
    return counts


def load_bank_manifest(
    *,
    bank_root: Path | None = None,
    dataset_name: str = "mergecraft-eval-bank",
    fixture_hash: str | None = None,
    evaluator_version: str = "structural-replay/1",
) -> BankManifest:
    """Build dataset items with schema, env block, and content digest."""
    root = resolve_bank_root(bank_root)
    files = discover_bank_files(root)
    try:
        tree = _git_tree_id(root.relative_to(_repo_root()))
    except ValueError:
        tree = _git_tree_id(_BANK_ROOT)
    items: list[BankDatasetItem] = []
    for row in files:
        raw = row.path.read_bytes()
        digest = content_digest(raw)
        rel = _relative_path(row.path, root)
        env = build_env_block(
            repo_commit=tree,
            relative_path=rel,
            content_digest=digest,
            fixture_hash=fixture_hash,
            evaluator_version=evaluator_version,
        )
        schema = BankItemSchema(
            case_id=row.case_id,
            bucket=row.bucket,
            category=row.category,
            kind=row.kind,
            relative_path=rel,
        )
        items.append(
            BankDatasetItem(
                id=row.case_id,
                input={"schema": schema.model_dump(mode="json"), "env": env, "body_sha256": digest},
                expected_output=None,
                metadata={"bucket": row.bucket, "category": row.category or ""},
            )
        )
    return BankManifest(dataset_name=dataset_name, items=items, counts=_summarize_counts(files))


__all__ = [
    "BankCaseFile",
    "BankDatasetItem",
    "BankItemSchema",
    "BankManifest",
    "discover_bank_files",
    "load_bank_manifest",
    "resolve_bank_root",
]
