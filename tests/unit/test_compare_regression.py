# Covers: FR-CMP-004, FR-CMP-005, FR-CMP-006, FR-CMP-007, FR-CMP-008, FR-CMP-009, FR-CMP-010
# Covers: FR-RUN-009
"""The decision list of BENCHMARK_METHODOLOGY § 4.2, one rule at a time."""

import copy
import json
from dataclasses import asdict
from typing import Any

import pytest
from helpers.result_fixtures import RESULTS
from pydantic import ValidationError

from netbench_ci.compare import regression
from netbench_ci.compare.regression import evaluate_metrics, exit_code_of
from netbench_ci.exit_codes import ExitCode
from netbench_ci.results.models import (
    BootstrapPolicy,
    Comparison,
    ComparisonPolicy,
    Compatibility,
    MetricComparison,
    NoisePolicy,
    Result,
    ThresholdPolicy,
    overall_verdict,
)
from netbench_ci.stats import summarize

SUCCESS = json.loads((RESULTS / "result-v1-success.json").read_text(encoding="utf-8"))
COMPATIBLE = Compatibility(status="compatible", mismatches=[])
INCOMPATIBLE = Compatibility(status="incompatible", mismatches=[])
LOWER = "lower_is_better"
HIGHER = "higher_is_better"


def policy(
    *,
    regression_pct: float = 5.0,
    regression_abs: float = 1.0,
    improvement_pct: float | None = None,
    max_cv_pct: float = 5.0,
    min_samples: int = 5,
    per_metric: dict[str, ThresholdPolicy] | None = None,
) -> ComparisonPolicy:
    return ComparisonPolicy(
        thresholds={
            "default": ThresholdPolicy(
                regression_pct=regression_pct,
                regression_abs=regression_abs,
                improvement_pct=improvement_pct,
            ),
            **(per_metric or {}),
        },
        noise=NoisePolicy(max_cv_pct=max_cv_pct, min_samples=min_samples),
        allow_mismatch=[],
        allow_inconclusive=False,
        bootstrap=BootstrapPolicy(resamples=2000, seed=20261030, confidence=0.95),
    )


def metric(
    values: list[Any] | None,
    *,
    name: str = "primary",
    direction: str = LOWER,
    unit: str = "ns",
    derived: bool = False,
    status: str = "available",
    reason: str | None = None,
    resolution: float | None = None,
) -> dict[str, Any]:
    numeric = bool(values) and not isinstance(values[0], str)
    return {
        "name": name,
        "unit": unit,
        "direction": direction,
        "derived": derived,
        "method": "test",
        "resolution": resolution,
        "status": status,
        "reason": reason,
        "warmup_values": [],
        "values": values or [],
        "summary": asdict(summarize(values)) if numeric else None,
    }


def result(
    *metrics: dict[str, Any],
    case: str = "a",
    selected: tuple[str, ...] | None = None,
    run_status: str = "success",
) -> Result:
    if selected is None:
        selected = tuple(
            m["name"] for m in metrics if not m["derived"] and m["direction"] != "informational"
        )
    document = copy.deepcopy(SUCCESS)
    document["cases"] = [
        {
            "name": case,
            "packet_sha256": "a" * 64,
            "packet_size": 64,
            "checks": [],
            "metrics": list(metrics),
        }
    ]
    document["samples"] = []
    document["scenario"]["normalized"]["metrics"] = list(selected)
    if run_status != "success":
        document["run"].update(
            status=run_status,
            exit_code=4,
            error={"type": "BackendError", "message": "it broke", "hint": None},
        )
    return Result.model_validate(document)


def decide(
    baseline: list[float] | None,
    current: list[float] | None,
    *,
    direction: str = LOWER,
    using: ComparisonPolicy | None = None,
    compatibility: Compatibility = COMPATIBLE,
    resolution: tuple[float | None, float | None] = (None, None),
) -> MetricComparison:
    rows = evaluate_metrics(
        result(metric(baseline, direction=direction, resolution=resolution[0])),
        result(metric(current, direction=direction, resolution=resolution[1])),
        compatibility,
        using or policy(),
    )
    assert len(rows) == 1
    return rows[0]


WORSE = {LOWER: [110.0] * 10, HIGHER: [90.0] * 10}
BETTER = {LOWER: [90.0] * 10, HIGHER: [110.0] * 10}
BASE = [100.0] * 10
BOTH = [LOWER, HIGHER]


# --- rule 8: pass ------------------------------------------------------------------------------


@pytest.mark.parametrize("direction", BOTH)
def test_no_change_passes(direction: str) -> None:
    row = decide(BASE, BASE, direction=direction)

    assert row.verdict == "pass"
    assert row.abs_delta == 0.0
    assert row.rel_delta_pct == 0.0
    assert row.reasons == ["no change"]


@pytest.mark.parametrize(("direction", "current"), [(LOWER, [102.0] * 10), (HIGHER, [98.0] * 10)])
def test_worse_but_under_the_threshold_passes(direction: str, current: list[float]) -> None:
    row = decide(BASE, current, direction=direction)

    assert row.verdict == "pass"
    assert "under" in row.reasons[0]


@pytest.mark.parametrize("direction", BOTH)
def test_better_without_an_improvement_threshold_passes(direction: str) -> None:
    assert decide(BASE, BETTER[direction], direction=direction).verdict == "pass"


