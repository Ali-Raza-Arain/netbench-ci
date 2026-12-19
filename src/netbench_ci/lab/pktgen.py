"""The lab's traffic generator: the kernel's pktgen, inside the generator namespace (ADR-0013).

pktgen is driven by writes to ``/proc/net/pktgen/*``, of which every network namespace has its own,
through ``lab.nsfile``. ``load_module`` loads the kernel module if it is not there, and then the run
owns unloading it. ``Pktgen`` sets up one device and sends for a fixed time per sample.

Rates come from pktgen's own start and stop times, not from how long the child process took: the
child takes 0.1 to 0.3 s longer than the traffic (T5.3).
"""

import logging
import re
import sys
from dataclasses import dataclass
from pathlib import Path

from netbench_ci.errors import BackendError, HostEnvironmentError
from netbench_ci.issues import short_and_printable
from netbench_ci.lab.topology import DUT_ADDR, GEN_ADDR, Topology
from netbench_ci.procs import ProcessRunner, ProcResult
from netbench_ci.resources import CleanupStatus, Resource, ResourceTracker

logger = logging.getLogger(__name__)

MODULE = "pktgen"
COMMAND_TIMEOUT_S = 30.0
RATE_TOLERANCE = 0.02
"""How far the offered rate may be from the one asked for: the DUT's cost depends on it."""
_PROC = "/proc/net/pktgen"
_NS_PER_US = 1_000
_US_PER_S = 1_000_000
_MAX_ERROR = 300


@dataclass(frozen=True, slots=True)
class Stream:
    """What to send. ``rate_pps`` None means as fast as the CPU can."""

    size: int
    src_port: int
    dst_port: int
    rate_pps: int | None


@dataclass(frozen=True, slots=True)
class Sent:
    """What pktgen did in one sample. ``errors`` are packets the veth did not take."""

    started_us: int
    stopped_us: int
    packets: int
    errors: int

    @property
    def duration_ns(self) -> int:
        """How long pktgen sent, by its own clock."""
        return (self.stopped_us - self.started_us) * _NS_PER_US

    @property
    def offered(self) -> int:
        """Every packet pktgen tried to send."""
        return self.packets + self.errors


def parse_device(text: str) -> Sent:
    """The counters in ``/proc/net/pktgen/<device>`` after a run.

    Raises:
        BackendError: a counter is missing, or the times make no sense.
    """
    found = {}
    for name, pattern in (
        ("packets", r"^\s*pkts-sofar: (\d+)\s+errors: \d+\s*$"),
        ("errors", r"^\s*pkts-sofar: \d+\s+errors: (\d+)\s*$"),
        ("started_us", r"^\s*started: (\d+)us\s+stopped: \d+us"),
        ("stopped_us", r"^\s*started: \d+us\s+stopped: (\d+)us"),
    ):
        match = re.search(pattern, text, re.MULTILINE)
        if match is None:
            raise BackendError(f"cannot read pktgen's result: no {name} in {_shown(text)!r}")
        found[name] = int(match.group(1))
    sent = Sent(**found)
    if sent.stopped_us <= sent.started_us:
        raise BackendError(
            f"pktgen sent nothing: it started at {sent.started_us} us and stopped at "
            f"{sent.stopped_us} us"
        )
    return sent


def load_module(tracker: ResourceTracker, procs: ProcessRunner, root: Path = Path("/")) -> None:
    """Load pktgen unless it is there already. Only a module this run loaded is unloaded again.

    Raises:
        HostEnvironmentError: the kernel has no pktgen, or it may not be loaded.
    """
    present = root / "sys/module" / MODULE
    if present.exists():
        return

    def unload() -> CleanupStatus:
        if not present.exists():
            return "already_gone"
        done = procs.run(("modprobe", "-r", MODULE), timeout=COMMAND_TIMEOUT_S)
        if done.returncode != 0:
            raise OSError("timed out" if done.timed_out else _shown(done.stderr) or "failed")
        return "removed"

    tracker.register(
        Resource("kernel_module", MODULE, unload, manual_hint=f"sudo modprobe -r {MODULE}")
    )
    done = procs.run(("modprobe", MODULE), timeout=COMMAND_TIMEOUT_S)
    if done.returncode != 0:
        detail = "timed out" if done.timed_out else _shown(done.stderr) or "no message"
        raise HostEnvironmentError(
            f"cannot load the kernel module {MODULE}: {detail}",
            hint="check it with: netbench doctor --backend lab_veth",
        )


