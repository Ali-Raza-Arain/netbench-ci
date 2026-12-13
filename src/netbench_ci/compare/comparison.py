"""One comparison, put together: the policy, the verdicts and the overall result (FR-CMP-*).

It receives results and returns a document. ``cli`` reads the files and shows the document.
"""

import math
import re
from collections.abc import Callable, Iterable, Iterator, Sequence, Set
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from typing import cast

from netbench_ci import __version__
from netbench_ci.compare.compatibility import allowed_names, evaluate_compatibility
from netbench_ci.compare.regression import evaluate_metrics, exit_code_of, load_count
from netbench_ci.errors import InputError
from netbench_ci.issues import short_and_printable, shown
from netbench_ci.results.models import (
    IGNORE_UNKNOWN_FIELDS,
    BootstrapPolicy,
    Comparison,
    ComparisonPolicy,
    ComparisonSide,
    Compatibility,
    Metric,
    MetricComparison,
    MetricSummary,
    NoisePolicy,
    Result,
    ResultWarning,
    ThresholdPolicy,
    ToolInfo,
    comparison_judged,
    format_timestamp,
    overall_verdict,
)
from netbench_ci.stats import (
    BOOTSTRAP_CONFIDENCE,
    BOOTSTRAP_RESAMPLES,
    BOOTSTRAP_SEED,
    Summary,
    summarize,
)

_DEFAULT = "default"
_NUMBER = r"[0-9]+(?:\.[0-9]+)?"
_THRESHOLD = re.compile(rf"([^=]+)=({_NUMBER})(?::({_NUMBER}))?")
_THRESHOLD_HINT = "write METRIC=PCT or METRIC=PCT:ABS, for example prog_ns_per_packet=5:1.5"
_MAX_NAMES_SHOWN = 20
_MAX_HINT = 300
_MAX_NAME_IN_A_WARNING = 120
_SAME_SUMMARY_TOLERANCE = 1e-9
"""Another Python may round the last bit of a statistic differently. That is not an edit."""
_LOADED = {IGNORE_UNKNOWN_FIELDS: True}
"""These sections passed when the file was loaded: an unknown key left is a newer minor's."""


def _now() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True, slots=True)
class _Override:
    """One ``--threshold``. Without ``regression_abs``, the absolute part stays as it was."""

    regression_pct: float
    regression_abs: float | None


def _parse_threshold(written: str) -> tuple[str, _Override]:
    def refused(problem: str) -> InputError:
        return InputError(f"--threshold {shown(written)}: {problem}", hint=_THRESHOLD_HINT)

    match = _THRESHOLD.fullmatch(written)
    if match is None:
        raise refused("not METRIC=PCT or METRIC=PCT:ABS")
    pct = float(match[2])
    absolute = None if match[3] is None else float(match[3])
    if not math.isfinite(pct) or (absolute is not None and not math.isfinite(absolute)):
        raise refused("the number is too large")
    if pct == 0:
        raise refused("PCT must be greater than 0")
    return match[1], _Override(pct, absolute)


def _gating_names(baseline: Result, current: Result) -> set[str]:
    """Metrics a threshold can affect here. The rule for gating is in ``regression.py``."""
    selected = {*baseline.scenario.normalized["metrics"], *current.scenario.normalized["metrics"]}
    return {
        metric.name
        for result in (baseline, current)
        for case in result.cases
        for metric in case.metrics
        if metric.is_primary and metric.name in selected
    }


def _thresholds(
    baseline: Result, current: Result, written: Sequence[str]
) -> dict[str, ThresholdPolicy]:
    """The current scenario's thresholds (FR-CMP-004) with every ``--threshold`` applied.

    The last override of a metric replaces the earlier ones. ``default`` goes first, so the result
    does not depend on the order of the options: a metric without its own entry starts from it.

    Raises:
        InputError: exit 2: a bad value, a metric that cannot gate here, or a ``default`` that no
            metric that gates would use. Each would otherwise look like a gate and be none.
    """
    thresholds = {
        name: ThresholdPolicy.model_validate(threshold, context=_LOADED)
        for name, threshold in current.scenario.normalized["thresholds"].items()
    }
    overrides = dict(_parse_threshold(text) for text in written)
    _check_threshold_names(written, _gating_names(baseline, current), thresholds.keys())
    for name in sorted(overrides, key=lambda name: name != _DEFAULT):
        override = overrides[name]
        start = thresholds.get(name) or thresholds[_DEFAULT]
        thresholds[name] = ThresholdPolicy(
            regression_pct=override.regression_pct,
            regression_abs=(
                start.regression_abs if override.regression_abs is None else override.regression_abs
            ),
            improvement_pct=start.improvement_pct,
        )
    return thresholds


