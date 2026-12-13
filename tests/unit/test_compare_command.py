# Covers: FR-CMP-001, FR-CMP-004, FR-CMP-011, FR-CI-002, FR-CI-003, FR-BASE-003, NFR-REP-005
"""``netbench compare``, through the command: exit codes, JSON, text, files."""

import copy
import json
import math
import os
import re
import stat
import subprocess
import sys
import time
import uuid
from dataclasses import asdict
from pathlib import Path
from typing import Any

import jsonschema
import pytest
from helpers.result_fixtures import RESULTS

from netbench_ci import cli
from netbench_ci.baselines import save_baseline
from netbench_ci.errors import HostEnvironmentError
from netbench_ci.exit_codes import ExitCode
from netbench_ci.report.text import render_comparison
from netbench_ci.results import io
from netbench_ci.results.models import Comparison
from netbench_ci.stats import summarize

SUCCESS = json.loads((RESULTS / "result-v1-success.json").read_text(encoding="utf-8"))
FAILED = RESULTS / "result-v1-failed.json"
GOOD = [18.0, 18.0, 19.0, 18.0, 18.0]
SLOWER = [22.0, 22.0, 23.0, 22.0, 22.0]
FASTER = [15.0, 15.0, 16.0, 15.0, 15.0]
NOISY = [10.0, 30.0, 18.0, 5.0, 40.0]


def document_with(values: list[float] | None = None, **changes: Any) -> dict[str, Any]:
    """The success fixture, with the measured values of its primary metric replaced everywhere."""
    document = copy.deepcopy(SUCCESS)
    document["run"]["id"] = str(uuid.uuid4())
    if values is not None:
        for case in document["cases"]:
            metric = case["metrics"][0]
            metric["values"] = values
            metric["summary"] = asdict(summarize(values))
    document.update(changes)
    return document


def write(path: Path, document: dict[str, Any]) -> Path:
    path.write_text(json.dumps(document), encoding="utf-8")
    return path


@pytest.fixture
def base(tmp_path: Path) -> Path:
    return write(tmp_path / "base.json", document_with(GOOD))


@pytest.fixture
def slower(tmp_path: Path) -> Path:
    return write(tmp_path / "slower.json", document_with(SLOWER))


def compare(baseline: Path | str, current: Path | str, *extra: str) -> int:
    return cli.main(["compare", "--baseline", str(baseline), "--current", str(current), *extra])


def run_id_of(path: Path) -> str:
    run_id: str = json.loads(path.read_text(encoding="utf-8"))["run"]["id"]
    return run_id


def as_json(capsys: pytest.CaptureFixture[str]) -> dict[str, Any]:
    document: dict[str, Any] = json.loads(capsys.readouterr().out)
    return document


# --- exit codes --------------------------------------------------------------------------------


