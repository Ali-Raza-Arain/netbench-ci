# Covers: FR-AB-001, FR-SAFE-005, NFR-REL-002
"""``netbench ab`` on a real kernel: one session, two objects, ABBA order (T4.3).

Root only: use a VM.

make -C bpf
sudo -E env NETBENCH_PRIVILEGED_TESTS=1 .venv/bin/pytest -m privileged tests/integration

The slow object holds a program named ``xdp_parse_drop`` too, a slower build of the same program,
so the scenario's ``program.name`` is in both objects.
"""

import json
import os
from pathlib import Path

import pytest

from netbench_ci import cli
from netbench_ci.exit_codes import ExitCode

REPO = Path(__file__).parents[2]
BUILD = REPO / "bpf" / "build"
BPFFS = Path("/sys/fs/bpf")
SCENARIO = REPO / "scenarios" / "micro-xdp-parse-drop.yaml"
SHORT = ["--warmup", "1", "--pairs", "6", "--repeat", "100000"]
# The regression needs a quiet measurement: pinned, 10 pairs, the scenario's repeat. With SHORT
# and no pin, the slow side's own spread (CV 10-29 %, stdev far over 1 ns, VM 2026-12-05) left
# it inconclusive.
PINNED = ["--cpu", "1" if (os.cpu_count() or 1) > 1 else "0", "--pairs", "10"]

pytestmark = [
    pytest.mark.privileged,
    pytest.mark.skipif(not BUILD.is_dir(), reason="build the sample programs first: make -C bpf"),
]


def ours() -> list[str]:
    return sorted(entry.name for entry in BPFFS.iterdir() if entry.name.startswith("netbench-"))


def ab(
    tmp_path: Path, a: Path, b: Path, settings: list[str] = SHORT
) -> tuple[int, list[dict[str, object]], dict[str, object]]:
    """``netbench ab``: the exit code, both saved results and the comparison."""
    work = tmp_path / "work"
    output = tmp_path / "comparison.json"
    argv = ["ab", str(SCENARIO), "--a", str(a), "--b", str(b), *settings, "--workdir", str(work)]
    code = cli.main([*argv, "--output", str(output)])
    results = [json.loads(p.read_text()) for p in sorted((work / "results").glob("*.json"))]
    comparison = json.loads(output.read_text()) if output.exists() else {}
    return code, results, comparison


def test_the_same_object_twice_gives_two_results_and_no_regression(tmp_path: Path) -> None:
    before = ours()
    obj = BUILD / "xdp_parse_drop.bpf.o"

    code, results, comparison = ab(tmp_path, obj, obj)

    assert code in (ExitCode.OK, ExitCode.INCONCLUSIVE)  # A/A: noise may leave it open, never 1
    assert [r["run"]["status"] for r in results] == ["success", "success"]  # type: ignore[index]
    assert comparison["verdict"] in ("pass", "inconclusive")
    assert comparison["compatibility"]["status"] == "compatible"  # type: ignore[index]
    assert ours() == before


def test_the_slow_build_is_a_regression(tmp_path: Path) -> None:
    # T4.3 acceptance. The slow build costs about 12 times as much (5 vs 60 ns, VM 2026-12-05).
    # A fast side of whole-ns values like [5, 5, 6, 5, ...] is within the 1 ns resolution.
    code, _, comparison = ab(
        tmp_path, BUILD / "xdp_parse_drop.bpf.o", BUILD / "xdp_parse_drop_slow.bpf.o", PINNED
    )

    assert code == ExitCode.REGRESSION
    assert comparison["verdict"] == "regression"
