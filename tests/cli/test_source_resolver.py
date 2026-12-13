"""TS4 — CLI source resolver (`.ignorelocal/02-cli-sources-trust-wave-plan.md`).

Pins D8 (``review`` verb; ``diff-review`` hidden alias), D9 (worktrees via
``--git-common-dir``), D10 (auth precedence), and integration with trust tier
(TS1) plus unchanged ``DiffMaterialization`` downstream.

Authoring wave: **TS4.1** (RED). Implementation: **TS4.2**.
"""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from mergecraft.cli.app import app
from mergecraft.utils.offline_diff import DiffMaterialization, materialize_diff

runner = CliRunner()
_ANSI = re.compile(r"\x1b\[[0-9;]*m")


def _plain(text: str) -> str:
    return _ANSI.sub("", text)


def _resolver_mod() -> Any:
    from mergecraft.utils import source_resolve

    return source_resolve


def _spec_cls() -> Any:
    cls = getattr(_resolver_mod(), "SourceResolverSpec", None)
    if cls is None:
        pytest.fail("SourceResolverSpec not defined in mergecraft.utils.source_resolve")
    return cls


def _resolve_workspace() -> Any:
    fn = getattr(_resolver_mod(), "resolve_workspace", None)
    if fn is None:
        pytest.fail("resolve_workspace not defined in mergecraft.utils.source_resolve")
    return fn


def _materialize_resolved_diff() -> Any:
    fn = getattr(_resolver_mod(), "materialize_resolved_diff", None)
    if fn is None:
        pytest.fail("materialize_resolved_diff not defined in mergecraft.utils.source_resolve")
    return fn


def _resolve_auth_token() -> Any:
    fn = getattr(_resolver_mod(), "resolve_auth_token", None)
    if fn is None:
        pytest.fail("resolve_auth_token not defined in mergecraft.utils.source_resolve")
    return fn


