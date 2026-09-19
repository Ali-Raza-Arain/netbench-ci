# Covers: NFR-REP-006, FR-RUN-006
"""Per-metric summaries (BENCHMARK_METHODOLOGY § 4.1).

Expected values are worked out by hand from the definitions, never computed with ``statistics``.
"""

import json
import math
import random
from dataclasses import asdict
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from netbench_ci.results.models import MetricSummary, ResultWarning
from netbench_ci.stats import Summary, summarize, summary_warnings

RESULTS = Path(__file__).parents[1] / "fixtures" / "results"
TOLERANCE = 1e-9


def assert_summary(summary: Summary, **expected: Any) -> None:
    for name, value in expected.items():
        actual = getattr(summary, name)
        if isinstance(value, float):
            assert actual == pytest.approx(value, abs=TOLERANCE), name
        else:
            assert actual == value, name


def test_a_single_value() -> None:
    assert_summary(
        summarize([42.0]),
        n=1,
        median=42.0,
        mean=42.0,
        stdev=0.0,
        min=42.0,
        max=42.0,
        q1=42.0,
        q3=42.0,
        iqr=0.0,
        mad=0.0,
        cv_pct=0.0,
        outliers=[],
    )


def test_two_values() -> None:
    assert_summary(
        summarize([10.0, 20.0]),
        n=2,
        median=15.0,
        mean=15.0,
        stdev=math.sqrt(50),
        min=10.0,
        max=20.0,
        q1=12.5,
        q3=17.5,
        iqr=5.0,
        mad=5.0,
        cv_pct=math.sqrt(50) / 15 * 100,
        outliers=[],
    )


def test_all_values_equal() -> None:
    assert_summary(
        summarize([18.0] * 10),
        n=10,
        median=18.0,
        mean=18.0,
        stdev=0.0,
        min=18.0,
        max=18.0,
        q1=18.0,
        q3=18.0,
        iqr=0.0,
        mad=0.0,
        cv_pct=0.0,
        outliers=[],
    )


@pytest.mark.parametrize("value", [0.1, 18.3, 1234.567, 1e-7, 3.3333333333333335])
@pytest.mark.parametrize("count", [2, 3, 5, 6, 7, 10, 11, 30])
def test_equal_values_that_do_not_fit_binary_exactly_are_not_outliers(
    value: float, count: int
) -> None:
    summary = summarize([value] * count)

    assert summary.q1 == value
    assert summary.q3 == value
    assert summary.iqr == 0.0
    assert summary.stdev == 0.0
    assert summary.outliers == []


def test_a_dataset_with_one_spike() -> None:
    # Sorted: q1 at position 2.25, q3 at 6.75. Fences 12.25 - 6.75 and 16.75 + 6.75.
    # Sum of squares 11824, n * mean^2 = 5107.6, so the variance is 6716.4 / 9.
    stdev = math.sqrt(6716.4 / 9)

    assert_summary(
        summarize([10.0, 11.0, 12.0, 13.0, 14.0, 15.0, 16.0, 17.0, 18.0, 100.0]),
        n=10,
        median=14.5,
        mean=22.6,
        stdev=stdev,
        min=10.0,
        max=100.0,
        q1=12.25,
        q3=16.75,
        iqr=4.5,
        mad=2.5,
        cv_pct=stdev / 22.6 * 100,
        outliers=[9],
    )


def test_outliers_on_both_sides_are_indices_into_the_original_order() -> None:
    values = [100.0, 13.0, 12.0, 14.0, -50.0, 15.0, 11.0, 16.0, 200.0]

    summary = summarize(values)

    # Sorted: -50 11 12 13 14 15 16 100 200. Fences 12 - 6 and 16 + 6.
    # The spread keeps the outliers: without them the MAD would be 1.5 and the mean 13.5.
    assert_summary(
        summary,
        median=14.0,
        mean=331 / 9,
        min=-50.0,
        max=200.0,
        q1=12.0,
        q3=16.0,
        iqr=4.0,
        mad=2.0,
        outliers=[0, 4, 8],
    )
    assert values == [100.0, 13.0, 12.0, 14.0, -50.0, 15.0, 11.0, 16.0, 200.0]  # input untouched


