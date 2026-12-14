# Covers: FR-CMP-010, FR-RUN-003
"""ADR-0011 end to end: a per-load offset is in the interval, so an A/A is not a regression.

Each load of the fake program has its own steady speed, as the T4.4 finding on GitHub runners
showed. Two runs of the same program then differ by chance in their loads' offsets. With the
loads in the bootstrap, that chance shows as a wide interval; without them, it looks certain.
"""

from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from helpers.fake_adapter import FakeAdapter
from helpers.run_host import fake_host

from netbench_ci.adapters.base import MeasuredValue, SampleOutcome
from netbench_ci.compare.comparison import compare_results
from netbench_ci.compare.regression import load_count, value_loads
from netbench_ci.exit_codes import ExitCode
from netbench_ci.results.models import Result
from netbench_ci.runner import RunOptions, execute, prepare
from netbench_ci.scenario import load_scenario
from netbench_ci.stats import relative_delta_interval

SCENARIO = """
schema_version: 1
name: load-offsets
backend: fake
packets:
  - name: a
    template: ipv4_udp
run:
  warmup_samples: 1
  samples: 20
  loads: {loads}
thresholds:
  default:
    regression_pct: 5.0
    improvement_pct: 5.0
noise:
  max_cv_pct: {max_cv}
  min_samples: 5
"""
# Both sides run the same program. Only the luck of the loads differs, within the -6 to +5 % seen
# on a GitHub runner (T4.4): the baseline's loads came out faster on the whole, so the medians
# differ by about 6 %.
BASELINE_OFFSETS = (-3.0, -1.0, -5.0, -2.0, -5.0)
CURRENT_OFFSETS = (6.0, 1.0, -5.0, 4.0, 3.0)
JITTER = (-0.2, 0.0, 0.2, 0.1)  # the small spread of the measured samples inside one load


class LoadOffsets(FakeAdapter):
    """``fake_ns`` is ``base_ns``, shifted by this load's offset in %, plus a little jitter."""

    def __init__(self, offsets_pct: tuple[float, ...], base_ns: float = 100.0) -> None:
        super().__init__()
        self.offsets_pct = offsets_pct
        self.base_ns = base_ns
        self.load = -1
        self.measured_in_load = 0

    def setup(self, scenario: object, ctx: Any) -> None:
        super().setup(scenario, ctx)
        self.load += 1
        self.measured_in_load = 0

    def run_sample(
        self, scenario: object, ctx: Any, index: int, phase: str, case: str
    ) -> SampleOutcome:
        outcome = super().run_sample(scenario, ctx, index, phase, case)
        jitter = JITTER[self.measured_in_load % len(JITTER)]
        self.measured_in_load += phase == "measure"
        value = self.base_ns * (1 + self.offsets_pct[self.load] / 100) + jitter
        fake_ns = MeasuredValue("fake_ns", round(value, 1), "available")
        return replace(outcome, values=(fake_ns, *outcome.values[1:]))


def measured(
    tmp_path: Path,
    offsets: tuple[float, ...],
    loads: int,
    name: str,
    *,
    base_ns: float = 100.0,
    max_cv: float = 10.0,
) -> Result:
    path = tmp_path / f"{name}.yaml"
    path.write_text(SCENARIO.format(loads=loads, max_cv=max_cv), encoding="utf-8")
    scenario = load_scenario(path, backends={"fake": FakeAdapter.info}, source=path.name)
    host = fake_host(new_run_id=lambda: f"00000000-0000-4000-8000-00000000000{len(name)}")
    prepared = prepare(scenario, LoadOffsets(offsets, base_ns), host)
    outcome = execute(prepared, RunOptions(workdir=tmp_path / name), host)
    assert outcome.exit_code == ExitCode.OK, outcome.result.run.error
    return outcome.result


