"""Deterministic geometry for the pipeline graph (spec §4.3; D8, D9).

``layout(view)`` turns the server's view into integer boxes and orthogonal
polylines. It is a pure function of the view: no file is read, nothing from
``mergecraft.friend.api`` is imported, and two calls on the same view return the
same mapping. The browser draws exactly what this returns.
"""

from __future__ import annotations

import itertools
from collections.abc import Mapping, Sequence
from typing import Any

STAGE_W = 176
STAGE_H = 64
STAGE_GAP = 48
MARGIN_LEFT = 32
STAGE_TOP = 88
ROSTER_TOP = 216
PADDING = 24
AGENT_W = 232
COLUMN_GAP = 80
ROW_GAP = 48
MIN_WIDTH = 1000
#: The height one line of card text takes; app.css keeps a line under it.
LINE_H = 20
VERDICT_DROP = 80
PUBLISH_LEFT = 48

TOP_STAGES: tuple[str, ...] = ("event", "trust", "gates", "analyzers", "context")
VERDICT_ID = "verdict"
PUBLISH_ID = "publish"

Box = dict[str, int]
Point = tuple[int, int]


def card_height(chain_length: int, lines: int = 0) -> int:
    """Return the agent card height for *chain_length* models and *lines* text lines.

    A card has room for its role, its chain and one more line; *lines* makes it
    taller when the card says more than that.
    """
    return 36 + LINE_H * max(max(1, chain_length) + 2, lines)


def _blocked_slots(view: Mapping[str, Any], name: str) -> set[str]:
    """Return the chain positions of *name* my-ci cannot run with an API key."""
    prefix = f"agents.{name}.modelChain."
    return {
        str(issue["path"]).removeprefix(prefix)
        for issue in view.get("issues") or []
        if isinstance(issue, Mapping)
        and issue.get("code") == "provider-not-api-key"
        and str(issue.get("path") or "").startswith(prefix)
    }


def card_lines(agent: Mapping[str, Any], blocked: set[str]) -> int:
    """Return how many lines ``graph.js`` writes under the title of *agent*'s card."""
    chain = [entry for entry in agent.get("modelChain") or [] if isinstance(entry, Mapping)]
    lines = 1 + len(chain)
    lines += bool(agent.get("required"))
    lines += not agent.get("explicit")
    if agent.get("origin"):
        lines += 1
        lines += sum(entry.get("credential") in {"stored", "missing"} for entry in chain)
        lines += sum(str(entry.get("slot", "")).removeprefix("p") in blocked for entry in chain)
    return lines


def layout(view: Mapping[str, Any], *, top_stages: Sequence[str] = TOP_STAGES) -> dict[str, Any]:
    """Return ``{width, height, nodes, paths}`` for one view payload.

    *top_stages* names the stages drawn in the top row, in order; the hosted
    view puts ``my-ci`` first, and the default is the laptop's five stages.
    """
    stages = {
        str(stage["id"]): stage
        for stage in view.get("stages", [])
        if isinstance(stage, Mapping) and "id" in stage
    }
    agents = [agent for agent in view.get("agents", []) if isinstance(agent, Mapping)]
    edges = [edge for edge in view.get("edges", []) if isinstance(edge, Mapping)]

    nodes: dict[str, Box] = {}
    top_ids = [stage_id for stage_id in top_stages if stage_id in stages]
    for index, stage_id in enumerate(top_ids):
        nodes[stage_id] = {
            "x": MARGIN_LEFT + index * (STAGE_W + STAGE_GAP),
            "y": STAGE_TOP,
            "w": STAGE_W,
            "h": STAGE_H,
        }

    columns = _agent_columns(agents)
    column_of: dict[str, int] = {}
    roster_bottom = ROSTER_TOP + PADDING
    for index, column in enumerate(columns):
        x = MARGIN_LEFT + PADDING + index * (AGENT_W + COLUMN_GAP)
        y = ROSTER_TOP + PADDING
        for agent in column:
            name = str(agent["name"])
            height = card_height(
                len(agent.get("modelChain") or []),
                card_lines(agent, _blocked_slots(view, name)),
            )
            nodes[name] = {"x": x, "y": y, "w": AGENT_W, "h": height}
            column_of[name] = index
            y += height + ROW_GAP
        if column:
            roster_bottom = max(roster_bottom, y - ROW_GAP + PADDING)
    roster_bottom = max(roster_bottom, ROSTER_TOP + PADDING)

    verifier_column = _column_index(columns, "verifier")
    if VERDICT_ID in stages:
        base = _column_x(len(columns) - 1) if columns else MARGIN_LEFT + PADDING
        if verifier_column is not None:
            base = _column_x(verifier_column)
        nodes[VERDICT_ID] = {
            "x": base + (AGENT_W - STAGE_W) // 2,
            "y": roster_bottom + VERDICT_DROP,
            "w": STAGE_W,
            "h": STAGE_H,
        }
    if PUBLISH_ID in stages:
        if VERDICT_ID in nodes:
            publish_x = nodes[VERDICT_ID]["x"] - PUBLISH_LEFT - STAGE_W
            publish_y = nodes[VERDICT_ID]["y"]
        else:
            publish_x = _column_x(len(columns) - 1) if columns else MARGIN_LEFT + PADDING
            publish_y = roster_bottom + VERDICT_DROP
        nodes[PUBLISH_ID] = {"x": publish_x, "y": publish_y, "w": STAGE_W, "h": STAGE_H}

    corridor = roster_bottom + PADDING
    top_corridor = (STAGE_TOP + STAGE_H + ROSTER_TOP) // 2
    router = _Router(nodes, column_of, corridor=corridor, top_corridor=top_corridor)
    paths = _paths(router, nodes, stages, agents, edges, top_ids)

    width = max(
        MIN_WIDTH, max((box["x"] + box["w"] for box in nodes.values()), default=0) + MARGIN_LEFT
    )
    height = max((box["y"] + box["h"] for box in nodes.values()), default=0) + MARGIN_LEFT
    return {"width": width, "height": height, "nodes": nodes, "paths": paths}


