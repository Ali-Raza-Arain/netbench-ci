# Covers: F-36, FR-CMP-005, FR-CMP-008, FR-RPT-001, FR-RPT-002, FR-RPT-003
"""Several packets in one scenario: each case judged by itself, and reports grouped by case."""

import copy
import csv
import io
import json
from pathlib import Path
from typing import Any

import pytest
from helpers.pair_fixtures import build_pairs
from helpers.result_fixtures import available_metrics

from netbench_ci import cli
from netbench_ci.exit_codes import ExitCode

STEADY = [100.0, 100.0, 101.0, 100.0, 100.0]
PAIR = build_pairs()["pass"]
CASES = ("udp-64", "udp-1500", "udp-other-port")
NS = "prog_ns_per_packet"


def measured(values: list[float], factor: float) -> list[float]:
    return [value * factor for value in values]


def with_numbers(document: dict[str, Any], numbers: dict[str, list[float]]) -> dict[str, Any]:
    changed = copy.deepcopy(document)
    for case in changed["cases"]:
        if case["name"] in numbers:
            action = case["metrics"][2]["values"][0]
            case["metrics"] = available_metrics(numbers[case["name"]], [], action)
    return changed


@pytest.fixture
def mix(tmp_path: Path) -> tuple[Path, Path]:
    """Each packet costs something else, and each changes in its own way."""
    baseline = with_numbers(
        PAIR.baseline,
        {
            "udp-64": STEADY,
            "udp-1500": measured(STEADY, 2),
            "udp-other-port": measured(STEADY, 0.5),
        },
    )
    current = with_numbers(
        PAIR.current,
        {
            "udp-64": measured(STEADY, 1.2),  # worse
            "udp-1500": measured(STEADY, 2),  # the same
            "udp-other-port": measured(STEADY, 0.4),  # better
        },
    )
    return write(tmp_path / "b.json", baseline), write(tmp_path / "c.json", current)


def write(path: Path, document: dict[str, Any]) -> Path:
    path.write_text(json.dumps(document), encoding="utf-8")
    return path


def compared(
    baseline: Path, current: Path, capsys: pytest.CaptureFixture[str], *extra: str
) -> tuple[int, dict[str, Any]]:
    arguments = ["compare", "--baseline", str(baseline), "--current", str(current), "--json"]
    code = cli.main([*arguments, *extra])
    document: dict[str, Any] = json.loads(capsys.readouterr().out)
    return code, document