# --- rule 6: regression ------------------------------------------------------------------------


@pytest.mark.parametrize("direction", BOTH)
def test_a_clear_regression_in_either_direction(direction: str) -> None:
    row = decide(BASE, WORSE[direction], direction=direction)

    assert row.verdict == "regression"
    assert abs(row.rel_delta_pct or 0) == 10.0
    assert "worse by 10%" in row.reasons[0]
    assert "CI excludes 0" in row.reasons[0]


def test_the_relative_threshold_is_reached_at_exactly_its_value() -> None:
    assert decide(BASE, [105.0] * 10).verdict == "regression"
    assert decide(BASE, [104.9] * 10).verdict == "pass"


def test_the_absolute_threshold_is_reached_at_exactly_its_value() -> None:
    assert (
        decide([18.0] * 10, [19.0] * 10, using=policy(regression_abs=1.0)).verdict == "regression"
    )


def test_a_threshold_above_one_step_ignores_a_single_step_of_integer_ns() -> None:
    # One step, all samples, a CI of no width, and the true change could be 18.99 to 19.00.
    row = decide([18.0] * 10, [19.0] * 10, using=policy(regression_abs=1.5))

    assert row.verdict == "pass"
    assert row.rel_delta_pct == pytest.approx(5.5555555)
    assert "1.5 ns" in row.reasons[0]
    assert (
        decide([18.0] * 10, [20.0] * 10, using=policy(regression_abs=1.5)).verdict == "regression"
    )


def test_with_no_absolute_threshold_a_single_step_counts() -> None:
    assert (
        decide([18.0] * 10, [19.0] * 10, using=policy(regression_abs=0.0)).verdict == "regression"
    )


def test_a_big_relative_change_under_the_absolute_threshold_passes() -> None:
    assert decide([1.0] * 10, [1.5] * 10, using=policy(regression_abs=1.0)).verdict == "pass"


def test_an_exact_threshold_is_not_lost_to_float_rounding() -> None:
    # 29 / 100 * 100 is 28.999999999999996.
    row = decide(BASE, [129.0] * 10, using=policy(regression_pct=29.0))

    assert row.rel_delta_pct == 29.0
    assert row.verdict == "regression"


def noisy_policy() -> ComparisonPolicy:
    return policy(max_cv_pct=100.0)


NOISY_B = [90.0, 95.0, 100.0, 105.0, 110.0] * 2
NOISY_C = [95.0, 100.0, 107.0, 112.0, 118.0] * 2


def test_over_the_threshold_within_the_noise_is_inconclusive() -> None:
    row = decide(NOISY_B, NOISY_C, using=noisy_policy())

    assert row.verdict == "inconclusive"
    assert row.rel_delta_pct == pytest.approx(7.0)
    assert row.rel_delta_ci95_pct is not None
    assert row.rel_delta_ci95_pct[0] <= 0
    assert "not distinguishable" in row.reasons[0]


@pytest.mark.parametrize(
    ("direction", "interval", "verdict"),
    [
        (LOWER, (0.0, 20.0), "inconclusive"),
        (LOWER, (0.001, 20.0), "regression"),
        (LOWER, (-1.0, 20.0), "inconclusive"),
        (HIGHER, (-20.0, 0.0), "inconclusive"),
        (HIGHER, (-20.0, -0.001), "regression"),
        (HIGHER, (-20.0, 1.0), "inconclusive"),
    ],
)
def test_the_ci_must_lie_entirely_on_the_worse_side_touching_0_is_not_enough(
    monkeypatch: pytest.MonkeyPatch,
    direction: str,
    interval: tuple[float, float],
    verdict: str,
) -> None:
    monkeypatch.setattr(regression, "relative_delta_interval", lambda *a, **k: interval)

    assert decide(BASE, WORSE[direction], direction=direction).verdict == verdict


def test_no_interval_at_all_cannot_be_a_regression() -> None:
    # Over 2.5 % of the resamples have a baseline median of 0, so there is no interval.
    row = decide([0.0, 0.0, 10.0, 10.0, 10.0], [20.0] * 5, using=policy(max_cv_pct=500.0))

    assert row.rel_delta_ci95_pct is None
    assert row.verdict == "inconclusive"
    assert "no interval" in row.reasons[0]


def test_a_collapse_to_zero_is_a_regression_when_higher_is_better() -> None:
    row = decide(BASE, [0.0] * 10, direction=HIGHER)

    assert row.verdict == "regression"
    assert row.rel_delta_pct == -100.0
    assert row.current is not None
    assert row.current.cv_pct is None


def test_a_negative_baseline_keeps_the_direction_right() -> None:
    raised = decide([-20.0] * 10, [-10.0] * 10, direction=LOWER)
    lowered = decide([-20.0] * 10, [-30.0] * 10, direction=HIGHER)

    assert raised.verdict == "regression"
    assert raised.rel_delta_pct == 50.0
    assert raised.rel_delta_ci95_pct == [50.0, 50.0]
    assert lowered.verdict == "regression"
    assert lowered.rel_delta_pct == -50.0


# --- rule 7: improvement -----------------------------------------------------------------------


