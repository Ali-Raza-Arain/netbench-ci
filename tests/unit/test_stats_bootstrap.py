# Covers: FR-CMP-010, NFR-PERF-002
"""The bootstrap interval of the relative median difference (BENCHMARK_METHODOLOGY § 4.3)."""

import math
import random
import statistics
import time
from collections.abc import Callable

import pytest

from netbench_ci.stats import (
    BOOTSTRAP_CONFIDENCE,
    BOOTSTRAP_RESAMPLES,
    BOOTSTRAP_SEED,
    _resampled_median,
    relative_delta_interval,
    summarize,
    within_load_spread,
)

BASE = [18.0, 18.0, 19.0, 18.0, 18.0, 18.0, 17.0, 18.0, 18.0, 18.0]
SLOWER = [20.0, 20.0, 21.0, 20.0, 19.0, 20.0, 20.0, 21.0, 20.0, 20.0]
SMOOTH_B = [101.3, 98.7, 103.1, 99.2, 100.4, 97.8, 102.6, 100.9, 96.5, 104.2, 99.9, 101.7]
SMOOTH_C = [104.8, 101.2, 99.6, 107.3, 103.5, 105.1, 100.7, 102.4, 106.6, 98.9, 103.9]


def test_the_documented_settings() -> None:
    assert BOOTSTRAP_RESAMPLES == 2000
    assert BOOTSTRAP_SEED == 20261030
    assert BOOTSTRAP_CONFIDENCE == 0.95


# --- what the interval means -------------------------------------------------------------------


def test_identical_constant_sides_give_exactly_zero() -> None:
    assert relative_delta_interval([18.0] * 10, [18.0] * 10) == (0.0, 0.0)


@pytest.mark.parametrize(
    ("baseline", "current", "expected"),
    [
        ([100.0] * 10, [110.0] * 10, 10.0),
        ([100.0] * 10, [90.0] * 10, -10.0),
        ([100.0], [110.0], 10.0),
        ([100.0] * 3, [110.0] * 7, 10.0),
    ],
)
def test_a_clean_change_gives_exactly_that_change(
    baseline: list[float], current: list[float], expected: float
) -> None:
    assert relative_delta_interval(baseline, current) == (expected, expected)


def test_a_slower_current_lies_above_zero_and_a_faster_one_below() -> None:
    above = relative_delta_interval(BASE, SLOWER)
    below = relative_delta_interval(SLOWER, BASE)

    assert above is not None
    assert below is not None
    assert 0 < above[0] <= above[1]
    assert below[0] <= below[1] < 0


def test_a_negative_baseline_keeps_the_sign_of_the_change() -> None:
    # § 4.2: Δ% divides by |median(b)|. Current is higher here, so Δ% must be positive.
    assert relative_delta_interval([-20.0] * 5, [-10.0] * 5) == (50.0, 50.0)


def test_more_noise_gives_a_wider_interval() -> None:
    rng = random.Random(1)
    quiet_b = [rng.gauss(100, 1) for _ in range(30)]
    quiet_c = [rng.gauss(100, 1) for _ in range(30)]
    noisy_b = [rng.gauss(100, 20) for _ in range(30)]
    noisy_c = [rng.gauss(100, 20) for _ in range(30)]

    quiet = relative_delta_interval(quiet_b, quiet_c)
    noisy = relative_delta_interval(noisy_b, noisy_c)

    assert quiet is not None
    assert noisy is not None
    assert noisy[1] - noisy[0] > 5 * (quiet[1] - quiet[0])


def test_the_interval_is_not_grossly_wrong_about_how_often_it_holds_the_truth() -> None:
    # A smoke test: 200 trials cannot tell 95 % from 90 %. The T3.1 note has the measured coverage.
    rng = random.Random(2)
    true_delta = 10.0
    held = 0
    trials = 200
    for _ in range(trials):
        baseline = [rng.gauss(100, 5) for _ in range(31)]
        current = [rng.gauss(110, 5) for _ in range(31)]
        interval = relative_delta_interval(baseline, current, resamples=400)
        assert interval is not None
        held += interval[0] <= true_delta <= interval[1]

    assert 0.88 <= held / trials <= 0.995