def gating(document: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {row["case"]: row for row in document["metrics"] if row["gating"]}


def contiguous(names: list[str]) -> bool:
    """Each name appears in one run, never coming back after another."""
    seen: list[str] = []
    for name in names:
        if not seen or seen[-1] != name:
            if name in seen:
                return False
            seen.append(name)
    return True


# --- compared per case -------------------------------------------------------------------------


def test_each_case_is_judged_by_its_own_numbers(
    mix: tuple[Path, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    code, document = compared(*mix, capsys)
    rows = gating(document)

    assert code == ExitCode.REGRESSION
    assert rows["udp-64"]["verdict"] == "regression"
    assert rows["udp-64"]["baseline"]["median"] == 100.0
    assert rows["udp-64"]["current"]["median"] == 120.0
    assert rows["udp-1500"]["verdict"] == "pass"
    assert rows["udp-1500"]["baseline"]["median"] == 200.0
    assert rows["udp-1500"]["abs_delta"] == 0.0
    assert rows["udp-other-port"]["verdict"] == "improvement"
    assert rows["udp-other-port"]["baseline"]["median"] == 50.0
    assert rows["udp-other-port"]["current"]["median"] == 40.0


def test_cases_are_matched_by_name_not_by_position(
    mix: tuple[Path, Path], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    baseline, current = mix
    document = json.loads(current.read_text(encoding="utf-8"))
    document["cases"].reverse()
    reordered = write(tmp_path / "reordered.json", document)

    code, comparison = compared(baseline, reordered, capsys)
    rows = gating(comparison)

    assert code == ExitCode.REGRESSION
    assert rows["udp-64"]["verdict"] == "regression"
    assert rows["udp-1500"]["abs_delta"] == 0.0
    assert rows["udp-other-port"]["verdict"] == "improvement"


def test_one_worse_case_is_not_hidden_by_the_better_ones(
    mix: tuple[Path, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    # The point of a packet mix: no average over the cases could show this.
    code, document = compared(*mix, capsys)

    assert code == ExitCode.REGRESSION
    assert document["verdict"] == "regression"


def test_dropping_a_case_cannot_turn_a_build_green(
    mix: tuple[Path, Path], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # The worse case is gone, so what is left looks fine. It must not pass.
    baseline, current = mix
    document = json.loads(current.read_text(encoding="utf-8"))
    document["cases"] = [case for case in document["cases"] if case["name"] != "udp-64"]
    dropped = write(tmp_path / "dropped.json", document)

    code, comparison = compared(baseline, dropped, capsys)
    row = gating(comparison)["udp-64"]

    assert code == ExitCode.INCONCLUSIVE
    assert row["verdict"] == "inconclusive"
    assert row["reasons"] == ["missing on current"]
    assert row["current"] is None


def test_a_case_only_the_current_has_is_not_judged_either(
    mix: tuple[Path, Path], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    baseline, current = mix
    document = json.loads(baseline.read_text(encoding="utf-8"))
    document["cases"] = [case for case in document["cases"] if case["name"] != "udp-1500"]
    shorter = write(tmp_path / "shorter.json", document)

    _, comparison = compared(shorter, current, capsys)
    row = gating(comparison)["udp-1500"]

    assert row["verdict"] == "inconclusive"
    assert row["reasons"] == ["missing on baseline"]


def test_another_set_of_packets_is_not_comparable_at_all(
    mix: tuple[Path, Path], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # In a real run the packets are part of the comparability hash, so this is what happens.
    baseline, current = mix
    document = json.loads(current.read_text(encoding="utf-8"))
    document["cases"] = [case for case in document["cases"] if case["name"] != "udp-64"]
    document["scenario"]["comparability_sha256"] = "0" * 64
    other = write(tmp_path / "other.json", document)

    code, comparison = compared(baseline, other, capsys, "--allow-inconclusive")

    assert code == ExitCode.INCONCLUSIVE
    assert comparison["compatibility"]["status"] == "incompatible"


def test_the_largest_mix_has_a_row_per_case(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    def many(document: dict[str, Any]) -> dict[str, Any]:
        changed = copy.deepcopy(document)
        first = changed["cases"][0]
        changed["cases"] = [{**copy.deepcopy(first), "name": f"case-{i}"} for i in range(16)]
        return changed

    baseline = write(tmp_path / "b.json", many(PAIR.baseline))
    current = write(tmp_path / "c.json", many(PAIR.current))

    code, comparison = compared(baseline, current, capsys)

    assert code == ExitCode.OK
    assert list(gating(comparison)) == [f"case-{i}" for i in range(16)]


# --- reports grouped by case -------------------------------------------------------------------


def report_of(path: Path, capsys: pytest.CaptureFixture[str], *extra: str) -> str:
    assert cli.main(["-v", "report", str(path), *extra]) == ExitCode.OK
    return capsys.readouterr().out


def first_words(lines: list[str], names: tuple[str, ...]) -> list[str]:
    """The case each line belongs to, for the lines that start with one."""
    found = []
    for line in lines:
        word = line.strip(" |-").split(" ", 1)[0].rstrip(":")
        if word in names:
            found.append(word)
    return found


@pytest.fixture
def stored(mix: tuple[Path, Path], tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> Path:
    baseline, current = mix
    cli.main(["compare", "--baseline", str(baseline), "--current", str(current), "--json"])
    return write(tmp_path / "comparison.json", json.loads(capsys.readouterr().out))


@pytest.mark.parametrize("fmt", ["text", "markdown"])
def test_a_comparison_report_keeps_each_case_together(
    fmt: str, stored: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    lines = report_of(stored, capsys, "--format", fmt).splitlines()

    table = [line for line in lines if line.startswith(("udp-", "| udp-"))]
    assert len(table) == 9  # three metrics of three cases
    assert contiguous(first_words(table, CASES))
    assert list(dict.fromkeys(first_words(table, CASES))) == list(CASES)

    # The sections after the table follow the same order, so a case can be read in one go.
    others = [line for line in lines if line.startswith(("  udp-", "- udp-"))]
    words = first_words(others, CASES)
    assert words
    for section in _sections(lines, fmt):
        assert contiguous(first_words(section, CASES))
        assert list(dict.fromkeys(first_words(section, CASES))) == list(CASES)


def _sections(lines: list[str], fmt: str) -> list[list[str]]:
    titles = ("### Why", "### Samples") if fmt == "markdown" else ("Why", "Samples")
    found = []
    for title in titles:
        start = lines.index(title) + 1
        section = []
        for line in lines[start:]:
            if line.strip() and not line.startswith(("  ", "- ")):
                break
            section.append(line)
        found.append(section)
    return found


def test_a_case_only_the_baseline_has_comes_last_and_stays_together(
    mix: tuple[Path, Path], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    baseline, current = mix
    document = json.loads(current.read_text(encoding="utf-8"))
    document["cases"] = [case for case in document["cases"] if case["name"] != "udp-64"]
    dropped = write(tmp_path / "dropped.json", document)

    _, comparison = compared(baseline, dropped, capsys)

    names = [row["case"] for row in comparison["metrics"]]
    assert contiguous(names)
    assert list(dict.fromkeys(names)) == ["udp-1500", "udp-other-port", "udp-64"]


@pytest.mark.parametrize("fmt", ["text", "markdown"])
def test_a_result_report_keeps_each_case_together(
    fmt: str, mix: tuple[Path, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    lines = report_of(mix[1], capsys, "--format", fmt).splitlines()

    table = [line for line in lines if line.startswith(("udp-", "| udp-"))]
    assert len(table) == 9
    assert contiguous(first_words(table, CASES))
    assert list(dict.fromkeys(first_words(table, CASES))) == list(CASES)


def test_a_csv_keeps_each_case_together(
    mix: tuple[Path, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    rows = list(csv.DictReader(io.StringIO(report_of(mix[1], capsys, "--format", "csv"))))

    assert contiguous([row["case"] for row in rows])
    assert list(dict.fromkeys(row["case"] for row in rows)) == list(CASES)
    for name in CASES:
        metrics = [row["metric"] for row in rows if row["case"] == name]
        assert contiguous(metrics)
