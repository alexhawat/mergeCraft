"""Change-gate statistics core (section 7)."""

from evals.stats.mcnemar import exact_mcnemar_p_value, superiority_mde_gain
from evals.stats.tango import TangoResult, tango_non_inferiority
from evals.stats.wilson import wilson_interval

__all__ = [
    "TangoResult",
    "exact_mcnemar_p_value",
    "superiority_mde_gain",
    "tango_non_inferiority",
    "wilson_interval",
]
