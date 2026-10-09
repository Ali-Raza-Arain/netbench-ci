"""Summaries and the bootstrap interval (BENCHMARK_METHODOLOGY § 4). Pure, standard library only."""

import math
import random
import statistics
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from itertools import repeat, starmap

BOOTSTRAP_RESAMPLES = 2000
BOOTSTRAP_SEED = 20261030
BOOTSTRAP_CONFIDENCE = 0.95
_MIN_DELTAS_FOR_THE_CUTS = 39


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
    data = _checked(values)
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


def _checked(values: Sequence[float]) -> list[float]:
    try:
        non_finite = [value for value in values if not math.isfinite(value)]
    except OverflowError as err:
        raise ValueError("cannot summarize a number too large for a float") from err
    if non_finite:
        raise ValueError(f"cannot summarize non-finite values: {non_finite}")
    if not values:
        raise ValueError("cannot summarize an empty list of values")
    return [float(value) for value in values]


def relative_delta_interval(
    baseline: Sequence[float],
    current: Sequence[float],
    *,
    resamples: int = BOOTSTRAP_RESAMPLES,
    seed: int = BOOTSTRAP_SEED,
) -> tuple[float, float] | None:
    """The 95 % bootstrap percentile interval of ``Δ%`` in § 4.2, or None if there is none (§ 4.3).

    The same values give the same interval (FR-CMP-010). The values are sorted first, so their
    order does not count. The draws use only ``random()``, the one method whose sequence Python
    guarantees across versions. The rest is pinned by a test on Python 3.11 to 3.13, which catches
    a change on any version added to CI.

    There is no interval when ``median(baseline)`` is 0, since ``Δ%`` is undefined; when over 2.5 %
    of the resamples were skipped for a baseline median of 0, since that is more than the tail
    the interval leaves out; when fewer than 39 are left, too few to reach the 2.5 % cut; and when
    the numbers are too extreme to compare.

    Raises:
        ValueError: a bug in the caller: no values, NaN or infinity, or no resamples.
        TypeError: a bug in the caller: a value is not a number.
    """
    if resamples < 1:
        raise ValueError(f"resamples must be at least 1, not {resamples}")
    baseline_data = sorted(_checked(baseline))
    current_data = sorted(_checked(current))
    if statistics.median(baseline_data) == 0:
        return None
    draw = random.Random(seed).random  # noqa: S311  (a fixed, documented seed: not security)
    deltas = []
    for _ in range(resamples):
        baseline_median = _resampled_median(baseline_data, draw)
        current_median = _resampled_median(current_data, draw)
        if baseline_median != 0:
            deltas.append((current_median - baseline_median) * 100 / abs(baseline_median))
    skipped = resamples - len(deltas)
    if skipped * 40 > resamples or len(deltas) < _MIN_DELTAS_FOR_THE_CUTS:
        return None
    if not all(map(math.isfinite, deltas)):
        return None
    cuts = statistics.quantiles(deltas, n=40, method="exclusive")
    low, high = cuts[0], cuts[38]
    return (low, high) if math.isfinite(low) and math.isfinite(high) else None


def _resampled_median(data: Sequence[float], draw: Callable[[], float]) -> float:
    """The median of ``len(data)`` values drawn with replacement from sorted ``data``.

    The drawn index ``int(d * size)`` grows with the draw ``d``, so the middle draws pick the
    middle values, and sorting the draws gives the same median as sorting the values. It is about
    twice as fast, which NFR-PERF-002 needs at 1,000 samples.
    """
    size = len(data)
    draws = sorted(starmap(draw, repeat((), size)))
    middle = size // 2
    upper = data[int(draws[middle] * size)]
    if size % 2:
        return upper
    return (data[int(draws[middle - 1] * size)] + upper) / 2


def summary_warnings(summary: Summary) -> list[SummaryWarning]:
    """What ``result.warnings`` must say about a summary."""
    if summary.cv_pct is None:
        return [SummaryWarning("cv_undefined", "the mean is 0, so the CV is undefined")]
    return []
