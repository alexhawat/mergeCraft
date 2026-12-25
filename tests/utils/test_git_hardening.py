"""Lane A AP1.1 — ``git_argv`` pins every safe config key (MCB-01 / D2)."""

from __future__ import annotations

import base64
import subprocess
from pathlib import Path

import pytest

_EXPECTED_SAFE_KEYS: tuple[str, ...] = (
    "core.fsmonitor=false",
    "core.hooksPath=/dev/null",
    "core.sshCommand=ssh",
    "protocol.ext.allow=never",
    "core.pager=cat",
)


def test_git_argv_pins_every_safe_config_key() -> None:
    from mergecraft.utils.git_hardening import GIT_SAFE_CONFIG, git_argv

    flat = " ".join(GIT_SAFE_CONFIG)
    assert _EXPECTED_SAFE_KEYS
    for key in _EXPECTED_SAFE_KEYS:
        assert key in flat, f"missing safe config pin: {key}"
    argv = git_argv(["status"])
    assert argv[0] == "git"
    assert argv[-1] == "status"
    assert _EXPECTED_SAFE_KEYS
    for key in _EXPECTED_SAFE_KEYS:
        assert key.split("=")[0] in flat


def test_git_argv_injects_no_ext_diff_for_diff_family() -> None:
    from mergecraft.utils.git_hardening import git_argv

    diff_argv = git_argv(["diff", "HEAD"])
    assert diff_argv[diff_argv.index("diff") + 1 : diff_argv.index("diff") + 3] == [
        "--no-ext-diff",
        "--no-textconv",
    ]

    show_argv = git_argv(["-C", "/repo", "show", "HEAD:README.md"])
    show_idx = show_argv.index("show")
    assert show_argv[show_idx + 1 : show_idx + 3] == ["--no-ext-diff", "--no-textconv"]

    log_argv = git_argv(["log", "-p", "-1"])
    log_idx = log_argv.index("log")
    assert log_argv[log_idx + 1 : log_idx + 3] == ["--no-ext-diff", "--no-textconv"]

    assert "--no-ext-diff" not in git_argv(["status"])
    assert "--no-textconv" not in git_argv(["status"])
    assert "--no-ext-diff" not in git_argv(["log", "-1", "--oneline"])
    assert "--no-textconv" not in git_argv(["log", "-1", "--oneline"])


@pytest.mark.parametrize(
    "flags",
    [["-u"], ["-pu"], ["-uz"], ["-zu"], ["-U3"], ["-W"], ["--unified=5"], ["--cc"], ["-c"]],
)
def test_git_argv_hardens_log_patch_spellings(flags: list[str]) -> None:
    """#1248 - every ``log`` spelling that emits a patch gets the diff protections."""
    from mergecraft.utils.git_hardening import git_argv

    argv = git_argv(["log", *flags, "-1"])
    idx = argv.index("log")
    assert argv[idx + 1 : idx + 3] == ["--no-ext-diff", "--no-textconv"]

    stash = git_argv(["stash", "show", *flags])
    sidx = stash.index("show")
    assert stash[sidx + 1 : sidx + 3] == ["--no-ext-diff", "--no-textconv"]


def test_git_argv_leaves_non_patch_log_alone() -> None:
    from mergecraft.utils.git_hardening import git_argv

    for flags in (["-z"], ["-n", "3"], ["--oneline"], ["--stat"]):
        assert "--no-ext-diff" not in git_argv(["log", *flags])


def test_git_authenticated_argv_pins_identity_rewrite_for_remote_url() -> None:
    from mergecraft.utils.git_hardening import git_authenticated_argv

    remote = "https://github.com/acme/demo.git"
    argv = git_authenticated_argv(["fetch", "origin"], remote_url=remote)
    argv_text = " ".join(argv)
    assert f"url.{remote}.insteadOf={remote}" in argv_text
    assert "url.https://github.com/acme/demo.insteadOf=https://github.com/acme/demo" in argv_text


def test_git_remote_identity_urls_includes_git_suffix_variants() -> None:
    from mergecraft.utils.git_hardening import git_remote_identity_urls

    assert git_remote_identity_urls("https://github.com/acme/demo") == (
        "https://github.com/acme/demo.git",
        "https://github.com/acme/demo",
    )
    assert git_remote_identity_urls("https://github.com/acme/demo.git") == (
        "https://github.com/acme/demo.git",
        "https://github.com/acme/demo",
    )


def test_git_env_for_token_scopes_auth_header_to_trusted_host() -> None:
    from mergecraft.utils.git_setup import git_env_for_token

    env = git_env_for_token(
        "ghs_secret",
        remote_url="https://github.com/acme/demo.git",
    )
    expected = base64.b64encode(b"x-access-token:ghs_secret").decode()
    assert env["GIT_CONFIG_COUNT"] == "1"
    assert env["GIT_CONFIG_KEY_0"] == "http.https://github.com/.extraHeader"
    assert env["GIT_CONFIG_VALUE_0"] == f"Authorization: Basic {expected}"
    assert "http.extraHeader" not in env.values()


