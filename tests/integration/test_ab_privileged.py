# Covers: FR-AB-001, FR-SAFE-005, NFR-REL-002
"""``netbench ab`` on a real kernel: one session, two objects, ABBA order (T4.3).

Root only: use a VM.

make -C bpf
sudo -E env NETBENCH_PRIVILEGED_TESTS=1 .venv/bin/pytest -m privileged tests/integration

The regression check (parse_drop against parse_drop_slow) waits for STATUS question 13: the slow
program has another function name, so the scenario's ``program.name`` is not in its object.
"""

import json
from pathlib import Path

import pytest

from netbench_ci import cli
from netbench_ci.exit_codes import ExitCode

REPO = Path(__file__).parents[2]
BUILD = REPO / "bpf" / "build"
BPFFS = Path("/sys/fs/bpf")
SCENARIO = REPO / "scenarios" / "micro-xdp-parse-drop.yaml"
SHORT = ["--warmup", "1", "--pairs", "6", "--repeat", "100000"]

pytestmark = [
    pytest.mark.privileged,
    pytest.mark.skipif(not BUILD.is_dir(), reason="build the sample programs first: make -C bpf"),
]


def ours() -> list[str]:
    return sorted(entry.name for entry in BPFFS.iterdir() if entry.name.startswith("netbench-"))


def ab(tmp_path: Path, a: Path, b: Path) -> tuple[int, list[dict[str, object]], dict[str, object]]:
    """``netbench ab``: the exit code, both saved results and the comparison."""
    work = tmp_path / "work"
    output = tmp_path / "comparison.json"
    argv = ["ab", str(SCENARIO), "--a", str(a), "--b", str(b), *SHORT, "--workdir", str(work)]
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


@pytest.mark.skip(reason="needs STATUS question 13: xdp_parse_drop_slow has another function name")
def test_the_slow_build_is_a_regression(tmp_path: Path) -> None:  # pragma: no cover
    code, _, comparison = ab(
        tmp_path, BUILD / "xdp_parse_drop.bpf.o", BUILD / "xdp_parse_drop_slow.bpf.o"
    )

    assert code == ExitCode.REGRESSION
    assert comparison["verdict"] == "regression"
