"""Check the bank adapter against the optional SDK without sending data."""

from unittest.mock import create_autospec, patch

import pytest
from evals.langfuse_bank.bank import BankDatasetItem
from evals.langfuse_bank.langfuse_client import LangfuseSdkClient


def test_sdk_dataset_contract() -> None:
    pytest.importorskip("langfuse")
    from langfuse._client.datasets import DatasetClient

    with patch("langfuse.Langfuse", autospec=True) as sdk:
        adapter = LangfuseSdkClient(
            public_key="public", langfuse_secret="dummy", host="https://example.invalid"
        )
    client = sdk.return_value
    dataset = create_autospec(DatasetClient, instance=True)
    client.get_dataset.return_value = dataset
    item = BankDatasetItem(id="case", input={"key": "value"})
    assert adapter.create_dataset("bank") == "bank"
    client.create_dataset.assert_called_once_with(name="bank", description=None)
    assert adapter.upsert_dataset_items("bank", [item]) == 1
    client.create_dataset_item.assert_called_once_with(
        dataset_name="bank", input=item.input, expected_output=None, metadata={}, id="case"
    )
    row = {"case_id": item.id, "status": "passed", "evaluated": True}
    adapter.run_experiment(name="trial", dataset_name="bank", task_results=[row])
    client.get_dataset.assert_called_once_with("bank")
    args = dataset.run_experiment.call_args.kwargs
    output = args["task"](item=item)
    assert args["evaluators"][0](output=output).value == 1.0