def test_outliers_are_reported_and_still_counted() -> None:
    # NFR-REP-006: never silently removed.
    summary = summarize([10.0, 10.0, 10.0, 10.0, 1000.0])

    assert summary.outliers == [4]
    assert summary.n == 5
    assert summary.max == 1000.0
    assert summary.mean == pytest.approx(208.0, abs=TOLERANCE)


@pytest.mark.parametrize(
    ("values", "outliers"),
    [
        # q1 = 2, q3 = 4, iqr = 2: the fences are exactly -1 and 7.
        ([1.0, 2.0, 3.0, 4.0, 7.0], []),
        ([1.0, 2.0, 3.0, 4.0, 7.5], [4]),
        ([-1.0, 2.0, 3.0, 4.0, 5.0], []),
        ([-1.5, 2.0, 3.0, 4.0, 5.0], [0]),
    ],
)
def test_a_value_exactly_on_the_fence_is_not_an_outlier(
    values: list[float], outliers: list[int]
) -> None:
    assert summarize(values).outliers == outliers


def test_mean_zero_has_no_cv_and_a_warning() -> None:
    summary = summarize([-1.0, 0.0, 1.0])

    assert_summary(
        summary,
        n=3,
        median=0.0,
        mean=0.0,
        stdev=1.0,
        min=-1.0,
        max=1.0,
        q1=-0.5,
        q3=0.5,
        iqr=1.0,
        mad=1.0,
        cv_pct=None,
        outliers=[],
    )
    warnings = summary_warnings(summary)
    assert [warning.code for warning in warnings] == ["cv_undefined"]
    assert "mean is 0" in warnings[0].message


def test_it_is_the_mean_that_decides_the_cv_not_the_median() -> None:
    # Mean 0, median not 0: sorted -1 -1 0 2, variance 6 / 3.
    assert_summary(
        summarize([-1.0, 0.0, 2.0, -1.0]),
        median=-0.5,
        mean=0.0,
        stdev=math.sqrt(2),
        q1=-1.0,
        q3=0.5,
        iqr=1.5,
        mad=0.5,
        cv_pct=None,
        outliers=[],
    )
    # Median 0, mean not 0: variance (4 * 1 + 16) / 4.
    summary = summarize([0.0, 0.0, 0.0, 0.0, 5.0])
    assert_summary(
        summary,
        median=0.0,
        mean=1.0,
        stdev=math.sqrt(5),
        q1=0.0,
        q3=0.0,
        iqr=0.0,
        mad=0.0,
        cv_pct=math.sqrt(5) * 100,
        outliers=[4],
    )
    assert summary_warnings(summary) == []


def test_all_zeros_do_not_crash_and_have_no_cv() -> None:
    # A drop counter is often all zeros. 0 / 0 must not be reported as "no noise".
    summary = summarize([0.0, 0.0, 0.0, 0.0])

    assert summary.cv_pct is None
    assert summary.stdev == 0.0
    assert summary.outliers == []
    assert summary_warnings(summary)


@pytest.mark.parametrize("values", [[1.0, 2.0, 3.0], [18.0] * 10, [42.0]])
def test_a_normal_summary_has_no_warnings_even_with_a_cv_of_0(values: list[float]) -> None:
    assert summary_warnings(summarize(values)) == []


def test_a_negative_mean_gives_a_positive_cv_so_the_noise_gate_still_works() -> None:
    assert_summary(summarize([-10.0, -20.0, -30.0]), mean=-20.0, stdev=10.0, cv_pct=50.0)


