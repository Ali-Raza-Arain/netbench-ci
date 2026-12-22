# Covers: FR-LAB-001, FR-LAB-003, FR-SAFE-004, FR-SAFE-005, NFR-SEC-006
"""The lab topology: owned names, register before create, threaded NAPI pinned (ADR-0013, T5.1)."""

import json
from pathlib import Path

import pytest
from helpers.elf import elf_object
from helpers.fake_runner import FakeRunner

from netbench_ci.errors import BackendError, HostEnvironmentError, InputError
from netbench_ci.lab.topology import DUT_ADDR, GEN_ADDR, Topology, TopologyNames, VethTopology
from netbench_ci.resources import ResourceTracker

RUN_ID = "0a1b2c3d4e5f60718293a4b5c6d7e8f9"
GEN_NS, DUT_NS, GEN_IF, DUT_IF = "nb0a1b2cg", "nb0a1b2cd", "nb0a1b2ca", "nb0a1b2cb"
GEN_MAC, DUT_MAC = "02:00:00:00:00:0a", "02:00:00:00:00:0b"
NAPI_PID = 4242
PYTHON = "/venv/bin/python"
NSFILE = ("ip", "netns", "exec", DUT_NS, PYTHON, "-I", "-B", "-m", "netbench_ci.lab.nsfile")
THREADED = f"/sys/class/net/{DUT_IF}/threaded"
OBJECT = Path("/objs/xdp_drop.bpf.o")


class FakeAffinity:
    """Affinity of fake tasks; pid 0 is this process."""

    def __init__(self, usable: set[int]) -> None:
        self.cpus: dict[int, frozenset[int]] = {0: frozenset(usable)}
        self.refuse = False

    def get(self, pid: int) -> frozenset[int]:
        if pid not in self.cpus:
            raise ProcessLookupError(3, "No such process")
        return self.cpus[pid]

    def set(self, pid: int, cpus: frozenset[int]) -> None:
        if self.refuse:
            raise OSError(22, "Invalid argument")
        self.cpus[pid] = cpus


def stat_line(pid: int, comm: str, last_cpu: int) -> str:
    fields = ["S"] + ["0"] * 35 + [str(last_cpu)] + ["0"] * 13
    return f"{pid} ({comm}) {' '.join(fields)}\n"


def add_task(root: Path, pid: int, comm: str, last_cpu: int = 2, runs: int = 5) -> None:
    task = root / "proc" / str(pid)
    task.mkdir(parents=True, exist_ok=True)
    (task / "comm").write_text(f"{comm}\n")
    (task / "stat").write_text(stat_line(pid, comm, last_cpu))
    (task / "schedstat").write_text(f"123456 789 {runs}\n")


def link_json(mac: str) -> str:
    return json.dumps([{"ifname": "x", "address": mac}])


def happy_runner(
    root: Path, *, napi_appears: bool = True, threaded_reads: str = "1\n"
) -> FakeRunner:
    runner = FakeRunner()
    runner.add(("ip",))
    runner.add(("ip", "-n", GEN_NS, "-j", "link", "show"), stdout=link_json(GEN_MAC))
    runner.add(("ip", "-n", DUT_NS, "-j", "link", "show"), stdout=link_json(DUT_MAC))

    def kthread_starts(argv: tuple[str, ...]) -> None:
        if napi_appears:
            add_task(root, NAPI_PID, f"napi/{DUT_IF}-8213")  # full name, as kernel 6.8 shows it

    runner.add((*NSFILE, "write"), effect=kthread_starts)
    runner.add((*NSFILE, "read"), stdout=threaded_reads)
    return runner


@pytest.fixture
def root(tmp_path: Path) -> Path:
    add_task(tmp_path, 1, "systemd", last_cpu=0)
    add_task(tmp_path, 77, "napi/eth0-8193", last_cpu=0)  # somebody else's NAPI thread
    return tmp_path


def make(
    root: Path, runner: FakeRunner, affinity: FakeAffinity, tracker: ResourceTracker | None = None
) -> tuple[VethTopology, ResourceTracker]:
    tracker = tracker or ResourceTracker(RUN_ID)
    clock = iter(float(tick) for tick in range(1000))
    topology = VethTopology(
        RUN_ID,
        tracker,
        runner,
        root=root,
        python=PYTHON,
        affinity=affinity,
        sleep=lambda _: None,
        clock=lambda: next(clock),
    )
    return topology, tracker


def commands(runner: FakeRunner) -> list[tuple[str, ...]]:
    return [call.args for call in runner.calls]


