"""The verdict for one metric of one case: the decision list of BENCHMARK_METHODOLOGY § 4.2.

Every number comes from a metric's ``values``. A summary stored in a file is not trusted, because
files can be hand-edited (threat T7). ``_decide`` keeps the rules in the order of the document.
"""

import math
from collections.abc import Collection, Iterator
from dataclasses import dataclass
from typing import Literal, cast

from netbench_ci.exit_codes import ExitCode
from netbench_ci.results.models import (
    ComparisonPolicy,
    Compatibility,
    Metric,
    MetricComparison,
    MetricSide,
    OverallVerdict,
    Result,
    ThresholdPolicy,
    comparison_exit_code,
)
from netbench_ci.stats import Summary, relative_delta_interval, summarize, within_load_spread

Verdict = Literal["pass", "regression", "improvement", "inconclusive", "error", "info"]
_BASELINE_ZERO = "the baseline median is 0, so the relative change is undefined"


def exit_code_of(verdict: OverallVerdict, *, allow_inconclusive: bool, judged: bool) -> ExitCode:
    """The exit code of a comparison (CLI_SPEC § 3.5). ``judged``: was anything compared?"""
    return ExitCode(
        comparison_exit_code(verdict, allow_inconclusive=allow_inconclusive, judged=judged)
    )


def evaluate_metrics(
    baseline: Result,
    current: Result,
    compatibility: Compatibility,
    policy: ComparisonPolicy,
) -> list[MetricComparison]:
    """One row per metric of each case: the current order, then what only the baseline has."""
    selected = {*baseline.scenario.normalized["metrics"], *current.scenario.normalized["metrics"]}
    return [
        _Row(baseline, current, compatibility, policy, case, name, old, new).build(selected)
        for case, name, old, new in _pairs(baseline, current)
    ]


def value_loads(result: Result, case: str, count: int) -> list[int] | None:
    """The load of each of a metric's ``count`` values in ``case``, or None to treat it as one load.

    A metric's values follow the measured samples of its case in order (ADR-0011), so the loads
    are used only when there is exactly one sample per value. A result whose samples were left
    out, or an older one without loads, reads as a single load.
    """
    loads = result.sample_loads(case, "measure")
    return loads if len(loads) == count else None


def load_count(result: Result) -> int:
    """How many loads the measured samples of ``result`` came from (0 when it has none)."""
    return len({sample.load for sample in result.samples if sample.phase == "measure"})


def _pairs(
    baseline: Result, current: Result
) -> Iterator[tuple[str, str, Metric | None, Metric | None]]:
    before = {case.name: {m.name: m for m in case.metrics} for case in baseline.cases}
    after = {case.name: {m.name: m for m in case.metrics} for case in current.cases}
    for case in [*after, *(name for name in before if name not in after)]:
        old, new = before.get(case, {}), after.get(case, {})
        for name in [*new, *(name for name in old if name not in new)]:
            yield case, name, old.get(name), new.get(name)


@dataclass(frozen=True, slots=True)
class _Numbers:
    """What one side measured, recomputed from its values."""

    values: list[float]
    summary: Summary
    warmup_count: int

    @property
    def side(self) -> MetricSide:
        return MetricSide(
            n=self.summary.n,
            median=self.summary.median,
            cv_pct=self.summary.cv_pct,
            iqr=self.summary.iqr,
            warmup_count=self.warmup_count,
            outlier_count=len(self.summary.outliers),
        )


def _numbers_of(metric: Metric | None) -> _Numbers | str | None:
    """The numbers of a metric; None if it has none on purpose; text says why it cannot have any."""
    if metric is None or metric.status != "available":
        return None
    if any(isinstance(value, str) for value in metric.values):
        return "it holds text, not numbers"
    values = cast(list[float], metric.values)
    try:
        summary = summarize(values)
    except (OverflowError, ValueError):
        return "its numbers are too extreme to compute with"
    finite = (
        math.isfinite(summary.median)
        and math.isfinite(summary.iqr)
        and (summary.cv_pct is None or math.isfinite(summary.cv_pct))
    )
    if not finite:
        return "its numbers are too extreme to compute with"
    return _Numbers(values, summary, len(metric.warmup_values))


