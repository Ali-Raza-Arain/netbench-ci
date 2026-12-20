# Covers: FR-LAB-001, FR-LAB-002, NFR-SEC-006
"""The pktgen driver on captured output: setup, results, and the module only if ours (T5.3)."""

import re
from pathlib import Path

import pytest
from helpers.fake_runner import FakeRunner
from helpers.tool_output import TOOL_OUTPUT

from netbench_ci.errors import BackendError, HostEnvironmentError
from netbench_ci.lab.pktgen import Pktgen, Sent, Stream, load_module, parse_device
from netbench_ci.lab.topology import Topology, TopologyNames
from netbench_ci.resources import ResourceTracker

RUN_ID = "c" * 32  # the run ID the fixtures were captured with
CAPTURED = TOOL_OUTPUT / "pktgen" / "6.8.0"
NSFILE = ("ip", "netns", "exec", "nbccccccg", "/py", "-I", "-B", "-m", "netbench_ci.lab.nsfile")
THREAD = "/proc/net/pktgen/kpktgend_1"
DEVICE = "/proc/net/pktgen/nbcccccca"
CONFIGURED = (CAPTURED / "device.configured.txt").read_text(encoding="utf-8")
FIXED = (CAPTURED / "device.fixed-rate.txt").read_text(encoding="utf-8")
MAX = (CAPTURED / "device.max-rate.txt").read_text(encoding="utf-8")
THREAD_WITH_DEVICE = (CAPTURED / "thread.device.txt").read_text(encoding="utf-8")
DUT_MAC = re.findall(r"dst_mac: (\S+)", CONFIGURED)[0]
STREAM = Stream(size=64, src_port=12345, dst_port=9, rate_pps=200_000)


def make(runner: FakeRunner, cpu: int = 1) -> Pktgen:
    names = TopologyNames.for_run(RUN_ID)
    topology = Topology(names, "02:00:00:00:00:0a", DUT_MAC, (42,), frozenset({2}))
    return Pktgen(topology, cpu, runner, python="/py")


def happy_runner(*, thread: str = THREAD_WITH_DEVICE, device: str = CONFIGURED) -> FakeRunner:
    runner = FakeRunner()
    runner.add((*NSFILE, "write"))
    runner.add((*NSFILE, "read", THREAD), stdout=thread)
    runner.add((*NSFILE, "read", DEVICE), stdout=device)
    return runner


def configured(runner: FakeRunner | None = None, stream: Stream = STREAM) -> Pktgen:
    text = CONFIGURED if stream.rate_pps else CONFIGURED.replace("delay: 5000", "delay: 0")
    pktgen = make(runner or happy_runner(device=text))
    pktgen.configure(stream)
    return pktgen


def test_configure_adds_the_veth_to_the_cpu_and_sends_one_kind_of_packet() -> None:
    runner = happy_runner()

    configured(runner)

    writes = [call.args[len(NSFILE) + 1 :] for call in runner.calls if "write" in call.args]
    assert writes[0] == (THREAD, "add_device nbcccccca")
    path, *settings = writes[1]
    assert path == DEVICE
    assert settings == [
        "count 0", "pkt_size 64", "clone_skb 0", "burst 1",
        "src_min 198.18.0.1", "src_max 198.18.0.1", "dst_min 198.18.0.2", "dst_max 198.18.0.2",
        f"dst_mac {DUT_MAC}", "udp_src_min 12345", "udp_src_max 12345",
        "udp_dst_min 9", "udp_dst_max 9", "ratep 200000",
    ]  # fmt: skip


def test_max_rate_is_no_delay() -> None:
    runner = happy_runner(device=CONFIGURED.replace("delay: 5000", "delay: 0"))
    configured(runner, Stream(64, 12345, 9, None))
    assert any(call.args[-1] == "delay 0" for call in runner.calls)


@pytest.mark.parametrize(
    ("was", "now"),
    [
        ("delay: 5000", "delay: 50000"),
        ("min_pkt_size: 64", "min_pkt_size: 640"),
        ("udp_dst_max: 9", "udp_dst_max: 90"),
        (f"dst_mac: {DUT_MAC}", "dst_mac: 00:00:00:00:00:00"),
        ("count 0", "count 1000"),
    ],
)
def test_a_setting_pktgen_did_not_take_is_an_error(was: str, now: str) -> None:
    assert was in CONFIGURED
    with pytest.raises(BackendError, match="did not take its settings"):
        make(happy_runner(device=CONFIGURED.replace(was, now))).configure(STREAM)


def test_a_thread_that_did_not_take_the_device_is_an_error() -> None:
    empty = (CAPTURED / "thread.no-device.txt").read_text(encoding="utf-8")
    with pytest.raises(BackendError, match="did not take nbcccccca"):
        make(happy_runner(thread=empty)).configure(STREAM)


def test_an_offline_generator_cpu_is_named() -> None:
    runner = FakeRunner()
    runner.add((*NSFILE, "read"), returncode=1, stderr="cannot read x: No such file or directory\n")
    with pytest.raises(HostEnvironmentError, match="no thread for CPU 7") as caught:
        make(runner, cpu=7).configure(STREAM)
    assert "generator_cpus" in str(caught.value.hint)