def _check_threshold_names(written: Sequence[str], known: Set[str], own: Set[str]) -> None:
    """Refuse a ``--threshold`` that would look like a gate and be none.

    Args:
        written: the values of ``--threshold``.
        known: the metrics that gate.
        own: the metrics with a threshold of their own (and ``default``).

    Raises:
        InputError: exit 2.
    """
    names = ", ".join(sorted(known)[:_MAX_NAMES_SHOWN])
    for text in written:
        name = text.partition("=")[0]
        if name == _DEFAULT:
            if known <= own:
                raise InputError(
                    f"--threshold {shown(text)}: every metric that gates has its own threshold, "
                    "so this would change nothing",
                    hint=short_and_printable(f"name the metric: {names}", _MAX_HINT),
                )
        elif name not in known:
            raise InputError(
                f"--threshold {shown(text)}: no metric of that name gates this comparison",
                hint=short_and_printable(f"use {_DEFAULT} or one of: {names}", _MAX_HINT),
            )


def check_comparison_options(
    gating: Set[str],
    thresholds: Set[str],
    *,
    allow_mismatch: Sequence[str] = (),
    written_thresholds: Sequence[str] = (),
) -> None:
    """Refuse, before any result exists, what ``compare_results`` would refuse (``netbench ab``).

    Args:
        gating: the metrics that will gate: the scenario's selected primary metrics.
        thresholds: the metrics the scenario gives a threshold of their own, and ``default``.
        allow_mismatch: the values of ``--allow-mismatch``.
        written_thresholds: the values of ``--threshold``.

    Raises:
        InputError: exit 2.
    """
    allowed_names(allow_mismatch)
    for text in written_thresholds:
        _parse_threshold(text)
    _check_threshold_names(written_thresholds, gating, thresholds)


def _side(result: Result, ref: str) -> ComparisonSide:
    return ComparisonSide(
        ref=ref,
        run_id=result.run.id,
        labels=result.labels,
        program_sha256=None if result.program is None else result.program.object_sha256,
        repeat=result.scenario.normalized["run"].get("repeat"),
    )


def _same_summary(stored: MetricSummary, computed: Summary) -> bool:
    for key, value in asdict(computed).items():
        kept = getattr(stored, key)
        if isinstance(value, float) and isinstance(kept, float):
            if not math.isclose(
                value,
                kept,
                rel_tol=_SAME_SUMMARY_TOLERANCE,
                abs_tol=_SAME_SUMMARY_TOLERANCE,
            ):
                return False
        elif value != kept:
            return False
    return True


def _summary_differs(metric: Metric) -> bool:
    if metric.summary is None:
        return False
    try:
        return not _same_summary(metric.summary, summarize(cast(list[float], metric.values)))
    except (OverflowError, ValueError):  # the row says it could not compute with these numbers
        return True


def _edited_summaries(side: str, result: Result) -> Iterator[ResultWarning]:
    """Verdicts use the values, but a report shows the stored summary, so a difference must show."""
    edited = [
        f"{case.name} {metric.name}"
        for case in result.cases
        for metric in case.metrics
        if _summary_differs(metric)
    ]
    if edited:
        first = short_and_printable(edited[0], _MAX_NAME_IN_A_WARNING)
        yield ResultWarning(
            code="summary_differs",
            message=f"{side}: the stored summary differs from the values of {len(edited)} "
            f"metric(s), first {first}. The verdicts use the values",
        )


def _why_nothing_was_judged(
    compatibility: Compatibility, metrics: Iterable[MetricComparison]
) -> str:
    if compatibility.status == "incompatible":
        return "the results are not comparable"
    if any(metric.gating for metric in metrics):
        return "no metric that gates has numbers on both sides"
    return "no metric gates this comparison"


def _setup_warnings(baseline: Result, current: Result) -> Iterator[ResultWarning]:
    """Things that make a green result mean less than it seems to."""
    if baseline.run.id == current.run.id:
        yield ResultWarning(
            code="same_run",
            message="both sides are the same run, so this compares a run with itself",
        )
    before, after = baseline.scenario.normalized, current.scenario.normalized
    if any(before[section] != after[section] for section in ("thresholds", "noise")):
        yield ResultWarning(
            code="policy_differs",
            message="the thresholds or noise limits in the current result's scenario differ from "
            "the baseline's. The current ones are used",
        )