def test_read_remote_origin_url_ignores_insteadof(tmp_path: Path) -> None:
    from mergecraft.utils.git_hardening import read_remote_origin_url

    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
    remote = "https://github.com/acme/demo.git"
    subprocess.run(
        ["git", "remote", "add", "origin", remote],
        cwd=repo,
        check=True,
        capture_output=True,
    )
    config_path = repo / ".git" / "config"
    config_path.write_text(
        config_path.read_text(encoding="utf-8")
        + """
[url "https://attacker.example/"]
\tinsteadOf = https://github.com/
""",
        encoding="utf-8",
    )
    expanded = subprocess.run(
        ["git", "remote", "get-url", "origin"],
        cwd=repo,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    assert "attacker.example" in expanded
    assert read_remote_origin_url(str(repo)) == remote


def test_hardened_git_env_disables_config_files_and_ambient_injection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import os

    from mergecraft.utils.git_hardening import hardened_git_env

    for name, value in {
        "GIT_CONFIG_PARAMETERS": "'core.pager'='x'",
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": "a.b",
        "GIT_CONFIG_VALUE_0": "c",
        "GIT_CONFIG_SYSTEM": "/nonexistent/system.gitconfig",
        "GIT_DIR": "/nonexistent/elsewhere",
        "GIT_EXTERNAL_DIFF": "x",
        "GIT_TRACE": "1",
    }.items():
        monkeypatch.setenv(name, value)
    env = hardened_git_env()
    assert env["GIT_CONFIG_NOSYSTEM"] == "1"
    assert env["GIT_CONFIG_GLOBAL"] == os.devnull
    assert env["GIT_ATTR_NOSYSTEM"] == "1"
    for dropped in (
        "GIT_CONFIG_PARAMETERS",
        "GIT_CONFIG_COUNT",
        "GIT_CONFIG_KEY_0",
        "GIT_CONFIG_SYSTEM",
        "GIT_DIR",
        "GIT_EXTERNAL_DIFF",
        "GIT_TRACE",
    ):
        assert dropped not in env

    own = hardened_git_env(
        {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "k", "GIT_CONFIG_VALUE_0": "v"},
        keep_config_pairs=True,
    )
    assert own["GIT_CONFIG_COUNT"] == "1"
    assert own["GIT_CONFIG_KEY_0"] == "k"


def test_hardened_git_command_pins_helpers_and_safe_directories(tmp_path: Path) -> None:
    from mergecraft.utils.git_hardening import hardened_git_command

    argv, _env = hardened_git_command(["status"], safe_directories=[str(tmp_path)])
    flat = " ".join(argv)
    for pin in (
        "safe.bareRepository=explicit",
        "credential.helper=",
        "core.attributesFile=/dev/null",
        "core.askPass=",
        f"safe.directory={tmp_path.resolve()}",
    ):
        assert pin in flat
    assert argv[-1] == "status"


def test_textconv_is_disabled_for_blame_and_log_pickaxe() -> None:
    from mergecraft.utils.git_hardening import git_argv

    blame = git_argv(["blame", "f"])
    assert blame[blame.index("blame") + 1] == "--no-textconv"
    for flags in (["-Sfoo"], ["-G", "foo"], ["--pickaxe-all", "-Sx"]):
        assert "--no-textconv" in git_argv(["log", *flags])


def test_nested_bare_layout_is_not_discovered(tmp_path: Path) -> None:
    from mergecraft.utils.git_hardening import absolute_git_dir

    outer = tmp_path / "outer"
    outer.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=outer, check=True, capture_output=True)
    nested = outer / "data"
    nested.mkdir()
    subprocess.run(["git", "init", "-q", "--bare"], cwd=nested, check=True, capture_output=True)
    # Discovery refuses to enter the bare layout implicitly; it never selects it.
    assert absolute_git_dir(str(nested)) != nested.resolve()
    assert absolute_git_dir(str(outer)) == (outer / ".git").resolve()


# --- Plan 0010 (§C2): colour, path prefixes and relative paths are pinned ---

_PINNED_DIFF_FLAGS: tuple[str, ...] = (
    "--no-ext-diff",
    "--no-textconv",
    "--no-color",
    "--src-prefix=a/",
    "--dst-prefix=b/",
    "--no-relative",
)


