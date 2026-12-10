"""Langfuse client protocol — implemented by memory and live SDK backends."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:
    from evals.langfuse_bank.bank import BankDatasetItem


class LangfuseBankClient(Protocol):
    """Minimal surface for datasets and experiments (CI uses in-memory)."""

    def create_dataset(self, name: str, *, description: str | None = None) -> str: ...

    def upsert_dataset_items(self, dataset_name: str, items: list[BankDatasetItem]) -> int: ...

    def run_experiment(
        self,
        *,
        name: str,
        dataset_name: str,
        task_results: list[dict[str, Any]],
        metadata: dict[str, str] | None = None,
    ) -> dict[str, Any]: ...


__all__ = ["LangfuseBankClient"]
