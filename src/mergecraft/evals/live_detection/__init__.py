"""Live detection eval — replay ``mergecraft review`` at merge time (off CI gate)."""

from mergecraft.evals.live_detection.schema import DetectionCaseKind, DetectionCaseRecord

__all__ = ["DetectionCaseKind", "DetectionCaseRecord"]