def _column_x(index: int) -> int:
    return MARGIN_LEFT + PADDING + index * (AGENT_W + COLUMN_GAP)


def _column_index(columns: Sequence[Sequence[Mapping[str, Any]]], kind: str) -> int | None:
    for index, column in enumerate(columns):
        if column and str(column[0]["role"]) == kind:
            return index
    return None


def _agent_columns(agents: Sequence[Mapping[str, Any]]) -> list[list[Mapping[str, Any]]]:
    orchestrators = sorted(
        (agent for agent in agents if str(agent["role"]) == "orchestrator"),
        key=lambda agent: str(agent["name"]),
    )
    verifiers = sorted(
        (agent for agent in agents if str(agent["role"]) == "verifier"),
        key=lambda agent: str(agent["name"]),
    )
    others = [agent for agent in agents if str(agent["role"]) not in {"orchestrator", "verifier"}]
    levels = sorted({int(agent.get("level", 0)) for agent in others})
    columns: list[list[Mapping[str, Any]]] = []
    if orchestrators:
        columns.append(list(orchestrators))
    for level in levels:
        columns.append(
            sorted(
                (agent for agent in others if int(agent.get("level", 0)) == level),
                key=lambda agent: str(agent["name"]),
            )
        )
    if verifiers:
        columns.append(list(verifiers))
    return columns


