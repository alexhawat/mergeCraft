"""D11: the copied agent recordings are the source's and carry the contract it spoke."""

from __future__ import annotations

import json
from pathlib import Path

FIXTURES = Path(__file__).parent / "fixtures" / "my_ci_agent"
ROUTES = ("editor", "effective", "repo", "repos", "review")


def test_the_copy_names_its_source_and_carries_no_marker() -> None:
    source = (FIXTURES / "SOURCE").read_text(encoding="utf-8")
    assert "alexhawat/my-ci" in source
    assert "e9bdbce4f9a05e1dfe35c287df5f4e8d636ffbd9" in source
    texts = [(FIXTURES / f"{route}.json").read_text(encoding="utf-8") for route in ROUTES]
    assert [text for text in texts if "DO-NOT-LEAK" in text] == []


def test_every_route_has_a_success_answer_and_the_recorded_contract() -> None:
    recorded = {
        route: json.loads((FIXTURES / f"{route}.json").read_text(encoding="utf-8"))
        for route in ROUTES
    }
    assert [route for route in ROUTES if "success" not in recorded[route]] == []
    # The copy is my-ci's answer at the commit SOURCE names, where my-ci spoke
    # contract 1. It is not this editor's number: the editor raised it to 2 and
    # my-ci's own contract 2 answers replace this copy once it has shipped them.
    assert recorded["editor"]["success"]["body"]["contract"] == 1
    assert "contract: 1" in (FIXTURES / "SOURCE").read_text(encoding="utf-8")


def test_the_error_scenarios_d11_names_are_present() -> None:
    effective = json.loads((FIXTURES / "effective.json").read_text(encoding="utf-8"))
    review = json.loads((FIXTURES / "review.json").read_text(encoding="utf-8"))
    assert effective["not-loaded"]["status"] == 409
    assert effective["not-loaded"]["body"]["code"] == "not-loaded"
    assert review["stale"]["status"] == 409
    assert review["stale"]["body"]["code"] == "stale"
    assert review["stale"]["body"]["revision"]
    assert review["read-only"]["status"] == 409
    assert review["read-only"]["body"]["code"] == "read-only"


def test_the_recorded_contract_is_the_copy_s_until_my_ci_ships_contract_two() -> None:
    from mergecraft.friend.hosted import CONTRACT_VERSION

    editor = json.loads((FIXTURES / "editor.json").read_text(encoding="utf-8"))
    recorded = editor["success"]["body"]["contract"]
    assert recorded == 1
    assert CONTRACT_VERSION == 2
    # The pair is deliberately out of step until my-ci's contract 2 answers are
    # copied in: a copy that silently moved to 2 without them must fail here.
    assert recorded != CONTRACT_VERSION


def test_importing_the_hosted_app_does_not_import_the_client() -> None:
    import subprocess
    import sys

    repo = Path(__file__).resolve().parents[2]
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import sys\n"
                "import mergecraft.friend.hosted.server\n"
                "print('mergecraft.friend.hosted.client' in sys.modules)\n"
            ),
        ],
        cwd=repo,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "False"