def test_names_fit_in_an_interface_name_and_carry_the_run_prefix() -> None:
    names = TopologyNames.for_run(RUN_ID)
    assert (names.gen_ns, names.dut_ns, names.gen_if, names.dut_if) == (
        GEN_NS,
        DUT_NS,
        GEN_IF,
        DUT_IF,
    )
    assert all(len(name) <= 15 for name in (names.gen_ns, names.dut_ns, names.gen_if, names.dut_if))
    assert names.napi_comm == "napi/nb0a1b2cb-"
    assert len(names.napi_comm) == 15  # what kernels before 5.17 leave of "napi/nb0a1b2cb-8213"


def test_create_builds_the_pair_and_pins_the_napi_kthread(root: Path) -> None:
    runner = happy_runner(root)
    affinity = FakeAffinity({0, 1, 2, 3})
    lab, _ = make(root, runner, affinity)

    topology = lab.create([2], OBJECT, "xdp_drop")

    assert topology == Topology(
        TopologyNames.for_run(RUN_ID), GEN_MAC, DUT_MAC, (NAPI_PID,), frozenset({2})
    )
    assert affinity.cpus[NAPI_PID] == frozenset({2})
    assert 77 not in affinity.cpus  # another device's NAPI thread is left alone
    calls = commands(runner)
    assert calls[:3] == [
        ("ip", "netns", "add", GEN_NS),
        ("ip", "netns", "add", DUT_NS),
        (
            "ip", "link", "add", GEN_IF, "netns", GEN_NS, "type", "veth",
            "peer", "name", DUT_IF, "netns", DUT_NS,
        ),
    ]  # fmt: skip
    assert ("ip", "-n", GEN_NS, "addr", "add", f"{GEN_ADDR}/30", "dev", GEN_IF) in calls
    assert ("ip", "-n", DUT_NS, "addr", "add", f"{DUT_ADDR}/30", "dev", DUT_IF) in calls
    assert ("ip", "-n", DUT_NS, "link", "set", "dev", DUT_IF, "up") in calls
    attach = (
        "ip", "-n", DUT_NS, "link", "set", "dev", DUT_IF, "xdpdrv",
        "object", str(OBJECT), "program", "xdp_drop",
    )  # fmt: skip
    # The program goes on first: veth has no NAPI to make threaded before that.
    assert calls.index(attach) < calls.index((*NSFILE, "write", THREADED, "1"))
    assert not any("xdpdrv" in call and GEN_IF in call for call in calls)
    assert (*NSFILE, "write", THREADED, "1") in calls
    assert (*NSFILE, "read", THREADED) in calls
    assert all(call.timeout > 0 for call in runner.calls)
    # No program on the generator side, and nothing run through a shell.
    assert not any("sh" in call or "bash" in call for call in calls)


def test_cleanup_is_lifo_and_removes_only_this_runs_resources(root: Path) -> None:
    runner = happy_runner(root)
    lab, tracker = make(root, runner, FakeAffinity({0, 1, 2, 3}))
    lab.create([2], OBJECT, "xdp_drop")
    runner.calls.clear()

    outcomes = tracker.cleanup_all()

    assert [(o.kind, o.id, o.status) for o in outcomes] == [
        ("veth", GEN_IF, "removed"),
        ("netns", DUT_NS, "removed"),
        ("netns", GEN_NS, "removed"),
    ]
    assert commands(runner) == [
        ("ip", "-n", GEN_NS, "link", "delete", GEN_IF),
        ("ip", "netns", "delete", DUT_NS),
        ("ip", "netns", "delete", GEN_NS),
    ]
    assert tracker.cleanup_all() == outcomes  # a second call does nothing more


def test_cleanup_counts_what_went_with_the_namespace_as_already_gone(root: Path) -> None:
    runner = happy_runner(root)
    lab, tracker = make(root, runner, FakeAffinity({0, 1, 2, 3}))
    lab.create([2], OBJECT, "xdp_drop")
    runner.add(
        ("ip", "-n", GEN_NS, "link", "delete"),
        returncode=1,
        stderr=f'Cannot open network namespace "{GEN_NS}": No such file or directory\n',
    )
    gone = f'Cannot remove namespace file "/run/netns/{DUT_NS}": No such file or directory\n'
    runner.add(("ip", "netns", "delete", DUT_NS), returncode=1, stderr=gone)

    statuses = [o.status for o in tracker.cleanup_all()]

    assert statuses == ["already_gone", "already_gone", "removed"]


