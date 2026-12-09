"""pydantic-evals evaluators for the labeled PR accuracy harness."""

from __future__ import annotations

from dataclasses import dataclass

from pydantic_evals.evaluators import Evaluator, EvaluatorContext

from evals.labeled_pr_accuracy.scoring import SuiteMetrics


@dataclass
class RecallEvaluator(Evaluator):
    """Corpus recall from a :class:`SuiteMetrics` task output."""

    def evaluate(self, ctx: EvaluatorContext[object, SuiteMetrics, object]) -> float:
        return float(ctx.output.recall)


@dataclass
class PrecisionEvaluator(Evaluator):
    """Corpus precision from a :class:`SuiteMetrics` task output."""

    def evaluate(self, ctx: EvaluatorContext[object, SuiteMetrics, object]) -> float:
        return float(ctx.output.precision)


@dataclass
class F1Evaluator(Evaluator):
    """Corpus F1 from a :class:`SuiteMetrics` task output."""

    def evaluate(self, ctx: EvaluatorContext[object, SuiteMetrics, object]) -> float:
        return float(ctx.output.f1)