class Pktgen:
    """One pktgen device on one CPU of the generator namespace."""

    def __init__(
        self, topology: Topology, cpu: int, procs: ProcessRunner, *, python: str = sys.executable
    ) -> None:
        """Bind to a topology. pktgen sends from its kernel thread of ``cpu``."""
        self._names = topology.names
        self._dut_mac = topology.dut_mac
        self._cpu = cpu
        self._procs = procs
        self._python = python
        self._device = f"{_PROC}/{topology.names.gen_if}"
        self._stream: Stream | None = None
        self._last_start_us = 0

    def traffic_argv(self, seconds: float) -> tuple[str, ...]:
        """The command that sends for ``seconds``."""
        return traffic_argv(self._names.gen_ns, seconds, self._python)

    def configure(self, stream: Stream) -> None:
        """Give the CPU's pktgen thread the veth, and the veth its packet and rate.

        The namespace is this run's own and new, so its pktgen has no devices yet.

        Raises:
            HostEnvironmentError: a write failed.
            BackendError: pktgen did not take the configuration.
        """
        thread = f"{_PROC}/kpktgend_{self._cpu}"
        seen = self._nsfile("read", thread)
        if seen.returncode == 1 and "No such file" in seen.stderr:
            raise HostEnvironmentError(
                f"pktgen has no thread for CPU {self._cpu}",
                hint="lab.generator_cpus must name a CPU that is online",
            )
        self._checked(seen)
        self._checked(self._nsfile("write", thread, f"add_device {self._names.gen_if}"))
        listed = self._checked(self._nsfile("read", thread)).stdout
        if not re.search(rf"^Stopped:.*\b{self._names.gen_if}\b", listed, re.MULTILINE):
            raise BackendError(f"pktgen did not take {self._names.gen_if}: {_shown(listed)!r}")
        settings = [
            "count 0",  # no limit: lab.nsfile stops it after the time of a sample
            f"pkt_size {stream.size}",
            "clone_skb 0",
            "burst 1",
            f"src_min {GEN_ADDR}",
            f"src_max {GEN_ADDR}",
            f"dst_min {DUT_ADDR}",
            f"dst_max {DUT_ADDR}",
            f"dst_mac {self._dut_mac}",
            f"udp_src_min {stream.src_port}",
            f"udp_src_max {stream.src_port}",
            f"udp_dst_min {stream.dst_port}",
            f"udp_dst_max {stream.dst_port}",
            "delay 0" if stream.rate_pps is None else f"ratep {stream.rate_pps}",
        ]
        self._checked(self._nsfile("write", self._device, *settings))
        self._confirm(stream, self._checked(self._nsfile("read", self._device)).stdout)
        self._stream = stream

    def _confirm(self, stream: Stream, text: str) -> None:
        delay = 0 if stream.rate_pps is None else 1_000_000_000 // stream.rate_pps
        for expected in (
            "count 0",
            f"min_pkt_size: {stream.size}",
            f"max_pkt_size: {stream.size}",
            f"delay: {delay}",
            f"src_min: {GEN_ADDR}",
            f"dst_min: {DUT_ADDR}",
            f"dst_mac: {self._dut_mac}",
            f"udp_src_min: {stream.src_port}",
            f"udp_src_max: {stream.src_port}",
            f"udp_dst_min: {stream.dst_port}",
            f"udp_dst_max: {stream.dst_port}",
        ):
            if not re.search(rf"(?<!\S){re.escape(expected)}(?!\S)", text):
                raise BackendError(f"pktgen did not take its settings: no {expected!r}")

    def send(self, seconds: float, *, timeout: float) -> ProcResult:
        """Send for ``seconds``; returns when pktgen has stopped. Judge it with ``result``.

        On a timeout the child is killed, which stops pktgen, and pktgen is told to stop again.
        """
        done = self._procs.run(self.traffic_argv(seconds), timeout=timeout)
        if done.timed_out:
            self._nsfile("write", f"{_PROC}/pgctrl", "stop")
        return done

    def read_device(self) -> str:
        """What pktgen says about the device now.

        Raises:
            HostEnvironmentError: it cannot be read.
        """
        return self._checked(self._nsfile("read", self._device)).stdout

    def result(self, text: str, seconds: float) -> Sent:
        """Read the result of the last ``send`` from ``text`` and check that it is that one.

        Raises:
            BackendError: pktgen did not run, stopped early, or missed the fixed rate.
        """
        sent = parse_device(text)
        if sent.started_us == self._last_start_us:
            raise BackendError("pktgen did not start: its result is from the sample before")
        self._last_start_us = sent.started_us
        ran = (sent.stopped_us - sent.started_us) / _US_PER_S
        if ran < seconds / 2:
            raise BackendError(f"pktgen stopped after {ran:.3g} s of {seconds:g} s")
        wanted = None if self._stream is None else self._stream.rate_pps
        if wanted is not None:
            offered = sent.offered / ran
            if abs(offered - wanted) > wanted * RATE_TOLERANCE:
                raise BackendError(
                    f"pktgen offered {offered:.0f} pps instead of {wanted}: the DUT's cost "
                    "per packet depends on the rate",
                    hint="lower traffic.rate_pps, or use a faster generator CPU",
                )
        return sent

    def _nsfile(self, *args: str) -> ProcResult:
        argv = nsfile_argv(self._names.gen_ns, self._python, *args)
        return self._procs.run(argv, timeout=COMMAND_TIMEOUT_S)

    @staticmethod
    def _checked(done: ProcResult) -> ProcResult:
        if done.timed_out:
            raise HostEnvironmentError(f"pktgen setup timed out after {COMMAND_TIMEOUT_S:g} s")
        if done.returncode != 0:
            detail = _shown(done.stderr) or f"exit code {done.returncode}"
            raise HostEnvironmentError(f"pktgen setup failed: {detail}")
        return done


def traffic_argv(namespace: str, seconds: float, python: str = sys.executable) -> tuple[str, ...]:
    """The command that makes pktgen send for ``seconds`` in ``namespace`` (also for the plan)."""
    return nsfile_argv(namespace, python, "traffic", f"{seconds:g}")


def nsfile_argv(namespace: str, python: str, *args: str) -> tuple[str, ...]:
    """``lab.nsfile`` inside ``namespace``. -I: no cwd on the path. -B: root writes no cache."""
    return (
        *("ip", "netns", "exec", namespace, python, "-I", "-B", "-m", "netbench_ci.lab.nsfile"),
        *args,
    )


def _shown(text: str) -> str:
    return short_and_printable(text.strip(), _MAX_ERROR)
