# Covers: FR-LAB-001, FR-LAB-002, FR-LAB-003, FR-SAFE-003, FR-SAFE-005
"""Lab mode end to end on a real kernel, through the CLI (T5.3).

Root only, 2 or more CPUs: use a disposable VM. Loads pktgen, sends traffic between two namespaces
of its own, and changes ``kernel.bpf_stats_enabled`` for a while.

make -C bpf
sudo -E env PYTHONDONTWRITEBYTECODE=1 NETBENCH_PRIVILEGED_TESTS=1 .venv/bin/pytest -m privileged \
    tests/integration/test_lab_veth_privileged.py
"""

import json
import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from netbench_ci import cli
from netbench_ci.exit_codes import ExitCode

BUILD = Path(__file__).parents[2] / "bpf" / "build"
STATS = Path("/proc/sys/kernel/bpf_stats_enabled")
RATE = 200_000

pytestmark = [
    pytest.mark.privileged,
    pytest.mark.skipif(not BUILD.is_dir(), reason="build the sample programs first: make -C bpf"),
    pytest.mark.skipif(
        len(os.sched_getaffinity(0)) < 2, reason="lab mode needs 2 CPUs: generator and DUT"
    ),
]


def host_state() -> tuple[list[str], bool, str]:
    """What a run may leave behind: our namespaces, the pktgen module, the sysctl."""
    netns = Path("/run/netns")
    names = [entry.name for entry in netns.iterdir()] if netns.is_dir() else []
    ours = sorted(name for name in names if re.fullmatch(r"nb[0-9a-f]{6}[gd]", name))
    return ours, Path("/sys/module/pktgen").exists(), STATS.read_text()


def scenario(
    tmp_path: Path, rate: int | None, metrics: list[str] | None = None, loads: int = 2
) -> Path:
    usable = sorted(os.sched_getaffinity(0))
    document = {
        "schema_version": 1,
        "name": "lab-test",
        "backend": "lab_veth",
        "program": {"object": str(BUILD / "xdp_parse_drop.bpf.o"), "name": "xdp_parse_drop"},
        "lab": {"dut_cpus": [usable[-1]], "generator_cpus": [usable[-2]], "duration_s": 1},
        "traffic": {"rate_pps": rate},
        "run": {"warmup_samples": 1, "samples": 6, "loads": loads},
    }
    if metrics is not None:
        document["metrics"] = metrics
    path = tmp_path / "lab.yaml"
    path.write_text(json.dumps(document))  # JSON is YAML
    return path


def run(tmp_path: Path, path: Path, *options: str) -> tuple[int, dict[str, Any]]:
    output = tmp_path / "result.json"
    argv = ["run", str(path), "--workdir", str(tmp_path / "work"), "--output", str(output)]
    code = cli.main([*argv, *options])
    return code, json.loads(output.read_text()) if output.exists() else {}


def metrics_of(result: dict[str, Any]) -> dict[str, dict[str, Any]]:
    (case,) = result["cases"]
    assert case["name"] == "default"
    return {metric["name"]: metric for metric in case["metrics"]}


def test_a_fixed_rate_run_measures_the_cost_and_leaves_nothing(tmp_path: Path) -> None:
    before = host_state()
    selected = ["dut_napi_ns_per_packet", "prog_run_ns_per_packet"]

    code, result = run(tmp_path, scenario(tmp_path, RATE, selected), "--allow-sysctl", "--yes")

    assert code == ExitCode.OK
    assert host_state() == before
    metrics = metrics_of(result)
    assert {metric["status"] for metric in metrics.values()} == {"available"}
    napi = metrics["dut_napi_ns_per_packet"]["summary"]["median"]
    program = metrics["prog_run_ns_per_packet"]["summary"]["median"]
    assert 0 < program < napi  # the kthread's time includes the program's
    assert metrics["dut_rx_pps"]["direction"] == "informational"
    # The rate holds against pktgen's own clock; the window would give 10 % less.
    assert metrics["gen_tx_pps"]["summary"]["median"] == pytest.approx(RATE, rel=0.02)
    assert {r["kind"] for r in result["cleanup"]["resources"]} >= {"netns", "veth", "sysctl"}


def test_max_rate_gates_on_throughput_without_the_sysctl(tmp_path: Path) -> None:
    before = host_state()

    code, result = run(tmp_path, scenario(tmp_path, None))

    assert code == ExitCode.OK
    assert host_state() == before
    metrics = metrics_of(result)
    assert result["scenario"]["normalized"]["metrics"] == ["dut_rx_pps"]
    assert metrics["dut_rx_pps"]["direction"] == "higher_is_better"
    assert metrics["dut_rx_pps"]["summary"]["median"] > RATE
    assert metrics["dut_napi_ns_per_packet"]["direction"] == "informational"
    assert metrics["prog_run_ns_per_packet"]["status"] == "unavailable"


def test_the_sysctl_needs_its_flag(tmp_path: Path) -> None:
    before = host_state()
    path = scenario(tmp_path, RATE, ["prog_run_ns_per_packet"])

    code, result = run(tmp_path, path)

    assert (code, result) == (ExitCode.ENVIRONMENT, {})
    assert host_state() == before


def test_ab_finds_the_slow_program(tmp_path: Path) -> None:
    before = host_state()
    path = scenario(tmp_path, RATE, ["prog_run_ns_per_packet"])
    output = tmp_path / "comparison.json"

    code = cli.main(
        ["ab", str(path), "--a", str(BUILD / "xdp_parse_drop.bpf.o"),
         "--b", str(BUILD / "xdp_parse_drop_slow.bpf.o"), "--allow-sysctl", "--yes",
         "--workdir", str(tmp_path / "work"), "--output", str(output)]
    )  # fmt: skip

    assert code == ExitCode.REGRESSION
    assert json.loads(output.read_text())["compatibility"]["status"] == "compatible"
    assert host_state() == before  # two labs at once, one module and one sysctl between them


def test_an_interrupt_during_traffic_cleans_up(tmp_path: Path) -> None:
    before = host_state()
    argv = [sys.executable, "-m", "netbench_ci", "run", str(scenario(tmp_path, RATE, loads=1))]
    child = subprocess.Popen([*argv, "--workdir", str(tmp_path / "work")])  # noqa: S603
    deadline = time.monotonic() + 20
    while not list(tmp_path.glob("work/runs/*/samples/*.stdout")):  # the first sample is done
        assert time.monotonic() < deadline
        time.sleep(0.05)
    time.sleep(0.3)  # into the traffic of the next one

    child.send_signal(signal.SIGINT)

    assert child.wait(timeout=30) == ExitCode.INTERRUPTED
    assert host_state() == before