@pytest.mark.parametrize("direction", BOTH)
def test_an_improvement_needs_the_setting(direction: str) -> None:
    row = decide(BASE, BETTER[direction], direction=direction, using=policy(improvement_pct=5.0))

    assert row.verdict == "improvement"
    assert "better by 10%" in row.reasons[0]


def test_an_improvement_under_its_threshold_passes() -> None:
    assert decide(BASE, [97.0] * 10, using=policy(improvement_pct=5.0)).verdict == "pass"


def test_an_improvement_at_exactly_its_threshold_counts() -> None:
    assert decide(BASE, [95.0] * 10, using=policy(improvement_pct=5.0)).verdict == "improvement"


@pytest.mark.parametrize(
    ("direction", "interval", "verdict"),
    [
        (LOWER, (-20.0, 0.0), "pass"),
        (LOWER, (-20.0, -0.001), "improvement"),
        (HIGHER, (0.0, 20.0), "pass"),
        (HIGHER, (0.001, 20.0), "improvement"),
    ],
)
def test_an_improvement_needs_a_ci_entirely_on_the_better_side(
    monkeypatch: pytest.MonkeyPatch,
    direction: str,
    interval: tuple[float, float],
    verdict: str,
) -> None:
    monkeypatch.setattr(regression, "relative_delta_interval", lambda *a, **k: interval)

    row = decide(BASE, BETTER[direction], direction=direction, using=policy(improvement_pct=5.0))

    assert row.verdict == verdict


def test_an_improvement_with_no_interval_is_only_a_pass() -> None:
    row = decide(
        [0.0, 0.0, 10.0, 10.0, 10.0],
        [5.0] * 5,
        using=policy(improvement_pct=5.0, max_cv_pct=500.0),
    )

    assert row.rel_delta_ci95_pct is None
    assert row.verdict == "pass"


def test_going_to_zero_when_lower_is_better_is_an_improvement_not_inconclusive() -> None:
    row = decide(BASE, [0.0] * 10, direction=LOWER, using=policy(improvement_pct=5.0))

    assert row.verdict == "improvement"


# --- rule 4b: clear despite noise (ADR-0012 amendment, T6.6) -----------------------------------
# Covers: FR-CMP-005, FR-CMP-006

NOISY = [92.0, 108.0, 95.0, 105.0, 90.0, 110.0, 97.0, 103.0, 94.0, 106.0]  # CV 7.2 %, over 5 %


def _scaled(direction: str, factor: float) -> list[float]:
    """NOISY moved ``factor`` times worse for ``direction`` (below 1: better)."""
    if direction == LOWER:
        return [value * factor for value in NOISY]
    return [value / factor for value in NOISY]


@pytest.mark.parametrize("direction", BOTH)
def test_a_noisy_side_whose_interval_is_wholly_past_the_threshold_is_a_regression(
    direction: str,
) -> None:
    row = decide(NOISY, _scaled(direction, 2.0), direction=direction)

    assert row.verdict == "regression"
    assert "is wholly past the 5% threshold; clear despite noise (too noisy: " in row.reasons[0]


@pytest.mark.parametrize("direction", BOTH)
def test_an_interval_past_zero_but_not_past_the_threshold_stays_too_noisy(direction: str) -> None:
    row = decide(NOISY, _scaled(direction, 1.08), direction=direction)

    assert row.verdict == "inconclusive"
    assert row.reasons[0].startswith("too noisy: baseline CV ")


@pytest.mark.parametrize("direction", BOTH)
def test_a_noisy_clear_improvement_needs_an_improvement_threshold(direction: str) -> None:
    better = _scaled(direction, 0.5)

    assert decide(NOISY, better, direction=direction).verdict == "inconclusive"
    row = decide(NOISY, better, direction=direction, using=policy(improvement_pct=5.0))
    assert row.verdict == "improvement"
    assert "clear despite noise" in row.reasons[0]


def test_a_noisy_change_under_the_absolute_threshold_stays_too_noisy() -> None:
    row = decide(NOISY, _scaled(LOWER, 2.0), using=policy(regression_abs=500.0))

    assert row.verdict == "inconclusive"


# --- rule 5: a baseline median of zero ---------------------------------------------------------


def test_an_all_zero_baseline_says_the_relative_change_is_undefined() -> None:
    row = decide([0.0] * 10, [5.0] * 10)

    assert row.verdict == "inconclusive"
    assert row.rel_delta_pct is None
    assert row.rel_delta_ci95_pct is None
    assert row.abs_delta == 5.0
    assert "baseline median is 0" in row.reasons[0]


def test_a_null_relative_change_always_comes_with_its_reason() -> None:
    # FR-CMP-007. Here an earlier rule decided the verdict.
    row = decide([0.0] * 4, [5.0] * 4)

    assert "too few samples" in row.reasons[0]
    assert row.rel_delta_pct is None
    assert any("baseline median is 0" in reason for reason in row.reasons)


def test_both_all_zero_also_says_the_baseline_median_is_zero() -> None:
    assert "baseline median is 0" in decide([0.0] * 10, [0.0] * 10).reasons[0]


def test_a_noisy_baseline_with_median_zero_needs_a_noise_limit_high_enough_to_reach_rule_5() -> (
    None
):
    values = [0.0, 0.0, 0.0, 0.0, 5.0]

    assert "noisy" in decide(values, values).reasons[0]
    row = decide(values, values, using=policy(max_cv_pct=500.0))
    assert "baseline median is 0" in row.reasons[0]


