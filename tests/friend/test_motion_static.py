"""Motion assets and reduced-motion CSS for the friend static tree."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

STATIC = Path(__file__).resolve().parents[2] / "src" / "mergecraft" / "friend" / "static"
VENDOR = STATIC / "vendor" / "motion.mini.mjs"


def test_vendored_motion_bundle_is_present_and_served(friend_repo: Path) -> None:
    assert VENDOR.is_file(), "motion.mini.mjs must be vendored under static/vendor/"
    text = VENDOR.read_text(encoding="utf-8")
    assert "motion@15.0.2" in text or "Motion" in text
    assert "export{" in text.replace(" ", "") or "export {" in text

    from mergecraft.friend.server import create_friend_app
    from mergecraft.friend.state import FriendState
    from mergecraft.friend.workspaces import local_workspace
    from tests.friend.conftest import TOKEN
    from tests.friend.support_github import UnavailableGitHub

    workspace = local_workspace(friend_repo)
    assert workspace is not None
    port = 48191
    state = FriendState(token=TOKEN, port=port, workspaces=(workspace,), github=UnavailableGitHub())
    with TestClient(create_friend_app(state), base_url=f"http://127.0.0.1:{port}") as client:
        response = client.get("/vendor/motion.mini.mjs")
        assert response.status_code == 200
        assert "animate" in response.text


def test_app_css_defines_reduced_motion_override() -> None:
    css = (STATIC / "app.css").read_text(encoding="utf-8")
    assert "prefers-reduced-motion: reduce" in css
    assert "--motion-duration-fast: 0ms" in css


def test_motion_module_reexports_timing_tokens() -> None:
    source = (STATIC / "motion.js").read_text(encoding="utf-8")
    assert "./vendor/motion.mini.mjs" in source
    assert "prefers-reduced-motion" in source