def _short(number: float) -> str:
    return f"{number:.4g}"


@dataclass(frozen=True, slots=True)
class _Row:
    """One metric of one case on its way to a verdict."""

    baseline: Result
    current: Result
    compatibility: Compatibility
    policy: ComparisonPolicy
    case: str
    name: str
    old: Metric | None
    new: Metric | None

    def build(self, selected: Collection[str]) -> MetricComparison:
        """The comparison row. Rule 0 comes first and holds on every row, gating or not."""
        spec = cast(Metric, self.new or self.old)
        before = _numbers_of(self.old)
        after = _numbers_of(self.new)
        before_ok = before if isinstance(before, _Numbers) else None
        after_ok = after if isinstance(after, _Numbers) else None
        not_gating = _why_not_gating(self.old, self.new, selected)
        threshold = None
        if not_gating is None:
            threshold = self.policy.thresholds.get(self.name) or self.policy.thresholds["default"]
        delta: float | None = None
        relative: float | None = None
        interval = None
        failed = self._failed_run()
        changed = self._changed_meaning()
        if failed is not None:
            verdict: Verdict = "error"
            reason = failed
        elif threshold is None:
            delta, relative = _deltas(before_ok, after_ok)
            verdict, reason = "info", cast(str, not_gating)
        else:
            if changed is None:
                delta, relative = _deltas(before_ok, after_ok)
                if before_ok is not None and after_ok is not None:
                    interval = relative_delta_interval(
                        before_ok.values,
                        after_ok.values,
                        baseline_loads=value_loads(self.baseline, self.case, len(before_ok.values)),
                        current_loads=value_loads(self.current, self.case, len(after_ok.values)),
                        resamples=self.policy.bootstrap.resamples,
                        seed=self.policy.bootstrap.seed,
                    )
            verdict, reason = self._decide(
                spec, before, after, changed, delta, relative, interval, threshold
            )
        reasons = [reason]
        if (
            failed is None
            and changed is None
            and before_ok is not None
            and before_ok.summary.median == 0
            and _BASELINE_ZERO not in reason
        ):
            reasons.append(_BASELINE_ZERO)  # FR-CMP-007: a null Δ% always says why
        return MetricComparison(
            case=self.case,
            name=self.name,
            unit=spec.unit,
            method=spec.method,
            direction=spec.direction,
            gating=not_gating is None,
            baseline=before_ok.side if before_ok else None,
            current=after_ok.side if after_ok else None,
            abs_delta=delta,
            rel_delta_pct=relative,
            rel_delta_ci95_pct=None if interval is None else list(interval),
            threshold=threshold,
            verdict=verdict,
            reasons=reasons,
        )

    def _resolution(self) -> float:
        """The coarser resolution of the two sides, or 0 when neither records one."""
        steps = [m.resolution for m in (self.old, self.new) if m is not None and m.resolution]
        return max(steps, default=0.0)

    def _failed_run(self) -> str | None:
        """Rule 0: FR-RUN-009. A failed functional check leaves the metrics available."""
        for side, result in (("current", self.current), ("baseline", self.baseline)):
            if result.run.status != "success":
                return f"the {side} run {result.run.status}: its numbers are not compared"
        return None

    def _changed_meaning(self) -> str | None:
        """Rule 1b: the numbers now mean something else (§ 5)."""
        if self.old is None or self.new is None:
            return None
        for key in ("unit", "direction", "derived"):
            was, now = getattr(self.old, key), getattr(self.new, key)
            if was != now:
                return f"the metric's {key} changed from {was} to {now}"
        return None

    def _decide(
        self,
        spec: Metric,
        before: _Numbers | str | None,
        after: _Numbers | str | None,
        changed: str | None,
        delta: float | None,
        relative: float | None,
        interval: tuple[float, float] | None,
        threshold: ThresholdPolicy,
    ) -> tuple[Verdict, str]:
        """Rules 1 to 8 of § 4.2, in order. The first match wins. ``build`` has done rule 0."""
        # Rule 1.
        if self.new is not None and self.new.status in ("error", "invalid"):
            return "error", f"current: {self.new.status}: {self.new.reason}"
        missing = _why_no_numbers("current", self.new, after) or _why_no_numbers(
            "baseline", self.old, before
        )
        if missing is not None:
            return "inconclusive", missing
        first, second = cast(_Numbers, before), cast(_Numbers, after)
        # Rule 1b.
        if changed is not None:
            return "error", changed
        # Rule 2.
        if self.compatibility.status == "incompatible":
            return "inconclusive", "the results are not comparable: see the compatibility section"
        # Rule 3.
        minimum = self.policy.noise.min_samples
        for side, numbers in (("baseline", first), ("current", second)):
            if numbers.summary.n < minimum:
                return (
                    "inconclusive",
                    f"too few samples: {side} has {numbers.summary.n}, needs {minimum}",
                )
        # Rule 4. A spread within one step of the source's resolution is not noise it can show.
        # With several loads, the spread inside the loads (ADR-0012): the interval has the rest.
        limit = self.policy.noise.max_cv_pct
        step = self._resolution()
        noisy: str | None = None
        for side, numbers, result in (
            ("baseline", first, self.baseline),
            ("current", second, self.current),
        ):
            if numbers.summary.cv_pct is None and numbers.summary.stdev != 0:
                return "inconclusive", f"noise cannot be judged: {side} values average to 0"
            stdev, cv, within = _noise(numbers, value_loads(result, self.case, len(numbers.values)))
            if noisy is None and cv is not None and cv > limit and stdev > step:
                kind = " within loads" if within else ""
                noisy = f"too noisy: {side} CV{kind} {_short(cv)}% is over {_short(limit)}%"
                if step:
                    noisy += (
                        f" and its stdev{kind} {_short(stdev)} {spec.unit} is over the"
                        f" resolution {_short(step)} {spec.unit}"
                    )
        if noisy is not None:
            # Rule 4b: the interval already holds the noise, so one wholly past the threshold
            # is a change bigger than it (ADR-0012 amendment, T6.6).
            clear = None
            if first.summary.median != 0 and delta is not None and relative is not None:
                clear = _clear_despite_noise(spec, delta, relative, interval, threshold)
            if clear is None:
                return "inconclusive", noisy
            verdict, why = clear
            return verdict, f"{why}; clear despite noise ({noisy})"
        # Rule 5.
        if first.summary.median == 0:
            return "inconclusive", _BASELINE_ZERO
        if delta is None or relative is None:
            return "inconclusive", "these numbers are too extreme to compute a change"
        return _judge(spec, delta, relative, interval, threshold)


