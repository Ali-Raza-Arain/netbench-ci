# Covers: NFR-REL-004, NFR-REP-005, FR-CMP-005, FR-CMP-006, FR-CMP-007, FR-CMP-008, FR-CMP-009
"""Every verdict case of TESTING_STRATEGY § 4, through the real command, byte for byte.

A golden file only says that nothing changed. ``EXPECTED`` says what is right, so regenerating the
files cannot make a wrong verdict pass.
"""

import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from datetime import UTC, datetime, tzinfo
from pathlib import Path
from typing import Any

import pytest
from helpers.golden import assert_golden
from helpers.pair_fixtures import PAIRS, build_inputs, build_pairs

from netbench_ci import cli
from netbench_ci.exit_codes import ExitCode
from netbench_ci.report.text import render_comparison
from netbench_ci.results.models import Comparison

JSON_GOLDEN = "expected-comparison.json"
TEXT_GOLDEN = "expected.txt"
DOCS = Path(__file__).parents[2] / "docs" / "engineering" / "TESTING_STRATEGY.md"
CASE_ORDER = ("udp-64", "udp-1500", "udp-other-port")
# The pair fixtures hold no samples, so each side reads as one load (ADR-0011 § 6): a warning on
# each side whenever something is compared, and the pinned intervals stay as they were.
ONE_LOAD = ("one_load", "one_load")
THRESHOLD_SHOWN = "5% & 1 ns"


@dataclass(frozen=True, slots=True)
class Expected:
    """What a person decided this case must give, for ``prog_ns_per_packet`` in each case."""

    verdict: str
    exit_code: ExitCode
    gating: tuple[str, ...]
    says: str
    warnings: tuple[str, ...] = ONE_LOAD
    compatibility: str = "compatible"


EXPECTED = {
    "pass": Expected("pass", ExitCode.OK, ("pass", "pass", "pass"), "under the thresholds"),
    "regression": Expected(
        "regression", ExitCode.REGRESSION, ("regression", "pass", "pass"), "CI excludes 0"
    ),
    "improvement": Expected(
        "improvement", ExitCode.OK, ("improvement", "pass", "pass"), "better by 20%"
    ),
    "inconclusive-noise": Expected(
        "inconclusive", ExitCode.INCONCLUSIVE, ("inconclusive", "pass", "pass"), "too noisy"
    ),
    "inconclusive-few-samples": Expected(
        "inconclusive",
        ExitCode.INCONCLUSIVE,
        ("inconclusive", "inconclusive", "inconclusive"),
        "too few samples: current has 3, needs 5",
    ),
    "inconclusive-ci-spans-zero": Expected(
        "inconclusive",
        ExitCode.INCONCLUSIVE,
        ("inconclusive", "pass", "pass"),
        "not distinguishable from noise",
    ),
    "incompatible-kernel": Expected(
        "inconclusive",
        ExitCode.INCONCLUSIVE,
        ("inconclusive", "inconclusive", "inconclusive"),
        "not comparable",
        warnings=("nothing_judged",),
        compatibility="incompatible",
    ),
    "incompatible-allowed-kernel": Expected(
        "regression",
        ExitCode.REGRESSION,
        ("regression", "regression", "regression"),
        "strict, allowed: environment.kernel.release",
        compatibility="compatible_with_warnings",
    ),
    "zero-baseline": Expected(
        "inconclusive",
        ExitCode.INCONCLUSIVE,
        ("inconclusive", "inconclusive", "inconclusive"),
        "the baseline median is 0",
    ),
    "metric-error": Expected(
        "error", ExitCode.BACKEND_FAILURE, ("error", "pass", "pass"), "current: error: bpftool"
    ),
    "missing-metric": Expected(
        "inconclusive",
        ExitCode.INCONCLUSIVE,
        ("inconclusive", "inconclusive", "inconclusive"),
        "missing on current",
        warnings=("nothing_judged",),
    ),
    "derived-only": Expected(
        "inconclusive",
        ExitCode.INCONCLUSIVE,
        (),
        "No metric gates this comparison.",
        warnings=("nothing_judged",),
    ),
}
CASES = sorted(EXPECTED)


class _FrozenClock(datetime):
    @classmethod
    def now(cls, tz: tzinfo | None = None) -> "_FrozenClock":
        return cls(2026, 11, 15, 10, 30, tzinfo=tz or UTC)


@pytest.fixture
def pinned(monkeypatch: pytest.MonkeyPatch) -> None:
    """What legitimately differs between two runs, so everything else can match to the byte."""
    monkeypatch.setattr("netbench_ci.compare.comparison.datetime", _FrozenClock)
    monkeypatch.setattr("netbench_ci.compare.comparison.__version__", "0.2.0")


def run_compare(
    case: str,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    *extra: str,
) -> tuple[int, str]:
    monkeypatch.chdir(PAIRS / case)
    arguments = ["compare", "--baseline", "baseline.json", "--current", "current.json"]
    code = cli.main([*arguments, *build_pairs()[case].args, *extra])
    return code, capsys.readouterr().out


def golden(case: str, name: str) -> str:
    return (PAIRS / case / name).read_text(encoding="utf-8")


