"""``reveal_hidden_text`` when git refuses to render a file."""

from __future__ import annotations

import pytest

from mergecraft.diff import reveal_hidden_text


def _binary(path: str) -> str:
    return f"diff --git a/{path} b/{path}\nindex 1..2 100644\nBinary files a/{path} and b/{path} differ\n"


def _text(path: str) -> str:
    return (
        f"diff --git a/{path} b/{path}\nindex 1..2 100644\n"
        f"--- a/{path}\n+++ b/{path}\n@@ -1 +1 @@\n-old\n+new\n"
    )


def test_one_refused_file_does_not_hide_the_others() -> None:
    """A batch over the output limit is halved until only the oversized file is left."""
    names = ["a.py", "big.dat", "c.py", "film.mp4"]

    def render(specs: list[str]) -> str:
        paths = [spec.removeprefix(":(top,literal)") for spec in specs]
        if {"big.dat", "film.mp4"} & set(paths):
            msg = "git output exceeded the limit"
            raise RuntimeError(msg)
        return "".join(_text(path) for path in paths)

    text, unreadable = reveal_hidden_text("".join(_binary(name) for name in names), render)

    assert text == _text("a.py") + _binary("big.dat") + _text("c.py") + _binary("film.mp4")
    assert unreadable == ("big.dat",)


def test_a_diff_with_nothing_hidden_is_returned_without_running_git() -> None:
    def render(_specs: list[str]) -> str:
        pytest.fail("git must not run")

    assert reveal_hidden_text(_text("a.py"), render) == (_text("a.py"), ())


def _reveal(path: str, body: str) -> tuple[str, tuple[str, ...]]:
    rendered = _text(path).replace("@@ -1 +1 @@\n-old\n+new\n", f"@@ -0,0 +1,3 @@\n{body}")
    return reveal_hidden_text(_binary(path), lambda _specs: rendered)


@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("zeros.dat", "+" + "\0" * 5000 + "\n"),
        ("pack.tar", "+name\0\0\n" + "+plain text\n" * 50),
        ("program", "+\x7fELF" + "\0\ufffd" * 500 + "\n"),
    ],
)
def test_binary_content_stays_out_of_the_diff(path: str, body: str) -> None:
    assert _reveal(path, body) == (_binary(path), ())


@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("bin/deploy", "+#!/bin/sh\n+" + "\0\ufffd" * 500 + "\n+echo two\n"),
        ("app.py", "+one = 1\n+# \ufffd\n"),
        ("page.erb", "+<%= one %>\n" * 20 + "+# \0\ufffd\n"),
        ("setup.py", "+" + "\0" * 5000 + "\n"),
    ],
)
def test_text_that_cannot_be_shown_is_reported(path: str, body: str) -> None:
    assert _reveal(path, body) == (_binary(path), (path,))


def _refuse(_specs: list[str]) -> str:
    msg = "git output exceeded the limit"
    raise RuntimeError(msg)


@pytest.mark.parametrize(("suffix", "gaps"), [("png", ()), ("py", ("(unreadable path)",))])
def test_a_path_that_is_not_utf8_is_judged_by_its_suffix(
    suffix: str, gaps: tuple[str, ...]
) -> None:
    quoted = f"caf\\351.{suffix}"
    text = (
        f'diff --git "a/{quoted}" "b/{quoted}"\nnew file mode 100644\nindex 0..2\n'
        f'Binary files /dev/null and "b/{quoted}" differ\n'
    )

    assert reveal_hidden_text(text, _refuse) == (text, gaps)


@pytest.mark.parametrize(("path", "gaps"), [("model.onnx", ()), ("deploy", ("deploy",))])
def test_a_file_too_large_to_render_is_a_gap_unless_its_format_is_binary(
    path: str, gaps: tuple[str, ...]
) -> None:
    assert reveal_hidden_text(_binary(path), _refuse) == (_binary(path), gaps)