def _noise(numbers: _Numbers, loads: list[int] | None) -> tuple[float, float | None, bool]:
    """The stdev and CV rule 4 judges, and whether they are pooled within loads (ADR-0012).

    A side from one load, or with one value per load, keeps its plain stdev and CV.
    """
    plain = numbers.summary.stdev, numbers.summary.cv_pct, False
    if loads is None or len(set(loads)) in (1, len(loads)):
        return plain
    stdev, cv = within_load_spread(numbers.values, loads)
    if not math.isfinite(stdev) or (cv is not None and not math.isfinite(cv)):
        return plain
    return stdev, cv, True


def _why_not_gating(
    old: Metric | None, new: Metric | None, selected: Collection[str]
) -> str | None:
    """Primary on either side and selected by either scenario gates (FR-CMP-009).

    So a later file or release cannot turn a regression into ``info`` by changing a flag or
    dropping the metric: rules 1 and 1b then give ``inconclusive`` or ``error``.
    """
    metrics = [metric for metric in (new, old) if metric is not None]
    if not any(metric.is_primary for metric in metrics):
        kind = "derived" if metrics[0].derived else "informational"
        return f"{kind} metric; never gates"
    if metrics[0].name not in selected:
        return "not selected by either scenario; never gates"
    return None


def _why_no_numbers(side: str, metric: Metric | None, numbers: _Numbers | str | None) -> str | None:
    if metric is None:
        return f"missing on {side}"
    if metric.status != "available":
        return f"{side}: {metric.status}: {metric.reason}"
    if isinstance(numbers, str):
        return f"{side}: {numbers}"
    return None


