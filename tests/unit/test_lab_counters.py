# Covers: FR-LAB-002, NFR-SEC-006
"""The lab's counters: parsers on captured output, deltas, and reasons instead of zeros (T5.2)."""

import json
from dataclasses import replace
from pathlib import Path

import pytest
from helpers.fake_runner import FakeRunner
from helpers.tool_output import TOOL_OUTPUT

from netbench_ci.errors import HostEnvironmentError
from netbench_ci.fsread import Unavailable
from netbench_ci.lab.counters import (
    LabCounters,
    LinkCounters,
    ProgCounters,
    Snapshot,
    dut_values,
    parse_link,
    parse_prog,
    window,
)
from netbench_ci.lab.topology import Topology, TopologyNames

RUN_ID = "c" * 32  # the run ID the fixtures were captured with
GEN_NS, DUT_NS, GEN_IF, DUT_IF = "nbccccccg", "nbccccccd", "nbcccccca", "nbccccccb"
PROG_ID = 535
GEN_LINK = ("ip", "-n", GEN_NS, "-j", "-s", "link", "show", "dev", GEN_IF)
DUT_LINK = ("ip", "-n", DUT_NS, "-j", "-s", "link", "show", "dev", DUT_IF)
PROG_SHOW = ("bpftool", "-j", "prog", "show", "id", str(PROG_ID))


def captured(name: str) -> str:
    return (TOOL_OUTPUT / name).read_text(encoding="utf-8")


IP_DUT = captured("iproute2/6.1.0/ip-link-stats.dut-xdp.txt")
IP_GEN = captured("iproute2/6.1.0/ip-link-stats.gen.txt")
BPF_ON = captured("bpftool/7.4.0/prog-show.stats-on.txt")


def topology(*pids: int) -> Topology:
    names = TopologyNames.for_run(RUN_ID)
    return Topology(names, "02:00:00:00:00:0a", "02:00:00:00:00:0b", pids, frozenset({2}))


def fake_proc(root: Path, *, stats_enabled: str = "1\n", **schedstat: str) -> Path:
    sysctl = root / "proc/sys/kernel/bpf_stats_enabled"
    sysctl.parent.mkdir(parents=True, exist_ok=True)
    sysctl.write_text(stats_enabled)
    for pid, text in (schedstat or {"p42": "1000 5 7\n"}).items():
        (root / "proc" / pid[1:]).mkdir(exist_ok=True)
        (root / "proc" / pid[1:] / "schedstat").write_text(text)
    return root


def happy_runner() -> FakeRunner:
    runner = FakeRunner()
    runner.add(GEN_LINK, stdout=IP_GEN)
    runner.add(DUT_LINK, stdout=IP_DUT)
    runner.add(PROG_SHOW, stdout=BPF_ON)
    return runner


def read(root: Path, runner: FakeRunner, *pids: int) -> Snapshot:
    ticks = iter((100, 250))
    return LabCounters(
        topology(*(pids or (42,))), runner, root=root, clock_ns=lambda: next(ticks)
    ).snapshot()


def reason(value: object) -> str:
    assert isinstance(value, Unavailable), value
    return value.reason


def snap(began: int, ended: int, *, rx: int = 0, dropped: int = 0, tx: int = 0, napi: int = 0,
         run_time: int = 0, runs: int = 0) -> Snapshot:  # fmt: skip
    return Snapshot(
        began,
        ended,
        LinkCounters(0, 0, tx, None),
        LinkCounters(rx, dropped, 0, PROG_ID),
        napi,
        ProgCounters(PROG_ID, run_time, runs),
    )


BEFORE = snap(0, 1_000, rx=10, dropped=1, tx=20, napi=500, run_time=100, runs=10)
AFTER = snap(
    2_000_001_000, 2_000_009_000, rx=1010, dropped=5, tx=1040, napi=400_500, run_time=20_100,
    runs=1010,
)  # fmt: skip

SENDING = 1_000_000_000


# --- snapshot -----------------------------------------------------------------------------


def test_a_snapshot_reads_both_veths_the_kthreads_and_the_attached_program(tmp_path: Path) -> None:
    runner = happy_runner()

    got = read(fake_proc(tmp_path, p42="1000 5 7\n", p43="30 0 1\n"), runner, 42, 43)

    assert got == Snapshot(
        began_ns=100,
        ended_ns=250,
        gen=LinkCounters(53, 0, 53, None),
        dut=LinkCounters(53, 0, 53, PROG_ID),
        napi_runtime_ns=1030,
        prog=ProgCounters(PROG_ID, 33697, 53),
    )
    assert [call.args for call in runner.calls] == [GEN_LINK, DUT_LINK, PROG_SHOW]


