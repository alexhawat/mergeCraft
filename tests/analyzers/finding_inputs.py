"""Required keyword arguments shared by finding constructor tests."""

from typing import Literal, TypedDict


class FindingInputs(TypedDict):
    tool: str
    rule_id: str
    category: str
    severity: str
    confidence: str
    message: str
    path: str
    start_line: int
    end_line: int
    source: Literal["agent"]