def test_the_same_result_passes(base: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert compare(base, base) == ExitCode.OK
    assert "Overall pass" in capsys.readouterr().out


def test_a_regression_is_exit_1(
    base: Path, slower: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert compare(base, slower) == ExitCode.REGRESSION

    out = capsys.readouterr().out
    assert "REGRESSION" in out
    assert "Overall REGRESSION" in out


def test_an_improvement_is_exit_0(
    base: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    faster = write(tmp_path / "faster.json", document_with(FASTER))

    assert compare(base, faster) == ExitCode.OK
    assert "Overall improvement" in capsys.readouterr().out


def test_too_much_noise_is_exit_5(
    base: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    noisy = write(tmp_path / "noisy.json", document_with(NOISY))

    assert compare(base, noisy) == ExitCode.INCONCLUSIVE

    captured = capsys.readouterr()
    assert "Overall inconclusive" in captured.out
    assert captured.err == ""


def test_allow_inconclusive_is_exit_0_with_a_warning(
    base: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    noisy = write(tmp_path / "noisy.json", document_with(NOISY))

    assert compare(base, noisy, "--allow-inconclusive") == ExitCode.OK

    captured = capsys.readouterr()
    assert "warning:" in captured.err
    assert "inconclusive" in captured.err
    assert "Overall inconclusive" in captured.out


def test_allow_inconclusive_does_not_touch_a_regression(
    base: Path, slower: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert compare(base, slower, "--allow-inconclusive") == ExitCode.REGRESSION


def test_a_current_run_that_failed_is_exit_4(
    base: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert compare(base, FAILED) == ExitCode.BACKEND_FAILURE
    assert "Overall ERROR" in capsys.readouterr().out


def test_allow_inconclusive_does_not_hide_an_error(
    base: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert compare(base, FAILED, "--allow-inconclusive") == ExitCode.BACKEND_FAILURE


def test_allow_inconclusive_does_not_cover_results_that_are_not_comparable(
    base: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # A kernel update on a runner must not leave a gate green with nothing compared.
    document = document_with(SLOWER)
    document["environment"]["kernel"]["release"] = "6.12.1"
    current = write(tmp_path / "other-kernel.json", document)

    assert compare(base, current, "--allow-inconclusive", "--json") == ExitCode.INCONCLUSIVE

    captured = capsys.readouterr()
    comparison = json.loads(captured.out)
    assert comparison["compatibility"]["status"] == "incompatible"
    assert [w["code"] for w in comparison["warnings"]] == ["nothing_judged"]
    assert "not comparable" in captured.err


def test_allow_inconclusive_does_not_cover_a_blocking_mismatch(
    base: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    document = document_with(SLOWER)
    document["environment"]["arch"] = "aarch64"
    current = write(tmp_path / "other-arch.json", document)

    assert compare(base, current, "--allow-inconclusive") == ExitCode.INCONCLUSIVE


def test_allow_inconclusive_does_not_cover_metrics_with_no_numbers(
    base: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    document = document_with(GOOD)
    for case in document["cases"]:
        case["metrics"][0].update(
            status="unavailable", reason="no", values=[], warmup_values=[], summary=None
        )
    current = write(tmp_path / "none.json", document)

    assert compare(base, current, "--allow-inconclusive", "--json") == ExitCode.INCONCLUSIVE
    assert [w["code"] for w in as_json(capsys)["warnings"]] == ["nothing_judged"]


def test_allow_inconclusive_covers_one_missing_metric_when_others_were_judged(
    base: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    document = document_with(GOOD)
    document["cases"][0]["metrics"][0].update(
        status="unavailable", reason="no", values=[], warmup_values=[], summary=None
    )
    current = write(tmp_path / "one-missing.json", document)

    assert compare(base, current) == ExitCode.INCONCLUSIVE
    capsys.readouterr()
    assert compare(base, current, "--allow-inconclusive", "--json") == ExitCode.OK
    assert [w["code"] for w in as_json(capsys)["warnings"]] == ["inconclusive_allowed"]


def test_a_document_cannot_claim_exit_0_with_nothing_compared(
    base: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    document = document_with(SLOWER)
    document["environment"]["kernel"]["release"] = "6.12.1"
    current = write(tmp_path / "other-kernel.json", document)
    compare(base, current, "--allow-inconclusive", "--json")
    comparison = as_json(capsys)
    comparison["exit_code"] = 0

    with pytest.raises(ValueError, match="does not follow"):
        Comparison.model_validate(comparison)


def test_nothing_that_gates_stays_exit_5_even_when_allowed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    document = document_with(GOOD)
    document["scenario"]["normalized"]["metrics"] = ["xdp_action"]
    path = write(tmp_path / "only-action.json", document)

    assert compare(path, path, "--allow-inconclusive", "--json") == ExitCode.INCONCLUSIVE

    comparison = as_json(capsys)
    assert comparison["verdict"] == "inconclusive"
    assert "nothing_judged" in [warning["code"] for warning in comparison["warnings"]]


@pytest.mark.parametrize(
    "fixture",
    ["baseline-v1.json", "doctor-v1.json", "result-v2-unknown-major.json"],
)
def test_a_current_that_is_no_result_is_exit_2(
    base: Path, fixture: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert compare(base, RESULTS / fixture) == ExitCode.INVALID_INPUT
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.startswith("error: ")


def test_a_missing_current_is_exit_2(
    base: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert compare(base, tmp_path / "missing.json") == ExitCode.INVALID_INPUT


@pytest.mark.parametrize("reference", ["nope", "./missing.json"])
def test_a_baseline_that_cannot_be_found_is_exit_2(
    slower: Path, reference: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert compare(reference, slower) == ExitCode.INVALID_INPUT


def test_a_failed_result_as_the_baseline_is_exit_2(
    slower: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert compare(FAILED, slower) == ExitCode.INVALID_INPUT


def test_arguments_are_required(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["compare"]) == ExitCode.INVALID_INPUT
    assert cli.main(["compare", "--baseline", "x"]) == ExitCode.INVALID_INPUT


def test_help_has_an_example(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["compare", "--help"]) == 0
    assert "example" in capsys.readouterr().out.lower()


# --- finding the baseline ----------------------------------------------------------------------


def test_a_stored_baseline_is_found_by_name(
    tmp_path: Path, base: Path, slower: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    workdir = tmp_path / "work"
    save_baseline(base, "main", workdir)

    code = compare("main", slower, "--workdir", str(workdir), "--json")

    assert code == ExitCode.REGRESSION
    assert as_json(capsys)["baseline"]["ref"] == "main"


def test_a_stored_envelope_is_found_by_path(
    tmp_path: Path, base: Path, slower: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = save_baseline(base, "main", tmp_path / "work")[1]

    assert compare(path, slower, "--json") == ExitCode.REGRESSION
    assert as_json(capsys)["baseline"]["ref"] == "main"


# --- the document ------------------------------------------------------------------------------


def test_the_json_is_one_valid_document(
    base: Path, slower: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert compare(base, slower, "--json") == ExitCode.REGRESSION

    document = as_json(capsys)

    assert cli.main(["schema", "comparison"]) == 0
    jsonschema.Draft202012Validator(json.loads(capsys.readouterr().out)).validate(document)
    assert Comparison.model_validate(document).verdict == "regression"
    assert document["exit_code"] == 1
    assert document["kind"] == "netbench.comparison"
    assert document["tool"]["name"] == "netbench-ci"
    assert document["created_at"].endswith("Z")


def test_each_side_says_what_it_is(
    tmp_path: Path, base: Path, slower: Path, capsys: pytest.CaptureFixture[str], monkeypatch: Any
) -> None:
    monkeypatch.chdir(tmp_path)

    compare(base, slower, "--json")

    document = as_json(capsys)
    assert document["baseline"]["ref"] == "base.json"
    assert document["current"]["ref"] == "slower.json"
    assert document["baseline"]["run_id"] == run_id_of(base)
    assert document["current"]["run_id"] == run_id_of(slower)
    assert document["baseline"]["labels"] == SUCCESS["labels"]
    assert document["baseline"]["program_sha256"] == SUCCESS["program"]["object_sha256"]


def test_each_side_is_the_right_one(
    base: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    document = document_with(GOOD)
    document["run"]["id"] = "9f8e7d6c-5e6f-4a7b-8c9d-0e1f2a3b4c5d"
    document["labels"]["git_sha"] = "def5678"
    document["program"]["object_sha256"] = "0" * 64
    current = write(tmp_path / "other-run.json", document)

    compare(base, current, "--json")

    comparison = as_json(capsys)
    assert comparison["baseline"]["run_id"] == run_id_of(base)
    assert comparison["current"]["run_id"] == document["run"]["id"]
    assert comparison["current"]["labels"]["git_sha"] == "def5678"
    assert comparison["current"]["program_sha256"] == "0" * 64


def test_a_path_outside_the_working_directory_leaks_nothing(
    tmp_path: Path, base: Path, slower: Path, capsys: pytest.CaptureFixture[str], monkeypatch: Any
) -> None:
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)

    compare(base, slower, "--json")

    out = capsys.readouterr().out
    assert str(tmp_path) not in out
    assert json.loads(out)["current"]["ref"] == "slower.json"


def test_a_result_with_no_program_can_be_compared(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    document = document_with(GOOD, program=None)
    path = write(tmp_path / "no-program.json", document)

    assert compare(path, path, "--json") == ExitCode.OK
    assert as_json(capsys)["baseline"]["program_sha256"] is None


def test_the_policy_records_what_decided_it(
    base: Path, slower: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    compare(base, slower, "--json", "--allow-mismatch", "kernel.release")

    policy = as_json(capsys)["policy"]
    normalized = SUCCESS["scenario"]["normalized"]
    assert policy["thresholds"] == normalized["thresholds"]
    assert policy["noise"] == normalized["noise"]
    assert policy["allow_mismatch"] == ["kernel.release"]
    assert policy["allow_inconclusive"] is False
    assert policy["bootstrap"] == {"resamples": 2000, "seed": 20261030, "confidence": 0.95}


def test_the_thresholds_come_from_the_current_result(
    base: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    document = document_with(SLOWER)
    relaxed = {"regression_pct": 90.0, "regression_abs": 0.0, "improvement_pct": None}
    document["scenario"]["normalized"]["thresholds"]["prog_ns_per_packet"] = relaxed
    current = write(tmp_path / "relaxed.json", document)

    assert compare(base, current) == ExitCode.OK


def test_the_noise_limits_come_from_the_current_result(
    base: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    document = document_with(NOISY)
    document["scenario"]["normalized"]["noise"] = {"max_cv_pct": 500.0, "min_samples": 5}
    current = write(tmp_path / "patient.json", document)

    assert compare(base, current) == ExitCode.OK


def test_a_stored_summary_that_differs_from_its_values_is_said_out_loud(
    base: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    document = document_with(SLOWER)
    document["cases"][0]["metrics"][0]["summary"]["median"] = 18.0
    current = write(tmp_path / "edited.json", document)

    assert compare(base, current, "--json") == ExitCode.REGRESSION

    captured = capsys.readouterr()
    warnings = json.loads(captured.out)["warnings"]
    assert [w["code"] for w in warnings] == ["summary_differs"]
    assert "udp-64" in warnings[0]["message"]
    assert "current" in warnings[0]["message"]
    assert "warning:" in captured.err


def test_a_summary_differing_only_in_the_last_bit_is_no_edit(
    base: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # Another Python may round a statistic differently.
    document = document_with(SLOWER)
    summary = document["cases"][0]["metrics"][0]["summary"]
    summary["stdev"] = math.nextafter(summary["stdev"], math.inf)
    current = write(tmp_path / "rounded.json", document)

    compare(base, current, "--json")

    assert as_json(capsys)["warnings"] == []


def test_a_summary_differing_on_either_side_is_named(
    base: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    document = document_with(GOOD)
    document["cases"][0]["metrics"][0]["summary"]["median"] = 1.0
    edited = write(tmp_path / "edited.json", document)

    compare(edited, base, "--json")

    warnings = as_json(capsys)["warnings"]
    assert [w["code"] for w in warnings] == ["summary_differs"]
    assert warnings[0]["message"].startswith("baseline:")


def test_a_run_compared_with_itself_is_said_out_loud(
    base: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # A pipeline that saves the baseline before comparing would be green for ever.
    assert compare(base, base, "--json") == ExitCode.OK

    captured = capsys.readouterr()
    assert [w["code"] for w in json.loads(captured.out)["warnings"]] == ["same_run"]
    assert "warning:" in captured.err


def test_a_scenario_that_changed_its_limits_is_said_out_loud(
    base: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # A change can loosen its own gate. Both are outside the comparability hash, on purpose.
    for section, value in (
        (
            "thresholds",
            {"default": {"regression_pct": 90.0, "regression_abs": 0.0, "improvement_pct": None}},
        ),
        ("noise", {"max_cv_pct": 500.0, "min_samples": 5}),
    ):
        document = document_with(GOOD)
        document["scenario"]["normalized"][section] = value
        current = write(tmp_path / "loose.json", document)

        compare(base, current, "--json")

        assert [w["code"] for w in as_json(capsys)["warnings"]] == ["policy_differs"]


def test_a_threshold_given_on_the_command_line_is_no_surprise(
    base: Path, slower: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    compare(base, slower, "--threshold", "prog_ns_per_packet=90", "--json")

    assert as_json(capsys)["warnings"] == []


def test_honest_files_give_no_warning(
    base: Path, slower: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    compare(base, slower, "--json")

    assert as_json(capsys)["warnings"] == []


# --- --threshold -------------------------------------------------------------------------------


def threshold_of(capsys: pytest.CaptureFixture[str], metric: str) -> dict[str, Any]:
    thresholds: dict[str, Any] = as_json(capsys)["policy"]["thresholds"]
    return thresholds[metric]  # type: ignore[no-any-return]


def test_a_threshold_override_changes_the_verdict(
    base: Path, slower: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = compare(base, slower, "--threshold", "prog_ns_per_packet=90", "--json")

    assert code == ExitCode.OK
    assert threshold_of(capsys, "prog_ns_per_packet") == {
        "regression_pct": 90.0,
        "regression_abs": 1.0,  # not given, so it stays
        "improvement_pct": 5.0,  # never touched
    }


def test_a_threshold_override_can_set_the_absolute_part(
    base: Path, slower: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = compare(base, slower, "--threshold", "prog_ns_per_packet=5:50", "--json")

    assert code == ExitCode.OK
    assert threshold_of(capsys, "prog_ns_per_packet")["regression_abs"] == 50.0


def test_a_threshold_for_a_metric_without_its_own_starts_from_the_default(
    base: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    document = document_with(SLOWER)
    del document["scenario"]["normalized"]["thresholds"]["prog_ns_per_packet"]
    current = write(tmp_path / "c.json", document)

    compare(base, current, "--threshold", "prog_ns_per_packet=7", "--json")

    assert threshold_of(capsys, "prog_ns_per_packet") == {
        "regression_pct": 7.0,
        "regression_abs": 1.0,
        "improvement_pct": None,
    }


def test_a_metric_without_its_own_starts_from_the_overridden_default_in_any_order(
    base: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    document = document_with(SLOWER)
    del document["scenario"]["normalized"]["thresholds"]["prog_ns_per_packet"]
    current = write(tmp_path / "c.json", document)
    first = ("--threshold", "default=9:50")
    second = ("--threshold", "prog_ns_per_packet=7")

    compare(base, current, *first, *second, "--json")
    one_way = threshold_of(capsys, "prog_ns_per_packet")
    compare(base, current, *second, *first, "--json")
    other_way = threshold_of(capsys, "prog_ns_per_packet")

    assert one_way == other_way
    assert one_way["regression_abs"] == 50.0


def test_the_last_override_replaces_an_earlier_one_entirely(
    base: Path, slower: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    compare(
        base,
        slower,
        "--threshold",
        "prog_ns_per_packet=9:50",
        "--threshold",
        "prog_ns_per_packet=7",
        "--json",
    )

    assert threshold_of(capsys, "prog_ns_per_packet")["regression_abs"] == 1.0


def with_extra_primary_metric(document: dict[str, Any], name: str) -> dict[str, Any]:
    for case in document["cases"]:
        case["metrics"].append({**case["metrics"][0], "name": name})
    return document


def test_a_threshold_on_a_derived_metric_is_refused_even_when_selected(
    base: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    document = document_with(SLOWER)
    document["scenario"]["normalized"]["metrics"].append("prog_mpps_single_core")
    current = write(tmp_path / "selected.json", document)

    code = compare(base, current, "--threshold", "prog_mpps_single_core=5")

    assert code == ExitCode.INVALID_INPUT


def test_a_threshold_on_a_primary_metric_nobody_selected_is_refused(
    base: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    current = write(tmp_path / "extra.json", with_extra_primary_metric(document_with(SLOWER), "x"))

    assert compare(base, current, "--threshold", "x=5") == ExitCode.INVALID_INPUT


def test_a_threshold_on_a_metric_only_the_baseline_has_is_accepted(
    tmp_path: Path, slower: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # It gates: it would turn inconclusive, not disappear, so it is not a typo.
    document = with_extra_primary_metric(document_with(GOOD), "x")
    document["scenario"]["normalized"]["metrics"].append("x")
    baseline = write(tmp_path / "with-x.json", document)

    assert compare(baseline, slower, "--threshold", "x=5", "--json") == ExitCode.REGRESSION
    assert threshold_of(capsys, "x")["regression_pct"] == 5.0


@pytest.mark.parametrize("metric", ["prog_mpps_single_core", "xdp_action"])
def test_a_threshold_on_a_metric_that_never_gates_is_refused(
    base: Path, slower: Path, metric: str, capsys: pytest.CaptureFixture[str]
) -> None:
    # It would look like a gate and be none, so a CI could believe it is protected.
    assert compare(base, slower, "--threshold", f"{metric}=5") == ExitCode.INVALID_INPUT

    captured = capsys.readouterr()
    assert captured.out == ""
    assert "prog_ns_per_packet" in captured.err


def test_the_default_can_be_overridden(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    document = document_with(GOOD)
    del document["scenario"]["normalized"]["thresholds"]["prog_ns_per_packet"]
    base = write(tmp_path / "b.json", document)
    current_document = document_with(SLOWER)
    del current_document["scenario"]["normalized"]["thresholds"]["prog_ns_per_packet"]
    current = write(tmp_path / "c.json", current_document)

    assert compare(base, current, "--threshold", "default=90") == ExitCode.OK


def test_a_default_that_nothing_uses_is_refused(
    base: Path, slower: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # Every metric that gates has its own entry: the user asks for 1 % and would silently get 5 %.
    assert compare(base, slower, "--threshold", "default=1:1") == ExitCode.INVALID_INPUT

    captured = capsys.readouterr()
    assert captured.out == ""
    assert "prog_ns_per_packet" in captured.err


def test_the_last_override_of_a_metric_wins(
    base: Path, slower: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = compare(
        base,
        slower,
        "--threshold",
        "prog_ns_per_packet=90",
        "--threshold",
        "prog_ns_per_packet=5",
        "--json",
    )

    assert code == ExitCode.REGRESSION


def test_a_threshold_too_large_for_a_number_is_refused(
    base: Path, slower: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    huge = "9" * 400
    assert compare(base, slower, "--threshold", f"prog_ns_per_packet={huge}") == 2
    assert compare(base, slower, "--threshold", f"prog_ns_per_packet=5:{huge}") == 2
    assert "too large" in capsys.readouterr().err


def test_an_unknown_threshold_lists_names_from_the_file_safely(
    tmp_path: Path, slower: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    document = document_with(GOOD)
    bad_name = "evil\x1b[2K"
    document["scenario"]["normalized"]["metrics"] = [bad_name]
    for case in document["cases"]:
        case["metrics"][0]["name"] = bad_name
    path = write(tmp_path / "bad-name.json", document)

    assert compare(path, slower, "--threshold", "nope=5") == ExitCode.INVALID_INPUT
    assert "\x1b" not in capsys.readouterr().err


@pytest.mark.parametrize(
    "written",
    [
        "prog_ns_per_packet",
        "prog_ns_per_packet=",
        "=5",
        "prog_ns_per_packet=abc",
        "prog_ns_per_packet=5:abc",
        "prog_ns_per_packet=5:1:2",
        "prog_ns_per_packet=0",
        "prog_ns_per_packet=-5",
        "prog_ns_per_packet=5:-1",
        "prog_ns_per_packet=nan",
        "prog_ns_per_packet=inf",
        "prog_ns_per_packet=5:inf",
        "prog_ns_per_packet=5%",
        "prog_nss=5",
        "\x1b[2K=5",
    ],
)
def test_a_bad_threshold_is_exit_2_and_says_how_to_write_it(
    base: Path, slower: Path, written: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert compare(base, slower, "--threshold", written) == ExitCode.INVALID_INPUT

    captured = capsys.readouterr()
    assert captured.out == ""
    assert "--threshold" in captured.err
    assert "\x1b" not in captured.err
    assert "hint: " in captured.err


# --- --allow-mismatch --------------------------------------------------------------------------


@pytest.fixture
def other_kernel(tmp_path: Path) -> Path:
    document = document_with(SLOWER)
    document["environment"]["kernel"]["release"] = "6.12.1"
    return write(tmp_path / "other-kernel.json", document)


def test_another_kernel_is_inconclusive(
    base: Path, other_kernel: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert compare(base, other_kernel) == ExitCode.INCONCLUSIVE
    assert "INCOMPATIBLE" in capsys.readouterr().out


def test_allowing_it_lets_the_comparison_judge_and_it_stays_reported(
    base: Path, other_kernel: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert compare(base, other_kernel, "--allow-mismatch", "kernel.release") == 1

    out = capsys.readouterr().out
    assert "environment.kernel.release" in out
    assert "allowed" in out
    assert "6.12.1" in out


def test_the_allowed_names_are_recorded_once_and_in_order(
    base: Path, other_kernel: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    compare(
        base,
        other_kernel,
        "--json",
        "--allow-mismatch",
        "environment.kernel.release",
        "--allow-mismatch",
        "cpu.boost",
        "--allow-mismatch",
        "kernel.release",
    )

    assert as_json(capsys)["policy"]["allow_mismatch"] == ["cpu.boost", "kernel.release"]


@pytest.mark.parametrize(
    "name",
    [
        "arch",
        "kernel.relase",
        "tools.",
        "tools.\udcff",
        "labels.a b",
        "labels.\x1b[2K",
        "python." + "x" * 1000,
    ],
)
def test_a_bad_allow_mismatch_is_exit_2(
    base: Path, slower: Path, name: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert compare(base, slower, "--allow-mismatch", name, "--json") == ExitCode.INVALID_INPUT

    captured = capsys.readouterr()
    assert captured.out == ""
    assert "--allow-mismatch" in captured.err
    assert "\x1b" not in captured.err


# --- --output ----------------------------------------------------------------------------------


def test_output_writes_the_document_it_prints(
    base: Path, slower: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    target = tmp_path / "out" / "comparison.json"

    assert compare(base, slower, "--json", "--output", str(target)) == ExitCode.REGRESSION

    assert target.read_text(encoding="utf-8").strip() == capsys.readouterr().out.strip()
    assert isinstance(io.load_document(target), Comparison)


@pytest.mark.parametrize("make_bad", ["under a file", "a directory"])
def test_an_output_that_cannot_be_written_is_found_before_comparing(
    base: Path,
    slower: Path,
    tmp_path: Path,
    make_bad: str,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    blocker = tmp_path / "file"
    blocker.write_text("x", encoding="utf-8")
    target = blocker / "c.json" if make_bad == "under a file" else tmp_path

    def forbidden(*args: object, **kwargs: object) -> None:
        raise AssertionError("no comparison should run")

    monkeypatch.setattr("netbench_ci.compare.comparison.evaluate_metrics", forbidden)

    assert compare(base, slower, "--output", str(target)) == ExitCode.ENVIRONMENT


def test_an_output_that_is_no_regular_file_is_not_replaced(
    base: Path, slower: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # The write is a rename: as root, --output /dev/null would turn /dev/null into a file.
    special = tmp_path / "fifo"
    os.mkfifo(special)

    assert compare(base, slower, "--output", str(special)) == ExitCode.ENVIRONMENT

    assert stat.S_ISFIFO(special.lstat().st_mode)
    assert "not a regular file" in capsys.readouterr().err


def test_an_output_through_a_symlink_replaces_the_link_only(
    base: Path, slower: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    target = tmp_path / "target.json"
    target.write_text("keep", encoding="utf-8")
    link = tmp_path / "link.json"
    link.symlink_to(target)

    assert compare(base, slower, "--output", str(link)) == ExitCode.REGRESSION

    assert target.read_text(encoding="utf-8") == "keep"
    assert isinstance(io.load_document(link), Comparison)


def test_a_link_to_a_special_file_is_replaced_and_the_file_is_not(
    base: Path, slower: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    special = tmp_path / "fifo"
    os.mkfifo(special)
    link = tmp_path / "link.json"
    link.symlink_to(special)

    assert compare(base, slower, "--output", str(link)) == ExitCode.REGRESSION

    assert stat.S_ISFIFO(special.lstat().st_mode)
    assert stat.S_ISREG(link.lstat().st_mode)


def test_an_output_that_fails_at_the_end_still_shows_the_verdict(
    base: Path, slower: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: Any
) -> None:
    def full_disk(*args: object) -> None:
        raise HostEnvironmentError("cannot write: no space left")

    monkeypatch.setattr(io, "save_document", full_disk)

    assert compare(base, slower, "--output", str(tmp_path / "c.json")) == ExitCode.ENVIRONMENT

    captured = capsys.readouterr()
    assert "Overall REGRESSION" in captured.out
    assert "no space left" in captured.err


def test_a_failed_write_does_not_hide_a_comparison_error(
    base: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: Any
) -> None:
    def full_disk(*args: object) -> None:
        raise HostEnvironmentError("cannot write: no space left")

    monkeypatch.setattr(io, "save_document", full_disk)

    # CLI_SPEC § Exit codes: 4 goes before 3.
    assert compare(base, FAILED, "--output", str(tmp_path / "c.json")) == ExitCode.BACKEND_FAILURE


@pytest.mark.parametrize("which", ["baseline", "current", "a stored baseline"])
def test_an_output_never_overwrites_an_input(
    base: Path, slower: Path, tmp_path: Path, which: str, capsys: pytest.CaptureFixture[str]
) -> None:
    workdir = tmp_path / "work"
    stored = save_baseline(base, "main", workdir)[1]
    baseline, target = {
        "baseline": (str(base), base),
        "current": (str(base), slower),
        "a stored baseline": ("main", stored),
    }[which]
    before = target.read_bytes()

    code = compare(baseline, slower, "--workdir", str(workdir), "--output", str(target))

    assert code == ExitCode.INVALID_INPUT
    assert target.read_bytes() == before
    assert "--output" in capsys.readouterr().err


def test_without_output_nothing_is_written_and_no_process_starts(
    base: Path,
    slower: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def forbidden(*args: object, **kwargs: object) -> None:
        raise AssertionError("compare must not start a process")

    monkeypatch.setattr(subprocess, "Popen", forbidden)
    empty = tmp_path / "empty"
    empty.mkdir()
    monkeypatch.chdir(empty)

    # A forbidden call would show as an internal error: exit 70.
    assert compare(base, slower) == ExitCode.REGRESSION

    assert list(empty.iterdir()) == []


# --- the text (NFR-REP-005, METHODOLOGY § 8) ---------------------------------------------------


def test_the_text_shows_what_decided_the_verdict(
    base: Path, slower: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    compare(base, slower)

    out = capsys.readouterr().out
    assert "Noise limits" in out
    assert "CV within a load up to 5%" in out
    assert "at least 5 samples" in out
    assert "5% & 1 ns" in out
    assert "prog_ns_per_packet" in out
    assert "18 ns" in out
    assert "22 ns" in out
    assert "+4 ns" in out
    assert "+22.2%" in out
    assert "[+" in out
    assert "worse by 22.22%" in out
    assert out.rstrip().endswith("Overall REGRESSION → exit 1")


def test_every_row_of_the_table_lines_up(
    base: Path, slower: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    compare(base, slower)

    lines = capsys.readouterr().out.splitlines()
    header = next(line for line in lines if line.startswith("case "))
    start = lines.index(header)
    rows = [line for line in lines[start + 1 :] if line.startswith("udp-")]
    assert len(rows) == 3
    for column in ("metric", "baseline", "verdict"):
        position = header.index(column)
        assert all(row[position - 1] == " " and row[position] != " " for row in rows)


def test_the_text_says_where_each_side_comes_from(
    tmp_path: Path, base: Path, slower: Path, capsys: pytest.CaptureFixture[str], monkeypatch: Any
) -> None:
    monkeypatch.chdir(tmp_path)

    compare(base, slower)

    out = capsys.readouterr().out
    assert re.search(rf"Baseline\s+base\.json \(run {run_id_of(base)[:8]}\)", out)
    assert re.search(rf"Current\s+slower\.json \(run {run_id_of(slower)[:8]}\)", out)


def test_info_mismatches_and_non_gating_rows_appear_only_with_verbose(
    base: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    document = document_with(GOOD)
    document["labels"]["git_sha"] = "other"
    current = write(tmp_path / "labelled.json", document)

    compare(base, current)
    quiet = capsys.readouterr().out

    cli.main(["-v", "compare", "--baseline", str(base), "--current", str(current)])
    verbose = capsys.readouterr().out

    assert "labels.git_sha" not in quiet
    assert "prog_mpps_single_core" not in quiet
    assert "labels.git_sha" in verbose
    assert "prog_mpps_single_core" in verbose
    assert "xdp_action" in verbose


def test_an_allowed_mismatch_keeps_its_severity(
    base: Path, other_kernel: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # METHODOLOGY § 8: severity and allowed state.
    compare(base, other_kernel, "--allow-mismatch", "kernel.release")

    assert "strict, allowed: environment.kernel.release" in capsys.readouterr().out


def test_a_label_with_a_dot_in_its_name_is_compared(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    before = document_with(GOOD)
    before["labels"]["ci.job"] = "a"
    after = document_with(GOOD)
    after["labels"]["ci.job"] = "b"
    baseline = write(tmp_path / "b.json", before)
    current = write(tmp_path / "c.json", after)

    compare(baseline, current, "--allow-mismatch", "labels.ci.job", "--json")

    found = {m["field"]: m for m in as_json(capsys)["compatibility"]["mismatches"]}
    assert found["labels.ci.job"]["baseline"] == "a"
    assert found["labels.ci.job"]["allowed"] is True


def test_a_tool_with_a_dot_in_its_name_is_compared(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    before = document_with(GOOD)
    before["environment"]["tools"]["a.b"] = "1"
    after = document_with(GOOD)
    after["environment"]["tools"]["a.b"] = "2"
    baseline = write(tmp_path / "b.json", before)
    current = write(tmp_path / "c.json", after)

    compare(baseline, current, "--json")

    fields = [m["field"] for m in as_json(capsys)["compatibility"]["mismatches"]]
    assert "environment.tools.a.b" in fields


def test_a_warn_mismatch_is_always_shown(
    base: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    document = document_with(GOOD)
    document["environment"]["cpu"]["boost"] = "enabled"
    current = write(tmp_path / "boost.json", document)

    compare(base, current)

    out = capsys.readouterr().out
    assert "with warnings" in out
    assert "warn: environment.cpu.boost disabled → enabled" in out


def test_a_value_missing_on_one_side_shows_why(
    base: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    document = document_with(GOOD)
    document["environment"]["cpu"]["boost"] = None
    document["environment"]["collection_errors"]["cpu.boost"] = "no such file"
    current = write(tmp_path / "boost.json", document)

    compare(base, current)

    assert "current: no such file" in capsys.readouterr().out


def test_hostile_text_from_a_file_cannot_reach_the_terminal(
    base: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    document = document_with(GOOD)
    document["environment"]["kernel"]["release"] = "evil\x1b[2K\nhidden"
    document["labels"]["git_sha"] = "\x1b[2K"
    current = write(tmp_path / "hostile.json", document)

    cli.main(["-v", "compare", "--baseline", str(base), "--current", str(current)])

    captured = capsys.readouterr()
    assert "\x1b" not in captured.out + captured.err
    assert not any(line.startswith("hidden") for line in captured.out.splitlines())


def _huge_kernel(document: dict[str, Any], huge: str) -> None:
    document["environment"]["kernel"]["release"] = huge


def _huge_case_name(document: dict[str, Any], huge: str) -> None:
    document["cases"][0]["name"] = huge


def _huge_metric_reason(document: dict[str, Any], huge: str) -> None:
    document["cases"][0]["metrics"][0].update(
        status="unavailable", reason=huge, values=[], warmup_values=[], summary=None
    )


def _huge_collection_error(document: dict[str, Any], huge: str) -> None:
    document["environment"]["cpu"]["boost"] = None
    document["environment"]["collection_errors"]["cpu.boost"] = huge


@pytest.mark.parametrize(
    "make_huge",
    [_huge_kernel, _huge_case_name, _huge_metric_reason, _huge_collection_error],
)
def test_a_huge_value_from_a_file_does_not_flood_the_text(
    base: Path, tmp_path: Path, make_huge: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    document = document_with(GOOD)
    make_huge(document, "x" * 100_000)
    current = write(tmp_path / "huge.json", document)

    compare(base, current)

    assert len(capsys.readouterr().out) < 5000


def test_a_huge_name_does_not_flood_a_warning_or_a_hint(
    tmp_path: Path, base: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    huge = "x" * 100_000
    document = document_with(GOOD)
    document["cases"][0]["name"] = huge
    document["cases"][0]["metrics"][0]["summary"]["median"] = 1.0
    current = write(tmp_path / "huge.json", document)

    compare(base, current, "--json")

    captured = capsys.readouterr()
    assert len(captured.err) < 5000
    assert len(json.loads(captured.out)["warnings"][0]["message"]) < 5000

    document = document_with(GOOD)
    document["scenario"]["normalized"]["metrics"] = [huge]
    for case in document["cases"]:
        case["metrics"][0]["name"] = huge
    named = write(tmp_path / "huge-metric.json", document)

    assert compare(named, base, "--threshold", "nope=5") == ExitCode.INVALID_INPUT
    assert len(capsys.readouterr().err) < 5000

    document = document_with(GOOD)
    normalized = document["scenario"]["normalized"]
    normalized["metrics"] = [huge]
    normalized["thresholds"][huge] = normalized["thresholds"]["default"]
    for case in document["cases"]:
        case["metrics"][0]["name"] = huge
    named = write(tmp_path / "huge-threshold.json", document)

    assert compare(base, named, "--threshold", "default=5") == ExitCode.INVALID_INPUT
    assert len(capsys.readouterr().err) < 5000


def test_a_row_with_no_numbers_says_so_in_the_table(
    base: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    compare(base, FAILED)

    out = capsys.readouterr().out
    assert "the current run failed" in out
    assert " - " in out


def test_an_error_on_a_row_that_never_gates_is_shown_without_verbose(
    base: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # It decides the overall verdict, so hiding it would leave the verdict unexplained.
    compare(base, FAILED)

    assert "prog_mpps_single_core" in capsys.readouterr().out


def test_an_allowed_info_mismatch_is_shown_without_verbose(
    base: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # Someone asked for it by name: it must not disappear, or a typo could not be noticed.
    document = document_with(GOOD)
    document["labels"]["git_sha"] = "other"
    current = write(tmp_path / "labelled.json", document)

    compare(base, current, "--allow-mismatch", "labels.git_sha")

    assert "allowed: labels.git_sha abc1234 → other" in capsys.readouterr().out


def test_every_kind_of_text_from_a_file_is_escaped(
    tmp_path: Path, base: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    evil = "evil\x1b[2K"
    document = document_with(SLOWER)
    document["cases"][0]["name"] = evil
    document["cases"][0]["metrics"][0]["summary"]["median"] = 1.0
    document["cases"][1]["metrics"][0].update(
        status="unavailable", reason=evil, values=[], warmup_values=[], summary=None
    )
    document["cases"][2]["metrics"][0]["unit"] = evil
    current = write(tmp_path / "evil.json", document)

    cli.main(["-v", "compare", "--baseline", str(base), "--current", str(current)])

    captured = capsys.readouterr()
    assert "\x1b" not in captured.out + captured.err
    assert "evil" in captured.out
    assert "evil" in captured.err


def test_the_text_never_says_more_than_the_document(
    base: Path, slower: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # T4.1 renders stored comparisons with the same code, so it must need nothing else.
    compare(base, slower, "--json")
    comparison = Comparison.model_validate_json(capsys.readouterr().out)

    compare(base, slower)

    assert render_comparison(comparison) == capsys.readouterr().out


# --- a real process: what happens to stdout must not change the verdict -------------------------


def real_compare(
    baseline: Path,
    current: Path,
    *extra: str,
    stdout: int,
    stderr: int = subprocess.PIPE,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(  # noqa: S603  (our own interpreter, our own arguments)
        [
            sys.executable,
            "-m",
            "netbench_ci",
            "compare",
            "--baseline",
            str(baseline),
            "--current",
            str(current),
            *extra,
        ],
        stdout=stdout,
        stderr=stderr,
        env={**os.environ, **(env or {})},
        check=False,
        timeout=60,
    )


def test_a_working_directory_that_was_removed_is_no_bug(
    base: Path, slower: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def removed() -> str:
        raise FileNotFoundError(2, "No such file or directory")

    monkeypatch.setattr(os, "getcwd", removed)

    assert compare(base, slower, "--json") == ExitCode.REGRESSION
    assert as_json(capsys)["current"]["ref"] == "slower.json"


def test_a_relative_output_from_a_removed_working_directory_is_no_bug(
    base: Path,
    slower: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)

    def removed() -> str:
        raise FileNotFoundError(2, "No such file or directory")

    monkeypatch.setattr(os, "getcwd", removed)

    assert compare(base, slower, "--output", "out.json") == ExitCode.REGRESSION
    assert (tmp_path / "out.json").is_file()


def test_json_is_utf_8_whatever_the_locale_says(base: Path, tmp_path: Path) -> None:
    document = document_with(SLOWER)
    document["labels"]["who"] = "😀é"
    current = write(tmp_path / "emoji.json", document)

    done = real_compare(
        base, current, "--json", stdout=subprocess.PIPE, env={"PYTHONIOENCODING": "ascii"}
    )

    assert done.returncode == ExitCode.REGRESSION
    assert json.loads(done.stdout.decode("utf-8"))["current"]["labels"]["who"] == "😀é"


def test_a_stderr_that_cannot_be_written_does_not_change_the_exit_code(
    base: Path, tmp_path: Path, slower: Path
) -> None:
    noisy = write(tmp_path / "noisy.json", document_with(NOISY))
    with Path("/dev/full").open("wb") as full:
        wrong = subprocess.run(
            [
                sys.executable,
                "-m",
                "netbench_ci",
                "compare",
                "--baseline",
                "nope",
                "--current",
                "x",
            ],
            stdout=subprocess.PIPE,
            stderr=full.fileno(),
            check=False,
            timeout=60,
        )
        warned = real_compare(
            base, noisy, "--allow-inconclusive", stdout=subprocess.PIPE, stderr=full.fileno()
        )

    assert wrong.returncode == ExitCode.INVALID_INPUT
    assert warned.returncode == ExitCode.OK


def test_a_full_disk_on_stdout_does_not_hide_a_comparison_error_or_the_file(
    base: Path, tmp_path: Path
) -> None:
    target = tmp_path / "c.json"
    with Path("/dev/full").open("wb") as full:
        done = real_compare(base, FAILED, "--output", str(target), stdout=full.fileno())

    assert done.returncode == ExitCode.BACKEND_FAILURE
    assert b"standard output" in done.stderr
    assert isinstance(io.load_document(target), Comparison)


def test_a_terminal_that_cannot_show_the_text_does_not_change_the_verdict(
    base: Path, slower: Path
) -> None:
    done = real_compare(base, slower, stdout=subprocess.PIPE, env={"PYTHONIOENCODING": "ascii"})

    assert done.returncode == ExitCode.REGRESSION
    assert b"internal error" not in done.stderr
    assert b"Overall REGRESSION" in done.stdout


def test_a_reader_that_went_away_does_not_change_the_verdict(base: Path, slower: Path) -> None:
    # `netbench compare ... | head -1`, with pipefail. Closing first makes it certain, not a race.
    reader, writer = os.pipe()
    os.close(reader)
    try:
        done = real_compare(base, slower, stdout=writer)
    finally:
        os.close(writer)

    assert done.returncode == ExitCode.REGRESSION
    assert done.stderr == b""


def test_a_full_disk_on_stdout_is_said_plainly(base: Path, slower: Path) -> None:
    with Path("/dev/full").open("wb") as full:
        done = real_compare(base, slower, stdout=full.fileno())

    assert done.returncode == ExitCode.ENVIRONMENT
    assert b"standard output" in done.stderr
    assert b"Exception ignored" not in done.stderr
    assert b"internal error" not in done.stderr


# --- speed (NFR-PERF-002) ----------------------------------------------------------------------


def test_the_largest_result_takes_seconds_not_minutes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # A soft guard. The measurement against the 2 s budget was taken in T3.5.
    values = [18.0 + index % 7 * 0.1 for index in range(1000)]
    path = write(tmp_path / "large.json", document_with(values))
    started = time.monotonic()

    assert compare(path, path, "--json") == ExitCode.OK

    assert time.monotonic() - started < 30


def test_a_newer_minor_with_unknown_keys_can_still_be_compared(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # FR-RES-005. The sections compare reads again must not refuse what loading accepted.
    document = document_with(GOOD, schema_version="1.99")
    normalized = document["scenario"]["normalized"]
    normalized["thresholds"]["default"]["from_the_future"] = 1
    normalized["noise"]["from_the_future"] = 1
    path = write(tmp_path / "newer.json", document)

    assert compare(path, path, "--json") == ExitCode.OK
    assert "from_the_future" not in json.dumps(as_json(capsys)["policy"])


def test_the_number_of_cases_is_limited_as_in_a_scenario(
    tmp_path: Path, base: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # A hostile file must not mean hours of bootstrap: threat T7.
    def with_cases(count: int) -> Path:
        document = document_with(GOOD)
        document["cases"] = [
            {**copy.deepcopy(document["cases"][0]), "name": f"case-{index}"}
            for index in range(count)
        ]
        return write(tmp_path / f"{count}.json", document)

    assert compare(base, with_cases(16)) != ExitCode.INVALID_INPUT
    capsys.readouterr()

    assert compare(base, with_cases(17)) == ExitCode.INVALID_INPUT
    assert "cases" in capsys.readouterr().err


def test_the_number_of_metrics_of_a_case_is_limited(
    tmp_path: Path, base: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    def with_metrics(count: int) -> Path:
        document = document_with(GOOD)
        metrics = document["cases"][0]["metrics"]
        metrics += [{**metrics[0], "name": f"m{index}"} for index in range(count - len(metrics))]
        return write(tmp_path / f"{count}.json", document)

    assert compare(base, with_metrics(32)) != ExitCode.INVALID_INPUT
    capsys.readouterr()

    assert compare(base, with_metrics(33)) == ExitCode.INVALID_INPUT
    assert "cases[0].metrics" in capsys.readouterr().err


@pytest.mark.parametrize("depth", [100, 300, 5000])
def test_a_deeply_nested_result_is_refused_by_every_command(
    base: Path, tmp_path: Path, depth: int, capsys: pytest.CaptureFixture[str]
) -> None:
    # Loading accepted it, and the JSON writer then crashed on it with exit 70: threat T7.
    path = tmp_path / "deep.json"
    text = json.dumps(document_with(GOOD))
    inner = "[" * depth + "0" + "]" * depth
    path.write_text(
        text.replace('"normalized": {', f'"normalized": {{"x": {inner}, ', 1), encoding="utf-8"
    )

    assert compare(base, path) == ExitCode.INVALID_INPUT
    assert cli.main(["baseline", "show", str(path), "--json"]) == ExitCode.INVALID_INPUT
    assert "nested too deeply" in capsys.readouterr().err


def test_hostile_files_are_refused_by_the_command_too(
    base: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    hostile = tmp_path / "hostile.json"
    hostile.write_text('{"kind": ["x"]}', encoding="utf-8")

    assert compare(base, hostile) == ExitCode.INVALID_INPUT
    assert compare(hostile, base) == ExitCode.INVALID_INPUT