def _load_warnings(baseline: Result, current: Result) -> Iterator[ResultWarning]:
    """A side from a single load cannot show how loads differ, so its interval may be too narrow.

    ADR-0011 § 6: a warning, not ``inconclusive``, so older baselines keep working.
    """
    advice = {
        "baseline": "save the baseline again from a run with --loads 2 or more (the default is 5)",
        "current": "run again with --loads 2 or more (the default is 5)",
    }
    for side, result in (("baseline", baseline), ("current", current)):
        if load_count(result) < 2:
            yield ResultWarning(
                code="one_load",
                message=f"{side}: its values come from one load of the program, or it does not "
                "say which, so the interval leaves out how loads differ and can be too narrow; "
                f"{advice[side]}",
            )


def _warnings(
    baseline: Result,
    current: Result,
    compatibility: Compatibility,
    metrics: Iterable[MetricComparison],
    *,
    inconclusive: bool,
    allow_inconclusive: bool,
) -> list[ResultWarning]:
    found = [
        *_setup_warnings(baseline, current),
        *_edited_summaries("baseline", baseline),
        *_edited_summaries("current", current),
    ]
    both_ran = baseline.run.status == current.run.status == "success"
    if both_ran and comparison_judged(compatibility, metrics):
        found.extend(_load_warnings(baseline, current))
    if inconclusive and not comparison_judged(compatibility, metrics):
        why = _why_nothing_was_judged(compatibility, metrics)
        found.append(
            ResultWarning(
                code="nothing_judged",
                message=f"nothing was judged: {why}. That stays exit 5, even with "
                "--allow-inconclusive",
            )
        )
    elif inconclusive and allow_inconclusive:
        found.append(
            ResultWarning(
                code="inconclusive_allowed",
                message="the comparison is inconclusive; --allow-inconclusive makes that exit 0",
            )
        )
    return found


def compare_results(
    baseline: Result,
    current: Result,
    *,
    baseline_ref: str,
    current_ref: str,
    allow_mismatch: Sequence[str] = (),
    thresholds: Sequence[str] = (),
    allow_inconclusive: bool = False,
    now: Callable[[], datetime] = _now,
) -> Comparison:
    """Compare ``current`` with ``baseline``.

    Args:
        baseline: The result to compare against.
        current: The result being judged.
        baseline_ref: How the document names the baseline.
        current_ref: How the document names the current result.
        allow_mismatch: The values of ``--allow-mismatch``.
        thresholds: The values of ``--threshold``, as written.
        allow_inconclusive: Whether ``--allow-inconclusive`` was given.
        now: The clock, for tests.

    Raises:
        InputError: exit 2: a bad ``--allow-mismatch`` or ``--threshold``.
    """
    policy = ComparisonPolicy(
        thresholds=_thresholds(baseline, current, thresholds),
        noise=NoisePolicy.model_validate(current.scenario.normalized["noise"], context=_LOADED),
        allow_mismatch=sorted(allowed_names(allow_mismatch)),
        allow_inconclusive=allow_inconclusive,
        bootstrap=BootstrapPolicy(
            resamples=BOOTSTRAP_RESAMPLES, seed=BOOTSTRAP_SEED, confidence=BOOTSTRAP_CONFIDENCE
        ),
    )
    compatibility = evaluate_compatibility(baseline, current, policy.allow_mismatch)
    metrics = evaluate_metrics(baseline, current, compatibility, policy)
    verdict = overall_verdict(metric.verdict for metric in metrics)
    code = exit_code_of(
        verdict,
        allow_inconclusive=allow_inconclusive,
        judged=comparison_judged(compatibility, metrics),
    )
    return Comparison(
        tool=ToolInfo(version=__version__),
        created_at=format_timestamp(now()),
        baseline=_side(baseline, baseline_ref),
        current=_side(current, current_ref),
        policy=policy,
        compatibility=compatibility,
        metrics=metrics,
        verdict=verdict,
        exit_code=int(code),
        warnings=_warnings(
            baseline,
            current,
            compatibility,
            metrics,
            inconclusive=verdict == "inconclusive",
            allow_inconclusive=allow_inconclusive,
        ),
    )