def _deltas(before: _Numbers | None, after: _Numbers | None) -> tuple[float | None, float | None]:
    """``Δ`` and ``Δ%`` of § 4.2. None where they are undefined or too extreme to represent."""
    if before is None or after is None:
        return None, None
    baseline = before.summary.median
    delta = after.summary.median - baseline
    if not math.isfinite(delta):
        return None, None
    relative = delta * 100 / abs(baseline) if baseline != 0 else None
    return delta, relative if relative is not None and math.isfinite(relative) else None


def _clear_despite_noise(
    spec: Metric,
    delta: float,
    relative: float,
    interval: tuple[float, float] | None,
    threshold: ThresholdPolicy,
) -> tuple[Verdict, str] | None:
    """Rule 4b: the verdict of a noisy side whose whole interval is past the threshold, else None.

    Worse: ``|Δ%| ≥ regression_pct``, ``|Δ| ≥ regression_abs`` and the CI wholly past
    ``regression_pct`` on the worse side. Better: ``improvement_pct`` set, ``|Δ%|`` at least it,
    and the CI wholly past it on the better side. Past the threshold, not only past 0.
    """
    if interval is None or delta == 0:
        return None
    low, high = interval
    lower_is_better = spec.direction == "lower_is_better"
    worse = (delta > 0) if lower_is_better else (delta < 0)
    span = f"CI [{_short(low)}%, {_short(high)}%]"
    if worse:
        needed = threshold.regression_pct
        past = low >= needed if lower_is_better else high <= -needed
        if abs(relative) >= needed and abs(delta) >= threshold.regression_abs and past:
            return "regression", (
                f"worse by {_short(abs(relative))}% and {_short(abs(delta))} {spec.unit}; "
                f"{span} is wholly past the {_short(needed)}% threshold"
            )
        return None
    wanted = threshold.improvement_pct
    if wanted is None:
        return None
    past = high <= -wanted if lower_is_better else low >= wanted
    if abs(relative) >= wanted and past:
        return "improvement", (
            f"better by {_short(abs(relative))}% and {_short(abs(delta))} {spec.unit}; "
            f"{span} is wholly past the {_short(wanted)}% threshold"
        )
    return None


def _judge(
    spec: Metric,
    delta: float,
    relative: float,
    interval: tuple[float, float] | None,
    threshold: ThresholdPolicy,
) -> tuple[Verdict, str]:
    """Rules 6, 7 and 8: the thresholds and the interval, in either direction."""
    if delta == 0:
        return "pass", "no change"
    lower_is_better = spec.direction == "lower_is_better"
    worse = (delta > 0) if lower_is_better else (delta < 0)
    change = f"{_short(abs(relative))}%"
    size = f"{_short(abs(delta))} {spec.unit}"
    if worse:
        reached = abs(relative) >= threshold.regression_pct
        limits = (
            f"{_short(threshold.regression_pct)}%",
            f"{_short(threshold.regression_abs)} {spec.unit}",
        )
        if not reached or abs(delta) < threshold.regression_abs:
            return "pass", (
                f"worse by {change} and {size}: under the thresholds "
                f"(at least {limits[0]} and at least {limits[1]})"
            )
        if interval is None:
            return "inconclusive", (
                f"worse by {change} and {size}: over the thresholds, but there is no interval to "
                "tell it from noise"
            )
        if (interval[0] > 0) if lower_is_better else (interval[1] < 0):
            return "regression", (
                f"worse by {change} (≥ {limits[0]}) and {size} (≥ {limits[1]}); CI excludes 0"
            )
        return "inconclusive", (
            f"worse by {change} and {size}: over the thresholds, but not distinguishable from "
            f"noise: CI [{_short(interval[0])}%, {_short(interval[1])}%] includes 0"
        )
    wanted = threshold.improvement_pct
    if wanted is None:
        return "pass", f"better by {change} and {size}"
    if abs(relative) < wanted:
        return "pass", f"better by {change} and {size}: under the improvement threshold"
    if interval is not None and ((interval[1] < 0) if lower_is_better else (interval[0] > 0)):
        return "improvement", f"better by {change} (≥ {_short(wanted)}%); CI excludes 0"
    return "pass", f"better by {change} and {size}, but not distinguishable from noise"