def test_with_bpf_stats_off_old_numbers_are_not_read(tmp_path: Path) -> None:
    # bpftool still prints the totals from when stats were on (captured).
    stale = json.loads(captured("bpftool/7.4.0/prog-show.stats-off-after-runs.txt"))
    assert stale["run_cnt"] == 53
    runner = happy_runner()

    got = read(fake_proc(tmp_path, stats_enabled="0\n"), runner)

    assert "kernel.bpf_stats_enabled=0" in reason(got.prog)
    assert PROG_SHOW not in [call.args for call in runner.calls]
    assert isinstance(got.dut, LinkCounters)


def test_a_kernel_without_the_sysctl_gives_a_reason(tmp_path: Path) -> None:
    fake_proc(tmp_path)
    (tmp_path / "proc/sys/kernel/bpf_stats_enabled").unlink()
    assert "not present" in reason(read(tmp_path, happy_runner()).prog)


def test_a_veth_without_a_program_gives_a_reason(tmp_path: Path) -> None:
    runner = FakeRunner()
    runner.add(GEN_LINK, stdout=IP_GEN)
    runner.add(DUT_LINK, stdout=IP_GEN.replace(GEN_IF, DUT_IF))
    assert "no XDP program is attached" in reason(read(fake_proc(tmp_path), runner).prog)


def test_a_failed_ip_also_explains_the_missing_program(tmp_path: Path) -> None:
    runner = FakeRunner()
    runner.add(GEN_LINK, stdout=IP_GEN)
    runner.add(
        DUT_LINK,
        returncode=1,
        stderr=captured("iproute2/6.1.0/ip-link-stats.error-missing-dev.stderr.txt"),
    )

    got = read(fake_proc(tmp_path), runner)

    assert "does not exist" in reason(got.dut)
    assert "does not exist" in reason(got.prog)
    assert isinstance(got.gen, LinkCounters)


def test_a_failed_bpftool_reports_its_error_from_stdout(tmp_path: Path) -> None:
    runner = FakeRunner()
    runner.add(GEN_LINK, stdout=IP_GEN)
    runner.add(DUT_LINK, stdout=IP_DUT)
    runner.add(
        PROG_SHOW,
        returncode=255,
        stdout=captured("bpftool/7.4.0/prog-show.error-missing-id.txt"),
    )
    assert "No such file or directory" in reason(read(fake_proc(tmp_path), runner).prog)


def test_a_timeout_and_a_missing_tool_are_errors(tmp_path: Path) -> None:
    def not_installed(_: tuple[str, ...]) -> None:
        raise HostEnvironmentError("cannot run bpftool: No such file or directory")

    runner = FakeRunner()
    runner.add_timeout(GEN_LINK)
    runner.add(DUT_LINK, stdout=IP_DUT)
    runner.add(PROG_SHOW, effect=not_installed)

    got = read(fake_proc(tmp_path), runner)

    assert isinstance(got.gen, Unavailable)
    assert got.gen.kind == "error"
    assert "timed out" in got.gen.reason
    assert "cannot run bpftool" in reason(got.prog)


def test_output_that_is_not_json_is_invalid(tmp_path: Path) -> None:
    runner = FakeRunner()
    runner.add(("ip",), stdout="1: lo: <LOOPBACK>")
    got = read(fake_proc(tmp_path), runner)
    assert isinstance(got.dut, Unavailable)
    assert got.dut.kind == "invalid"


@pytest.mark.parametrize("text", ["", "12 3\n", "x 3 4\n", "-1 3 4\n"])
def test_an_unexpected_schedstat_is_invalid(tmp_path: Path, text: str) -> None:
    got = read(fake_proc(tmp_path, p42=text), happy_runner())
    assert "/proc/42/schedstat" in reason(got.napi_runtime_ns)


def test_one_missing_kthread_spoils_the_sum(tmp_path: Path) -> None:
    got = read(fake_proc(tmp_path, p42="1000 5 7\n"), happy_runner(), 42, 43)
    assert "/proc/43/schedstat" in reason(got.napi_runtime_ns)


def test_no_kthread_at_all_is_not_zero_runtime(tmp_path: Path) -> None:
    counters = LabCounters(topology(), happy_runner(), root=fake_proc(tmp_path))
    assert "no NAPI kthread" in reason(counters.snapshot().napi_runtime_ns)


# --- parsers ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "output",
    [None, {}, [], [1], [{}, {}], [{"ifname": "other"}], [{"ifname": DUT_IF}],
     [{"ifname": DUT_IF, "stats64": {"rx": {"packets": True, "dropped": 0}}}],
     [{"ifname": DUT_IF, "stats64": {"rx": {"packets": -1, "dropped": 0}}}]],
)  # fmt: skip
def test_unusable_link_output_is_invalid(output: object) -> None:
    got = parse_link(output, DUT_IF)
    assert isinstance(got, Unavailable)
    assert got.kind == "invalid"