# --- determinism (FR-CMP-010) ------------------------------------------------------------------


def test_the_same_input_gives_an_identical_interval() -> None:
    assert relative_delta_interval(BASE, SLOWER) == relative_delta_interval(BASE, SLOWER)


def test_only_the_values_count_not_their_order() -> None:
    rng = random.Random(3)
    shuffled_base = SMOOTH_B[:]
    shuffled_current = SMOOTH_C[:]
    rng.shuffle(shuffled_base)
    rng.shuffle(shuffled_current)

    assert relative_delta_interval(shuffled_base, shuffled_current) == relative_delta_interval(
        SMOOTH_B, SMOOTH_C
    )


def test_the_global_random_state_is_neither_used_nor_touched() -> None:
    saved = random.getstate()
    try:
        random.seed(1)
        before = random.getstate()
        first = relative_delta_interval(SMOOTH_B, SMOOTH_C)
        assert random.getstate() == before

        random.seed(2)
        assert relative_delta_interval(SMOOTH_B, SMOOTH_C) == first
    finally:
        random.setstate(saved)


def test_the_input_lists_are_not_changed() -> None:
    baseline = [3.0, 1.0, 2.0]
    current = [6.0, 4.0, 5.0]

    relative_delta_interval(baseline, current)

    assert baseline == [3.0, 1.0, 2.0]
    assert current == [6.0, 4.0, 5.0]


def test_another_seed_gives_another_interval() -> None:
    first = relative_delta_interval(SMOOTH_B, SMOOTH_C)

    assert relative_delta_interval(SMOOTH_B, SMOOTH_C, seed=1) != first


# Pinned on Python 3.11, 3.12 and 3.13: the T3.1 note has the runs. If these change on a new Python,
# stored verdicts could change too, so this test is what catches it.
PINNED = [
    (BASE, SLOWER, (11.11111111111111, 13.88888888888889)),
    (SLOWER, BASE, (-12.195121951219512, -10.0)),
    (SMOOTH_B, SMOOTH_C, (-0.4916420845624385, 5.341766958948857)),
]


@pytest.mark.parametrize(("baseline", "current", "expected"), PINNED)
def test_pinned_numbers_never_change(
    baseline: list[float], current: list[float], expected: tuple[float, float]
) -> None:
    assert relative_delta_interval(baseline, current) == expected


def by_hand(baseline: list[float], current: list[float], resamples: int) -> tuple[float, float]:
    """§ 4.3 written out differently: explicit median, explicit exclusive quantile."""
    draw = random.Random(BOOTSTRAP_SEED).random

    def median(values: list[float]) -> float:
        ordered = sorted(values)
        middle = len(ordered) // 2
        if len(ordered) % 2:
            return ordered[middle]
        return (ordered[middle - 1] + ordered[middle]) / 2

    def resampled(values: list[float]) -> list[float]:
        ordered = sorted(values)
        picked = []
        for _ in ordered:
            picked.append(ordered[math.floor(draw() * len(ordered))])
        return picked

    deltas = []
    for _ in range(resamples):
        b_star = median(resampled(baseline))
        c_star = median(resampled(current))
        if b_star != 0:
            deltas.append((c_star - b_star) * 100 / abs(b_star))
    deltas.sort()

    def cut(index: int) -> float:
        position = index * (len(deltas) + 1) / 40
        whole = max(1, min(math.floor(position), len(deltas) - 1))
        return deltas[whole - 1] + (position - whole) * (deltas[whole] - deltas[whole - 1])

    return cut(1), cut(39)


