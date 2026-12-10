# Covers: FR-RPT-003
"""``netbench report --format csv``: one row per sample per case per metric."""

import copy
import csv
import io as stdlib_io
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from helpers.golden import assert_golden
from helpers.result_fixtures import RESULTS

from netbench_ci import cli
from netbench_ci.exit_codes import ExitCode
from netbench_ci.issues import DocumentError
from netbench_ci.report import csv_export
from netbench_ci.results import io

REPORTS = RESULTS / "reports"
SUCCESS_FILE = RESULTS / "result-v1-success.json"
SUCCESS = json.loads(SUCCESS_FILE.read_text(encoding="utf-8"))
COMPARISON = RESULTS / "pairs" / "regression" / "expected-comparison.json"
COLUMNS = [
    *("run_id", "case", "metric", "unit", "phase", "index", "load", "value", "status", "reason")
]
DANGEROUS = ("=", "+", "-", "@", "\uff1d", "\uff0b", "\uff0d", "\uff20")


def rows_of(text: str) -> list[dict[str, str]]:
    return list(csv.DictReader(stdlib_io.StringIO(text)))


def report_csv(path: Path, capsys: pytest.CaptureFixture[str], *extra: str) -> str:
    assert cli.main(["report", str(path), "--format", "csv", *extra]) == ExitCode.OK
    return capsys.readouterr().out


def write(path: Path, document: dict[str, Any]) -> Path:
    path.write_text(json.dumps(document), encoding="utf-8")
    return path


@pytest.mark.parametrize(
    ("name", "file"),
    [
        ("result-success", "result-v1-success.json"),
        ("result-failed", "result-v1-failed.json"),
        ("result-interrupted", "result-v1-interrupted.json"),
        ("baseline", "baseline-v1.json"),
    ],
)
def test_the_csv_is_byte_identical(
    name: str, file: str, update_golden: bool, capsys: pytest.CaptureFixture[str]
) -> None:
    out = report_csv(RESULTS / file, capsys)

    assert_golden(REPORTS / f"{name}.csv", out, update=update_golden)


def test_the_header_is_the_documented_one(capsys: pytest.CaptureFixture[str]) -> None:
    out = report_csv(SUCCESS_FILE, capsys)

    assert out.splitlines()[0] == ",".join(COLUMNS)
    spec = (Path(__file__).parents[2] / "docs/design/CLI_SPEC.md").read_text(encoding="utf-8")
    assert ",".join(COLUMNS) in spec


def test_one_row_per_sample_per_case_per_metric(capsys: pytest.CaptureFixture[str]) -> None:
    rows = rows_of(report_csv(SUCCESS_FILE, capsys))

    expected = sum(
        len(metric["values"]) + len(metric["warmup_values"])
        for case in SUCCESS["cases"]
        for metric in case["metrics"]
    )
    assert len(rows) == expected
    assert {row["run_id"] for row in rows} == {SUCCESS["run"]["id"]}
    assert {row["phase"] for row in rows} == {"warmup", "measure"}
    assert {row["status"] for row in rows} == {"available"}
    assert {row["reason"] for row in rows} == {""}


def test_each_row_holds_exactly_the_stored_value(capsys: pytest.CaptureFixture[str]) -> None:
    rows = rows_of(report_csv(SUCCESS_FILE, capsys))

    for case in SUCCESS["cases"]:
        for metric in case["metrics"]:
            for phase, stored in (("warmup", "warmup_values"), ("measure", "values")):
                got = [
                    row
                    for row in rows
                    if row["case"] == case["name"]
                    and row["metric"] == metric["name"]
                    and row["phase"] == phase
                ]
                assert [int(row["index"]) for row in got] == list(range(len(metric[stored])))
                for row, value in zip(got, metric[stored], strict=True):
                    assert row["unit"] == metric["unit"]
                    if isinstance(value, str):
                        assert row["value"] == value
                    else:
                        assert float(row["value"]) == value


