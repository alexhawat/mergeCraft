"""The deterministic pipeline layout: boxes, columns, paths (spec §4.3; D8, D9)."""

from __future__ import annotations

import itertools
from typing import Any

MODEL = "anthropic/claude-sonnet"
MODEL2 = "anthropic/claude-haiku"
MODEL3 = "anthropic/claude-opus"


def _entry(
    *,
    role: str = "reviewer",
    after: str | None = None,
    lens: str | None = None,
    chain: list[str] | None = None,
) -> dict[str, Any]:
    entry: dict[str, Any] = {"role": role, "modelChain": list(chain or [MODEL])}
    if after is not None:
        entry["after"] = after
    if lens is not None:
        entry["lens"] = lens
    return entry


def _default_document() -> dict[str, Any]:
    return {"trust": {"selfReview": "off"}}


def _parallel_document() -> dict[str, Any]:
    return {"agents": {"reviewer": _entry(), "reviewer2": _entry()}}


def _lens_document() -> dict[str, Any]:
    return {
        "agents": {
            "reviewer": _entry(),
            "reviewer2": _entry(after="reviewer"),
            "security": _entry(after="reviewer", lens="security"),
        }
    }


def _three_level_document() -> dict[str, Any]:
    return {
        "agents": {
            "reviewer": _entry(),
            "reviewer2": _entry(after="reviewer"),
            "reviewer3": _entry(after="reviewer2"),
        }
    }


def _six_parallel_document() -> dict[str, Any]:
    names = ["reviewer", "reviewer2", "reviewer3", "reviewer4", "reviewer5", "reviewer6"]
    return {"agents": {name: _entry() for name in names}}


def _layout(view: dict[str, Any]) -> dict[str, Any]:
    import importlib

    try:
        module = importlib.import_module("mergecraft.friend.layout")
    except ImportError as exc:
        raise AssertionError(f"mergecraft.friend.layout is not implemented yet: {exc}") from None
    return module.layout(view)


def _view_and_layout(
    workspace: Any, document: dict[str, Any]
) -> tuple[dict[str, Any], dict[str, Any]]:
    from mergecraft.friend.document import view

    drawing = view(workspace, document)
    return drawing, _layout(drawing)


def _rect(node: dict[str, Any]) -> tuple[int, int, int, int]:
    return (node["x"], node["y"], node["w"], node["h"])


def _overlaps(left: tuple[int, int, int, int], right: tuple[int, int, int, int]) -> bool:
    lx, ly, lw, lh = left
    rx, ry, rw, rh = right
    return lx < rx + rw and rx < lx + lw and ly < ry + rh and ry < ly + lh


def _point_in_rect(px: int, py: int, rect: tuple[int, int, int, int]) -> bool:
    x, y, w, h = rect
    return x <= px <= x + w and y <= py <= y + h


def _segment_intersects_rect(
    start: tuple[int, int],
    end: tuple[int, int],
    rect: tuple[int, int, int, int],
) -> bool:
    x1, y1 = start
    x2, y2 = end
    if _point_in_rect(x1, y1, rect) or _point_in_rect(x2, y2, rect):
        return True
    x, y, w, h = rect
    if y1 == y2:
        low, high = sorted((x1, x2))
        return y <= y1 <= y + h and low <= x + w and high >= x
    if x1 == x2:
        low, high = sorted((y1, y2))
        return x <= x1 <= x + w and low <= y + h and high >= y
    return False