@pytest.mark.parametrize(
    ("baseline", "current"),
    [
        (BASE, SLOWER),
        (SLOWER, BASE),
        (SMOOTH_B, SMOOTH_C),
        ([10.0, 12.0, 11.0], [13.0, 12.0, 14.0, 15.0, 13.0, 12.0, 16.0]),
        ([1.0, 3.0], [4.0, 9.0]),
        ([7.0], [1.0, 2.0]),
        ([0.0, 1.0, 1.0, 1.0, 1.0, 1.0, 1.0], [1.0, 2.0, 2.0, 2.0, 3.0]),
        ([-5.0, -6.0, -7.0, -5.0], [-4.0, -3.0, -5.0, -4.0]),
    ],
)
def test_a_second_implementation_agrees(baseline: list[float], current: list[float]) -> None:
    interval = relative_delta_interval(baseline, current)

    assert interval is not None
    expected = by_hand(baseline, current, BOOTSTRAP_RESAMPLES)
    assert interval[0] == pytest.approx(expected[0], abs=1e-9)
    assert interval[1] == pytest.approx(expected[1], abs=1e-9)


def test_it_is_what_statistics_quantiles_gives_on_the_resampled_differences() -> None:
    # Pins the documented method: exclusive, n=40, indices 0 and 38.
    # The BASE data would not do: its bounds fall between equal values, where all methods agree.
    draw = random.Random(BOOTSTRAP_SEED).random
    baseline = sorted(SMOOTH_B)
    current = sorted(SMOOTH_C)
    deltas = []
    for _ in range(BOOTSTRAP_RESAMPLES):
        b_star = statistics.median([baseline[int(draw() * len(baseline))] for _ in baseline])
        c_star = statistics.median([current[int(draw() * len(current))] for _ in current])
        deltas.append((c_star - b_star) * 100 / abs(b_star))
    cuts = statistics.quantiles(deltas, n=40, method="exclusive")

    assert relative_delta_interval(SMOOTH_B, SMOOTH_C) == (cuts[0], cuts[38])


@pytest.mark.parametrize("size", range(1, 21))
@pytest.mark.parametrize(
    "make",
    [
        lambda i: float(i),
        lambda i: float(i % 3),
        lambda i: float(i) - 10.0,
        lambda i: 0.1 * i,
    ],
    ids=["distinct", "duplicates", "negatives", "fractions"],
)
def test_sorting_the_draws_gives_exactly_the_median_of_the_drawn_values(
    size: int, make: Callable[[int], float]
) -> None:
    data = sorted(make(index) for index in range(size))
    fast = random.Random(5).random
    plain = random.Random(5).random

    for _ in range(50):
        drawn = [data[int(plain() * size)] for _ in range(size)]

        assert _resampled_median(data, fast) == statistics.median(drawn)


# --- when there is no interval -----------------------------------------------------------------


def test_a_baseline_of_zeros_has_no_interval() -> None:
    assert relative_delta_interval([0.0] * 5, [1.0] * 5) is None


def test_a_few_skipped_resamples_are_left_out_not_counted_as_zero() -> None:
    # About 1 % of the baseline medians are 0. All the others are 1, so the change is +100 %.
    interval = relative_delta_interval([0.0] + [1.0] * 6, [2.0] * 7)

    assert interval == (100.0, 100.0)


def test_too_many_skipped_resamples_mean_no_interval() -> None:
    # The median is 10, yet about 32 % of the resamples have a baseline median of 0. Those are all
    # on one side, so what is left would look certain: (-50, -50). More than 2.5 % skipped is more
    # than the tail the interval leaves out, so it could no longer claim 95 %.
    assert relative_delta_interval([0.0, 0.0, 10.0, 10.0, 10.0], [5.0] * 5) is None
    assert relative_delta_interval([0.0, 10.0, 10.0, 10.0, 10.0], [5.0] * 5) is None
    # About 3 %: this one holds the limit at 2.5 %, not somewhere higher.
    assert relative_delta_interval([0.0, 0.0] + [10.0] * 7, [5.0] * 9) is None


def test_a_baseline_median_of_zero_has_no_interval_since_the_change_is_undefined() -> None:
    # § 4.2: Δ% is undefined here, so an interval of it must not appear beside a null change.
    assert relative_delta_interval([0.0, 0.0, 0.0, 0.0, 1.0], [2.0] * 5) is None
    # About 2 % of these 1001 resampled medians are 0: few enough to pass the rule above.
    wide = [float(value) for value in range(-500, 501)]
    assert relative_delta_interval(wide, [2.0] * 1001, resamples=200) is None