def test_a_cleanup_failure_keeps_the_manual_command(root: Path) -> None:
    runner = happy_runner(root)
    lab, tracker = make(root, runner, FakeAffinity({0, 1, 2, 3}))
    lab.create([2], OBJECT, "xdp_drop")
    runner.add(("ip", "netns", "delete", DUT_NS), returncode=1, stderr="Device or resource busy\n")

    tracker.cleanup_all()
    failed = tracker.failures

    assert [(o.id, o.manual_hint) for o in failed] == [(DUT_NS, f"sudo ip netns delete {DUT_NS}")]
    assert "Device or resource busy" in (failed[0].error or "")


def test_a_failed_create_still_cleans_up_what_was_made(root: Path) -> None:
    runner = happy_runner(root)
    runner.add(
        ("ip", "link", "add"), returncode=2, stderr="RTNETLINK answers: Operation not permitted\n"
    )
    lab, tracker = make(root, runner, FakeAffinity({0, 1, 2, 3}))

    with pytest.raises(HostEnvironmentError, match="Operation not permitted") as caught:
        lab.create([2], OBJECT, "xdp_drop")

    assert "sudo" in (caught.value.hint or "")
    ids = [o.id for o in tracker.cleanup_all()]
    assert ids == [GEN_IF, DUT_NS, GEN_NS]  # registered before each create, so all are cleaned


def test_a_namespace_that_already_exists_is_not_deleted(root: Path) -> None:
    runner = happy_runner(root)
    runner.add(
        ("ip", "netns", "add", GEN_NS),
        returncode=1,
        stderr=f'Cannot create namespace file "/run/netns/{GEN_NS}": File exists\n',
    )
    lab, tracker = make(root, runner, FakeAffinity({0, 1, 2, 3}))

    with pytest.raises(HostEnvironmentError, match="already exists") as caught:
        lab.create([2], OBJECT, "xdp_drop")

    assert "cleanup --stale" in (caught.value.hint or "")
    runner.calls.clear()
    assert [o.status for o in tracker.cleanup_all()] == ["already_gone"]
    assert commands(runner) == []  # the foreign namespace was never touched


def test_a_timeout_is_an_environment_error(root: Path) -> None:
    runner = happy_runner(root)
    runner.add_timeout(("ip", "netns", "add", DUT_NS))
    lab, _ = make(root, runner, FakeAffinity({0, 1, 2, 3}))

    with pytest.raises(HostEnvironmentError, match="timed out"):
        lab.create([2], OBJECT, "xdp_drop")


@pytest.mark.parametrize(
    ("cpus", "message"), [([], "empty"), ([7], "CPU 7, which this process cannot use")]
)
def test_dut_cpus_must_be_usable(root: Path, cpus: list[int], message: str) -> None:
    runner = happy_runner(root)
    lab, tracker = make(root, runner, FakeAffinity({0, 1, 2, 3}))

    with pytest.raises(InputError, match=message):
        lab.create(cpus, OBJECT, "xdp_drop")

    assert runner.calls == []  # refused before anything was made
    assert tracker.cleanup_all() == []


def test_threaded_napi_that_does_not_turn_on_is_an_error(root: Path) -> None:
    runner = happy_runner(root, threaded_reads="0\n")
    lab, _ = make(root, runner, FakeAffinity({0, 1, 2, 3}))

    with pytest.raises(BackendError, match="threaded NAPI did not turn on"):
        lab.create([2], OBJECT, "xdp_drop")


def test_a_refused_threaded_write_names_the_kernel_reason(root: Path) -> None:
    runner = happy_runner(root)
    runner.add(
        (*NSFILE, "write", THREADED),
        returncode=1,
        stderr=f"cannot write {THREADED}: Input/output error\n",
    )
    lab, _ = make(root, runner, FakeAffinity({0, 1, 2, 3}))

    with pytest.raises(HostEnvironmentError, match="Input/output error"):
        lab.create([2], OBJECT, "xdp_drop")


def test_no_napi_kthread_is_an_error(root: Path) -> None:
    runner = happy_runner(root, napi_appears=False)
    lab, _ = make(root, runner, FakeAffinity({0, 1, 2, 3}))

    with pytest.raises(BackendError, match="no NAPI kthread"):
        lab.create([2], OBJECT, "xdp_drop")


def test_a_kthread_that_cannot_be_pinned_is_an_error(root: Path) -> None:
    affinity = FakeAffinity({0, 1, 2, 3})
    affinity.refuse = True
    lab, _ = make(root, happy_runner(root), affinity)

    with pytest.raises(BackendError, match="cannot pin the NAPI kthread"):
        lab.create([2], OBJECT, "xdp_drop")


