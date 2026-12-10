"""Live Langfuse SDK adapter (optional ``langfuse`` extra)."""

from __future__ import annotations

from typing import Any

from evals.langfuse_bank.bank import BankDatasetItem


class LangfuseSdkClient:
    """Thin wrapper around ``langfuse.get_client()`` dataset APIs."""

    def __init__(self, *, public_key: str, secret_key: str, host: str) -> None:
        try:
            from langfuse import Langfuse
        except ImportError as exc:
            msg = "langfuse extra is not installed; uv sync --extra langfuse"
            raise RuntimeError(msg) from exc
        self._client = Langfuse(public_key=public_key, secret_key=secret_key, host=host)

    def create_dataset(self, name: str, *, description: str | None = None) -> str:
        self._client.create_dataset(name=name, description=description)
        return name

    def upsert_dataset_items(self, dataset_name: str, items: list[BankDatasetItem]) -> int:
        for item in items:
            self._client.create_dataset_item(
                dataset_name=dataset_name,
                input=item.input,
                expected_output=item.expected_output,
                metadata=item.metadata,
                id=item.id,
            )
        return len(items)

    def run_experiment(
        self,
        *,
        name: str,
        dataset_name: str,
        task_results: list[dict[str, Any]],
        metadata: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        dataset = self._client.get_dataset(dataset_name)

        def task(*, item: Any) -> dict[str, Any]:
            case_id = item.id if hasattr(item, "id") else item.get("id")
            for row in task_results:
                if row.get("case_id") == case_id:
                    return row
            return {"case_id": case_id, "status": "missing"}

        def pass_evaluator(*, output: dict[str, Any], **_kwargs: Any) -> float:
            return 1.0 if output.get("status") == "passed" else 0.0

        result = dataset.run_experiment(
            name=name,
            task=task,
            evaluators=[pass_evaluator],
            metadata=metadata,
        )
        return {"experiment": str(result)}


__all__ = ["LangfuseSdkClient"]