class _Router:
    def __init__(
        self,
        nodes: Mapping[str, Box],
        column_of: Mapping[str, int],
        *,
        corridor: int,
        top_corridor: int,
    ) -> None:
        self.nodes = nodes
        self.column_of = column_of
        self.corridor = corridor
        self.top_corridor = top_corridor

    def route(self, source: str, target: str) -> list[Point]:
        start = self.nodes[source]
        end = self.nodes[target]
        source_column = self.column_of.get(source)
        target_column = self.column_of.get(target)

        if source_column is None and target_column is None:
            return self._box_to_box(source, target, start, end)
        if source_column is None and target_column is not None:
            return self._from_stage(start, end, target_column)
        if target == VERDICT_ID:
            return self._to_verdict(start, end)
        if source_column is not None and target_column is not None:
            if target_column == source_column + 1 and end["x"] > start["x"]:
                return self._adjacent(start, end)
            return self._around(start, end, source_column, target_column)
        return self._box_to_box(source, target, start, end)

    def _box_to_box(self, source: str, target: str, start: Box, end: Box) -> list[Point]:
        leftward = source == VERDICT_ID and target == PUBLISH_ID
        start_point = (
            (start["x"], start["y"] + start["h"] // 2)
            if leftward
            else (start["x"] + start["w"], start["y"] + start["h"] // 2)
        )
        end_point = (
            (end["x"] + end["w"], end["y"] + end["h"] // 2)
            if leftward
            else (end["x"], end["y"] + end["h"] // 2)
        )
        return [start_point, end_point]

    def _adjacent(self, start: Box, end: Box) -> list[Point]:
        middle = (start["x"] + start["w"] + end["x"]) // 2
        return [
            (start["x"] + start["w"], start["y"] + start["h"] // 2),
            (middle, start["y"] + start["h"] // 2),
            (middle, end["y"] + end["h"] // 2),
            (end["x"], end["y"] + end["h"] // 2),
        ]

    def _around(self, start: Box, end: Box, source_column: int, target_column: int) -> list[Point]:
        start_point = (start["x"] + start["w"], start["y"] + start["h"] // 2)
        end_point = (end["x"], end["y"] + end["h"] // 2)
        if target_column > source_column:
            exit_gap = start["x"] + start["w"] + COLUMN_GAP // 2
            entry_gap = end["x"] - COLUMN_GAP // 2
            return [
                start_point,
                (exit_gap, start["y"] + start["h"] // 2),
                (exit_gap, self.corridor),
                (entry_gap, self.corridor),
                (entry_gap, end["y"] + end["h"] // 2),
                end_point,
            ]
        entry_gap = end["x"] + end["w"] + COLUMN_GAP // 2
        return [
            start_point,
            (entry_gap, start["y"] + start["h"] // 2),
            (entry_gap, self.corridor),
            (entry_gap, end["y"] + end["h"] // 2),
            (end["x"] + end["w"], end["y"] + end["h"] // 2),
        ]

    def _from_stage(self, start: Box, end: Box, target_column: int) -> list[Point]:
        center = start["x"] + start["w"] // 2
        if end["y"] == ROSTER_TOP + PADDING:
            # The top card of a column has nothing above it, so the run enters
            # from above instead of looping round to the card's side.
            target_center = end["x"] + end["w"] // 2
            return [
                (center, start["y"] + start["h"]),
                (center, self.top_corridor),
                (target_center, self.top_corridor),
                (target_center, end["y"]),
            ]
        if target_column == 0:
            entry_gap = end["x"] + end["w"] + COLUMN_GAP // 2
            edge = end["x"] + end["w"]
        else:
            entry_gap = end["x"] - COLUMN_GAP // 2
            edge = end["x"]
        end_y = end["y"] + end["h"] // 2
        return [
            (center, start["y"] + start["h"]),
            (center, self.top_corridor),
            (entry_gap, self.top_corridor),
            (entry_gap, end_y),
            (edge, end_y),
        ]

    def _to_verdict(self, start: Box, end: Box) -> list[Point]:
        entry_gap = start["x"] + start["w"] + COLUMN_GAP // 2
        end_y = end["y"] + end["h"] // 2
        return [
            (start["x"] + start["w"], start["y"] + start["h"] // 2),
            (entry_gap, start["y"] + start["h"] // 2),
            (entry_gap, end_y),
            (end["x"] + end["w"], end_y),
        ]


def _paths(
    router: _Router,
    nodes: Mapping[str, Box],
    stages: Mapping[str, Mapping[str, Any]],
    agents: Sequence[Mapping[str, Any]],
    edges: Sequence[Mapping[str, Any]],
    top_ids: Sequence[str],
) -> list[dict[str, Any]]:
    paths: list[dict[str, Any]] = []

    def add(source: str, target: str, kind: str) -> None:
        if source not in nodes or target not in nodes or source == target:
            return
        points = router.route(source, target)
        if len(points) >= 2:
            paths.append({"from": source, "to": target, "kind": kind, "points": points})

    for previous, current in itertools.pairwise(top_ids):
        add(previous, current, "flow")

    if "context" in nodes:
        for agent in sorted(agents, key=lambda item: str(item["name"])):
            name = str(agent["name"])
            # The context feeds the first reviewers; the verifier is fed by the
            # reviewers, not by the context, whatever its dispatch level says.
            if int(agent.get("level", 0)) == 0 and str(agent["role"]) != "verifier":
                add("context", name, "flow")

    # An agent hands over to the verifier when no other agent runs after it.
    followed = {str(edge["from"]) for edge in edges if str(edge.get("kind")) == "after"}
    verifiers = [str(agent["name"]) for agent in agents if str(agent["role"]) == "verifier"]
    for agent in sorted(agents, key=lambda item: str(item["name"])):
        name = str(agent["name"])
        if str(agent["role"]) != "verifier" and name not in followed:
            for verifier in verifiers:
                add(name, verifier, "flow")

    for verifier in verifiers:
        add(verifier, VERDICT_ID, "flow")
    add(VERDICT_ID, PUBLISH_ID, "flow")

    for edge in sorted(
        edges,
        key=lambda item: (str(item.get("from")), str(item.get("to"))),
    ):
        if str(edge.get("kind")) == "after":
            add(str(edge["from"]), str(edge["to"]), "after")
    return paths


__all__ = ["card_height", "card_lines", "layout"]
