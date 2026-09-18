"""Per-metric summaries (BENCHMARK_METHODOLOGY § 4.1). Pure functions, standard library only."""

import math
import statistics
from collections.abc import Sequence
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Summary:
    """The statistics of one metric's measured values. Same fields as ``MetricSummary``."""

    n: int
    median: float
    mean: float
    stdev: float
    min: float
    max: float
    q1: float
    q3: float
    iqr: float
    mad: float
    cv_pct: float | None
    outliers: list[int]


@dataclass(frozen=True, slots=True)
class SummaryWarning:
    """An entry for ``result.warnings``. The caller says which case and metric it is about."""

    code: str
    message: str


def summarize(values: Sequence[float]) -> Summary:
    """Summarize measured values. Outliers are reported by index, never removed (NFR-REP-006).

    Raises:
        ValueError: a bug in the caller: no values, or NaN or infinity. A failed measurement is a
            metric status (FR-RUN-006), not a number to average.
        TypeError: a bug in the caller: a value is not a number.
    """
    non_finite = [value for value in values if not math.isfinite(value)]
    if non_finite:
        raise ValueError(f"cannot summarize non-finite values: {non_finite}")
    if not values:
        raise ValueError("cannot summarize an empty list of values")
    data = [float(value) for value in values]
    median = statistics.median(data)
    mean = statistics.fmean(data)
    if len(data) > 1:
        q1, _, q3 = statistics.quantiles(data, n=4, method="inclusive")
        stdev = statistics.stdev(data)
    else:
        q1 = q3 = median
        stdev = 0.0
    iqr = q3 - q1
    low, high = q1 - 1.5 * iqr, q3 + 1.5 * iqr
    return Summary(
        n=len(data),
        median=median,
        mean=mean,
        stdev=stdev,
        min=min(data),
        max=max(data),
        q1=q1,
        q3=q3,
        iqr=iqr,
        mad=statistics.median(abs(value - median) for value in data),
        cv_pct=None if mean == 0 else stdev / abs(mean) * 100,
        outliers=[index for index, value in enumerate(data) if value < low or value > high],
    )


def summary_warnings(summary: Summary) -> list[SummaryWarning]:
    """What ``result.warnings`` must say about a summary."""
    if summary.cv_pct is None:
        return [SummaryWarning("cv_undefined", "the mean is 0, so the CV is undefined")]
    return []
