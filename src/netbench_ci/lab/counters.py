"""The lab's counters and their change over one sample (FR-LAB-002, METRICS § 4, ADR-0013).

``LabCounters.snapshot`` reads everything once: both veths (``ip -n <ns> -j -s link show``; the
host's ``/sys/class/net`` does not show them), the runtime of the DUT's NAPI kthreads
(``/proc/<pid>/schedstat``) and the attached program's BPF stats (``bpftool -j prog show``). The
caller takes one snapshot right before the traffic and one right after it. ``window`` subtracts
them, and ``dut_values`` turns the difference into the DUT's metrics.

The window runs from the end of the first snapshot to the start of the second, so the time spent
reading counters is not in it. A counter that cannot be read stays ``Unavailable`` with its reason
all the way to the metric; it never becomes 0.
"""

import json
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TypeGuard

from netbench_ci.adapters.base import MeasuredValue, ValueStatus
from netbench_ci.errors import HostEnvironmentError
from netbench_ci.fsread import Unavailable, UnavailableKind, read_int, read_text
from netbench_ci.issues import short_and_printable
from netbench_ci.lab.topology import Topology
from netbench_ci.procs import ProcessRunner

COMMAND_TIMEOUT_S = 10.0
BPF_STATS_SYSCTL = "/proc/sys/kernel/bpf_stats_enabled"
_NS_PER_S = 1_000_000_000
_MAX_ERROR = 300
_STATUS: dict[UnavailableKind, ValueStatus] = {
    "missing": "unavailable",
    "denied": "unavailable",
    "invalid": "invalid",
    "error": "error",
}


@dataclass(frozen=True, slots=True)
class LinkCounters:
    """One veth's counters, and the ID of the XDP program on it (None: no program)."""

    rx_packets: int
    rx_dropped: int
    tx_packets: int
    xdp_prog_id: int | None


@dataclass(frozen=True, slots=True)
class ProgCounters:
    """BPF stats of one loaded program: total run time and number of runs."""

    prog_id: int
    run_time_ns: int
    run_cnt: int


@dataclass(frozen=True, slots=True)
class Snapshot:
    """Every counter, read between ``began_ns`` and ``ended_ns`` (monotonic clock)."""

    began_ns: int
    ended_ns: int
    gen: LinkCounters | Unavailable
    dut: LinkCounters | Unavailable
    napi_runtime_ns: int | Unavailable
    prog: ProgCounters | Unavailable


@dataclass(frozen=True, slots=True)
class Window:
    """How much each counter grew between two snapshots, and the time between them."""

    duration_ns: int
    gen_tx_packets: int | Unavailable
    dut_rx_packets: int | Unavailable
    dut_rx_dropped: int | Unavailable
    napi_runtime_ns: int | Unavailable
    prog_run_time_ns: int | Unavailable
    prog_run_cnt: int | Unavailable