@pytest.mark.parametrize(("resamples", "has_interval"), [(1, False), (38, False), (39, True)])
def test_fewer_than_39_resamples_cannot_reach_the_2_5_percent_cut(
    resamples: int, has_interval: bool
) -> None:
    # Below 39 the cut points fall outside the data and quantiles would extrapolate.
    interval = relative_delta_interval(SMOOTH_B, SMOOTH_C, resamples=resamples)

    assert (interval is not None) is has_interval


@pytest.mark.parametrize(
    ("baseline", "current"),
    [([1e-300] * 5, [1e300] * 5), ([1e308] * 2, [1e308] * 2), ([1.0] * 5, [1e305] * 5)],
    ids=["overflow to infinity", "overflow to nan", "only the cut points overflow"],
)
def test_numbers_too_extreme_to_compare_have_no_interval(
    baseline: list[float], current: list[float]
) -> None:
    assert relative_delta_interval(baseline, current) is None


def test_a_current_of_zeros_is_a_change_of_minus_100_percent() -> None:
    # A collapse to zero must be seen as one (§ 4.2 rule 4).
    assert relative_delta_interval([100.0] * 5, [0.0] * 5) == (-100.0, -100.0)


# --- bad input ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("baseline", "current"),
    [
        ([], [1.0]),
        ([1.0], []),
        ([math.nan], [1.0]),
        ([1.0], [math.inf]),
        ([-math.inf, 1.0], [1.0]),
    ],
)
def test_empty_or_non_finite_input_is_refused(baseline: list[float], current: list[float]) -> None:
    with pytest.raises(ValueError, match="cannot summarize"):
        relative_delta_interval(baseline, current)


def test_a_few_resamples_that_overflow_mean_no_interval() -> None:
    # Under 2.5 % of the resamples overflow, too few to reach the cut points, which would look
    # fine. NaN also breaks sorting, so they could even be wrong.
    assert relative_delta_interval([1e308, 1e308] + [1.0] * 10, [1.0] * 12) is None


def test_a_number_too_large_for_a_float_is_refused() -> None:
    with pytest.raises(ValueError, match="cannot summarize"):
        relative_delta_interval([10**400], [1.0])


def test_text_is_refused() -> None:
    with pytest.raises(TypeError):
        relative_delta_interval(["1"], [1.0])  # type: ignore[list-item]


@pytest.mark.parametrize("resamples", [0, -1])
def test_resamples_must_be_positive(resamples: int) -> None:
    with pytest.raises(ValueError, match="resamples"):
        relative_delta_interval(BASE, SLOWER, resamples=resamples)


# --- speed (NFR-PERF-002) ----------------------------------------------------------------------


def test_the_largest_supported_input_takes_seconds_not_minutes() -> None:
    # A soft guard: the 2 s budget itself was measured in T3.1, on an idle machine.
    rng = random.Random(4)
    baseline = [rng.gauss(100, 5) for _ in range(1000)]
    current = [rng.gauss(101, 5) for _ in range(1000)]
    started = time.monotonic()

    relative_delta_interval(baseline, current)

    assert time.monotonic() - started < 10


# --- loads: the two-stage draw (ADR-0011) ------------------------------------------------------
# Covers: FR-CMP-010

LOADED_B = [100.2, 100.0, 99.8, 96.1, 96.3, 96.0, 103.9, 104.2, 104.0, 98.1, 97.9]
LOADED_B_LOADS = [0, 0, 0, 1, 1, 1, 2, 2, 2, 3, 3]
LOADED_C = [105.8, 106.1, 101.0, 100.8, 95.2, 94.9, 104.1, 103.8, 102.9, 103.2]
LOADED_C_LOADS = [0, 0, 1, 1, 2, 2, 3, 3, 4, 4]