def test_numbers_too_extreme_to_compute_with_are_inconclusive() -> None:
    row = decide([1e-300] * 10, [1e300] * 10)

    assert row.verdict == "inconclusive"
    assert row.rel_delta_pct is None


def test_a_change_too_large_for_a_float_does_not_crash() -> None:
    # Only with a single value can a difference overflow: with more, the mean overflows first.
    row = decide([-1e308], [1e308])

    assert row.abs_delta is None
    assert row.rel_delta_pct is None
    assert row.verdict == "inconclusive"


def test_a_huge_change_whose_interval_overflows_does_not_crash() -> None:
    # Δ% itself is finite, but the cut points of the interval overflow to infinity.
    row = decide([1.0] * 10, [1e305] * 10)

    assert row.rel_delta_ci95_pct is None
    assert row.verdict == "inconclusive"


@pytest.mark.parametrize(
    ("baseline", "current"), [([1e308] * 10, [1.0] * 10), ([1.0] * 10, [-1e308, 1e308] * 5)]
)
def test_numbers_that_overflow_the_statistics_do_not_crash(
    baseline: list[float], current: list[float]
) -> None:
    def unsummarized(values: list[float]) -> dict[str, Any]:
        document = metric([1.0])
        document["values"] = values
        document["summary"] = dict(document["summary"], n=len(values))
        return document

    rows = evaluate_metrics(
        result(unsummarized(baseline)), result(unsummarized(current)), COMPATIBLE, policy()
    )

    assert rows[0].verdict == "inconclusive"


# --- rule 4: noise -----------------------------------------------------------------------------


NOISE = [50.0, 100.0, 150.0, 100.0, 100.0, 50.0, 150.0, 100.0, 100.0, 100.0]


@pytest.mark.parametrize(
    ("baseline", "current", "side"), [(NOISE, BASE, "baseline"), (BASE, NOISE, "current")]
)
def test_too_noisy_on_either_side_is_inconclusive(
    baseline: list[float], current: list[float], side: str
) -> None:
    row = decide(baseline, current)

    assert row.verdict == "inconclusive"
    assert "noisy" in row.reasons[0]
    assert side in row.reasons[0]


def test_a_cv_exactly_at_the_limit_is_not_too_noisy() -> None:
    values = [90.0, 110.0, 90.0, 110.0, 100.0, 100.0]
    cv = summarize(values).cv_pct
    assert cv is not None

    assert decide(values, values, using=policy(max_cv_pct=cv)).verdict == "pass"
    assert decide(values, values, using=policy(max_cv_pct=cv - 0.001)).verdict == "inconclusive"


# Rule 4 and the resolution (ADR-0007 amendment, 2026-12-05). Measured in a VM: the kernel reports
# whole ns, so one 6 among nine 5s is a CV of 6.2 % on a perfectly stable 5 ns program.
TICKS = [5.0, 5.0, 5.0, 5.0, 6.0, 5.0, 5.0, 5.0, 5.0, 5.0]
SLOW = [59.0, 60.0, 61.0, 62.0, 63.0, 65.0, 60.0, 61.0, 62.0, 61.0]


def test_a_cv_over_the_limit_from_one_tick_of_resolution_is_not_noise() -> None:
    noisy = decide(TICKS, SLOW)  # without a resolution: too noisy, but clear despite it (rule 4b)
    assert noisy.verdict == "regression"
    assert "clear despite noise (too noisy: baseline CV" in noisy.reasons[0]

    row = decide(TICKS, SLOW, resolution=(1.0, 1.0))

    assert row.verdict == "regression"
    assert "noise" not in row.reasons[0]


def test_a_stdev_exactly_at_the_resolution_is_not_too_noisy() -> None:
    stdev = summarize(NOISE).stdev
    assert stdev is not None

    assert decide(NOISE, NOISE, resolution=(stdev, stdev)).verdict == "pass"
    row = decide(NOISE, NOISE, resolution=(stdev - 0.001, stdev - 0.001))
    assert row.verdict == "inconclusive"
    assert "over the resolution" in row.reasons[0]


@pytest.mark.parametrize("resolution", [(1.0, None), (None, 1.0), (0.5, 1.0), (1.0, 0.5)])
def test_the_coarser_resolution_of_either_side_counts(
    resolution: tuple[float | None, float | None],
) -> None:
    spread = [4.0, 6.0, 5.0, 5.0, 4.0, 6.0, 5.0, 5.0, 4.0, 6.0]  # stdev 0.82, CV 16 %
    assert decide(spread, spread, resolution=(0.5, 0.5)).verdict == "inconclusive"

    assert decide(spread, spread, resolution=resolution).verdict == "pass"


def test_real_noise_is_still_noise_with_a_resolution() -> None:
    row = decide(BASE, NOISE, resolution=(1.0, 1.0))

    assert row.verdict == "inconclusive"
    assert row.reasons[0].startswith("too noisy: current CV ")
    assert row.reasons[0].endswith(" ns is over the resolution 1 ns")


def test_without_a_resolution_the_reason_names_only_the_cv() -> None:
    row = decide(BASE, NOISE)

    assert "resolution" not in row.reasons[0]