class LabCounters:
    """Reads the counters of one topology. Read-only: it changes nothing on the host."""

    def __init__(
        self,
        topology: Topology,
        procs: ProcessRunner,
        *,
        root: Path = Path("/"),
        clock_ns: Callable[[], int] = time.monotonic_ns,
    ) -> None:
        """Bind to a topology. ``root`` is where ``/proc`` is read, so tests can use a fake tree."""
        self._topology = topology
        self._procs = procs
        self._root = root
        self._clock_ns = clock_ns

    def snapshot(self) -> Snapshot:
        """Read every counter once. A counter that cannot be read is ``Unavailable``."""
        names = self._topology.names
        began = self._clock_ns()
        gen = self._link(names.gen_ns, names.gen_if)
        dut = self._link(names.dut_ns, names.dut_if)
        napi = self._napi_runtime()
        prog = self._prog(dut)
        return Snapshot(began, self._clock_ns(), gen, dut, napi, prog)

    def _link(self, ns: str, dev: str) -> LinkCounters | Unavailable:
        output = self._json("ip", "-n", ns, "-j", "-s", "link", "show", "dev", dev)
        return output if isinstance(output, Unavailable) else parse_link(output, dev)

    def _napi_runtime(self) -> int | Unavailable:
        """Time on a CPU, summed over the NAPI kthreads (``schedstat``, first field)."""
        if not self._topology.napi_pids:
            return Unavailable("missing", "the DUT veth has no NAPI kthread")
        total = 0
        for pid in self._topology.napi_pids:
            path = f"/proc/{pid}/schedstat"
            text = read_text(path, self._root)
            if isinstance(text, Unavailable):
                return text
            fields = text.split()
            if len(fields) != 3 or not all(field.isdecimal() for field in fields):
                return Unavailable("invalid", f"unexpected content in {path}: {_shown(text)!r}")
            total += int(fields[0])
        return total

    def _prog(self, dut: LinkCounters | Unavailable) -> ProgCounters | Unavailable:
        if isinstance(dut, Unavailable):
            return Unavailable(dut.kind, f"the attached program is not known: {dut.reason}")
        if dut.xdp_prog_id is None:
            return Unavailable(
                "missing", f"no XDP program is attached to {self._topology.names.dut_if}"
            )
        # bpftool leaves both fields out while they are 0, so only the sysctl tells "off" from
        # "on, but not run yet".
        enabled = read_int(BPF_STATS_SYSCTL, self._root)
        if isinstance(enabled, Unavailable):
            return enabled
        if enabled == 0:
            return Unavailable("missing", "BPF run-time stats are off (kernel.bpf_stats_enabled=0)")
        output = self._json("bpftool", "-j", "prog", "show", "id", str(dut.xdp_prog_id))
        return output if isinstance(output, Unavailable) else parse_prog(output, dut.xdp_prog_id)

    def _json(self, *argv: str) -> object:
        """The command's JSON output, or ``Unavailable``."""
        command = " ".join(argv)
        try:
            done = self._procs.run(argv, timeout=COMMAND_TIMEOUT_S)
        except HostEnvironmentError as err:
            return Unavailable("error", str(err))
        if done.timed_out:
            return Unavailable("error", f"{command} timed out after {COMMAND_TIMEOUT_S:g} s")
        if done.returncode != 0:
            # bpftool -j puts its error on stdout, ip on stderr.
            detail = _shown(done.stderr) or _shown(done.stdout) or "no message"
            return Unavailable("error", f"{command} failed (exit code {done.returncode}): {detail}")
        try:
            output: object = json.loads(done.stdout)
        except (ValueError, RecursionError):
            return Unavailable("invalid", f"{command} gave no JSON: {_shown(done.stdout)!r}")
        return output


def parse_link(output: object, dev: str) -> LinkCounters | Unavailable:
    """Counters of ``dev`` from the output of ``ip -j -s link show dev <dev>``."""
    links = output if isinstance(output, list) else []
    link = links[0] if len(links) == 1 and isinstance(links[0], dict) else {}
    if link.get("ifname") != dev:
        return Unavailable("invalid", f"ip did not describe {dev}")
    values = {}
    for side, name in (("rx", "packets"), ("rx", "dropped"), ("tx", "packets")):
        value = _child(_child(link, "stats64"), side).get(name)
        if not _is_count(value):
            return Unavailable("invalid", f"ip gave no stats64.{side}.{name} for {dev}")
        values[side, name] = value
    prog_id: int | None = None
    if "xdp" in link:
        found = _child(_child(link, "xdp"), "prog").get("id")
        if not _is_count(found):
            return Unavailable("invalid", f"ip gave no ID for the XDP program on {dev}")
        prog_id = found
    return LinkCounters(
        values["rx", "packets"], values["rx", "dropped"], values["tx", "packets"], prog_id
    )


def parse_prog(output: object, prog_id: int) -> ProgCounters | Unavailable:
    """BPF stats from the output of ``bpftool -j prog show id <prog_id>``, with stats turned on.

    bpftool prints ``run_time_ns`` and ``run_cnt`` only once they are not 0. With stats on, both
    missing therefore means the program has not run yet. One without the other is not understood.
    """
    prog = output if isinstance(output, dict) else {}
    if prog.get("id") != prog_id:
        return Unavailable("invalid", f"bpftool did not describe program {prog_id}")
    if "run_time_ns" not in prog and "run_cnt" not in prog:
        return ProgCounters(prog_id, 0, 0)
    run_time, run_cnt = prog.get("run_time_ns"), prog.get("run_cnt")
    if not (_is_count(run_time) and _is_count(run_cnt)):
        return Unavailable("invalid", f"bpftool gave unusable run stats for program {prog_id}")
    return ProgCounters(prog_id, run_time, run_cnt)


