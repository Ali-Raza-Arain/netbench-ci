# Covers: FR-RPT-001, FR-RPT-002, FR-RPT-004, NFR-UX-003, NFR-UX-004
"""``netbench report``: text and Markdown, from the document alone."""

import copy
import json
import os
import re
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from helpers.golden import assert_golden
from helpers.pair_fixtures import PAIRS, build_pairs
from helpers.result_fixtures import RESULTS
from markdown_it import MarkdownIt
from markdown_it.token import Token

from netbench_ci import cli
from netbench_ci.errors import HostEnvironmentError
from netbench_ci.exit_codes import ExitCode
from netbench_ci.issues import DocumentError
from netbench_ci.report import markdown, text
from netbench_ci.results import io

CASES = sorted(build_pairs())
REPORTS = RESULTS / "reports"
DOCUMENTS = {
    "result-success": RESULTS / "result-v1-success.json",
    "result-failed": RESULTS / "result-v1-failed.json",
    "result-interrupted": RESULTS / "result-v1-interrupted.json",
    "baseline": RESULTS / "baseline-v1.json",
}
COMPARISON = PAIRS / "regression" / "expected-comparison.json"
SUCCESS = json.loads(DOCUMENTS["result-success"].read_text(encoding="utf-8"))
SUFFIX = {"text": "txt", "markdown": "md"}


def report(path: Path | str, *extra: str) -> int:
    return cli.main(["report", str(path), *extra])


def write(path: Path, document: dict[str, Any]) -> Path:
    path.write_text(json.dumps(document), encoding="utf-8")
    return path


def as_document(path: Path) -> dict[str, Any]:
    document: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return document


# --- golden files ------------------------------------------------------------------------------


@pytest.mark.parametrize("fmt", SUFFIX)
@pytest.mark.parametrize("name", DOCUMENTS)
def test_a_result_or_baseline_report_is_byte_identical(
    name: str, fmt: str, update_golden: bool, capsys: pytest.CaptureFixture[str]
) -> None:
    assert report(DOCUMENTS[name], "--format", fmt) == ExitCode.OK

    golden = REPORTS / f"{name}.{SUFFIX[fmt]}"
    assert_golden(golden, capsys.readouterr().out, update=update_golden)