def _agents(view: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {agent["name"]: agent for agent in view["agents"]}


def test_every_stage_and_agent_has_a_box(workspace: Any) -> None:
    view, drawing = _view_and_layout(workspace, _default_document())
    nodes = drawing["nodes"]
    expected = [stage["id"] for stage in view["stages"]] + [
        agent["name"] for agent in view["agents"]
    ]
    assert sorted(expected) == sorted(set(expected))
    missing = [node_id for node_id in expected if node_id not in nodes]
    assert missing == []
    bad = [
        node_id
        for node_id in expected
        if set(nodes[node_id]) != {"x", "y", "w", "h"}
        or nodes[node_id]["w"] <= 0
        or nodes[node_id]["h"] <= 0
    ]
    assert bad == []


def test_boxes_do_not_overlap(workspace: Any) -> None:
    _, drawing = _view_and_layout(workspace, _three_level_document())
    items = list(drawing["nodes"].items())
    overlaps = [
        (left_id, right_id)
        for left_index, (left_id, left) in enumerate(items)
        for right_id, right in items[left_index + 1 :]
        if _overlaps(_rect(left), _rect(right))
    ]
    assert overlaps == []


def test_boxes_are_inside_width_and_height(workspace: Any) -> None:
    _, drawing = _view_and_layout(workspace, _six_parallel_document())
    width = drawing["width"]
    height = drawing["height"]
    outside = [
        node_id
        for node_id, node in drawing["nodes"].items()
        if node["x"] < 0
        or node["y"] < 0
        or node["x"] + node["w"] > width
        or node["y"] + node["h"] > height
    ]
    assert outside == []
    assert width >= 1000


def test_all_numbers_are_integers(workspace: Any) -> None:
    _, drawing = _view_and_layout(workspace, _parallel_document())
    numbers: list[Any] = [drawing["width"], drawing["height"]]
    for node in drawing["nodes"].values():
        numbers.extend([node["x"], node["y"], node["w"], node["h"]])
    for path in drawing["paths"]:
        for point in path["points"]:
            numbers.extend([point[0], point[1]])
    assert all(isinstance(number, int) and not isinstance(number, bool) for number in numbers)


def test_columns_follow_dispatch_levels(workspace: Any) -> None:
    view, drawing = _view_and_layout(workspace, _three_level_document())
    agents = _agents(view)
    nodes = drawing["nodes"]
    non_verifier = {name: agent for name, agent in agents.items() if agent["role"] != "verifier"}
    levels = {name: agent["level"] for name, agent in non_verifier.items()}
    assert levels == {"reviewer": 0, "reviewer2": 1, "reviewer3": 2}
    by_level = {level: name for name, level in levels.items()}
    assert nodes[by_level[0]]["x"] < nodes[by_level[1]]["x"] < nodes[by_level[2]]["x"]
    verifier_x = min(
        nodes[name]["x"] for name, agent in agents.items() if agent["role"] == "verifier"
    )
    assert verifier_x > max(nodes[name]["x"] for name in non_verifier)


def test_same_level_is_in_name_order(workspace: Any) -> None:
    view, drawing = _view_and_layout(workspace, _six_parallel_document())
    nodes = drawing["nodes"]
    names = [agent["name"] for agent in view["agents"] if agent["role"] != "verifier"]
    assert len(names) == 6
    xs = {nodes[name]["x"] for name in names}
    assert len(xs) == 1, "agents at one dispatch level share a column"
    by_y = sorted(names, key=lambda name: nodes[name]["y"])
    assert by_y == sorted(names)


def test_paths_are_orthogonal(workspace: Any) -> None:
    _, drawing = _view_and_layout(workspace, _three_level_document())
    assert drawing["paths"]
    short = [path for path in drawing["paths"] if len(path["points"]) < 2]
    assert short == []
    non_orthogonal = [
        (path, start, end)
        for path in drawing["paths"]
        for start, end in itertools.pairwise(path["points"])
        if start[0] != end[0] and start[1] != end[1]
    ]
    assert non_orthogonal == []


def test_no_path_crosses_a_box(workspace: Any) -> None:
    _, drawing = _view_and_layout(workspace, _three_level_document())
    nodes = {node_id: _rect(node) for node_id, node in drawing["nodes"].items()}
    crossings = [
        (path["from"], path["to"], index, node_id)
        for path in drawing["paths"]
        for index, (start, end) in enumerate(itertools.pairwise(path["points"]))
        for node_id, rect in nodes.items()
        if not (
            (index == 0 and node_id == path["from"])
            or (index == len(path["points"]) - 2 and node_id == path["to"])
        )
        and _segment_intersects_rect(start, end, rect)
    ]
    assert crossings == []


def test_after_edges_and_flow_edges_are_both_present_and_typed(workspace: Any) -> None:
    view, drawing = _view_and_layout(workspace, _lens_document())
    kinds = {path["kind"] for path in drawing["paths"]}
    assert {"after", "flow"} <= kinds
    after = {(path["from"], path["to"]) for path in drawing["paths"] if path["kind"] == "after"}
    assert ("reviewer", "reviewer2") in after
    assert ("reviewer", "security") in after
    flow = {(path["from"], path["to"]) for path in drawing["paths"] if path["kind"] == "flow"}
    assert ("context", "reviewer") in flow
    assert any(source == "context" for source, _target in flow)
    assert any(target == "verdict" for _source, target in flow)
    assert any((source, target) == ("verdict", "publish") for source, target in flow)
    # The view still lists the after edges it draws.
    assert {"from": "reviewer", "to": "security", "kind": "after"} in view["edges"]


def test_layout_is_deterministic(workspace: Any) -> None:
    document = _three_level_document()
    _, first = _view_and_layout(workspace, document)
    _, second = _view_and_layout(workspace, document)
    assert first == second

    reordered = dict(reversed(list(document.items())))
    agents = reordered["agents"]
    reordered["agents"] = dict(reversed(list(agents.items())))
    _, third = _view_and_layout(workspace, reordered)
    assert third == first


def test_card_height_grows_with_chain_length(workspace: Any) -> None:
    short = {"agents": {"reviewer": _entry(chain=[MODEL])}}
    long = {"agents": {"reviewer": _entry(chain=[MODEL, MODEL2, MODEL3])}}
    _, short_layout = _view_and_layout(workspace, short)
    _, long_layout = _view_and_layout(workspace, long)
    short_height = short_layout["nodes"]["reviewer"]["h"]
    long_height = long_layout["nodes"]["reviewer"]["h"]
    assert short_height == 56 + 20 * 1 + 20
    assert long_height == 56 + 20 * 3 + 20
    assert long_height > short_height


def test_a_card_is_tall_enough_for_every_line_it_says() -> None:
    entry = {"slot": "p0", "slug": MODEL, "credential": "missing"}
    agent = {
        "name": "reviewer",
        "role": "reviewer",
        "level": 0,
        "explicit": True,
        "required": True,
        "origin": "my-ci",
        "modelChain": [entry],
    }
    view: dict[str, Any] = {"stages": [], "agents": [agent], "edges": []}
    # role, model, required, my-ci, key missing
    assert _layout(view)["nodes"]["reviewer"]["h"] == 36 + 20 * 5

    issue = {"code": "provider-not-api-key", "path": "agents.reviewer.modelChain.0"}
    other = {"code": "provider-not-api-key", "path": "agents.reviewer2.modelChain.0"}
    view["issues"] = [issue, other]
    assert _layout(view)["nodes"]["reviewer"]["h"] == 36 + 20 * 6


def _flow_pairs(layout: dict[str, Any]) -> set[tuple[str, str]]:
    return {
        (str(path["from"]), str(path["to"])) for path in layout["paths"] if path["kind"] == "flow"
    }


def test_only_the_last_agents_hand_over_to_the_verifier(workspace: Any) -> None:
    _view, layout = _view_and_layout(workspace, _three_level_document())
    to_verifier = {source for source, target in _flow_pairs(layout) if target == "verifier"}
    assert to_verifier == {"reviewer3"}

    _view, layout = _view_and_layout(workspace, _lens_document())
    to_verifier = {source for source, target in _flow_pairs(layout) if target == "verifier"}
    assert to_verifier == {"reviewer2", "security"}


def test_the_context_feeds_first_reviewers_and_never_the_verifier(workspace: Any) -> None:
    _view, layout = _view_and_layout(workspace, _three_level_document())
    from_context = {target for source, target in _flow_pairs(layout) if source == "context"}
    assert from_context == {"reviewer"}

    _view, layout = _view_and_layout(workspace, _six_parallel_document())
    from_context = {target for source, target in _flow_pairs(layout) if source == "context"}
    assert "verifier" not in from_context
    assert len(from_context) == 6


def test_the_run_enters_the_top_card_of_a_column_from_above(workspace: Any) -> None:
    _view, layout = _view_and_layout(workspace, _three_level_document())
    reviewer = layout["nodes"]["reviewer"]
    path = next(
        item for item in layout["paths"] if item["from"] == "context" and item["to"] == "reviewer"
    )
    end_x, end_y = path["points"][-1]
    assert end_y == reviewer["y"]
    assert reviewer["x"] < end_x < reviewer["x"] + reviewer["w"]


#: A minimal view recorded from ``main`` before the ``top_stages`` keyword existed.
RECORDED_VIEW: dict[str, Any] = {
    "stages": [
        {"id": "event", "title": "Pull request event", "summary": "x", "editable": False},
        {"id": "verdict", "title": "Verdict", "summary": "x", "editable": True},
    ],
    "agents": [],
    "edges": [],
}

#: ``layout(RECORDED_VIEW)`` on the base, node for node.
RECORDED_LAYOUT: dict[str, Any] = {
    "height": 416,
    "nodes": {
        "event": {"h": 64, "w": 176, "x": 32, "y": 88},
        "verdict": {"h": 64, "w": 176, "x": 84, "y": 320},
    },
    "paths": [],
    "width": 1000,
}


def test_layout_without_the_keyword_is_the_recorded_laptop_layout() -> None:
    from mergecraft.friend.layout import layout

    assert layout(RECORDED_VIEW) == RECORDED_LAYOUT
    assert layout(
        RECORDED_VIEW, top_stages=("event", "trust", "gates", "analyzers", "context")
    ) == (RECORDED_LAYOUT)


def test_the_top_stages_keyword_places_a_new_stage_in_the_top_row() -> None:
    from mergecraft.friend.layout import STAGE_TOP, layout

    view = {
        "stages": [
            {"id": "event", "title": "Pull request event", "summary": "x", "editable": False},
            {"id": "my-ci", "title": "my-ci", "summary": "review off", "editable": True},
        ],
        "agents": [],
        "edges": [],
    }
    assert "my-ci" not in layout(view)["nodes"]
    drawing = layout(view, top_stages=("my-ci", "event", "trust", "gates", "analyzers", "context"))
    assert "my-ci" in drawing["nodes"]
    assert drawing["nodes"]["my-ci"]["y"] == STAGE_TOP
    assert drawing["nodes"]["my-ci"]["x"] < drawing["nodes"]["event"]["x"]