def test_check_cpus_catches_a_moved_or_gone_kthread(root: Path) -> None:
    affinity = FakeAffinity({0, 1, 2, 3})
    lab, _ = make(root, happy_runner(root), affinity)
    topology = lab.create([2], OBJECT, "xdp_drop")

    lab.check_cpus(topology)  # still in place

    # Before it runs again, the last CPU is where it started: not a finding.
    add_task(root, NAPI_PID, topology.names.napi_comm, last_cpu=1, runs=5)
    lab.check_cpus(topology)

    add_task(root, NAPI_PID, topology.names.napi_comm, last_cpu=1, runs=6)
    with pytest.raises(BackendError, match="last ran on CPU 1"):
        lab.check_cpus(topology)

    affinity.cpus[NAPI_PID] = frozenset({1, 2})
    with pytest.raises(BackendError, match="may run on CPUs 1,2"):
        lab.check_cpus(topology)

    del affinity.cpus[NAPI_PID]
    with pytest.raises(BackendError, match="is gone"):
        lab.check_cpus(topology)


def test_a_bad_mac_from_ip_is_a_backend_error(root: Path) -> None:
    runner = happy_runner(root)
    runner.add(
        ("ip", "-n", DUT_NS, "-j", "link", "show", "dev"), stdout=link_json("not\x1b[2Ja-mac")
    )
    lab, _ = make(root, runner, FakeAffinity({0, 1, 2, 3}))

    with pytest.raises(BackendError, match="MAC address") as caught:
        lab.create([2], OBJECT, "xdp_drop")

    assert "\x1b" not in caught.value.message


def test_a_program_alone_in_its_section_is_attached_by_section(root: Path, tmp_path: Path) -> None:
    # iproute2 5.15 knows no "program" (ip-link-set.program-unknown.stderr.txt).
    path = tmp_path / "one.bpf.o"
    path.write_bytes(elf_object([("xdp_drop", "xdp")]))
    runner = happy_runner(root)
    lab, _ = make(root, runner, FakeAffinity({0, 1, 2, 3}))

    lab.create([2], path, "xdp_drop")

    (attach,) = [args for args in commands(runner) if "xdpdrv" in args]
    assert attach[-4:] == ("object", str(path), "section", "xdp")


def test_a_program_the_kernel_refuses_is_a_backend_error(root: Path) -> None:
    runner = happy_runner(root)
    runner.add(
        ("ip", "-n", DUT_NS, "link", "set", "dev", DUT_IF, "xdpdrv"),
        returncode=2,
        stderr="libbpf: prog 'xdp_drop': BPF program load failed: Permission denied\n",
    )
    lab, tracker = make(root, runner, FakeAffinity({0, 1, 2, 3}))

    with pytest.raises(BackendError, match=r"cannot attach xdp_drop from xdp_drop\.bpf\.o"):
        lab.create([2], OBJECT, "xdp_drop")

    assert [o.status for o in tracker.cleanup_all()] == ["removed"] * 3


def test_a_napi_name_cut_to_15_characters_is_found_too(root: Path) -> None:
    runner = happy_runner(root, napi_appears=False)
    runner.add(
        (*NSFILE, "write", THREADED),
        effect=lambda argv: add_task(root, NAPI_PID, "napi/nb0a1b2cb-"),
    )
    lab, _ = make(root, runner, FakeAffinity({0, 1, 2, 3}))

    assert lab.create([2], OBJECT, "xdp_drop").napi_pids == (NAPI_PID,)


def test_other_devices_napi_threads_are_not_matched(root: Path) -> None:
    add_task(root, 90, "napi/nb0a1b2cbb-1")  # a different, longer name that starts alike
    runner = happy_runner(root)
    lab, _ = make(root, runner, FakeAffinity({0, 1, 2, 3}))

    assert lab.create([2], OBJECT, "xdp_drop").napi_pids == (NAPI_PID,)


def test_a_kthread_that_started_elsewhere_passes_until_it_runs(root: Path) -> None:
    runner = happy_runner(root, napi_appears=False)
    runner.add(
        (*NSFILE, "write", THREADED),
        effect=lambda argv: add_task(root, NAPI_PID, f"napi/{DUT_IF}-8213", last_cpu=0, runs=1),
    )
    lab, _ = make(root, runner, FakeAffinity({0, 1, 2, 3}))

    topology = lab.create([2], OBJECT, "xdp_drop")  # last ran on CPU 0, before it was pinned

    add_task(root, NAPI_PID, f"napi/{DUT_IF}-8213", last_cpu=2, runs=40)
    lab.check_cpus(topology)