@pytest.mark.parametrize("fmt", SUFFIX)
@pytest.mark.parametrize("case", CASES)
def test_a_comparison_report_is_byte_identical(
    case: str,
    fmt: str,
    update_golden: bool,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(PAIRS / case)

    assert report("expected-comparison.json", "--format", fmt) == ExitCode.OK

    golden = PAIRS / case / f"report.{SUFFIX[fmt]}"
    assert_golden(golden, capsys.readouterr().out, update=update_golden)


# --- what a report is --------------------------------------------------------------------------


def test_the_format_defaults_to_text(capsys: pytest.CaptureFixture[str]) -> None:
    report(COMPARISON)

    out = capsys.readouterr().out
    assert out.startswith("Baseline ")
    assert "## " not in out


def test_a_regression_is_rendered_with_exit_0(capsys: pytest.CaptureFixture[str]) -> None:
    # Rendering only. `compare` is the gate; CI runs this step with `if: always()`.
    assert report(COMPARISON) == ExitCode.OK
    assert "Overall REGRESSION → exit 1" in capsys.readouterr().out


@pytest.mark.parametrize(
    "file",
    ["doctor-v1.json", "plan-v1.json", "validation-v1.json", "result-v2-unknown-major.json"],
)
def test_another_kind_of_document_is_exit_2(file: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert report(RESULTS / file) == ExitCode.INVALID_INPUT

    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.startswith("error: ")


def test_a_missing_or_broken_file_is_exit_2(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    broken = tmp_path / "broken.json"
    broken.write_text("{", encoding="utf-8")

    assert report(tmp_path / "missing.json") == ExitCode.INVALID_INPUT
    assert report(broken) == ExitCode.INVALID_INPUT


def test_help_has_an_example(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["report", "--help"]) == 0
    assert "example" in capsys.readouterr().out.lower()


def test_rendering_starts_no_process_and_writes_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def forbidden(*args: object, **kwargs: object) -> None:
        raise AssertionError("report must not start a process")

    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.chdir(tmp_path)

    # A forbidden call would show as an internal error: exit 70.
    assert report(COMPARISON) == ExitCode.OK
    assert report(COMPARISON, "--format", "markdown") == ExitCode.OK
    assert list(tmp_path.iterdir()) == []


# --- FR-RPT-004: the document's numbers, not new ones ------------------------------------------


def test_a_comparison_is_shown_as_stored(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    document = as_document(COMPARISON)
    row = next(row for row in document["metrics"] if row["gating"])
    row["baseline"].update(median=999.0, iqr=7.0, cv_pct=3.25, warmup_count=9, outlier_count=8)
    row["abs_delta"] = 123.0
    path = write(tmp_path / "edited.json", document)

    report(path)

    out = capsys.readouterr().out
    assert "999 ns" in out
    assert "+123 ns" in out
    assert "IQR 7 ns, CV 3.2%, outliers 8" in out
    assert "warm-up 9" in out


def test_a_result_is_shown_as_stored(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    document = copy.deepcopy(SUCCESS)
    document["cases"][0]["metrics"][0]["summary"].update(median=999.0, iqr=7.0, cv_pct=3.25)
    path = write(tmp_path / "edited.json", document)

    report(path)

    out = capsys.readouterr().out
    assert "999 ns" in out
    assert "7 ns" in out
    assert "3.2%" in out


# Covers: FR-RPT-001 (ADR-0011: how many loads took the samples)
def test_a_result_from_before_loads_shows_no_loads_line(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    document = copy.deepcopy(SUCCESS)
    del document["scenario"]["normalized"]["run"]["loads"]
    for sample in document["samples"]:
        del sample["load"]

    assert report(write(tmp_path / "old.json", document)) == ExitCode.OK

    assert "Loads" not in capsys.readouterr().out


def test_a_run_that_measured_fewer_loads_than_planned_says_so(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    document = copy.deepcopy(SUCCESS)
    document["samples"] = [s for s in document["samples"] if s["load"] == 0]

    assert report(write(tmp_path / "short.json", document)) == ExitCode.OK

    assert "1 of 2 measured, each a fresh load of the program" in capsys.readouterr().out


# --- METHODOLOGY § 8, NFR-UX-003: what each report must show -----------------------------------


@pytest.mark.parametrize("fmt", SUFFIX)
def test_a_result_report_discloses_each_metric(
    fmt: str, capsys: pytest.CaptureFixture[str]
) -> None:
    report(DOCUMENTS["result-success"], "--format", fmt)

    out = capsys.readouterr().out
    plain = out.replace("\\", "")
    for column in ("case", "metric", "status", "n", "warm-up", "median", "IQR", "CV", "outliers"):
        assert column in plain
    assert "18 ns" in plain
    assert "55.5556 Mpps" in plain
    assert "2.5%" in plain
    assert "XDP_DROP" in plain
    assert "1000000 per sample" in plain
    assert "bpf_prog_test_run duration" in plain
    assert "kernel 6.8.0-45-generic" in plain


@pytest.mark.parametrize("fmt", SUFFIX)
def test_a_comparison_report_discloses_each_metric(
    fmt: str, capsys: pytest.CaptureFixture[str]
) -> None:
    report(COMPARISON, "--format", fmt)

    plain = capsys.readouterr().out.replace("\\", "")
    assert "n=5, warm-up 0, IQR 0 ns, CV 0.4%, outliers 1" in plain
    assert "1000000 per sample" in plain
    assert "bpf_prog_test_run duration" in plain
    assert "CV within a load up to 5%, at least 5 samples" in plain
    assert "5% & 1 ns" in plain
    assert "CI excludes 0" in plain


def test_a_step_that_makes_an_outlier_is_explained_not_alarmed_about(
    capsys: pytest.CaptureFixture[str],
) -> None:
    # METHODOLOGY § 9: with an IQR of 0, any step is an outlier. That says little about the host.
    report(COMPARISON)

    assert "read the outlier count together with the CV" in capsys.readouterr().out


def test_no_such_note_where_it_does_not_apply(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    document = as_document(COMPARISON)
    for row in document["metrics"]:
        for side in (row["baseline"], row["current"]):
            if side is not None:
                side["outlier_count"] = 0
    path = write(tmp_path / "calm.json", document)

    report(path)

    assert "outlier count together" not in capsys.readouterr().out


def test_a_result_with_no_such_outliers_has_no_note(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    document = copy.deepcopy(SUCCESS)
    for case in document["cases"]:
        for metric in case["metrics"]:
            if metric["summary"] is not None:
                metric["summary"]["outliers"] = []
    path = write(tmp_path / "calm.json", document)

    report(path)

    assert "outlier count together" not in capsys.readouterr().out


def test_a_baseline_has_the_warnings_of_its_result(capsys: pytest.CaptureFixture[str]) -> None:
    report(DOCUMENTS["baseline"], "--format", "markdown")

    captured = capsys.readouterr()
    assert "load average rose" in captured.err
    assert "load average rose" in captured.out


@pytest.mark.parametrize("fmt", SUFFIX)
def test_a_baseline_name_that_looks_like_a_link_stays_text(
    fmt: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # Its pattern allows this, so the attack on every string never gets here.
    document = as_document(DOCUMENTS["baseline"])
    document["name"] = "www.evil.example"
    path = write(tmp_path / "b.json", document)

    report(path, "--format", fmt)

    out = capsys.readouterr().out
    if fmt == "markdown":
        assert "www." not in out
        assert out.count("www\\.evil\\.example") == 2
    else:
        assert "Baseline       www.evil.example, saved" in out


@pytest.mark.parametrize(
    ("before", "after", "shown"),
    [
        (1000, 2000, "baseline 1000, current 2000, per sample"),
        (1000, None, "baseline 1000, current not used, per sample"),
        (None, None, None),
    ],
)
def test_the_repeat_of_each_side_is_shown_when_they_differ(
    before: int | None,
    after: int | None,
    shown: str | None,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    document = as_document(COMPARISON)
    document["baseline"]["repeat"] = before
    document["current"]["repeat"] = after
    path = write(tmp_path / "c.json", document)

    report(path)

    out = capsys.readouterr().out
    if shown is None:
        assert "Repeat" not in out
    else:
        assert f"Repeat         {shown}" in out


def test_a_value_that_is_missing_says_so(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    document = as_document(COMPARISON)
    document["compatibility"]["status"] = "compatible_with_warnings"
    document["compatibility"]["mismatches"] = [
        {
            "field": "environment.cpu.boost",
            "baseline": "enabled",
            "current": None,
            "severity": "warn",
            "allowed": False,
            "reason": "current: no such file",
        }
    ]
    path = write(tmp_path / "c.json", document)

    report(path)

    assert "warn: environment.cpu.boost enabled → missing (current: no such file)" in (
        capsys.readouterr().out
    )


def test_a_full_disk_on_stdout_is_said_plainly(tmp_path: Path) -> None:
    with Path("/dev/full").open("wb") as full:
        done = subprocess.run(  # noqa: S603  (our own interpreter, our own arguments)
            [sys.executable, "-m", "netbench_ci", "report", str(COMPARISON)],
            stdout=full.fileno(),
            stderr=subprocess.PIPE,
            check=False,
            timeout=60,
        )

    assert done.returncode == ExitCode.ENVIRONMENT
    assert b"standard output" in done.stderr
    assert b"internal error" not in done.stderr


def test_a_null_cv_says_so(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    document = copy.deepcopy(SUCCESS)
    document["cases"][0]["metrics"][0]["summary"]["cv_pct"] = None
    path = write(tmp_path / "no-cv.json", document)

    report(path)

    assert "n/a" in capsys.readouterr().out


def test_a_backend_with_no_repeat_and_no_program_shows_neither(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    document = copy.deepcopy(SUCCESS)
    document["program"] = None
    document["scenario"]["normalized"]["run"]["repeat"] = None
    path = write(tmp_path / "lab.json", document)

    assert report(path) == ExitCode.OK

    out = capsys.readouterr().out
    assert "Repeat" not in out
    assert "Program" not in out


def test_a_failed_run_says_what_went_wrong(capsys: pytest.CaptureFixture[str]) -> None:
    report(DOCUMENTS["result-failed"])

    out = capsys.readouterr().out
    assert "failed → exit 4" in out
    assert "BackendError: functional check failed" in out
    assert "numbers from this run are not compared" in out
    assert "udp-64 expect_action: fail, expected XDP_DROP, observed XDP_PASS" in out
    assert "udp-1500 prog_ns_per_packet: error: bpftool prog run exited 1" in out


def test_a_cleanup_failure_gives_the_command_to_fix_it(capsys: pytest.CaptureFixture[str]) -> None:
    # Golden rule 5: never hide a cleanup failure.
    report(DOCUMENTS["result-interrupted"])

    out = capsys.readouterr().out
    assert "interrupted → exit 130" in out
    assert "failed" in out
    assert "Device or resource busy" in out
    assert "sudo rm -r /sys/fs/bpf/netbench-1a2b3c4d" in out


def test_a_baseline_says_it_is_one(capsys: pytest.CaptureFixture[str]) -> None:
    report(DOCUMENTS["baseline"])

    out = capsys.readouterr().out
    assert "Baseline       main, saved 2026-11-15T10:20:00.000Z by 0.2.0" in out
    assert "micro-xdp-parse-drop" in out


def test_verbose_adds_what_never_decides_anything(capsys: pytest.CaptureFixture[str]) -> None:
    report(COMPARISON)
    quiet = capsys.readouterr().out
    cli.main(["-v", "report", str(COMPARISON)])
    verbose = capsys.readouterr().out

    assert "labels.git_sha" not in quiet
    assert "prog_mpps_single_core" not in quiet
    assert "labels.git_sha" in verbose
    assert "prog_mpps_single_core" in verbose


# --- compare keeps its short form --------------------------------------------------------------


def compare_regression(*extra: str) -> list[str]:
    pair = PAIRS / "regression"
    return [
        "compare",
        "--baseline",
        str(pair / "baseline.json"),
        "--current",
        str(pair / "current.json"),
        *extra,
    ]


def test_compare_adds_the_disclosure_only_with_verbose(capsys: pytest.CaptureFixture[str]) -> None:
    cli.main(compare_regression())
    short = capsys.readouterr().out
    cli.main(["-v", *compare_regression()])
    long = capsys.readouterr().out

    assert "Samples" not in short
    assert "1000000 per sample" not in short
    assert "Samples" in long
    assert "1000000 per sample" in long


def test_the_document_records_each_side_from_its_values(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # Threat T7: a stored summary is not trusted, here as for the verdicts.
    baseline = as_document(PAIRS / "regression" / "baseline.json")
    baseline["cases"][0]["metrics"][0]["summary"]["iqr"] = 999.0
    baseline["cases"][0]["metrics"][0]["warmup_values"] = [100.0, 100.0]
    path = write(tmp_path / "edited.json", baseline)
    pair = PAIRS / "regression"

    cli.main(
        ["compare", "--baseline", str(path), "--current", str(pair / "current.json"), "--json"]
    )

    document = json.loads(capsys.readouterr().out)
    row = document["metrics"][0]
    assert row["method"].startswith("bpf_prog_test_run duration")
    assert row["baseline"]["iqr"] == 0.0
    assert row["baseline"]["warmup_count"] == 2
    assert row["baseline"]["outlier_count"] == 1
    assert document["baseline"]["repeat"] == 1000000
    assert document["current"]["repeat"] == 1000000


@pytest.mark.parametrize(
    "run", [5, {"repeat": "x"}, {"repeat": True}, {"repeat": 1.5}, None], ids=repr
)
def test_a_result_with_a_damaged_run_section_is_refused(
    tmp_path: Path, run: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    document = copy.deepcopy(SUCCESS)
    document["scenario"]["normalized"]["run"] = run
    path = write(tmp_path / "damaged.json", document)

    assert report(path) == ExitCode.INVALID_INPUT
    assert "normalized.run" in capsys.readouterr().err


def test_numbers_too_extreme_for_an_iqr_are_no_crash(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    baseline = as_document(PAIRS / "regression" / "baseline.json")
    # Out of order, or the mean would overflow first. Only the quartiles go past the largest float.
    values = [-1e308, 1e308, -1e308, 1e308, -1e308, 1e308]
    baseline["cases"][0]["metrics"][0].update(values=values)
    baseline["cases"][0]["metrics"][0]["summary"]["n"] = len(values)
    path = write(tmp_path / "extreme.json", baseline)
    pair = PAIRS / "regression"

    code = cli.main(["compare", "--baseline", str(path), "--current", str(pair / "current.json")])

    assert code == ExitCode.INCONCLUSIVE
    assert "too extreme" in capsys.readouterr().out


# --- NFR-UX-004: told apart by words, with no color --------------------------------------------


@pytest.mark.parametrize("fmt", SUFFIX)
def test_every_outcome_has_its_own_word_and_no_color(
    fmt: str,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("NO_COLOR", "1")
    words = {
        "pass": "pass",
        "regression": "REGRESSION",
        "improvement": "improvement",
        "inconclusive-noise": "inconclusive",
        "metric-error": "ERROR",
    }
    for case, word in words.items():
        report(PAIRS / case / "expected-comparison.json", "--format", fmt)
        out = capsys.readouterr().out
        assert word in out
        assert "\x1b" not in out

    document = copy.deepcopy(SUCCESS)
    document["cases"][0]["metrics"][0].update(
        status="unsupported", reason="no", values=[], warmup_values=[], summary=None
    )
    report(write(tmp_path / "unsupported.json", document), "--format", fmt)
    assert "unsupported" in capsys.readouterr().out


# --- warnings ----------------------------------------------------------------------------------


def test_warnings_go_to_stderr_and_into_markdown(capsys: pytest.CaptureFixture[str]) -> None:
    path = PAIRS / "incompatible-kernel" / "expected-comparison.json"

    report(path)
    captured = capsys.readouterr()
    assert "warning: nothing was judged" in captured.err
    assert "nothing was judged" not in captured.out

    report(path, "--format", "markdown")
    captured = capsys.readouterr()
    assert "warning: nothing was judged" in captured.err
    assert "### Warnings" in captured.out
    assert "nothing was judged" in captured.out


def test_a_result_warning_reaches_a_report(capsys: pytest.CaptureFixture[str]) -> None:
    report(DOCUMENTS["result-success"], "--format", "markdown")

    captured = capsys.readouterr()
    assert "load average rose" in captured.err
    assert "load average rose" in captured.out


def test_many_warnings_do_not_flood(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    document = copy.deepcopy(SUCCESS)
    document["warnings"] = [{"code": "x", "message": "y" * 1000}] * 5000
    path = write(tmp_path / "loud.json", document)

    report(path, "--format", "markdown")

    captured = capsys.readouterr()
    assert len(captured.err) < 50_000
    assert len(captured.out) < 60_000
    assert "4900 more" in captured.err
    assert "4900 more" in captured.out


# --- --output ----------------------------------------------------------------------------------


@pytest.mark.parametrize("fmt", SUFFIX)
def test_output_writes_what_it_prints(
    fmt: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    target = tmp_path / "sub" / "report.out"

    assert report(COMPARISON, "--format", fmt, "--output", str(target)) == ExitCode.OK

    assert target.read_text(encoding="utf-8") == capsys.readouterr().out


def test_output_never_overwrites_the_file_it_renders(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = write(tmp_path / "c.json", as_document(COMPARISON))
    before = path.read_bytes()
    link = tmp_path / "link.json"
    link.symlink_to(path)

    assert report(path, "--output", str(path)) == ExitCode.INVALID_INPUT
    assert report(path, "--output", str(link)) == ExitCode.INVALID_INPUT

    assert path.read_bytes() == before
    assert "--output" in capsys.readouterr().err


def test_an_output_that_cannot_be_written_is_found_first(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    special = tmp_path / "fifo"
    os.mkfifo(special)

    assert report(COMPARISON, "--output", str(special)) == ExitCode.ENVIRONMENT

    captured = capsys.readouterr()
    assert captured.out == ""
    assert stat.S_ISFIFO(special.lstat().st_mode)


def test_an_output_that_fails_at_the_end_keeps_stdout(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def full_disk(*args: object) -> None:
        raise HostEnvironmentError("cannot write: no space left")

    monkeypatch.setattr(io, "write_atomic", full_disk)

    assert report(COMPARISON, "--output", str(tmp_path / "r.txt")) == ExitCode.ENVIRONMENT

    captured = capsys.readouterr()
    assert "Overall REGRESSION" in captured.out
    assert "no space left" in captured.err


# --- --github-summary --------------------------------------------------------------------------


def test_the_summary_needs_its_variable(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    assert report(COMPARISON, "--github-summary") == ExitCode.ENVIRONMENT
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", "")
    assert report(COMPARISON, "--github-summary") == ExitCode.ENVIRONMENT

    captured = capsys.readouterr()
    assert captured.out == ""
    assert "GITHUB_STEP_SUMMARY" in captured.err


def test_the_summary_is_appended_as_markdown_whatever_the_format(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    summary = tmp_path / "summary.md"
    summary.write_text("earlier step", encoding="utf-8")
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))

    assert report(COMPARISON, "--github-summary") == ExitCode.OK
    text_out = capsys.readouterr().out
    assert report(COMPARISON, "--format", "markdown", "--github-summary") == ExitCode.OK
    markdown_out = capsys.readouterr().out

    written = summary.read_text(encoding="utf-8")
    assert text_out.startswith("Baseline ")
    assert written.startswith("earlier step\n\n## NetBench comparison: REGRESSION")
    assert written.count("## NetBench comparison") == 2
    assert written.endswith(markdown_out)


def test_a_summary_that_is_no_regular_file_is_refused_without_a_hang(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    special = tmp_path / "fifo"
    os.mkfifo(special)
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(special))
    assert report(COMPARISON, "--github-summary") == ExitCode.ENVIRONMENT

    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(tmp_path))
    assert report(COMPARISON, "--github-summary") == ExitCode.ENVIRONMENT

    assert "cannot append" in capsys.readouterr().err


def test_a_summary_and_an_output_are_each_attempted(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(tmp_path))  # a directory: the append fails
    target = tmp_path / "r.txt"

    assert report(COMPARISON, "--github-summary", "--output", str(target)) == ExitCode.ENVIRONMENT
    assert target.is_file()


# --- Markdown from a hostile file --------------------------------------------------------------

HOSTILE = [
    "![pixel](https://evil.example/x.png)",
    "[click](https://evil.example)",
    "<img src=x onerror=alert(1)>",
    "<!-- hide -->",
    "https://evil.example/auto",
    "www.evil.example",
    "someone@evil.example",
    "@maintainer",
    "`code`",
    "**bold**",
    "$math$",
    "a|b",
    "&lt;tag&gt;",
    "line\nbreak\n## forged heading",
    "\x1b[2Kerased",
]


def unescaped(pattern: str, text: str) -> list[str]:
    return re.findall(rf"(?<!\\){pattern}", text)


def assert_no_markup(out: str) -> None:
    assert "\x1b" not in out
    for forbidden in ("<", "](", "`", "$", "https://", "www.", "@", "&lt;", "**bold"):
        assert not unescaped(re.escape(forbidden), out), forbidden


@pytest.mark.parametrize("value", HOSTILE)
def test_no_field_of_a_result_can_inject_markdown(
    value: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    document = copy.deepcopy(SUCCESS)
    case = document["cases"][0]
    case["name"] = value
    case["metrics"][0]["unit"] = value
    case["metrics"][0]["method"] = value
    case["checks"][0].update(expected=value, observed=[value], status="fail")
    document["run"].update(status="failed", exit_code=4)
    document["run"]["error"] = {"type": value, "message": value, "hint": value}
    case["metrics"][1].update(
        status="unavailable", reason=value, values=[], warmup_values=[], summary=None
    )
    case["metrics"][2]["values"] = [value] * len(case["metrics"][2]["values"])
    case["metrics"][2]["warmup_values"] = []
    document["labels"]["git_sha"] = value
    document["warnings"] = [{"code": "x", "message": value}]
    document["environment"]["kernel"]["release"] = value
    document["program"]["name"] = value
    document["cleanup"]["status"] = "failed"
    document["cleanup"]["resources"][0].update(status="failed", error=value, manual_hint=value)
    document["tool"]["version"] = value
    path = write(tmp_path / "hostile.json", document)

    assert report(path, "--format", "markdown") == ExitCode.OK

    captured = capsys.readouterr()
    assert_no_markup(captured.out)
    assert "\x1b" not in captured.err
    assert_tables_keep_their_shape(captured.out)


@pytest.mark.parametrize("value", HOSTILE)
def test_no_field_of_a_comparison_can_inject_markdown(
    value: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    document = as_document(PAIRS / "incompatible-allowed-kernel" / "expected-comparison.json")
    document["baseline"]["ref"] = value
    document["current"]["ref"] = value
    for row in document["metrics"]:
        row.update(case=value, name=value, unit=value, method=value, reasons=[value])
    for mismatch in document["compatibility"]["mismatches"]:
        mismatch.update(field=value, baseline=value, current=value, reason=value)
    document["warnings"] = [{"code": "x", "message": value}]
    path = write(tmp_path / "hostile.json", document)

    assert report(path, "--format", "markdown") == ExitCode.OK

    captured = capsys.readouterr()
    assert_no_markup(captured.out)
    assert "\x1b" not in captured.err
    assert_tables_keep_their_shape(captured.out)


def assert_tables_keep_their_shape(out: str) -> None:
    rows = [line for line in out.splitlines() if line.startswith("|")]
    assert rows
    assert len({len(unescaped(r"\|", line)) for line in rows}) == 1
    assert all(
        line.startswith(("## ", "### ", "- ", "  - ", "|", "**")) or not line
        for line in out.splitlines()
    )


# --- the same, through a real Markdown parser ----------------------------------------------------

PARSER = MarkdownIt("commonmark", {"html": True}).enable(
    "table"
)  # html: what GitHub then sanitizes
ATTACK = (
    "![p](https://evil.example/x.png) [c](https://evil.example) <img src=x onerror=a()> <!-- h --> "
    "<script>a()</script> <https://evil.example/auto> @someone `code` **bold** $m$ a|b &lt;t&gt; "
    "www.evil.example x@evil.example \n## forged\n| a | b |\n\x1b[2Kerased"
)
BLOCKS = {
    "heading",
    "paragraph",
    "inline",
    "bullet_list",
    "list_item",
    "table",
    "thead",
    "tbody",
    "tr",
    "th",
    "td",
}
INLINE = {"text", "text_special", "softbreak", "strong_open", "strong_close"}


def strings_in(node: Any, path: tuple[str | int, ...] = ()) -> list[tuple[str | int, ...]]:
    if isinstance(node, dict):
        return [found for key, value in node.items() for found in strings_in(value, (*path, key))]
    if isinstance(node, list):
        return [found for i, value in enumerate(node) for found in strings_in(value, (*path, i))]
    return [path] if isinstance(node, str) else []


def problems_in(rendered: str) -> list[str]:
    tokens = PARSER.parse(rendered)
    found = [
        f"block {token.type}"
        for token in tokens
        if token.type.removesuffix("_open").removesuffix("_close") not in BLOCKS
    ]
    for index, token in enumerate(tokens):
        found += [
            f"inline {child.type}: {child.content}"
            for child in token.children or []
            if child.type not in INLINE
        ]
        if token.type == "heading_open" and "forged" in tokens[index + 1].content:
            found.append("a forged heading")
    return found + [f"a table row of {n} cells" for n in cell_counts(tokens) if n != 9]


def cell_counts(tokens: list[Token]) -> list[int]:
    counts = []
    for token in tokens:
        if token.type == "tr_open":
            counts.append(0)
        elif token.type in ("th_open", "td_open"):
            counts[-1] += 1
    return counts


@pytest.mark.parametrize(
    "file",
    [
        "result-v1-success.json",
        "result-v1-failed.json",
        "result-v1-interrupted.json",
        "baseline-v1.json",
        "pairs/incompatible-allowed-kernel/expected-comparison.json",
        "pairs/metric-error/expected-comparison.json",
    ],
)
def test_every_string_of_a_document_is_harmless_in_both_formats(file: str) -> None:
    # Not a list of fields somebody remembered: each string in turn, so a new field is covered too.
    original = as_document(RESULTS / file)
    judged = 0
    for path in strings_in(original):
        document = copy.deepcopy(original)
        node: Any = document
        for key in path[:-1]:
            node = node[key]
        node[path[-1]] = ATTACK
        try:
            loaded = io.parse_document(json.dumps(document).encode(), source="attack")
        except DocumentError:
            continue  # validation refused it, which is fine too
        judged += 1
        rendered = markdown.render(loaded, verbose=True)  # type: ignore[arg-type]
        plain = text.render(loaded, verbose=True)  # type: ignore[arg-type]
        assert "\x1b" not in rendered + plain, path
        assert problems_in(rendered) == [], path
    assert judged > 50


def test_the_attack_is_a_real_one_without_the_escaping() -> None:
    # A check that cannot fail proves nothing. Escaping off: the parser must see the attack.
    unsafe = f"| case |\n| --- |\n| {ATTACK.replace(chr(10), ' ').replace(chr(27), '')} |\n"

    assert any(problem.startswith("inline ") for problem in problems_in(unsafe))
    assert "a forged heading" in problems_in("## forged\n")


@pytest.mark.parametrize(
    "value",
    [v for v in HOSTILE if "\n" not in v and "\x1b" not in v] + ["a_b|c.json", "x\\y", "50% [ok]"],
)
def test_escaped_text_reads_as_written_once_rendered(
    value: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    document = as_document(COMPARISON)
    document["metrics"][0]["case"] = value
    path = write(tmp_path / "c.json", document)

    report(path, "--format", "markdown")

    tokens = PARSER.parse(capsys.readouterr().out)
    first_row = next(i for i, t in enumerate(tokens) if t.type == "td_open")
    assert tokens[first_row + 1].children is not None
    assert "".join(child.content for child in tokens[first_row + 1].children) == value


def test_a_check_with_nothing_expected_says_so(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    document = copy.deepcopy(SUCCESS)
    document["cases"][0]["checks"][0].update(expected=None, observed=[], status="skip")
    path = write(tmp_path / "c.json", document)

    report(path)

    out = capsys.readouterr().out
    assert "expect_action: skip, expected nothing, observed nothing" in out
    assert "None" not in out


def test_escaped_text_still_reads_as_written(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    document = as_document(COMPARISON)
    document["baseline"]["ref"] = "a_b|c.json"
    path = write(tmp_path / "c.json", document)

    report(path, "--format", "markdown")

    assert "a\\_b\\|c\\.json" in capsys.readouterr().out


@pytest.mark.parametrize("fmt", SUFFIX)
def test_a_huge_value_does_not_flood(
    fmt: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    huge = "x" * 100_000
    document = copy.deepcopy(SUCCESS)
    document["cases"][0]["name"] = huge
    document["cases"][0]["metrics"][0]["method"] = huge
    document["labels"]["git_sha"] = huge
    document["environment"]["kernel"]["release"] = huge
    document["tool"]["version"] = huge
    path = write(tmp_path / "huge.json", document)

    report(path, "--format", fmt)

    assert len(capsys.readouterr().out) < 12_000


@pytest.mark.parametrize("fmt", SUFFIX)
def test_many_mismatches_do_not_flood(
    fmt: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    document = as_document(COMPARISON)
    document["compatibility"]["status"] = "compatible_with_warnings"
    mismatch = {
        "field": "environment.tools.x",
        "baseline": "1",
        "current": "2",
        "severity": "warn",
        "allowed": False,
        "reason": None,
    }
    document["compatibility"]["mismatches"] = [mismatch] * 5000
    path = write(tmp_path / "many.json", document)

    report(path, "--format", fmt)

    out = capsys.readouterr().out
    assert len(out) < 30_000
    assert "4900 more" in out
