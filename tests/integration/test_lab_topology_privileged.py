# Covers: FR-LAB-001, FR-LAB-003, FR-SAFE-004, FR-SAFE-005
"""The lab topology on a real kernel. Root only: run it in a disposable VM with 2 or more CPUs.

sudo -E env PYTHONDONTWRITEBYTECODE=1 NETBENCH_PRIVILEGED_TESTS=1 .venv/bin/pytest -m privileged \
    tests/integration/test_lab_topology_privileged.py
"""

import json
import os
import subprocess
from collections.abc import Iterator
from pathlib import Path

import pytest

from netbench_ci.lab.topology import DUT_ADDR, VethTopology
from netbench_ci.procs import SubprocessRunner
from netbench_ci.resources import ResourceTracker

RUN_ID = "e" * 32
OBJECTS = Path(__file__).resolve().parents[2] / "bpf" / "build"


def run(*args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(args, check=check, capture_output=True, text=True, timeout=60)  # noqa: S603


def cpus() -> tuple[int, int]:
    usable = sorted(os.sched_getaffinity(0))
    if len(usable) < 2:
        pytest.skip("lab mode needs 2 CPUs: one for the generator, one for the DUT")
    return usable[0], usable[-1]


@pytest.fixture
def lab() -> Iterator[tuple[VethTopology, ResourceTracker]]:
    tracker = ResourceTracker(RUN_ID)
    yield VethTopology(RUN_ID, tracker, SubprocessRunner()), tracker
    tracker.cleanup_all()  # also after a failed assertion


@pytest.mark.privileged
def test_pair_with_pinned_napi_carries_packets_and_cleans_up(
    lab: tuple[VethTopology, ResourceTracker],
) -> None:
    topology_maker, tracker = lab
    gen_cpu, dut_cpu = cpus()
    names = topology_maker.names

    topology = topology_maker.create([dut_cpu], OBJECTS / "xdp_pass.bpf.o", "xdp_pass")

    assert Path("/run/netns", names.gen_ns).exists()
    assert Path("/run/netns", names.dut_ns).exists()
    # Both ends live in their namespaces only, never on the host.
    assert not Path("/sys/class/net", names.gen_if).exists()
    assert not Path("/sys/class/net", names.dut_if).exists()
    link = json.loads(run("ip", "-n", names.dut_ns, "-j", "link", "show", names.dut_if).stdout)[0]
    assert link["xdp"]["mode"] == 1  # native (XDP_ATTACHED_DRV)
    assert link["address"] == topology.dut_mac
    gen_link = json.loads(run("ip", "-n", names.gen_ns, "-j", "link", "show", names.gen_if).stdout)
    assert "xdp" not in gen_link[0]
    assert topology.napi_pids
    for pid in topology.napi_pids:
        assert os.sched_getaffinity(pid) == {dut_cpu}

    def runs(pid: int) -> int:
        return int(Path("/proc", str(pid), "schedstat").read_text().split()[2])

    before = {pid: runs(pid) for pid in topology.napi_pids}
    # Traffic sent from the generator's CPU is received on the DUT's (FR-LAB-003).
    sent = run(
        "ip", "netns", "exec", names.gen_ns, "taskset", "-c", str(gen_cpu),
        "ping", "-c", "50", "-i", "0.01", "-W", "1", "-q", DUT_ADDR,
    )  # fmt: skip
    assert " 0% packet loss" in sent.stdout
    # The kthread ran, so check_cpus judged where it last ran, not only its affinity.
    assert any(runs(pid) > before[pid] for pid in topology.napi_pids)
    topology_maker.check_cpus(topology)

    outcomes = tracker.cleanup_all()

    assert [(o.kind, o.status) for o in outcomes] == [
        ("veth", "removed"),
        ("netns", "removed"),
        ("netns", "removed"),
    ]
    assert not Path("/run/netns", names.gen_ns).exists()
    assert not Path("/run/netns", names.dut_ns).exists()
    for pid in topology.napi_pids:
        assert (
            not Path("/proc", str(pid)).exists()
            or "napi" not in Path("/proc", str(pid), "comm").read_text()
        )
    assert tracker.cleanup_all() == outcomes  # safe to run twice


@pytest.mark.privileged
def test_a_missing_program_name_fails_and_still_cleans_up(
    lab: tuple[VethTopology, ResourceTracker],
) -> None:
    topology_maker, tracker = lab
    _, dut_cpu = cpus()

    with pytest.raises(Exception, match="cannot attach no_such_prog"):
        topology_maker.create([dut_cpu], OBJECTS / "xdp_pass.bpf.o", "no_such_prog")

    assert {o.status for o in tracker.cleanup_all()} == {"removed"}
    assert not Path("/run/netns", topology_maker.names.gen_ns).exists()