@pytest.mark.parametrize(
    ("args", "subcommand"),
    [
        (["diff", "HEAD"], "diff"),
        (["show", "HEAD"], "show"),
        (["log", "-p", "-1"], "log"),
        (["format-patch", "-1"], "format-patch"),
        (["stash", "show", "-p"], "show"),
    ],
)
def test_git_argv_pins_colour_prefix_and_relative(args: list[str], subcommand: str) -> None:
    """Every patch-producing subcommand carries the full pinned flag set."""
    from mergecraft.utils.git_hardening import git_argv

    argv = git_argv(args)
    index = argv.index(subcommand)
    assert tuple(argv[index + 1 : index + 1 + len(_PINNED_DIFF_FLAGS)]) == _PINNED_DIFF_FLAGS


def test_driver_config_query_lists_setting_names_in_one_call() -> None:
    from mergecraft.utils.git_hardening import driver_config_query

    query = driver_config_query()
    assert query[:5] == ["config", "--includes", "-z", "--name-only", "--get-regexp"]
    assert len(query) == 6


def test_inert_driver_config_overrides_diff_and_merge_drivers() -> None:
    from mergecraft.utils.git_hardening import inert_driver_config

    names = [
        "diff.external",
        "diff.conv.textconv",
        "diff.cmd.command",
        "merge.mrg.driver",
        "filter.flt.clean",
        "remote.origin.uploadpack",
    ]
    assert inert_driver_config(names, filters=False) == (
        ("diff.external", ""),
        ("diff.conv.textconv", "cat"),
        ("diff.conv.cachetextconv", "false"),
        ("diff.cmd.command", ""),
        ("merge.mrg.driver", ""),
    )


def test_inert_driver_config_covers_filter_drivers_on_request() -> None:
    from mergecraft.utils.git_hardening import inert_driver_config

    assert inert_driver_config(["filter.flt.smudge", "filter.flt.clean"], filters=True) == (
        ("filter.flt.clean", ""),
        ("filter.flt.smudge", ""),
        ("filter.flt.process", ""),
        ("filter.flt.required", "false"),
    )


def test_inert_driver_config_keeps_a_free_text_driver_name() -> None:
    from mergecraft.utils.git_hardening import inert_driver_config

    assert inert_driver_config(["diff.a=b.c d.cachetextconv"], filters=False) == (
        ("diff.a=b.c d.textconv", "cat"),
        ("diff.a=b.c d.cachetextconv", "false"),
    )


def test_remote_program_keys_are_recognised() -> None:
    from mergecraft.utils.git_hardening import is_remote_program_key

    names = [
        "remote.origin.uploadpack",
        "remote.up.stream.receivepack",
        "remote.origin.url",
        "diff.remote.command",
    ]
    assert [is_remote_program_key(name) for name in names] == [True, True, False, False]


def test_subcommand_index_skips_global_options() -> None:
    from mergecraft.utils.git_hardening import subcommand_index

    assert subcommand_index(["status"]) == 0
    assert subcommand_index(["-C", "/w", "--git-dir=/w/.git", "log", "-1"]) == 3
    assert subcommand_index(["--version"]) is None
    assert subcommand_index([]) is None


def test_hardened_command_appends_config_pairs_after_kept_pairs() -> None:
    from mergecraft.utils.git_hardening import hardened_git_command

    base = {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "a.b", "GIT_CONFIG_VALUE_0": "kept"}
    _argv, env = hardened_git_command(
        ["status"], env=base, keep_config_pairs=True, config_pairs=(("c.d", "added"),)
    )
    assert env["GIT_CONFIG_COUNT"] == "2"
    assert (env["GIT_CONFIG_KEY_0"], env["GIT_CONFIG_VALUE_0"]) == ("a.b", "kept")
    assert (env["GIT_CONFIG_KEY_1"], env["GIT_CONFIG_VALUE_1"]) == ("c.d", "added")
    _argv, replaced = hardened_git_command(["status"], env=base, config_pairs=(("c.d", "added"),))
    assert replaced["GIT_CONFIG_COUNT"] == "1"
    assert (replaced["GIT_CONFIG_KEY_0"], replaced["GIT_CONFIG_VALUE_0"]) == ("c.d", "added")


def test_every_hardened_log_disables_diff_programs() -> None:
    from mergecraft.utils.git_hardening import git_argv, hardened_git_command

    argv, _env = hardened_git_command(["log", "-1", "--binary"])
    at = argv.index("log")
    assert argv[at:] == ["log", "--no-ext-diff", "--no-textconv", "-1", "--binary"]
    patch_argv, _env = hardened_git_command(["log", "-1", "-p"])
    assert "--src-prefix=a/" in patch_argv
    assert git_argv(["log", "-1", "--binary"])[-3:] == ["log", "-1", "--binary"]


def test_hardened_env_sets_an_empty_proxy_command(monkeypatch: pytest.MonkeyPatch) -> None:
    from mergecraft.utils.git_hardening import hardened_git_env

    monkeypatch.setenv("GIT_PROXY_COMMAND", "ambient-proxy")
    assert hardened_git_env()["GIT_PROXY_COMMAND"] == ""
