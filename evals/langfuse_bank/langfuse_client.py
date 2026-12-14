"""Live Langfuse SDK adapter (optional ``langfuse`` extra)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from evals.langfuse_bank.bank import BankDatasetItem


class LangfuseSdkClient:
    """Thin wrapper around ``langfuse.get_client()`` dataset APIs."""

    def __init__(self, *, public_key: str, langfuse_secret: str, host: str) -> None:
        try:
            from langfuse import Langfuse
        except ImportError as exc:
            msg = "langfuse extra is not installed; uv sync --extra langfuse"
            raise RuntimeError(msg) from exc
        self._client = Langfuse(public_key=public_key, secret_key=langfuse_secret, host=host)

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
            if not output.get("evaluated"):
                return 0.0
            return 1.0 if output.get("status") == "passed" else 0.0

        result = dataset.run_experiment(
            name=name,
            # The ignores are needed with the ``langfuse`` extra installed and
            # unused without it (the client is then untyped).
            task=task,  # type: ignore[arg-type, unused-ignore]
            evaluators=[pass_evaluator],  # type: ignore[list-item, unused-ignore]
            metadata=metadata,
        )
        return {"experiment": str(result)}


__all__ = ["LangfuseSdkClient"]
