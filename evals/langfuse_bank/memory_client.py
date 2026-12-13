"""In-memory Langfuse client for deterministic CI (no network)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from evals.langfuse_bank.bank import BankDatasetItem


@dataclass
class InMemoryLangfuseClient:
    """Records datasets and experiment runs in memory."""

    datasets: dict[str, list[BankDatasetItem]] = field(default_factory=dict)
    experiments: list[dict[str, Any]] = field(default_factory=list)

    def create_dataset(self, name: str, *, description: str | None = None) -> str:
        _ = description
        self.datasets.setdefault(name, [])
        return name

    def upsert_dataset_items(self, dataset_name: str, items: list[BankDatasetItem]) -> int:
        self.datasets[dataset_name] = list(items)
        return len(items)

    def run_experiment(
        self,
        *,
        name: str,
        dataset_name: str,
        task_results: list[dict[str, Any]],
        metadata: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        record = {
            "name": name,
            "dataset_name": dataset_name,
            "task_results": task_results,
            "metadata": metadata or {},
        }
        self.experiments.append(record)
        return record


__all__ = ["InMemoryLangfuseClient"]