def compared(
    tmp_path: Path,
    loads: int,
    offsets: tuple[tuple[float, ...], tuple[float, ...]] = (BASELINE_OFFSETS, CURRENT_OFFSETS),
) -> tuple[Any, Result, Result]:
    baseline = measured(tmp_path, offsets[0], loads, "base")
    current = measured(tmp_path, offsets[1], loads, "current")
    comparison = compare_results(
        baseline, current, baseline_ref="base.json", current_ref="current.json"
    )
    return comparison, baseline, current


def test_an_a_a_with_load_offsets_is_not_a_regression(tmp_path: Path) -> None:
    comparison, _, _ = compared(tmp_path, loads=5)
    row = next(m for m in comparison.metrics if m.name == "fake_ns")

    assert row.rel_delta_pct is not None and row.rel_delta_pct > 5  # over the threshold
    assert row.rel_delta_ci95_pct is not None
    low, high = row.rel_delta_ci95_pct
    assert low < 0 < high, "the interval must cover what chance between loads can do"
    assert row.verdict == "inconclusive"
    assert comparison.verdict != "regression"
    assert "one_load" not in {warning.code for warning in comparison.warnings}


def test_the_same_values_seen_as_one_load_would_have_made_it_a_regression(
    tmp_path: Path,
) -> None:
    # Why ADR-0011 exists: the sample bootstrap treats 20 values as independent, and is sure.
    _, baseline, current = compared(tmp_path, loads=5)
    before = baseline.cases[0].metrics[0].values
    after = current.cases[0].metrics[0].values
    interval = relative_delta_interval(before, after)  # type: ignore[arg-type]

    assert interval is not None
    assert interval[0] > 0


def test_one_load_per_side_is_judged_as_before_with_a_warning_on_each_side(
    tmp_path: Path,
) -> None:
    # One load each: 0 % against +6 %. Nothing in the data can show that the loads differ.
    comparison, _, _ = compared(tmp_path, loads=1, offsets=((0.0,), (6.0,)))
    row = next(m for m in comparison.metrics if m.name == "fake_ns")

    assert row.verdict == "regression"
    warnings = [w for w in comparison.warnings if w.code == "one_load"]
    assert [w.message.split(":")[0] for w in warnings] == ["baseline", "current"]
    # Each side says what to do about it: an old baseline is saved again, a current run re-run.
    assert "save the baseline again from a run with --loads 2" in warnings[0].message
    assert "; run again with --loads 2" in warnings[1].message