def test_numbers_are_exact_not_rounded(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    value = 18.1 + 1 / 3
    document = copy.deepcopy(SUCCESS)
    metric = document["cases"][0]["metrics"][0]
    metric["values"] = [value] * len(metric["values"])
    path = write(tmp_path / "exact.json", document)

    rows = rows_of(report_csv(path, capsys))

    assert any(row["value"] == repr(value) for row in rows)


def test_a_negative_number_stays_a_number(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    document = copy.deepcopy(SUCCESS)
    metric = document["cases"][0]["metrics"][0]
    metric["values"] = [-1.5] * len(metric["values"])
    path = write(tmp_path / "negative.json", document)

    rows = rows_of(report_csv(path, capsys))

    assert any(row["value"] == "-1.5" for row in rows)


def test_a_metric_with_no_samples_has_a_row_that_says_why(
    capsys: pytest.CaptureFixture[str],
) -> None:
    # Golden rule 1: not left out, and never a 0.
    rows = rows_of(report_csv(RESULTS / "result-v1-failed.json", capsys))

    failed = [row for row in rows if row["status"] == "error"]
    assert len(failed) == 3
    assert {row["case"] for row in failed} == {"udp-1500"}
    for row in failed:
        assert row["value"] == row["phase"] == row["index"] == ""
        assert row["reason"].startswith("bpftool prog run exited 1")


def test_a_run_interrupted_before_any_sample_is_only_such_rows(
    capsys: pytest.CaptureFixture[str],
) -> None:
    rows = rows_of(report_csv(RESULTS / "result-v1-interrupted.json", capsys))

    assert len(rows) == 9
    assert {row["status"] for row in rows} == {"unavailable"}
    assert {row["value"] for row in rows} == {""}


def test_a_baseline_exports_its_result(capsys: pytest.CaptureFixture[str]) -> None:
    baseline = report_csv(RESULTS / "baseline-v1.json", capsys)

    assert baseline == report_csv(SUCCESS_FILE, capsys)


def test_a_comparison_holds_no_samples(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["report", str(COMPARISON), "--format", "csv"]) == ExitCode.INVALID_INPUT

    captured = capsys.readouterr()
    assert captured.out == ""
    assert "no samples" in captured.err
    assert "hint: " in captured.err


def test_a_comparison_refused_writes_no_summary(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    target = tmp_path / "out.csv"
    arguments = ["report", str(COMPARISON), "--format", "csv", "--github-summary"]

    assert cli.main([*arguments, "--output", str(target)]) == ExitCode.INVALID_INPUT

    assert not summary.exists()
    assert not target.exists()


def test_output_writes_what_it_prints(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    target = tmp_path / "out.csv"

    out = report_csv(SUCCESS_FILE, capsys, "--output", str(target))

    assert target.read_text(encoding="utf-8") == out


def test_the_summary_stays_markdown(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))

    out = report_csv(SUCCESS_FILE, capsys, "--github-summary")

    assert out.startswith("run_id,")
    assert "## NetBench result: success" in summary.read_text(encoding="utf-8")


def test_csv_is_utf_8_whatever_the_locale_says(tmp_path: Path) -> None:
    document = copy.deepcopy(SUCCESS)
    document["cases"][0]["name"] = "kés😀"
    path = write(tmp_path / "unicode.json", document)

    done = subprocess.run(  # noqa: S603  (our own interpreter, our own arguments)
        [sys.executable, "-m", "netbench_ci", "report", str(path), "--format", "csv"],
        env={**os.environ, "PYTHONIOENCODING": "ascii"},
        capture_output=True,
        check=False,
        timeout=60,
    )

    assert done.returncode == ExitCode.OK
    assert "kés😀" in done.stdout.decode("utf-8")


# --- hostile files -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "value",
    [
        '=HYPERLINK("https://evil.example","x")',
        "+1+1",
        "-1+1",
        "@SUM(A1)",
        "   =1+1",
        "\uff1d1+1",
        "\uff0b1",
        "\uff0d1",
        "\uff20x",
    ],
)
def test_a_cell_cannot_be_a_formula_in_a_spreadsheet(
    value: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    document = copy.deepcopy(SUCCESS)
    case = document["cases"][0]
    case["name"] = value
    case["metrics"][0]["unit"] = value
    case["metrics"][1]["name"] = value
    case["metrics"][2]["values"] = [value] * len(case["metrics"][2]["values"])
    case["metrics"][2]["warmup_values"] = []
    path = write(tmp_path / "formula.json", document)

    rows = rows_of(report_csv(path, capsys))

    for row in rows:
        for column in ("case", "metric", "unit", "value"):
            assert not row[column].lstrip().startswith(DANGEROUS) or (
                column == "value" and row["metric"] != "xdp_action"
            ), row


def test_a_reason_cannot_be_a_formula_either(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    document = copy.deepcopy(SUCCESS)
    document["cases"][0]["metrics"][0].update(
        status="unavailable", reason="=1+1", values=[], warmup_values=[], summary=None
    )
    path = write(tmp_path / "formula.json", document)

    rows = rows_of(report_csv(path, capsys))

    assert any(row["reason"] == "'=1+1" for row in rows)


def strings_in(node: Any, path: tuple[str | int, ...] = ()) -> list[tuple[str | int, ...]]:
    if isinstance(node, dict):
        return [found for key, value in node.items() for found in strings_in(value, (*path, key))]
    if isinstance(node, list):
        return [found for i, value in enumerate(node) for found in strings_in(value, (*path, i))]
    return [path] if isinstance(node, str) else []


@pytest.mark.parametrize(
    "file", ["result-v1-success.json", "result-v1-failed.json", "result-v1-interrupted.json"]
)
def test_every_string_of_a_document_is_harmless(file: str) -> None:
    # Each string in turn, so a field added later is covered too.
    attack = "=cmd|calc\n,forged,row\r\n\x1b[2Kerased"
    original = json.loads((RESULTS / file).read_text(encoding="utf-8"))
    expected = len(
        rows_of(
            csv_export.render(io.parse_document(json.dumps(original).encode(), source="original"))
        )
    )  # type: ignore[arg-type]
    for path in strings_in(original):
        document = copy.deepcopy(original)
        node: Any = document
        for key in path[:-1]:
            node = node[key]
        node[path[-1]] = attack
        try:
            loaded = io.parse_document(json.dumps(document).encode(), source="attack")
        except DocumentError:
            continue
        out = csv_export.render(loaded)  # type: ignore[arg-type]
        assert "\x1b" not in out, path
        assert "\r" not in out, path
        # A value can only break the rows by adding lines.
        assert len(out.splitlines()) == expected + 1, path
        for row in rows_of(out):
            assert list(row) == COLUMNS
            assert None not in row.values(), path
            assert not any(cell.lstrip().startswith("=") for cell in row.values()), path


def test_a_huge_name_cannot_become_gigabytes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # A cell repeats per sample, so a long name is multiplied.
    document = copy.deepcopy(SUCCESS)
    document["cases"][0]["name"] = "x" * 1_000_000
    path = write(tmp_path / "huge.json", document)

    assert len(report_csv(path, capsys)) < 100_000
