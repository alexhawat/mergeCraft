"""Only the reviewed Quickstart commands can be smoke tested."""

from pathlib import Path

import pytest
from scripts.consumer_install_pins import documented_release

from scripts import keyless_quickstart as smoke
from tests.ci.workflow_support import job, load_workflow

ROOT = Path(__file__).resolve().parents[2]


def test_documented_choices_are_checked_with_help_only() -> None:
    commands = smoke.check_commands((ROOT / "README.md").read_text(), documented_release(ROOT))
    assert commands == [
        ["provider", "auth", provider, "--scope", "github", "--help"]
        for provider in ("opencode", "opencode-go", "openai", "anthropic", "google")
    ]


@pytest.mark.parametrize(
    ("before", "after"),
    [
        ("mergecraft init ", "# skipped "),
        ("1. **Install the CLI", "~~~bash\nunknown\n~~~\n1. **Install the CLI"),
        ("mergecraft init ", "mergecraft init && echo unsafe "),
        ("mergecraft doctor ", "mergecraft doctor $(id) "),
        ("opencode --scope github", "opencode --scope local"),
        ("auth anthropic ", "auth openai "),
        ("mergecraft-action==", "mergecraft-action==9"),
        ("\nmergecraft doctor ", "\n```\n```sh\nmergecraft doctor "),
    ],
)
def test_drift_is_rejected_before_execution(before: str, after: str) -> None:
    readme = (ROOT / "README.md").read_text()
    with pytest.raises(ValueError, match="Quickstart"):
        smoke.check_commands(readme.replace(before, after), documented_release(ROOT))


def test_keyless_job_is_independent_of_secret_gate() -> None:
    workflow = load_workflow("quickstart-smoke.yml")
    keyless = job(workflow, "keyless")
    assert "needs" not in keyless
    assert "if" not in keyless
    assert "secrets." not in str(keyless)
    assert keyless["steps"][0]["with"]["persist-credentials"] is False
    assert "keyless_quickstart.py" in keyless["steps"][-1]["run"]
    assert job(workflow, "smoke")["steps"][0]["id"] == "gate"