def test_quantized_integer_ns_like_the_kernel_reports() -> None:
    # Sorted: eight 18s, two 19s. Position 2.25 and 6.75 both fall among the 18s.
    summary = summarize([18, 18, 19, 18, 18, 18, 19, 18, 18, 18])

    # Sum of squared deviations from 18.2: 8 * 0.04 + 2 * 0.64 = 1.6, so the variance is 1.6 / 9.
    assert_summary(
        summary,
        median=18.0,
        mean=18.2,
        stdev=math.sqrt(1.6 / 9),
        q1=18.0,
        q3=18.0,
        iqr=0.0,
        mad=0.0,
        cv_pct=math.sqrt(1.6 / 9) / 18.2 * 100,
        outliers=[2, 6],  # IQR 0: the method flags any step. Reported, never removed.
    )


def test_integers_come_out_as_floats() -> None:
    summary = summarize([5])

    for name in ("median", "mean", "stdev", "min", "max", "q1", "q3", "iqr", "mad", "cv_pct"):
        assert type(getattr(summary, name)) is float, name


@pytest.mark.parametrize(
    "values",
    [[], [math.nan], [1.0, math.inf], [-math.inf, 1.0], [1.0, math.nan, 3.0]],
)
def test_empty_or_non_finite_input_is_refused_not_averaged(values: list[float]) -> None:
    with pytest.raises(ValueError, match="cannot summarize"):
        summarize(values)


def test_text_is_refused_not_converted() -> None:
    with pytest.raises(TypeError):
        summarize(["12"])  # type: ignore[list-item]


@pytest.mark.parametrize(
    "values",
    [[42.0], [5], [10.0, 20.0], [-1.0, 0.0, 1.0], [18.0] * 10, [10.0, 10.0, 10.0, 1000.0]],
)
def test_a_summary_fills_the_result_document(values: list[float]) -> None:
    model = MetricSummary(**asdict(summarize(values)))

    assert MetricSummary.model_validate_json(model.to_json()) == model


def test_the_result_document_refuses_a_negative_cv() -> None:
    # A hand-edited baseline must not slip past the noise gate (§ 4.2 rule 4).
    fields = {**asdict(summarize([1.0, 2.0, 3.0])), "cv_pct": -50.0}

    with pytest.raises(ValidationError, match="cv_pct"):
        MetricSummary(**fields)


def test_a_warning_fills_the_result_document() -> None:
    warning = summary_warnings(summarize([0.0, 0.0]))[0]

    assert ResultWarning(**asdict(warning)).code == "cv_undefined"


def test_the_summaries_in_the_result_fixture_match() -> None:
    # The generator writes the definitions out separately, so this catches the two drifting apart.
    document = json.loads((RESULTS / "result-v1-success.json").read_text(encoding="utf-8"))
    checked = 0
    for case in document["cases"]:
        for metric in case["metrics"]:
            if metric["summary"] is not None:
                assert_summary(summarize(metric["values"]), **metric["summary"])
                checked += 1

    assert checked > 0


def test_invariants_hold_on_random_data() -> None:
    rng = random.Random(20261102)  # noqa: S311  (seeded test data, not security)
    for _ in range(300):
        count = rng.randint(1, 40)
        scale = 10 ** rng.randint(-3, 6)
        values = [rng.uniform(-1, 2) * scale for _ in range(count)]

        summary = summarize(values)

        assert summary.n == count
        assert summary.min - TOLERANCE * scale <= summary.q1 <= summary.median + TOLERANCE * scale
        assert summary.median - TOLERANCE * scale <= summary.q3 <= summary.max + TOLERANCE * scale
        assert min(summary.stdev, summary.iqr, summary.mad) >= 0
        assert summary.cv_pct is None or summary.cv_pct >= 0
        assert all(0 <= index < count for index in summary.outliers)

        shuffled = values[:]
        rng.shuffle(shuffled)
        again = summarize(shuffled)
        assert again.median == pytest.approx(summary.median, rel=1e-12, abs=1e-12)
        assert again.q1 == pytest.approx(summary.q1, rel=1e-12, abs=1e-12)
        assert len(again.outliers) == len(summary.outliers)
