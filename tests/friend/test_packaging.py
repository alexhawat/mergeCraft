"""The page and stylesheet are shipped inside the package (D12, D15)."""

from __future__ import annotations

from importlib.resources import files

import pytest


@pytest.mark.xfail(reason="green after W4", strict=True)
def test_static_index_is_package_data() -> None:
    static = files("mergecraft.friend").joinpath("static")
    assert static.joinpath("index.html").is_file()
    assert static.joinpath("app.js").is_file()
    assert static.joinpath("app.css").is_file()