@pytest.mark.parametrize("loads", [5, 1])
def test_the_result_records_where_each_value_came_from(tmp_path: Path, loads: int) -> None:
    result = measured(tmp_path, BASELINE_OFFSETS, loads, "base")

    assert result.sample_loads("a", "measure") == [i // (20 // loads) for i in range(20)]


def test_values_take_their_loads_only_when_there_is_one_sample_per_value(tmp_path: Path) -> None:
    result = measured(tmp_path, BASELINE_OFFSETS, 5, "base")

    assert value_loads(result, "a", 20) == result.sample_loads("a", "measure")
    assert value_loads(result, "a", 19) is None  # a hand-edited file: read as one load
    assert value_loads(result, "missing", 20) is None
    assert load_count(result) == 5
    assert load_count(result.model_copy(update={"samples": []})) == 0


def test_a_result_without_samples_reads_as_one_load_and_gets_the_warning(tmp_path: Path) -> None:
    _, baseline, current = compared(tmp_path, loads=5)
    without = baseline.model_copy(update={"samples": []})

    comparison = compare_results(without, current, baseline_ref="b", current_ref="c")

    assert [w.message.split(":")[0] for w in comparison.warnings if w.code == "one_load"] == [
        "baseline"
    ]


def test_no_load_warning_when_a_run_failed_since_nothing_is_compared(tmp_path: Path) -> None:
    _, baseline, current = compared(tmp_path, loads=1, offsets=((0.0,), (6.0,)))
    failed = current.model_copy(update={"run": current.run.model_copy(update={"status": "failed"})})

    comparison = compare_results(baseline, failed, baseline_ref="b", current_ref="c")

    assert comparison.verdict == "error"
    assert "one_load" not in {w.code for w in comparison.warnings}


# --- ADR-0012: the noise gate judges the spread inside the loads -------------------------------
# Covers: FR-CMP-005

SLOW_OFFSETS = (-8.0, 8.0, 0.0, 6.0, -6.0)  # like the slow sample in VM nb: loads 58 to 71 ns


def test_a_slow_build_with_load_offsets_is_a_regression_not_too_noisy(tmp_path: Path) -> None:
    # The second VM run of T3.9 step 5: the slow side's loads differ, so its CV over all values
    # is over 5 % while each load is quiet. That spread is in the interval; it is not host noise.
    baseline = measured(tmp_path, (0.0,) * 5, 5, "base", max_cv=5.0)
    current = measured(tmp_path, SLOW_OFFSETS, 5, "current", base_ns=150.0, max_cv=5.0)
    comparison = compare_results(baseline, current, baseline_ref="b", current_ref="c")
    row = next(m for m in comparison.metrics if m.name == "fake_ns")

    assert row.current is not None
    assert row.current.cv_pct is not None and row.current.cv_pct > 5  # shown as measured
    assert row.verdict == "regression", row.reasons


def test_the_same_values_from_one_load_are_too_noisy(tmp_path: Path) -> None:
    # +8 %: over the 5 % threshold, and the CI [+1.5 %, +14.5 %] excludes 0 but not the threshold,
    # so rule 4b does not apply: still too noisy.
    baseline = measured(tmp_path, (0.0,) * 5, 5, "base", max_cv=5.0)
    current = measured(tmp_path, SLOW_OFFSETS, 5, "current", base_ns=108.0, max_cv=5.0)
    one_load = current.model_copy(update={"samples": []})  # cannot tell the loads apart

    comparison = compare_results(baseline, one_load, baseline_ref="b", current_ref="c")
    row = next(m for m in comparison.metrics if m.name == "fake_ns")

    assert row.verdict == "inconclusive"
    assert row.reasons[0].startswith("too noisy: current CV ")  # the plain CV, as before
    assert row.rel_delta_ci95_pct is not None and 0 < row.rel_delta_ci95_pct[0] < 5


def test_noise_inside_the_loads_is_still_too_noisy_and_says_so(tmp_path: Path) -> None:
    class Noisy(LoadOffsets):
        def run_sample(
            self, scenario: object, ctx: Any, index: int, phase: str, case: str
        ) -> SampleOutcome:
            outcome = super().run_sample(scenario, ctx, index, phase, case)
            value = 108.0 * (1.2 if index % 2 else 0.85)  # ±15 % inside every load
            fake_ns = MeasuredValue("fake_ns", value, "available")
            return replace(outcome, values=(fake_ns, *outcome.values[1:]))

    baseline = measured(tmp_path, (0.0,) * 5, 5, "base", max_cv=5.0)
    path = tmp_path / "noisy.yaml"
    path.write_text(SCENARIO.format(loads=5, max_cv=5.0), encoding="utf-8")
    scenario = load_scenario(path, backends={"fake": FakeAdapter.info}, source=path.name)
    host = fake_host(new_run_id=lambda: "00000000-0000-4000-8000-000000000009")
    outcome = execute(
        prepare(scenario, Noisy((0.0,) * 5), host), RunOptions(workdir=tmp_path / "n"), host
    )

    comparison = compare_results(baseline, outcome.result, baseline_ref="b", current_ref="c")
    row = next(m for m in comparison.metrics if m.name == "fake_ns")

    assert row.verdict == "inconclusive"
    assert row.reasons[0].startswith("too noisy: current CV within loads ")
    assert "its stdev within loads" in row.reasons[0]