def test_values_that_cancel_out_to_mean_zero_cannot_have_their_noise_judged() -> None:
    row = decide([-1.0, 0.0, 2.0, -1.0, 0.0], [-1.0, 0.0, 2.0, -1.0, 0.0])

    assert row.verdict == "inconclusive"
    assert "cannot be judged" in row.reasons[0]


# --- rule 3: too few samples -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("baseline", "current", "side"),
    [([100.0] * 4, BASE, "baseline"), (BASE, [110.0] * 4, "current")],
)
def test_too_few_samples_is_inconclusive_even_with_a_clear_change(
    baseline: list[float], current: list[float], side: str
) -> None:
    row = decide(baseline, current)

    assert row.verdict == "inconclusive"
    assert "too few samples" in row.reasons[0]
    assert side in row.reasons[0]


def test_exactly_the_minimum_is_enough() -> None:
    assert decide([100.0] * 5, [110.0] * 5).verdict == "regression"


def test_the_minimum_comes_from_the_policy() -> None:
    row = decide([100.0] * 5, [110.0] * 5, using=policy(min_samples=6))

    assert row.verdict == "inconclusive"


# --- rule 2: compatibility ---------------------------------------------------------------------


def test_incompatible_results_are_inconclusive_even_with_a_clear_change() -> None:
    row = decide(BASE, [200.0] * 10, compatibility=INCOMPATIBLE)

    assert row.verdict == "inconclusive"
    assert "not comparable" in row.reasons[0]
    assert row.rel_delta_pct == 100.0  # the numbers are still reported


@pytest.mark.parametrize("status", ["compatible", "compatible_with_warnings"])
def test_compatible_results_are_judged(status: Any) -> None:
    compatibility = Compatibility(status=status, mismatches=[])

    assert decide(BASE, WORSE[LOWER], compatibility=compatibility).verdict == "regression"


# --- rule 1b: the metric changed its meaning ---------------------------------------------------


@pytest.mark.parametrize(
    "change", [{"unit": "ms"}, {"direction": HIGHER}], ids=["unit", "direction"]
)
def test_a_metric_that_changed_its_meaning_is_an_error_before_compatibility_counts(
    change: dict[str, str],
) -> None:
    rows = evaluate_metrics(
        result(metric(BASE)), result(metric(BASE, **change)), INCOMPATIBLE, policy()
    )

    assert rows[0].verdict == "error"
    assert next(iter(change)) in rows[0].reasons[0]


# --- rule 1: a metric without numbers ----------------------------------------------------------


@pytest.mark.parametrize("status", ["error", "invalid"])
def test_a_current_metric_that_failed_is_an_error(status: str) -> None:
    rows = evaluate_metrics(
        result(metric(BASE)),
        result(metric(None, status=status, reason="it broke")),
        COMPATIBLE,
        policy(),
    )

    assert rows[0].verdict == "error"
    assert "it broke" in rows[0].reasons[0]
    assert rows[0].current is None


@pytest.mark.parametrize("status", ["error", "invalid"])
def test_a_current_metric_that_failed_is_an_error_even_when_incompatible(status: str) -> None:
    rows = evaluate_metrics(
        result(metric(BASE)),
        result(metric(None, status=status, reason="it broke")),
        INCOMPATIBLE,
        policy(),
    )

    assert rows[0].verdict == "error"


@pytest.mark.parametrize("status", ["unsupported", "unavailable"])
def test_a_current_metric_that_is_absent_is_inconclusive(status: str) -> None:
    rows = evaluate_metrics(
        result(metric(BASE)),
        result(metric(None, status=status, reason="not here")),
        COMPATIBLE,
        policy(),
    )

    assert rows[0].verdict == "inconclusive"
    assert "current" in rows[0].reasons[0]
    assert "not here" in rows[0].reasons[0]


@pytest.mark.parametrize("status", ["error", "invalid", "unsupported", "unavailable"])
def test_a_baseline_metric_without_numbers_is_inconclusive(status: str) -> None:
    rows = evaluate_metrics(
        result(metric(None, status=status, reason="not then")),
        result(metric(BASE)),
        COMPATIBLE,
        policy(),
    )

    assert rows[0].verdict == "inconclusive"
    assert "baseline" in rows[0].reasons[0]
    assert rows[0].baseline is None
    assert rows[0].current is not None


def test_a_selected_metric_missing_from_one_side_is_inconclusive() -> None:
    both = result(metric(BASE), metric(BASE, name="second"))
    one = result(metric(BASE))

    missing_current = evaluate_metrics(both, one, COMPATIBLE, policy())
    missing_baseline = evaluate_metrics(one, both, COMPATIBLE, policy())

    assert missing_current[1].name == "second"
    assert missing_current[1].verdict == "inconclusive"
    assert "missing" in missing_current[1].reasons[0]
    assert "current" in missing_current[1].reasons[0]
    assert missing_baseline[1].verdict == "inconclusive"
    assert "baseline" in missing_baseline[1].reasons[0]


def test_text_in_a_gating_metric_cannot_be_judged() -> None:
    rows = evaluate_metrics(
        result(metric(["fast"] * 10)), result(metric(BASE)), COMPATIBLE, policy()
    )

    assert rows[0].verdict == "inconclusive"
    assert "text" in rows[0].reasons[0]


# --- rule 0: a run that failed -----------------------------------------------------------------


