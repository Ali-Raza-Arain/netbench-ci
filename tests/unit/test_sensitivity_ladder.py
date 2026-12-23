# Covers: BENCHMARK_METHODOLOGY § 10 (T6.5), FR-CMP-005
"""The pure parts of ``scripts/sensitivity_ladder.py``, and the builds it compares."""

import importlib.util
import shutil
import subprocess
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

ROOT = Path(__file__).parents[2]
SCRIPT = ROOT / "scripts" / "sensitivity_ladder.py"
if not SCRIPT.exists():
    pytest.skip("scripts/ is not shipped in the sdist", allow_module_level=True)


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("sensitivity_ladder", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


ladder = _load()


def metric(name: str, verdict: str, base: float, added: float, **changes: Any) -> dict[str, Any]:
    return {
        "name": name,
        "gating": True,
        "verdict": verdict,
        "baseline": {"median": base},
        "abs_delta": added,
        "rel_delta_pct": 100 * added / base,
        **changes,
    }


def comparison(*rows: dict[str, Any]) -> dict[str, Any]:
    return {"verdict": "pass", "metrics": list(rows)}


def row(steps: int, added_pct: float | None, found: int, n: int = 20) -> dict[str, Any]:
    return {"steps": steps, "metric": "ns", "added_pct": added_pct, "found": found, "n": n}


def test_every_build_takes_its_turn_in_every_round() -> None:
    assert ladder.schedule([2, 4, 8], 3) == [2, 4, 8, 8, 4, 2, 2, 4, 8]


def test_a_comparison_counts_once_however_many_cases_regressed() -> None:
    both = comparison(metric("ns", "regression", 5, 3), metric("ns", "regression", 5, 2))
    one = comparison(metric("ns", "pass", 6, 1), metric("ns", "regression", 6, 2))
    none = comparison(metric("ns", "pass", 5, 0), metric("ns", "inconclusive", 5, 1))

    (found,) = ladder.step_rows(16, [both, one, none])

    assert (found["steps"], found["found"], found["n"], found["missing"]) == (16, 2, 3, 0)
    assert (found["base"], found["added"]) == (5, 1.5)


def test_each_gating_metric_gets_its_own_row() -> None:
    doc = comparison(
        metric("napi", "pass", 1000, 5),
        metric("prog", "regression", 20, 5),
        metric("info", "regression", 1, 1, gating=False),
    )

    rows = ladder.step_rows(4, [doc])

    assert {r["metric"]: r["found"] for r in rows} == {"napi": 0, "prog": 1}


def test_a_missing_comparison_is_counted_and_never_found() -> None:
    (found,) = ladder.step_rows(4, [comparison(metric("ns", "regression", 5, 5)), None])

    assert (found["found"], found["missing"], found["n"]) == (1, 1, 2)


def test_a_difference_without_a_number_is_not_shown_as_zero() -> None:
    doc = comparison(metric("ns", "inconclusive", 5, 1, abs_delta=None, rel_delta_pct=None))
    rows = ladder.step_rows(4, [doc])

    assert (rows[0]["added"], rows[0]["added_pct"]) == (None, None)
    text = ladder.render(
        {"date": "d", "settings": {}, "rows": rows, "smallest_found": {"ns": None}}
    )
    assert "| not measured | 0 of 1 |" in text


def test_the_smallest_found_needs_every_slower_build_found_too() -> None:
    # 4 % was found by luck: 10 % was not.
    rows = [row(1, 4.0, 20), row(2, 10.0, 12), row(3, 30.0, 19), row(4, 50.0, 20)]

    assert ladder.smallest_found(rows, "ns")["added_pct"] == 30.0


def test_the_order_is_the_measured_slowdown_not_the_steps() -> None:
    rows = [row(8, 9.0, 20), row(4, 12.0, 20), row(2, 1.0, 0)]

    assert ladder.smallest_found(rows, "ns")["steps"] == 8


def test_nothing_is_claimed_when_the_slowest_build_was_missed() -> None:
    assert ladder.smallest_found([row(1, 10.0, 20), row(2, 50.0, 18)], "ns") is None
    assert ladder.smallest_found([row(1, None, 0)], "ns") is None


# --- the builds ---------------------------------------------------------------------------------


def test_the_source_keeps_the_program_name_and_the_license() -> None:
    source = (ROOT / "bpf" / "ladder" / "xdp_parse_drop_extra.bpf.c").read_text(encoding="utf-8")

    assert "SPDX-License-Identifier: (GPL-2.0-only OR BSD-2-Clause)" in source.splitlines()[0]
    assert 'SEC("xdp")\nint xdp_parse_drop(struct xdp_md *ctx)\n' in source
    assert "return parse_drop_action(data, data_end);" in source


@pytest.mark.skipif(
    not (
        shutil.which("clang")
        and shutil.which("make")
        and Path("/usr/include/bpf/bpf_endian.h").exists()
    ),
    reason="needs clang, make and libbpf-dev",
)
def test_every_build_differs_and_none_reaches_the_wheel(tmp_path: Path) -> None:
    copy = shutil.copytree(
        ROOT / "bpf", tmp_path / "bpf", ignore=shutil.ignore_patterns("build", "build-ladder")
    )
    subprocess.run(  # noqa: S603  (an argument list, no shell)
        [str(shutil.which("make")), "-C", str(copy), "all", "ladder"],
        check=True,
        capture_output=True,
        timeout=120,
    )

    # Not by size: clang keeps a loop for the largest ones, so they are smaller than some others.
    built = [p.read_bytes() for p in (copy / "build-ladder").glob("*.bpf.o")]
    assert len(built) >= 5
    assert len(set(built)) == len(built)
    # hatch_build.py ships everything in bpf/build.
    assert not list((copy / "build").glob("*extra*"))
