"""pydantic-evals evaluators for the labeled PR accuracy harness."""

from __future__ import annotations

from dataclasses import dataclass

from pydantic_evals.evaluators import Evaluator, EvaluatorContext


@dataclass
class RecallEvaluator(Evaluator):
    """Per-case recall from a scored replay/live run."""

    def evaluate(self, ctx: EvaluatorContext[object, dict[str, float], object]) -> float:
        return float(ctx.output["recall"])


@dataclass
class PrecisionEvaluator(Evaluator):
    """Per-case corpus-confirmed precision."""

    def evaluate(self, ctx: EvaluatorContext[object, dict[str, float], object]) -> float:
        return float(ctx.output["precision"])


@dataclass
class F1Evaluator(Evaluator):
    """Per-case F1."""

    def evaluate(self, ctx: EvaluatorContext[object, dict[str, float], object]) -> float:
        return float(ctx.output["f1"])
