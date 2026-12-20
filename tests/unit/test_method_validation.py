# Covers: BENCHMARK_METHODOLOGY § 10 (T3.7), FR-CMP-005
"""The pure parts of ``scripts/method_validation.py``: order, tallies, noise rows, acceptance."""

import copy
import importlib.util
import json
from collections import Counter
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from helpers.result_fixtures import RESULTS

SCRIPT = Path(__file__).parents[2] / "scripts" / "method_validation.py"
if not SCRIPT.exists():
    pytest.skip("scripts/ is not shipped in the sdist", allow_module_level=True)


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("method_validation", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


mv = _load()


def document(path: Path) -> dict[str, Any]:
    loaded: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return loaded


REGRESSION = document(RESULTS / "comparison-v1.json")
PASS = document(RESULTS / "pairs" / "pass" / "expected-comparison.json")
RESULT = document(RESULTS / "result-v1-success.json")


def test_the_two_tests_alternate_in_abba_blocks() -> None:
    order = mv.schedule(4)
    assert order == ["aa", "sens", "sens", "aa", "aa", "sens", "sens", "aa"]
    assert Counter(mv.schedule(20)) == {"aa": 20, "sens": 20}
    assert Counter(mv.schedule(3)) == {"aa": 3, "sens": 3}


def test_tally_counts_verdicts_and_missing_runs() -> None:
    assert mv.tally([REGRESSION, PASS, None, PASS]) == Counter(
        {"pass": 2, "regression": 1, "missing": 1}
    )


def test_cv_values_take_both_sides_of_gating_rows_only() -> None:
    values = mv.cv_values([REGRESSION, None])
    gating = [row for row in REGRESSION["metrics"] if row["gating"]]
    assert len(values) == 2 * len(gating)
    assert values[:2] == [gating[0]["baseline"]["cv_pct"], gating[0]["current"]["cv_pct"]]


def test_shift_is_the_mean_worsening_of_b_over_the_gating_cases() -> None:
    gating = [row["rel_delta_pct"] for row in REGRESSION["metrics"] if row["gating"]]
    assert mv.shift(REGRESSION) == round(sum(gating) / len(gating), 2)
    assert mv.shift(None) is None

    flipped = copy.deepcopy(REGRESSION)
    for row in flipped["metrics"]:
        row["direction"] = "higher_is_better"  # a positive delta is now B being better
    assert mv.shift(flipped) == -mv.shift(REGRESSION)


def test_shift_signs_tell_order_bias_from_scatter() -> None:
    assert mv.shift_signs([6.5, 0.0, -1.2, None, 3.0]) == {
        "b_worse": 2,
        "b_better": 1,
        "equal": 1,
        "unknown": 1,
    }


def test_distribution() -> None:
    assert mv.distribution([1.0, 2.0, 9.0, 4.0]) == {
        "n": 4,
        "min": 1.0,
        "median": 3.0,
        "max": 9.0,
        "over_5_pct": 25.0,
    }
    assert mv.distribution([])["median"] is None


def test_a_quiet_case_is_low_cv_or_spread_within_the_resolution() -> None:
    result = copy.deepcopy(RESULT)
    result["samples"] = []  # one load as far as it can tell: the stored summary decides
    summary = result["cases"][0]["metrics"][0]["summary"]
    rows = mv.noise_rows(result, 5.0)
    assert [row["metric"] for row in rows] == ["prog_ns_per_packet"] * len(result["cases"])
    assert rows[0]["quiet"]  # CV 2.46 %

    summary["cv_pct"], summary["stdev"] = 20.0, 0.9  # noisy by CV, but within 1 ns
    assert mv.noise_rows(result, 5.0)[0]["quiet"]

    summary["stdev"] = 1.5
    assert not mv.noise_rows(result, 5.0)[0]["quiet"]

    result["cases"][0]["metrics"][0]["status"] = "error"
    assert not mv.noise_rows(result, 5.0)[0]["quiet"]


@pytest.mark.parametrize(
    ("aa", "sens", "met"),
    [
        ({"pass": 15, "inconclusive": 5}, {"regression": 19, "inconclusive": 1}, (True, True)),
        ({"pass": 19, "regression": 1}, {"regression": 20}, (False, True)),
        ({"pass": 20}, {"regression": 18, "inconclusive": 2}, (True, False)),
        ({"pass": 19, "missing": 1}, {"regression": 19, "missing": 1}, (False, False)),
    ],
)
def test_acceptance(aa: dict[str, int], sens: dict[str, int], met: tuple[bool, bool]) -> None:
    quiet = [{"quiet": True}]
    result = mv.acceptance(Counter(aa), Counter(sens), 20, quiet)
    assert (result["aa_no_regression"], result["sensitivity_detects"]) == met
    assert result["aa_no_improvement"] == ("missing" not in aa)
    assert result["noise_two_runs_quiet"]
    assert not mv.acceptance(Counter(aa), Counter(sens), 20, [])["noise_two_runs_quiet"]


def test_matrix_row_has_the_compatibility_columns() -> None:
    row = mv.matrix_row(RESULT["environment"], Counter(), Counter({"regression": 20}), 20)
    cells = [cell.strip() for cell in row.strip("|").split("|")]
    assert len(cells) == 10
    assert cells[1:3] == ["ubuntu 24.04", RESULT["environment"]["kernel"]["release"]]
    assert cells[7:] == ["0 of 20", "20 of 20", ""]


def test_render_lists_every_noise_row() -> None:
    summary = {
        "date": "2026-12-05",
        "settings": {"n": 20},
        "aa": {"verdicts": {"pass": 20}, "metric_verdicts": {"m": {"pass": 20}}},
        "sensitivity": {"verdicts": {"regression": 20}, "metric_verdicts": {}},
        "aa_shift_pct": [6.5],
        "aa_shift_signs": {"b_worse": 1},
        "aa_cv_pct": {},
        "sensitivity_cv_pct": {},
        "acceptance": {},
        "noise": [{"scenario": "s", "run": 1, "quiet": False}],
        "matrix_row": "| x |",
    }
    text = mv.render(summary)
    assert "| s | 1 | None |" in text
    assert "A/A verdicts per metric: {'m': {'pass': 20}}" in text
    assert text.rstrip().endswith("| x |")


def test_refuses_to_start_without_root(capsys: pytest.CaptureFixture[str]) -> None:
    if mv.os.geteuid() == 0:
        pytest.skip("runs as root")
    assert mv.main(["--cpu", "0", "--out", "unused"]) == 2
    assert "run as root" in capsys.readouterr().err


def test_an_a_a_improvement_is_a_false_positive_too() -> None:
    # ADR-0011 § 7: the built-ins set improvement_pct, so A/A must not give improvement either.
    aa = Counter({"pass": 18, "improvement": 2})
    result = mv.acceptance(aa, Counter({"regression": 20}), 20, [{"quiet": True}])

    assert result["aa_no_regression"]
    assert not result["aa_no_improvement"]


def test_with_several_loads_the_spread_inside_them_decides() -> None:
    # Covers: FR-CMP-005 (ADR-0012). Two loads at 10 and 13 ns, each steady: quiet, as in compare.
    result = copy.deepcopy(RESULT)
    case = result["cases"][0]
    metric = case["metrics"][0]
    metric["values"] = [10.0, 10.0, 10.0, 13.0, 13.0]
    metric["summary"].update(cv_pct=15.0, stdev=1.6)  # what all five values give, about
    result["samples"] = [
        {**sample, "load": load}
        for sample, load in zip(
            [s for s in result["samples"] if s["case"] == case["name"] and s["phase"] == "measure"],
            [0, 0, 0, 1, 1],
            strict=True,
        )
    ]

    row = mv.noise_rows(result, 5.0)[0]

    assert row["quiet"]
    assert (row["cv_pct"], row["stdev"]) == (0.0, 0.0)


def test_verdicts_are_counted_per_gating_metric() -> None:
    counts = mv.metric_verdicts([REGRESSION, None, REGRESSION])

    gating = [row for row in REGRESSION["metrics"] if row["gating"]]
    assert sum(sum(verdicts.values()) for verdicts in counts.values()) == 2 * len(gating)
    assert set(counts) == {row["name"] for row in gating}


def test_lab_mode_brings_its_scenarios_and_flags_and_no_cpu(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[list[str]] = []
    monkeypatch.setattr(mv, "netbench", lambda argv, log: calls.append(list(argv)) or 4)
    monkeypatch.setattr(mv.os, "geteuid", lambda: 0)
    fast = tmp_path / "x.o"
    fast.touch()
    objects = ["--fast", str(fast), "--slow", str(fast)]

    code = mv.main(["--lab", "--n", "1", "--out", str(tmp_path / "out"), *objects])

    assert code == 2  # nothing was measured
    assert [call[1] for call in calls[:2]] == ["builtin:lab-xdp-parse-drop"] * 2
    assert {call[1] for call in calls[2:]} == {f"builtin:{n}" for n in mv.LAB_NOISE_SCENARIOS}
    for call in calls:
        assert "--cpu" not in call
        assert {"--allow-sysctl", "--yes"} <= set(call)


@pytest.mark.parametrize("where", [[], ["--lab", "--cpu", "1"]])
def test_a_run_is_either_pinned_or_in_lab_mode(where: list[str]) -> None:
    with pytest.raises(SystemExit):
        mv.main([*where, "--out", "unused"])