@pytest.mark.parametrize("status", ["failed", "interrupted"])
def test_numbers_from_a_run_that_did_not_succeed_are_not_compared(status: str) -> None:
    # A failed functional check leaves the metrics available: no other rule would catch this.
    rows = evaluate_metrics(
        result(metric(BASE)),
        result(metric([200.0] * 10), run_status=status),
        COMPATIBLE,
        policy(),
    )

    assert rows[0].verdict == "error"
    assert "current" in rows[0].reasons[0]
    assert status in rows[0].reasons[0]
    assert rows[0].abs_delta is None
    assert rows[0].rel_delta_ci95_pct is None


def test_rule_0_comes_before_rule_1() -> None:
    # A failed run normally has metrics that are not available.
    rows = evaluate_metrics(
        result(metric(BASE)),
        result(metric(None, status="unavailable", reason="no sample"), run_status="failed"),
        COMPATIBLE,
        policy(),
    )

    assert rows[0].verdict == "error"
    assert "failed" in rows[0].reasons[0]


def test_a_failed_run_with_no_cases_is_an_error_on_what_the_baseline_has() -> None:
    document = copy.deepcopy(SUCCESS)
    document["cases"] = []
    document["samples"] = []
    document["scenario"]["normalized"]["metrics"] = ["primary"]
    document["run"].update(
        status="failed", exit_code=4, error={"type": "BackendError", "message": "x", "hint": None}
    )

    rows = evaluate_metrics(
        result(metric(BASE)), Result.model_validate(document), COMPATIBLE, policy()
    )

    assert rows[0].verdict == "error"


def test_a_failed_run_with_nothing_that_gates_is_still_an_error() -> None:
    # A scenario that selects only `xdp_action`: every row would be `info`, and a failed
    # functional check would end in exit 5, or 0 with --allow-inconclusive.
    action = {"name": "action", "direction": "informational", "unit": "action"}

    rows = evaluate_metrics(
        result(metric(["XDP_DROP"] * 5, **action), selected=("action",)),
        result(metric(["XDP_PASS"] * 5, **action), selected=("action",), run_status="failed"),
        COMPATIBLE,
        policy(),
    )

    assert (rows[0].gating, rows[0].verdict) == (False, "error")
    assert overall_verdict(row.verdict for row in rows) == "error"


def test_a_baseline_that_did_not_succeed_is_an_error_too() -> None:
    rows = evaluate_metrics(
        result(metric(BASE), run_status="failed"), result(metric(BASE)), COMPATIBLE, policy()
    )

    assert rows[0].verdict == "error"
    assert "baseline" in rows[0].reasons[0]


# --- what does not gate ------------------------------------------------------------------------


def test_a_derived_metric_is_info_with_deltas_and_no_ci() -> None:
    derived = {"name": "rate", "direction": HIGHER, "derived": True, "unit": "Mpps"}

    rows = evaluate_metrics(
        result(metric(BASE, **derived)),
        result(metric([50.0] * 10, **derived)),
        COMPATIBLE,
        policy(),
    )

    row = rows[0]
    assert (row.verdict, row.gating) == ("info", False)
    assert row.abs_delta == -50.0
    assert row.rel_delta_pct == -50.0
    assert row.rel_delta_ci95_pct is None
    assert row.threshold is None
    assert "never gates" in row.reasons[0]


def test_an_informational_text_metric_is_info_without_numbers() -> None:
    action = {"name": "action", "direction": "informational", "unit": "action"}

    rows = evaluate_metrics(
        result(metric(["XDP_DROP"] * 5, **action)),
        result(metric(["XDP_PASS"] * 5, **action)),
        COMPATIBLE,
        policy(),
    )

    row = rows[0]
    assert (row.verdict, row.gating) == ("info", False)
    assert row.baseline is None
    assert row.current is None
    assert row.abs_delta is None


@pytest.mark.parametrize(
    "kind",
    [{"derived": True}, {"direction": "informational"}],
    ids=["derived", "informational"],
)
def test_selecting_a_metric_that_is_not_primary_does_not_make_it_gate(kind: dict[str, Any]) -> None:
    rows = evaluate_metrics(
        result(metric(BASE, **kind)), result(metric(WORSE[LOWER], **kind)), COMPATIBLE, policy()
    )

    assert (rows[0].verdict, rows[0].gating) == ("info", False)
    assert "never gates" in rows[0].reasons[0]
    assert "not selected" not in rows[0].reasons[0]
    assert "primary" not in rows[0].reasons[0]


def test_a_primary_metric_neither_scenario_selected_is_info() -> None:
    both = (metric(BASE), metric(BASE, name="other"))
    baseline = result(*both, selected=("primary",))
    current = result(*both, selected=("primary",))

    rows = evaluate_metrics(baseline, current, COMPATIBLE, policy())

    assert rows[1].name == "other"
    assert rows[1].verdict == "info"
    assert "not selected" in rows[1].reasons[0]


def test_dropping_a_metric_from_the_scenario_cannot_hide_it() -> None:
    # The baseline selected it. A pull request removes it from `metrics`, and it is still there.
    baseline = result(metric(BASE), metric(BASE, name="other"))
    current = result(metric(BASE), metric([900.0] * 10, name="other"), selected=("primary",))

    rows = evaluate_metrics(baseline, current, COMPATIBLE, policy())

    assert (rows[1].name, rows[1].verdict) == ("other", "regression")