@pytest.mark.parametrize(("baseline", "current", "expected"), PINNED)
def test_a_single_load_gives_the_pinned_numbers(
    baseline: list[float], current: list[float], expected: tuple[float, float]
) -> None:
    # Whatever its number: one load draws no load, so single-load results keep their verdicts.
    interval = relative_delta_interval(
        baseline, current, baseline_loads=[3] * len(baseline), current_loads=[0] * len(current)
    )

    assert interval == expected


def test_one_side_by_load_leaves_a_single_load_side_as_it_was() -> None:
    # Only the side with loads changes its draws; the interval still moves, as it should.
    mixed = relative_delta_interval(LOADED_B, LOADED_C, baseline_loads=LOADED_B_LOADS)
    both = relative_delta_interval(
        LOADED_B, LOADED_C, baseline_loads=LOADED_B_LOADS, current_loads=LOADED_C_LOADS
    )

    assert mixed is not None
    assert both is not None
    assert mixed != both


def test_the_load_numbers_and_the_order_of_the_values_do_not_count() -> None:
    expected = relative_delta_interval(
        LOADED_B, LOADED_C, baseline_loads=LOADED_B_LOADS, current_loads=LOADED_C_LOADS
    )
    pairs = list(zip(LOADED_B, (7 - load for load in LOADED_B_LOADS), strict=True))
    random.Random(6).shuffle(pairs)

    assert (
        relative_delta_interval(
            [value for value, _ in pairs],
            LOADED_C,
            baseline_loads=[load for _, load in pairs],
            current_loads=[load * 10 for load in LOADED_C_LOADS],
        )
        == expected
    )


def test_offsets_between_loads_widen_the_interval() -> None:
    # The same values: as one load they look like 20 independent samples, by load like 5 loads.
    plain = relative_delta_interval(LOADED_B, LOADED_C)
    by_load = relative_delta_interval(
        LOADED_B, LOADED_C, baseline_loads=LOADED_B_LOADS, current_loads=LOADED_C_LOADS
    )

    assert plain is not None
    assert by_load is not None
    assert by_load[0] < plain[0]
    assert by_load[1] > plain[1]


def test_loads_that_do_not_match_the_values_are_a_bug_in_the_caller() -> None:
    with pytest.raises(ValueError, match="2 loads do not match 3 values"):
        relative_delta_interval([1.0, 2.0, 3.0], [1.0], baseline_loads=[0, 1])
    with pytest.raises(ValueError, match="2 loads do not match 1 values"):
        relative_delta_interval([1.0], [1.0], current_loads=[0, 1])


def two_stage_by_hand(
    baseline: list[float], baseline_loads: list[int], current: list[float], current_loads: list[int]
) -> tuple[float, float]:
    """§ 4.3 with loads, written out differently: dicts, explicit loops, statistics.median."""
    draw = random.Random(BOOTSTRAP_SEED).random

    def groups(values: list[float], loads: list[int]) -> list[list[float]]:
        found: dict[int, list[float]] = {}
        for value, load in zip(values, loads, strict=True):
            found.setdefault(load, []).append(value)
        return sorted(sorted(group) for group in found.values())

    def resampled_median(side: list[list[float]]) -> float:
        if len(side) == 1:
            only = side[0]
            return statistics.median([only[math.floor(draw() * len(only))] for _ in only])
        picked = []
        for _ in side:
            picked.append(side[math.floor(draw() * len(side))])
        drawn = []
        for group in picked:
            for _ in group:
                drawn.append(group[math.floor(draw() * len(group))])
        return statistics.median(drawn)

    b_side = groups(baseline, baseline_loads)
    c_side = groups(current, current_loads)
    deltas = []
    for _ in range(BOOTSTRAP_RESAMPLES):
        b_star = resampled_median(b_side)
        c_star = resampled_median(c_side)
        deltas.append((c_star - b_star) * 100 / abs(b_star))
    cuts = statistics.quantiles(deltas, n=40, method="exclusive")
    return cuts[0], cuts[38]