def test_a_refused_write_says_what_the_kernel_said() -> None:
    runner = happy_runner()
    runner.add((*NSFILE, "write", DEVICE), returncode=1, stderr="cannot write: Invalid argument\n")
    with pytest.raises(HostEnvironmentError, match="Invalid argument"):
        make(runner).configure(STREAM)


# --- results ------------------------------------------------------------------------------


def test_captured_results_are_read_with_pktgens_own_times() -> None:
    fixed, fastest = parse_device(FIXED), parse_device(MAX)

    assert fixed == Sent(60379832168, 60380789613, 191491, 0)
    assert fixed.duration_ns == 957_445_000
    assert fastest.errors == 68543
    assert fastest.offered == fastest.packets + 68543


def test_a_device_that_never_ran_gives_no_result() -> None:
    with pytest.raises(BackendError, match="sent nothing"):
        parse_device(CONFIGURED)


def test_unknown_output_gives_no_result() -> None:
    with pytest.raises(BackendError, match="cannot read pktgen's result"):
        parse_device("Result: Idle\n")


def test_the_result_of_the_sample_before_is_not_used_again() -> None:
    pktgen = configured()
    assert pktgen.result(FIXED, 1).packets == 191491
    with pytest.raises(BackendError, match="did not start"):
        pktgen.result(FIXED, 1)


def test_a_run_cut_short_is_an_error() -> None:
    with pytest.raises(BackendError, match=r"stopped after 0\.957 s of 10 s"):
        configured().result(FIXED, 10)


def test_a_missed_fixed_rate_is_an_error_but_max_rate_has_none_to_miss() -> None:
    with pytest.raises(BackendError, match="instead of 200000"):
        configured().result(MAX, 1)
    assert configured(stream=Stream(64, 12345, 9, None)).result(MAX, 1).packets == 2360778


def test_packets_the_veth_refused_still_count_as_offered() -> None:
    # 5 % errors: the generator kept its rate, the DUT did not.
    lossy = FIXED.replace("pkts-sofar: 191491  errors: 0", "pkts-sofar: 181916  errors: 9575")
    assert configured().result(lossy, 1).errors == 9575


def test_a_timeout_also_tells_pktgen_to_stop() -> None:
    runner = happy_runner()
    runner.add_timeout((*NSFILE, "traffic"))

    assert make(runner).send(2.5, timeout=10).timed_out

    assert runner.calls[0].args == (*NSFILE, "traffic", "2.5")
    assert runner.calls[-1].args == (*NSFILE, "write", "/proc/net/pktgen/pgctrl", "stop")


# --- the kernel module --------------------------------------------------------------------


def module_runner(root: Path) -> FakeRunner:
    module = root / "sys/module/pktgen"
    runner = FakeRunner()
    runner.add(("modprobe", "pktgen"), effect=lambda _: module.mkdir(parents=True))
    runner.add(("modprobe", "-r", "pktgen"), effect=lambda _: module.rmdir())
    return runner


def test_a_module_this_run_loaded_is_unloaded(tmp_path: Path) -> None:
    runner, tracker = module_runner(tmp_path), ResourceTracker(RUN_ID)

    load_module(tracker, runner, tmp_path)

    assert [o.status for o in tracker.cleanup_all()] == ["removed"]
    assert [call.args for call in runner.calls] == [
        ("modprobe", "pktgen"),
        ("modprobe", "-r", "pktgen"),
    ]


def test_a_module_that_was_there_is_left_alone(tmp_path: Path) -> None:
    (tmp_path / "sys/module/pktgen").mkdir(parents=True)
    runner, tracker = FakeRunner(), ResourceTracker(RUN_ID)

    load_module(tracker, runner, tmp_path)

    assert tracker.cleanup_all() == []
    assert runner.calls == []


def test_a_missing_module_is_exit_3_and_nothing_to_clean(tmp_path: Path) -> None:
    runner, tracker = FakeRunner(), ResourceTracker(RUN_ID)
    runner.add(("modprobe",), returncode=1, stderr="modprobe: FATAL: Module pktgen not found\n")

    with pytest.raises(HostEnvironmentError, match="Module pktgen not found"):
        load_module(tracker, runner, tmp_path)

    assert [o.status for o in tracker.cleanup_all()] == ["already_gone"]


def test_a_module_in_use_is_a_failed_cleanup(tmp_path: Path) -> None:
    runner, tracker = FakeRunner(), ResourceTracker(RUN_ID)
    runner.add(("modprobe",), effect=lambda _: (tmp_path / "sys/module/pktgen").mkdir(parents=True))
    runner.add(("modprobe", "-r", "pktgen"), returncode=1, stderr="Module pktgen is in use.\n")
    load_module(tracker, runner, tmp_path)

    (outcome,) = tracker.cleanup_all()

    assert outcome.status == "failed"
    assert "in use" in str(outcome.error)
    assert outcome.manual_hint == "sudo modprobe -r pktgen"