def test_dropping_a_metric_entirely_is_inconclusive() -> None:
    baseline = result(metric(BASE), metric(BASE, name="other"))
    current = result(metric(BASE))

    rows = evaluate_metrics(baseline, current, COMPATIBLE, policy())

    assert (rows[1].name, rows[1].verdict) == ("other", "inconclusive")
    assert "missing on current" in rows[1].reasons[0]


# --- the two sides disagree about what a metric is ---------------------------------------------


def test_a_metric_marked_derived_on_one_side_still_gates_and_is_an_error() -> None:
    # A release that reclassifies a metric must not turn a regression into `info` and then `pass`.
    baseline = result(metric(BASE), metric(BASE, name="other"))
    current = result(
        metric([200.0] * 10, derived=True),
        metric(BASE, name="other"),
        selected=("primary", "other"),
    )

    rows = evaluate_metrics(baseline, current, COMPATIBLE, policy())

    assert (rows[0].verdict, rows[0].gating) == ("error", True)
    assert "derived" in rows[0].reasons[0]
    assert overall_verdict(row.verdict for row in rows) == "error"


def test_a_metric_marked_derived_on_the_baseline_side_too() -> None:
    baseline = result(metric(BASE, derived=True), selected=("primary",))
    current = result(metric(BASE))

    rows = evaluate_metrics(baseline, current, COMPATIBLE, policy())

    assert (rows[0].verdict, rows[0].gating) == ("error", True)


def test_a_metric_marked_informational_on_one_side_is_an_error() -> None:
    baseline = result(metric(BASE))
    current = result(metric([200.0] * 10, direction="informational"), selected=("primary",))

    rows = evaluate_metrics(baseline, current, COMPATIBLE, policy())

    assert (rows[0].verdict, rows[0].gating) == ("error", True)
    assert "direction" in rows[0].reasons[0]


@pytest.mark.parametrize(
    "change", [{"unit": "ms"}, {"direction": HIGHER}, {"derived": True}], ids=str
)
def test_rows_that_compare_what_must_not_be_compared_have_no_deltas(change: dict[str, Any]) -> None:
    current = result(metric(WORSE[LOWER], **change), selected=("primary",))

    row = evaluate_metrics(result(metric(BASE)), current, COMPATIBLE, policy())[0]

    assert row.verdict == "error"
    assert row.abs_delta is None
    assert row.rel_delta_pct is None
    assert row.rel_delta_ci95_pct is None


# --- thresholds --------------------------------------------------------------------------------


def test_a_threshold_for_the_metric_replaces_the_default() -> None:
    using = policy(
        regression_pct=50.0,
        per_metric={
            "primary": ThresholdPolicy(regression_pct=5.0, regression_abs=0.0, improvement_pct=None)
        },
    )

    row = decide(BASE, WORSE[LOWER], using=using)

    assert row.verdict == "regression"
    assert row.threshold is not None
    assert row.threshold.regression_pct == 5.0


def test_other_metrics_use_the_default() -> None:
    using = policy(
        per_metric={
            "second": ThresholdPolicy(regression_pct=99.0, regression_abs=0.0, improvement_pct=None)
        }
    )

    row = decide(BASE, WORSE[LOWER], using=using)

    assert row.threshold is not None
    assert row.threshold.regression_pct == 5.0


# --- what a row reports (FR-CMP-007) -----------------------------------------------------------


def test_a_row_reports_everything_the_requirement_asks_for() -> None:
    row = decide(BASE, WORSE[LOWER])

    assert (row.case, row.name, row.unit, row.direction, row.gating) == (
        "a",
        "primary",
        "ns",
        LOWER,
        True,
    )
    assert row.baseline is not None
    assert row.current is not None
    assert (row.baseline.n, row.baseline.median, row.baseline.cv_pct) == (10, 100.0, 0.0)
    assert (row.current.n, row.current.median) == (10, 110.0)
    assert row.abs_delta == 10.0
    assert row.rel_delta_pct == 10.0
    assert row.rel_delta_ci95_pct == [10.0, 10.0]
    assert row.threshold == policy().thresholds["default"]


@pytest.mark.parametrize(
    ("baseline", "current", "verdict"),
    [
        (BASE, BASE, "pass"),
        (BASE, WORSE[LOWER], "regression"),
        (NOISE, BASE, "inconclusive"),
        ([100.0] * 4, BASE, "inconclusive"),
        ([0.0] * 10, BASE, "inconclusive"),
    ],
)
def test_every_verdict_has_a_reason_and_the_numbers_stay_reported(
    baseline: list[float], current: list[float], verdict: str
) -> None:
    row = decide(baseline, current)

    assert row.verdict == verdict
    assert row.reasons
    assert row.abs_delta is not None
    assert row.baseline is not None


def test_a_cv_edited_in_the_file_decides_nothing() -> None:
    edited = metric(NOISE)
    edited["summary"]["cv_pct"] = 0.0

    rows = evaluate_metrics(result(metric(BASE)), result(edited), COMPATIBLE, policy())

    assert rows[0].verdict == "inconclusive"
    assert "noisy" in rows[0].reasons[0]


