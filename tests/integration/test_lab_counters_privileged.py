# Covers: FR-LAB-002, NFR-SEC-006
"""The lab counters on a real kernel. Root only: run it in a disposable VM with 2 or more CPUs.

sudo -E env PYTHONDONTWRITEBYTECODE=1 NETBENCH_PRIVILEGED_TESTS=1 .venv/bin/pytest -m privileged \
    tests/integration/test_lab_counters_privileged.py

Changes ``kernel.bpf_stats_enabled`` and puts the old value back.
"""

import os
import subprocess
from collections.abc import Iterator
from pathlib import Path

import pytest

from netbench_ci.lab.counters import BPF_STATS_SYSCTL, LabCounters, dut_values, window
from netbench_ci.lab.topology import DUT_ADDR, Topology, VethTopology
from netbench_ci.procs import SubprocessRunner
from netbench_ci.resources import ResourceTracker

RUN_ID = "d" * 32
OBJECTS = Path(__file__).resolve().parents[2] / "bpf" / "build"
PINGS = 200


@pytest.fixture
def bpf_stats() -> Iterator[Path]:
    sysctl = Path(BPF_STATS_SYSCTL)
    old = sysctl.read_text()
    yield sysctl
    sysctl.write_text(old)


@pytest.fixture
def topology() -> Iterator[Topology]:
    usable = sorted(os.sched_getaffinity(0))
    if len(usable) < 2:
        pytest.skip("lab mode needs 2 CPUs: one for the generator, one for the DUT")
    tracker = ResourceTracker(RUN_ID)
    try:
        yield VethTopology(RUN_ID, tracker, SubprocessRunner()).create(
            [usable[-1]], OBJECTS / "xdp_pass.bpf.o", "xdp_pass"
        )
    finally:
        tracker.cleanup_all()


def ping(topology: Topology) -> None:
    subprocess.run(  # noqa: S603
        ["ip", "netns", "exec", topology.names.gen_ns,  # noqa: S607
         "ping", "-c", str(PINGS), "-i", "0.005", "-W", "1", "-q", DUT_ADDR],
        check=True, capture_output=True, timeout=60,
    )  # fmt: skip


@pytest.mark.privileged
def test_a_window_counts_the_traffic_and_its_cost(topology: Topology, bpf_stats: Path) -> None:
    bpf_stats.write_text("1\n")
    counters = LabCounters(topology, SubprocessRunner())

    before = counters.snapshot()
    ping(topology)
    win = window(before, counters.snapshot())

    # A few more than the pings: ARP and IPv6 neighbour discovery.
    assert isinstance(win.dut_rx_packets, int)
    assert PINGS <= win.dut_rx_packets <= PINGS + 50
    assert isinstance(win.gen_tx_packets, int)
    assert PINGS <= win.gen_tx_packets <= PINGS + 50
    assert isinstance(win.prog_run_cnt, int)
    assert PINGS <= win.prog_run_cnt <= PINGS + 50
    values = {value.metric: value for value in dut_values(win, win.duration_ns)}
    assert {value.status for value in values.values()} == {"available"}
    program, napi = values["prog_run_ns_per_packet"].value, values["dut_napi_ns_per_packet"].value
    assert isinstance(program, float)
    assert isinstance(napi, float)
    assert 0 < program < napi  # the kthread's time includes the program's


@pytest.mark.privileged
def test_without_bpf_stats_only_the_program_cost_is_missing(
    topology: Topology, bpf_stats: Path
) -> None:
    bpf_stats.write_text("0\n")
    counters = LabCounters(topology, SubprocessRunner())

    before = counters.snapshot()
    ping(topology)
    win = window(before, counters.snapshot())
    values = {value.metric: value for value in dut_values(win, win.duration_ns)}

    program = values.pop("prog_run_ns_per_packet")
    assert (program.value, program.status) == (None, "unavailable")
    assert "bpf_stats_enabled=0" in str(program.reason)
    assert {value.status for value in values.values()} == {"available"}