@pytest.mark.parametrize(
    ("baseline", "baseline_loads", "current", "current_loads"),
    [
        (LOADED_B, LOADED_B_LOADS, LOADED_C, LOADED_C_LOADS),
        (LOADED_B, LOADED_B_LOADS, SMOOTH_C, [0] * len(SMOOTH_C)),
        (BASE, [0, 0, 0, 0, 0, 1, 1, 1, 1, 1], SLOWER, [0, 1] * 5),
        ([10.0, 12.0, 11.0], [0, 1, 2], [13.0, 12.0, 14.0], [5, 5, 6]),
    ],
)
def test_a_second_implementation_of_the_two_stage_draw_agrees(
    baseline: list[float], baseline_loads: list[int], current: list[float], current_loads: list[int]
) -> None:
    interval = relative_delta_interval(
        baseline, current, baseline_loads=baseline_loads, current_loads=current_loads
    )

    assert interval is not None
    expected = two_stage_by_hand(baseline, baseline_loads, current, current_loads)
    assert interval[0] == pytest.approx(expected[0], abs=1e-9)
    assert interval[1] == pytest.approx(expected[1], abs=1e-9)


# Pinned like PINNED above: a change here can change stored verdicts.
PINNED_TWO_STAGE = (-4.799999999999997, 8.069458631256374)


def test_pinned_two_stage_numbers_never_change() -> None:
    interval = relative_delta_interval(
        LOADED_B, LOADED_C, baseline_loads=LOADED_B_LOADS, current_loads=LOADED_C_LOADS
    )

    assert interval == PINNED_TWO_STAGE


def test_the_largest_supported_input_by_load_takes_seconds_not_minutes() -> None:
    # NFR-PERF-002 with the default 5 loads per side; T3.9 has the measured time.
    rng = random.Random(4)
    baseline = [rng.gauss(100, 5) for _ in range(1000)]
    current = [rng.gauss(101, 5) for _ in range(1000)]
    loads = [index // 200 for index in range(1000)]
    started = time.monotonic()

    relative_delta_interval(baseline, current, baseline_loads=loads, current_loads=loads)

    assert time.monotonic() - started < 10


# --- the spread inside the loads (ADR-0012) ----------------------------------------------------
# Covers: FR-CMP-005


@pytest.mark.parametrize("values", [BASE, SMOOTH_B, [5.0], [0.0, 0.0, 1.0]])
def test_one_load_gives_exactly_the_summary_stdev_and_cv(values: list[float]) -> None:
    summary = summarize(values)
    expected = (summary.stdev, summary.cv_pct)

    assert within_load_spread(values) == expected
    assert within_load_spread(values, [4] * len(values)) == expected


def test_one_value_per_load_has_nothing_to_pool_and_keeps_the_plain_spread() -> None:
    summary = summarize(BASE)

    assert within_load_spread(BASE, list(range(len(BASE)))) == (summary.stdev, summary.cv_pct)


def test_offsets_between_loads_are_left_out() -> None:
    # Two loads, 90 and 110, each with the same small spread: pooled stdev 1, CV 1 % of 100.
    values = [89.0, 90.0, 91.0, 109.0, 110.0, 111.0]
    stdev, cv = within_load_spread(values, [0, 0, 0, 1, 1, 1])

    assert stdev == pytest.approx(1.0)
    assert cv == pytest.approx(1.0)
    assert summarize(values).cv_pct is not None and summarize(values).cv_pct > 9  # type: ignore[operator]


def test_the_pooled_stdev_weighs_each_load_by_its_values() -> None:
    # Σ squares 2 + 0 over n - k = 5 - 2 = 3.
    stdev, _ = within_load_spread([1.0, 2.0, 3.0, 10.0, 10.0], [0, 0, 0, 1, 1])

    assert stdev == pytest.approx(math.sqrt(2 / 3))


def test_a_mean_of_zero_has_no_cv() -> None:
    assert within_load_spread([-1.0, 1.0, -1.0, 1.0], [0, 0, 1, 1]) == (
        pytest.approx(1.4142135),
        None,
    )


def test_loads_that_do_not_match_are_a_bug_in_the_caller() -> None:
    with pytest.raises(ValueError, match="1 loads do not match 2 values"):
        within_load_spread([1.0, 2.0], [0])