def test_a_summary_edited_in_the_file_decides_nothing() -> None:
    honest = metric(WORSE[LOWER])
    edited = copy.deepcopy(honest)
    edited["summary"].update(median=100.0, cv_pct=0.0)

    rows = evaluate_metrics(result(metric(BASE)), result(edited), COMPATIBLE, policy())

    assert rows[0].verdict == "regression"
    assert rows[0].current is not None
    assert rows[0].current.median == 110.0


def test_the_same_input_gives_the_same_rows_byte_for_byte() -> None:
    baseline = result(metric(NOISY_B))
    current = result(metric(NOISY_C))

    first = evaluate_metrics(baseline, current, COMPATIBLE, noisy_policy())
    second = evaluate_metrics(baseline, current, COMPATIBLE, noisy_policy())

    assert [row.to_json() for row in first] == [row.to_json() for row in second]


def test_the_bootstrap_settings_come_from_the_policy(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}

    def spy(baseline: list[float], current: list[float], **kwargs: Any) -> None:
        seen.update(kwargs)

    monkeypatch.setattr(regression, "relative_delta_interval", spy)
    using = policy().model_copy(
        update={"bootstrap": BootstrapPolicy(resamples=77, seed=5, confidence=0.95)}
    )

    decide(BASE, WORSE[LOWER], using=using)

    assert seen["resamples"] == 77
    assert seen["seed"] == 5


def test_rows_follow_the_current_order_and_a_case_on_one_side_comes_last() -> None:
    baseline = result(metric(BASE), case="old")
    current = result(metric(BASE), metric(BASE, name="second"), case="new")

    rows = evaluate_metrics(baseline, current, COMPATIBLE, policy())

    assert [(row.case, row.name) for row in rows] == [
        ("new", "primary"),
        ("new", "second"),
        ("old", "primary"),
    ]
    assert all(row.verdict == "inconclusive" for row in rows)


# --- the overall verdict and the exit code -----------------------------------------------------


@pytest.mark.parametrize(
    ("verdicts", "overall"),
    [
        (["pass"], "pass"),
        (["improvement"], "improvement"),
        (["pass", "improvement"], "improvement"),
        (["improvement", "inconclusive"], "inconclusive"),
        (["inconclusive", "regression", "pass"], "regression"),
        (["regression", "error"], "error"),
        (["error", "regression", "inconclusive", "improvement", "pass"], "error"),
        (["pass", "info"], "pass"),
        (["info", "info"], "inconclusive"),
        ([], "inconclusive"),
    ],
)
def test_overall_verdict_precedence(verdicts: list[Any], overall: str) -> None:
    assert overall_verdict(verdicts) == overall


@pytest.mark.parametrize(
    ("verdict", "allow", "code"),
    [
        ("pass", False, ExitCode.OK),
        ("improvement", False, ExitCode.OK),
        ("regression", False, ExitCode.REGRESSION),
        ("regression", True, ExitCode.REGRESSION),
        ("inconclusive", False, ExitCode.INCONCLUSIVE),
        ("inconclusive", True, ExitCode.OK),
        ("error", False, ExitCode.BACKEND_FAILURE),
        ("error", True, ExitCode.BACKEND_FAILURE),
    ],
)
def test_exit_codes(verdict: Any, allow: bool, code: ExitCode) -> None:
    assert exit_code_of(verdict, allow_inconclusive=allow, judged=True) == code


def test_having_judged_nothing_stays_exit_5_even_when_inconclusive_is_allowed() -> None:
    assert exit_code_of("inconclusive", allow_inconclusive=True, judged=False) == 5


def comparison_document(**changes: Any) -> dict[str, Any]:
    document = json.loads((RESULTS / "comparison-v1.json").read_text(encoding="utf-8"))
    document.update(changes)
    return document


def test_a_comparison_whose_verdict_does_not_follow_its_metrics_is_refused() -> None:
    with pytest.raises(ValidationError, match="follow"):
        Comparison.model_validate(comparison_document(verdict="pass", exit_code=0))


def test_a_comparison_whose_exit_code_does_not_follow_its_verdict_is_refused() -> None:
    with pytest.raises(ValidationError, match="exit code"):
        Comparison.model_validate(comparison_document(exit_code=0))


def test_a_row_that_does_not_gate_cannot_have_a_verdict_that_gates() -> None:
    document = comparison_document(verdict="pass", exit_code=0)
    for row in document["metrics"]:
        row.update(gating=False, verdict="pass")

    with pytest.raises(ValidationError, match="gat"):
        Comparison.model_validate(document)


def test_a_gating_row_cannot_be_info() -> None:
    document = comparison_document()
    document["metrics"][1].update(gating=True, verdict="info")

    with pytest.raises(ValidationError, match="gat"):
        Comparison.model_validate(document)


def test_a_comparison_with_no_gating_metric_cannot_pass() -> None:
    document = comparison_document(verdict="pass", exit_code=0)
    document["metrics"] = [row for row in document["metrics"] if row["verdict"] == "info"]

    with pytest.raises(ValidationError, match="follow"):
        Comparison.model_validate(document)


def test_rows_fit_a_comparison_document() -> None:
    document = comparison_document()
    rows = evaluate_metrics(
        result(metric(BASE)), result(metric(WORSE[LOWER])), COMPATIBLE, policy()
    )
    document["metrics"] = [json.loads(row.to_json()) for row in rows]

    assert Comparison.model_validate(document).verdict == "regression"