def test_a_program_without_an_id_is_invalid_not_absent() -> None:
    output = json.loads(IP_DUT)
    del output[0]["xdp"]["prog"]
    assert "no ID for the XDP program" in reason(parse_link(output, DUT_IF))


def test_stats_on_but_never_run_is_a_real_zero() -> None:
    # bpftool leaves both fields out while they are 0 (captured with stats on).
    output = json.loads(captured("bpftool/7.4.0/prog-show.stats-on-not-run.txt"))
    assert "run_cnt" not in output
    assert parse_prog(output, output["id"]) == ProgCounters(output["id"], 0, 0)


@pytest.mark.parametrize(
    "output",
    [None, [], {}, {"id": PROG_ID + 1}, {"id": PROG_ID, "run_cnt": 5},
     {"id": PROG_ID, "run_cnt": 5, "run_time_ns": "9"}],
)  # fmt: skip
def test_unusable_program_output_is_invalid(output: object) -> None:
    got = parse_prog(output, PROG_ID)
    assert isinstance(got, Unavailable)
    assert got.kind == "invalid"


# --- window and metrics -------------------------------------------------------------------


def test_a_window_leaves_out_the_time_spent_reading() -> None:
    win = window(BEFORE, AFTER)

    assert win.duration_ns == 2_000_000_000  # end of the first read to start of the second
    assert (win.gen_tx_packets, win.dut_rx_packets, win.dut_rx_dropped) == (1020, 1000, 4)
    assert (win.napi_runtime_ns, win.prog_run_time_ns, win.prog_run_cnt) == (400_000, 20_000, 1000)


def test_the_dut_metrics_follow_the_catalog() -> None:
    values = {value.metric: value.value for value in dut_values(window(BEFORE, AFTER), SENDING)}

    assert values == {
        "dut_rx_pps": 1000.0,  # over the second pktgen sent, not the two of the window
        "dut_rx_dropped_pps": 4.0,
        "dut_napi_ns_per_packet": 400.0,
        "prog_run_ns_per_packet": 20.0,
    }


def test_overlapping_snapshots_are_refused() -> None:
    with pytest.raises(ValueError, match="after the first one ended"):
        window(AFTER, BEFORE)


def test_no_traffic_is_a_measured_zero_rate_but_no_cost() -> None:
    idle = replace(BEFORE, began_ns=AFTER.began_ns, ended_ns=AFTER.ended_ns)
    values = {value.metric: value for value in dut_values(window(BEFORE, idle), SENDING)}

    assert values["dut_rx_pps"].value == 0.0
    for metric, why in (
        ("dut_napi_ns_per_packet", "received no packets"),
        ("prog_run_ns_per_packet", "did not run"),
    ):
        assert (values[metric].value, values[metric].status) == (None, "unavailable")
        assert why in str(values[metric].reason)


@pytest.mark.parametrize(
    ("kind", "status"),
    [("missing", "unavailable"), ("denied", "unavailable"), ("invalid", "invalid"),
     ("error", "error")],
)  # fmt: skip
@pytest.mark.parametrize("side", ["before", "after"])
def test_an_unreadable_counter_keeps_its_reason(kind: str, status: str, side: str) -> None:
    gone = Unavailable(kind, "why")  # type: ignore[arg-type]
    broken = {"dut": gone, "napi_runtime_ns": gone, "prog": gone}
    before = replace(BEFORE, **broken) if side == "before" else BEFORE
    after = replace(AFTER, **broken) if side == "after" else AFTER

    for value in dut_values(window(before, after), SENDING):
        assert (value.value, value.status, value.reason) == (None, status, "why")


def test_a_counter_that_goes_backwards_is_invalid() -> None:
    lower = replace(AFTER, dut=LinkCounters(3, 5, 0, PROG_ID))
    values = {value.metric: value for value in dut_values(window(BEFORE, lower), SENDING)}

    assert values["dut_rx_pps"].status == "invalid"
    assert "went backwards: 10, then 3" in str(values["dut_rx_pps"].reason)
    assert values["dut_napi_ns_per_packet"].status == "invalid"
    assert values["dut_rx_dropped_pps"].status == "available"


def test_a_program_replaced_mid_sample_is_invalid() -> None:
    swapped = replace(AFTER, prog=ProgCounters(PROG_ID + 1, 20_100, 1010))
    win = window(BEFORE, swapped)

    assert "the XDP program changed" in reason(win.prog_run_cnt)
    assert win.dut_rx_packets == 1000