def window(before: Snapshot, after: Snapshot) -> Window:
    """What each counter gained between two snapshots of the same topology.

    Raises:
        ValueError: ``after`` did not begin later than ``before`` ended.
    """
    duration = after.began_ns - before.ended_ns
    if duration <= 0:
        raise ValueError("the second snapshot must begin after the first one ended")

    run_time, run_cnt = _prog_gain(before.prog, after.prog)
    return Window(
        duration_ns=duration,
        gen_tx_packets=_link_gain(
            "generator tx_packets", before.gen, after.gen, lambda link: link.tx_packets
        ),
        dut_rx_packets=_link_gain(
            "DUT rx_packets", before.dut, after.dut, lambda link: link.rx_packets
        ),
        dut_rx_dropped=_link_gain(
            "DUT rx_dropped", before.dut, after.dut, lambda link: link.rx_dropped
        ),
        napi_runtime_ns=_gain("NAPI runtime", before.napi_runtime_ns, after.napi_runtime_ns),
        prog_run_time_ns=run_time,
        prog_run_cnt=run_cnt,
    )


def dut_values(win: Window, traffic_ns: int) -> tuple[MeasuredValue, ...]:
    """The DUT's metrics for one window (METRICS § 4).

    ``traffic_ns`` is how long pktgen sent. The window is longer, since it also holds the start and
    the end of the process that drives pktgen: dividing by it would give rates that are too low.
    """
    return (
        _per_second("dut_rx_pps", win.dut_rx_packets, traffic_ns),
        _per_second("dut_rx_dropped_pps", win.dut_rx_dropped, traffic_ns),
        _per_packet(
            "dut_napi_ns_per_packet",
            win.napi_runtime_ns,
            win.dut_rx_packets,
            "the DUT received no packets",
        ),
        _per_packet(
            "prog_run_ns_per_packet",
            win.prog_run_time_ns,
            win.prog_run_cnt,
            "the XDP program did not run",
        ),
    )


def _link_gain(
    what: str,
    old: LinkCounters | Unavailable,
    new: LinkCounters | Unavailable,
    field: Callable[[LinkCounters], int],
) -> int | Unavailable:
    if isinstance(old, Unavailable):
        return old
    if isinstance(new, Unavailable):
        return new
    return _gain(what, field(old), field(new))


def _prog_gain(
    old: ProgCounters | Unavailable, new: ProgCounters | Unavailable
) -> tuple[int | Unavailable, int | Unavailable]:
    if isinstance(old, Unavailable):
        return old, old
    if isinstance(new, Unavailable):
        return new, new
    if old.prog_id != new.prog_id:
        changed = Unavailable(
            "invalid",
            f"the XDP program changed during the sample: ID {old.prog_id}, then {new.prog_id}",
        )
        return changed, changed
    return (
        _gain("program run time", old.run_time_ns, new.run_time_ns),
        _gain("program run count", old.run_cnt, new.run_cnt),
    )


def _gain(what: str, old: int | Unavailable, new: int | Unavailable) -> int | Unavailable:
    if isinstance(old, Unavailable):
        return old
    if isinstance(new, Unavailable):
        return new
    if new < old:
        return Unavailable("invalid", f"{what} went backwards: {old}, then {new}")
    return new - old


def _per_second(metric: str, count: int | Unavailable, duration_ns: int) -> MeasuredValue:
    if isinstance(count, Unavailable):
        return missing(metric, count)
    return MeasuredValue(metric, count * _NS_PER_S / duration_ns, "available")


def _per_packet(
    metric: str, time_ns: int | Unavailable, packets: int | Unavailable, if_none: str
) -> MeasuredValue:
    if isinstance(time_ns, Unavailable):
        return missing(metric, time_ns)
    if isinstance(packets, Unavailable):
        return missing(metric, packets)
    if packets == 0:
        return MeasuredValue(metric, None, "unavailable", if_none)
    return MeasuredValue(metric, time_ns / packets, "available")


def missing(metric: str, why: Unavailable) -> MeasuredValue:
    """No value, with the reason. A command that failed is an ``error``, never just unavailable."""
    return MeasuredValue(metric, None, _STATUS[why.kind], why.reason)


def _child(parent: dict[str, object], key: str) -> dict[str, object]:
    value = parent.get(key)
    return value if isinstance(value, dict) else {}


def _is_count(value: object) -> TypeGuard[int]:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _shown(text: str) -> str:
    return short_and_printable(text.strip(), _MAX_ERROR)