def stored(case: str) -> dict[str, Any]:
    document: dict[str, Any] = json.loads(golden(case, JSON_GOLDEN))
    return document


@pytest.mark.usefixtures("pinned")
@pytest.mark.parametrize("case", CASES)
def test_the_json_is_byte_identical(
    case: str,
    update_golden: bool,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    code, out = run_compare(case, capsys, monkeypatch, "--json")

    assert code == EXPECTED[case].exit_code
    assert_golden(PAIRS / case / JSON_GOLDEN, out, update=update_golden)


@pytest.mark.parametrize("case", CASES)
def test_the_text_is_byte_identical(
    case: str,
    update_golden: bool,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    code, out = run_compare(case, capsys, monkeypatch)

    assert code == EXPECTED[case].exit_code
    assert_golden(PAIRS / case / TEXT_GOLDEN, out, update=update_golden)


@pytest.mark.parametrize("case", CASES)
def test_each_case_gives_what_it_is_named_for(case: str) -> None:
    document = stored(case)
    expected = EXPECTED[case]
    gating = {row["case"]: row["verdict"] for row in document["metrics"] if row["gating"]}

    assert document["verdict"] == expected.verdict
    assert document["exit_code"] == expected.exit_code
    assert tuple(gating[name] for name in CASE_ORDER if name in gating) == expected.gating
    assert document["compatibility"]["status"] == expected.compatibility
    assert tuple(warning["code"] for warning in document["warnings"]) == expected.warnings
    assert expected.says in golden(case, TEXT_GOLDEN)


@pytest.mark.parametrize("case", CASES)
def test_the_text_comes_from_the_document_alone(case: str) -> None:
    # T4.1: `report` renders a stored comparison and may compute nothing.
    comparison = Comparison.model_validate_json(golden(case, JSON_GOLDEN))

    assert render_comparison(comparison) == golden(case, TEXT_GOLDEN)


@pytest.mark.parametrize("case", CASES)
def test_every_output_shows_the_limits(case: str) -> None:
    # NFR-REP-005. With no metric that gates, no threshold applies, and the text says that instead.
    text = golden(case, TEXT_GOLDEN)

    assert "Noise limits   CV within a load up to 5%, at least 5 samples" in text
    assert THRESHOLD_SHOWN in text or case == "derived-only"
    policy = stored(case)["policy"]
    assert policy["noise"] == {"max_cv_pct": 5.0, "min_samples": 5}
    assert policy["thresholds"]["default"]["regression_pct"] == 5.0


def test_every_verdict_appears_in_the_suite() -> None:
    rows = {row["verdict"] for case in CASES for row in stored(case)["metrics"]}

    assert rows == {"pass", "regression", "improvement", "inconclusive", "error", "info"}
    assert {stored(case)["exit_code"] for case in CASES} == {0, 1, 4, 5}


def test_the_suite_has_every_case_the_strategy_lists() -> None:
    listed = re.search(
        r"Comparison pair fixtures exist for: ([^.]+)\.", DOCS.read_text(encoding="utf-8")
    )
    assert listed is not None

    names = {name.strip() for name in re.sub(r"\s+", " ", listed[1]).split(",")}
    assert names == set(EXPECTED)
    assert names == set(build_pairs())


def test_the_inputs_match_their_generator() -> None:
    for relative, text in build_inputs().items():
        assert (PAIRS / relative).read_text(encoding="utf-8") == text, relative


@pytest.mark.parametrize("case", CASES)
def test_comparing_writes_nothing(
    case: str, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    before = sorted(path.name for path in (PAIRS / case).iterdir())

    run_compare(case, capsys, monkeypatch)

    assert sorted(path.name for path in (PAIRS / case).iterdir()) == before


@pytest.mark.parametrize("seed", ["1", "2"])
def test_a_real_process_gives_the_same_bytes_whatever_the_hash_seed(seed: str) -> None:
    # NFR-REL-004. A set iterated in the wrong place would show up here, and not in-process.
    # This pair differs in several tools, so a wrong order would show.
    case = "incompatible-allowed-kernel"
    done = subprocess.run(  # noqa: S603  (our own interpreter, our own arguments)
        [
            sys.executable,
            "-m",
            "netbench_ci",
            "compare",
            "--baseline",
            "baseline.json",
            "--current",
            "current.json",
            *build_pairs()[case].args,
        ],
        cwd=PAIRS / case,
        env={**os.environ, "PYTHONHASHSEED": seed},
        capture_output=True,
        check=False,
        timeout=60,
    )

    assert done.returncode == EXPECTED[case].exit_code
    assert done.stdout.decode("utf-8") == golden(case, TEXT_GOLDEN)


def test_a_golden_file_catches_a_change_and_can_be_rewritten(tmp_path: Path) -> None:
    path = tmp_path / "sub" / "file.txt"

    with pytest.raises(AssertionError, match="missing golden file"):
        assert_golden(path, "one\n", update=False)
    assert_golden(path, "one\n", update=True)
    assert_golden(path, "one\n", update=False)
    with pytest.raises(AssertionError, match="differs"):
        assert_golden(path, "two\n", update=False)
    assert_golden(path, "two\n", update=True)
    assert path.read_text(encoding="utf-8") == "two\n"