def _git(cwd: Path, *args: str) -> None:
    result = subprocess.run(
        ["git", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr or result.stdout


def _init_repo(tmp_path: Path, name: str = "repo") -> Path:
    repo = tmp_path / name
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "test")
    (repo / "README.md").write_text("seed\n", encoding="utf-8")
    _git(repo, "add", "README.md")
    _git(repo, "commit", "-m", "init")
    return repo


def _init_bare_remote(tmp_path: Path, name: str = "remote.git") -> Path:
    bare = tmp_path / name
    bare.mkdir()
    _git(bare, "init", "--bare", "-b", "main")
    return bare


def _push_to_bare(content: Path, bare: Path, *, branch: str = "main") -> None:
    _git(content, "remote", "add", "origin", str(bare))
    _git(content, "push", "-u", "origin", branch)


def _patch_local_git(monkeypatch: pytest.MonkeyPatch) -> Any:
    mod = _resolver_mod()
    real_run = subprocess.run

    def _local_git(args: list[str], *, cwd: str, env: dict[str, str] | None = None) -> str:
        result = real_run(
            ["git", *args],
            cwd=cwd,
            env=env or os.environ.copy(),
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode != 0:
            err = (result.stderr or result.stdout or "").strip()
            msg = f"git {' '.join(args)} failed ({result.returncode}): {err}"
            raise RuntimeError(msg)
        return result.stdout

    monkeypatch.setattr(mod, "_run_git", _local_git)
    return mod


def test_local_path_source(tmp_path: Path) -> None:
    """``--repo <path>`` reviews a local checkout at that path."""
    repo = _init_repo(tmp_path)
    _git(repo, "checkout", "-b", "feature")
    (repo / "feature.txt").write_text("change\n", encoding="utf-8")
    _git(repo, "add", "feature.txt")
    _git(repo, "commit", "-m", "add feature")

    spec_cls = _spec_cls()
    resolve = _resolve_workspace()
    materialize = _materialize_resolved_diff()

    spec = spec_cls(repo=str(repo), base="main", invocation_root=tmp_path)
    workspace = resolve(spec)
    assert workspace.cwd.resolve() == repo.resolve()
    assert workspace.cloned is False

    result = materialize(workspace, spec=spec, out_dir=tmp_path / "out")
    assert isinstance(result, DiffMaterialization)
    assert result.empty is False
    assert "feature.txt" in result.path.read_text(encoding="utf-8")


def test_linked_worktree_resolves_common_dir(tmp_path: Path) -> None:
    """D9/T6 — base detection reads refs from the main checkout's git dir."""
    main = _init_repo(tmp_path, "main-checkout")
    _git(main, "branch", "develop")
    _git(main, "checkout", "develop")
    (main / "on-develop.txt").write_text("dev\n", encoding="utf-8")
    _git(main, "add", "on-develop.txt")
    _git(main, "commit", "-m", "on develop")
    _git(main, "checkout", "main")

    worktree = tmp_path / "linked-wt"
    _git(main, "worktree", "add", str(worktree), "develop")

    spec_cls = _spec_cls()
    resolve = _resolve_workspace()
    materialize = _materialize_resolved_diff()

    spec = spec_cls(repo=str(worktree), base="main", invocation_root=tmp_path)
    workspace = resolve(spec)
    common_dir = getattr(workspace, "git_common_dir", None)
    assert common_dir is not None
    assert common_dir.is_dir()

    result = materialize(workspace, spec=spec, out_dir=tmp_path / "wt-out")
    assert result.empty is False
    assert result.base_ref == "main"


def test_pinned_parent_does_not_need_a_second_shallow_fetch(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    content = _init_repo(tmp_path)
    _git(content, "commit", "--allow-empty", "-m", "child")
    bare = _init_bare_remote(tmp_path)
    _push_to_bare(content, bare)
    mod = _patch_local_git(monkeypatch)
    head, parent = mod._run_git(["rev-list", "--max-count=2", "HEAD"], cwd=str(content)).split()
    monkeypatch.setattr(
        mod, "_fetch_remote_ref", lambda **kwargs: pytest.fail("redundant shallow fetch")
    )
    workspace = mod.resolve_workspace(
        mod.SourceResolverSpec(repo=bare.as_uri(), head=head, base=parent)
    )
    assert (
        mod._run_git(["merge-base", "HEAD", f"origin/{parent}"], cwd=str(workspace.cwd)).strip()
        == parent
    )


@pytest.mark.parametrize("name", ["remote.git", "repo#name?literal.git"])
def test_public_repo_url_source(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    name: str,
) -> None:
    """A public ``file://`` bare URL is acquired and reviewed."""
    content = _init_repo(tmp_path, "content")
    bare = _init_bare_remote(tmp_path, name)
    _push_to_bare(content, bare)
    _patch_local_git(monkeypatch)

    spec_cls = _spec_cls()
    resolve = _resolve_workspace()
    materialize = _materialize_resolved_diff()

    file_url = bare.as_uri()
    spec = spec_cls(repo=file_url, invocation_root=tmp_path)
    workspace = resolve(spec)
    assert workspace.cloned is True
    assert workspace.cwd.is_dir()
    resolved_sha = _resolver_mod()._run_git(["rev-parse", "HEAD"], cwd=str(content)).strip()
    assert workspace.source_identity == f"{bare}@{resolved_sha}"

    result = materialize(workspace, spec=spec, out_dir=tmp_path / "url-out")
    assert isinstance(result, DiffMaterialization)
    assert result.path.is_file()


def test_owner_name_shorthand_source(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """``owner/repo`` shorthand resolves to a GitHub HTTPS clone."""
    mod = _patch_local_git(monkeypatch)
    captured_urls: list[str] = []
    acquired_cls = mod.AcquiredSource
    content = _init_repo(tmp_path, "shorthand-content")

    def _recording_acquire(source: Any, **kwargs: Any) -> Any:
        captured_urls.append(source.url)
        dest = kwargs["dest"]
        _git(tmp_path, "clone", str(content), str(dest))
        return acquired_cls(path=dest, workspace_root=dest)

    monkeypatch.setattr(mod, "acquire", _recording_acquire)

    spec_cls = _spec_cls()
    resolve = _resolve_workspace()

    spec = spec_cls(repo="acme/widget", invocation_root=tmp_path)
    workspace = resolve(spec)
    assert workspace.cloned is True
    assert captured_urls
    assert "github.com/acme/widget" in captured_urls[0]
    expected_sha = mod._run_git(["rev-parse", "HEAD"], cwd=str(content)).strip()
    assert workspace.source_identity == f"{captured_urls[0]}@{expected_sha}"


def test_private_repo_with_token(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Private repos require a token — ``--token`` satisfies auth (D10)."""
    content = _init_repo(tmp_path, "private-content")
    bare = _init_bare_remote(tmp_path)
    _push_to_bare(content, bare)
    _patch_local_git(monkeypatch)

    spec_cls = _spec_cls()
    resolve = _resolve_workspace()
    token = "ghp_private_test_token_xyz"

    spec = spec_cls(
        repo=bare.as_uri(),
        token=token,
        invocation_root=tmp_path,
    )
    workspace = resolve(spec)
    assert workspace.cloned is True
    assert workspace.cwd.is_dir()


def test_head_does_not_checkout_local_branch(tmp_path: Path) -> None:
    """``--head`` resolves the diff range without mutating the local checkout."""
    repo = _init_repo(tmp_path)
    _git(repo, "checkout", "-b", "feature")
    (repo / "head.txt").write_text("head change\n", encoding="utf-8")
    _git(repo, "add", "head.txt")
    _git(repo, "commit", "-m", "feature commit")
    _git(repo, "checkout", "main")

    spec_cls = _spec_cls()
    resolve = _resolve_workspace()
    materialize = _materialize_resolved_diff()

    before = subprocess.run(
        ["git", "branch", "--show-current"],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    assert before == "main"

    spec = spec_cls(
        repo=str(repo),
        head="feature",
        base="main",
        invocation_root=tmp_path,
    )
    workspace = resolve(spec)
    with pytest.raises(ValueError, match="clean checkout"):
        materialize(workspace, spec=spec, out_dir=tmp_path / "no-checkout-out")

    after = subprocess.run(
        ["git", "branch", "--show-current"],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    assert after == "main"


def test_head_and_base_refs_select_the_diff(tmp_path: Path) -> None:
    """``--head`` and ``--base`` select the diff range explicitly."""
    repo = _init_repo(tmp_path)
    _git(repo, "checkout", "-b", "feature")
    (repo / "head.txt").write_text("head change\n", encoding="utf-8")
    _git(repo, "add", "head.txt")
    _git(repo, "commit", "-m", "feature commit")

    spec_cls = _spec_cls()
    resolve = _resolve_workspace()
    materialize = _materialize_resolved_diff()

    spec = spec_cls(
        repo=str(repo),
        head="feature",
        base="main",
        invocation_root=tmp_path,
    )
    workspace = resolve(spec)
    result = materialize(workspace, spec=spec, out_dir=tmp_path / "hb-out")
    text = result.path.read_text(encoding="utf-8")
    assert "head.txt" in text
    assert result.base_ref == "main"


def test_remote_branch_that_is_not_default(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """A non-default remote branch is checked out for review."""
    content = _init_repo(tmp_path, "content")
    _git(content, "checkout", "-b", "release")
    (content / "release.txt").write_text("release\n", encoding="utf-8")
    _git(content, "add", "release.txt")
    _git(content, "commit", "-m", "release branch")
    _git(content, "checkout", "main")

    bare = _init_bare_remote(tmp_path)
    _git(content, "remote", "add", "origin", str(bare))
    _git(content, "push", "-u", "origin", "main")
    _git(content, "push", "-u", "origin", "release")
    _patch_local_git(monkeypatch)

    spec_cls = _spec_cls()
    resolve = _resolve_workspace()
    materialize = _materialize_resolved_diff()

    spec = spec_cls(
        repo=bare.as_uri(),
        head="release",
        base="main",
        invocation_root=tmp_path,
    )
    workspace = resolve(spec)
    result = materialize(workspace, spec=spec, out_dir=tmp_path / "branch-out")
    assert "release.txt" in result.path.read_text(encoding="utf-8")


def test_remote_head_without_base_fetches_default_branch(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """``--head`` on a remote clone without ``--base`` still resolves against main."""
    content = _init_repo(tmp_path, "content")
    _git(content, "checkout", "-b", "feature")
    (content / "feature.txt").write_text("feature\n", encoding="utf-8")
    _git(content, "add", "feature.txt")
    _git(content, "commit", "-m", "feature branch")
    _git(content, "checkout", "main")

    bare = _init_bare_remote(tmp_path)
    _git(content, "remote", "add", "origin", str(bare))
    _git(content, "push", "-u", "origin", "main")
    _git(content, "push", "-u", "origin", "feature")
    _patch_local_git(monkeypatch)

    spec_cls = _spec_cls()
    resolve = _resolve_workspace()
    materialize = _materialize_resolved_diff()

    spec = spec_cls(
        repo=bare.as_uri(),
        head="feature",
        invocation_root=tmp_path,
    )
    workspace = resolve(spec)
    result = materialize(workspace, spec=spec, out_dir=tmp_path / "head-only-out")
    text = result.path.read_text(encoding="utf-8")
    assert "feature.txt" in text
    assert result.base_ref in {"main", "origin/main"}


def test_staged_only(tmp_path: Path) -> None:
    """``--staged`` uses ``git diff --cached``, bypassing base detection."""
    repo = _init_repo(tmp_path)
    (repo / "staged.txt").write_text("staged only\n", encoding="utf-8")
    _git(repo, "add", "staged.txt")

    spec_cls = _spec_cls()
    resolve = _resolve_workspace()
    materialize = _materialize_resolved_diff()

    spec = spec_cls(repo=str(repo), staged=True, invocation_root=tmp_path)
    workspace = resolve(spec)
    result = materialize(workspace, spec=spec, out_dir=tmp_path / "staged-out")
    text = result.path.read_text(encoding="utf-8")
    assert "staged.txt" in text
    assert result.base_ref is None


def test_unstaged_only(tmp_path: Path) -> None:
    """``--unstaged`` reviews only the working-tree diff."""
    repo = _init_repo(tmp_path)
    (repo / "unstaged.txt").write_text("wip\n", encoding="utf-8")

    spec_cls = _spec_cls()
    resolve = _resolve_workspace()
    materialize = _materialize_resolved_diff()

    spec = spec_cls(repo=str(repo), unstaged=True, invocation_root=tmp_path)
    workspace = resolve(spec)
    result = materialize(workspace, spec=spec, out_dir=tmp_path / "unstaged-out")
    text = result.path.read_text(encoding="utf-8")
    assert "unstaged.txt" in text
    assert result.base_ref is None


def test_commit_range(tmp_path: Path) -> None:
    """``--range HEAD~3..HEAD`` is accepted; malformed ranges are rejected."""
    repo = _init_repo(tmp_path)
    for idx in range(3):
        (repo / f"f{idx}.txt").write_text(f"v{idx}\n", encoding="utf-8")
        _git(repo, "add", f"f{idx}.txt")
        _git(repo, "commit", "-m", f"commit {idx}")

    spec_cls = _spec_cls()
    resolve = _resolve_workspace()
    materialize = _materialize_resolved_diff()
    parse_range = getattr(_resolver_mod(), "parse_commit_range", None)
    if parse_range is None:
        pytest.fail("parse_commit_range not defined in mergecraft.utils.source_resolve")

    with pytest.raises(ValueError, match=r"range|malformed|invalid"):
        parse_range("HEAD~3; rm -rf /")

    spec = spec_cls(repo=str(repo), commit_range="HEAD~3..HEAD", invocation_root=tmp_path)
    workspace = resolve(spec)
    result = materialize(workspace, spec=spec, out_dir=tmp_path / "range-out")
    text = result.path.read_text(encoding="utf-8")
    assert "f0.txt" in text or "f1.txt" in text or "f2.txt" in text


def test_auth_precedence_order(monkeypatch: pytest.MonkeyPatch) -> None:
    """D10 — ``--token`` > ``GH_TOKEN``/``GITHUB_TOKEN`` > ``gh auth token`` > anonymous."""
    resolve_auth = _resolve_auth_token()

    assert resolve_auth(explicit="cli-token").token == "cli-token"
    assert resolve_auth(explicit="cli-token").source == "--token"

    monkeypatch.delenv("GH_TOKEN", raising=False)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.setenv("GH_TOKEN", "env-gh-token")
    assert resolve_auth().token == "env-gh-token"

    monkeypatch.delenv("GH_TOKEN", raising=False)
    monkeypatch.setenv("GITHUB_TOKEN", "env-github-token")
    assert resolve_auth().token == "env-github-token"

    monkeypatch.delenv("GITHUB_TOKEN", raising=False)

    def _fake_gh(*_args: Any, **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(
            args=[], returncode=0, stdout="gh-cli-token\n", stderr=""
        )

    monkeypatch.setattr(subprocess, "run", _fake_gh)
    assert resolve_auth().token == "gh-cli-token"

    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *_a, **_k: subprocess.CompletedProcess(args=[], returncode=1, stdout="", stderr=""),
    )
    assert resolve_auth().token is None
    assert resolve_auth().source == "anonymous"


def test_auth_falls_back_when_gh_is_not_installed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An actual missing executable still permits anonymous public acquisition."""
    monkeypatch.delenv("GH_TOKEN", raising=False)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.setenv("PATH", str(tmp_path))

    auth = _resolve_auth_token()()

    assert auth.token is None
    assert auth.source == "anonymous"


def test_auth_does_not_hide_other_execution_failures(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GH_TOKEN", raising=False)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)

    def denied(*args: object, **kwargs: object) -> None:
        raise PermissionError("fixture execution denied")

    monkeypatch.setattr(subprocess, "run", denied)
    with pytest.raises(PermissionError, match="execution denied"):
        _resolve_auth_token()()


def test_review_alias_diff_review_still_works(tmp_path: Path) -> None:
    """D8 — ``diff-review`` remains a working entry point (Harbor pin)."""
    patch = tmp_path / "change.diff"
    patch.write_text(
        "diff --git a/demo.py b/demo.py\n--- a/demo.py\n+++ b/demo.py\n@@ -0,0 +1 @@\n+print(1)\n",
        encoding="utf-8",
    )
    result = runner.invoke(
        app,
        ["diff-review", "--diff", str(patch), "--cwd", str(tmp_path), "--dry-run"],
        env={"NO_COLOR": "1", "TERM": "dumb"},
    )
    assert result.exit_code == 0, result.stdout + result.stderr
    out = _plain(result.stdout + result.stderr)
    assert "offline" in out.lower()
    assert "demo.py" in out


def test_downstream_pipeline_unchanged(tmp_path: Path) -> None:
    """Resolver produces the same ``DiffMaterialization`` shape as ``materialize_diff``."""
    repo = _init_repo(tmp_path)
    _git(repo, "checkout", "-b", "feature")
    (repo / "pipe.txt").write_text("pipe\n", encoding="utf-8")
    _git(repo, "add", "pipe.txt")
    _git(repo, "commit", "-m", "pipe change")

    direct = materialize_diff(cwd=repo, out_dir=tmp_path / "direct", base="main")

    spec_cls = _spec_cls()
    resolve = _resolve_workspace()
    materialize = _materialize_resolved_diff()
    spec = spec_cls(repo=str(repo), base="main", invocation_root=tmp_path)
    workspace = resolve(spec)
    resolved = materialize(workspace, spec=spec, out_dir=tmp_path / "resolved")

    assert type(resolved) is type(direct)
    assert resolved.base_ref == direct.base_ref
    assert resolved.empty == direct.empty
    assert resolved.line_count == direct.line_count
    assert "pipe.txt" in resolved.path.read_text(encoding="utf-8")


def test_cloned_source_reviews_at_untrusted_tier(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """TS1 integration — cloned sources review at untrusted tier."""
    import asyncio

    from mergecraft.offline_review import run_offline_diff_review

    content = _init_repo(tmp_path, "content")
    bare = _init_bare_remote(tmp_path)
    _push_to_bare(content, bare)
    _patch_local_git(monkeypatch)

    spec_cls = _spec_cls()
    file_url = bare.as_uri()
    spec = spec_cls(repo=file_url, invocation_root=tmp_path)

    tier_holder: dict[str, str] = {}
    import mergecraft.offline_review as offline_mod

    original_apply = offline_mod.apply_cli_trust_tier_env

    def _capture_tier(tier: str) -> dict[str, str | None]:
        tier_holder["tier"] = tier
        return original_apply(tier)

    monkeypatch.setattr(offline_mod, "apply_cli_trust_tier_env", _capture_tier)

    async def _run() -> None:
        result = await run_offline_diff_review(
            cwd=tmp_path,
            dry_run=True,
            invocation_root=tmp_path,
            source_spec=spec,
        )
        assert result.success, result.error

    asyncio.run(_run())
    assert tier_holder.get("tier") == "untrusted"
