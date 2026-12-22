"""The lab's veth pair between a generator and a DUT namespace (FR-LAB-001, ADR-0013).

``VethTopology.create`` makes namespaces ``nb<id6>g`` and ``nb<id6>d`` and the veth pair
``nb<id6>a`` (generator) ↔ ``nb<id6>b`` (DUT), registering each resource before it exists
(FR-SAFE-004). It attaches the XDP program natively to the DUT veth, then turns on threaded NAPI
there and pins the NAPI kthread to the DUT's CPUs: without that, veth runs the DUT's receive path
on the generator's CPU (FR-LAB-003). The order matters: veth has no NAPI, and so no threaded NAPI,
until a native XDP program is attached; detaching it removes the kthread again.
``check_cpus`` confirms after each sample that the kthread stayed there.

Deleting a namespace removes the veth, the XDP attachment and the NAPI kthread with it, so cleanup
needs no other step.
"""

import json
import logging
import os
import re
import sys
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from netbench_ci import bpfobject
from netbench_ci.errors import BackendError, HostEnvironmentError, InputError
from netbench_ci.fsread import Unavailable, list_dir, read_text
from netbench_ci.issues import short_and_printable
from netbench_ci.packets import LAB_DUT_IP, LAB_GEN_IP
from netbench_ci.procs import ProcessRunner, ProcResult
from netbench_ci.resources import CleanupStatus, Resource, ResourceTracker, short_prefix

logger = logging.getLogger(__name__)

GEN_ADDR = LAB_GEN_IP
DUT_ADDR = LAB_DUT_IP
PREFIX_LEN = 30
COMMAND_TIMEOUT_S = 30.0
NAPI_WAIT_S = 2.0
_POLL_S = 0.05
_MAX_ERROR = 300
_ALREADY_GONE = ("No such file or directory", "Cannot find device")
_MAC = re.compile(r"[0-9a-f]{2}(?::[0-9a-f]{2}){5}")


@dataclass(frozen=True, slots=True)
class TopologyNames:
    """The names of one run's lab resources; all at most 15 characters (IFNAMSIZ - 1)."""

    gen_ns: str
    dut_ns: str
    gen_if: str
    dut_if: str

    @classmethod
    def for_run(cls, run_id: str) -> "TopologyNames":
        """The names ADAPTER_SPEC § 4 gives a run's namespaces and veth ends."""
        prefix = short_prefix(run_id)
        return cls(f"{prefix}g", f"{prefix}d", f"{prefix}a", f"{prefix}b")

    @property
    def napi_comm(self) -> str:
        """How the names of the DUT veth's NAPI kthreads start (``napi/<if>-<napi id>``).

        Kernels since 5.17 show a kthread's full name in ``/proc/<pid>/comm``; older ones cut it to
        15 characters, which leaves exactly this prefix. Either way the name starts with it.
        """
        return f"napi/{self.dut_if}-"


@dataclass(frozen=True, slots=True)
class Topology:
    """A created topology: the MAC addresses pktgen needs and the pinned NAPI kthreads."""

    names: TopologyNames
    gen_mac: str
    dut_mac: str
    napi_pids: tuple[int, ...]
    dut_cpus: frozenset[int]


class Affinity(Protocol):
    """CPU affinity of a task. Production uses ``OsAffinity``; tests bring a fake."""

    def get(self, pid: int) -> frozenset[int]:
        """The CPUs ``pid`` may run on."""
        ...

    def set(self, pid: int, cpus: frozenset[int]) -> None:
        """Let ``pid`` run on ``cpus`` only. Raises ``OSError`` if the kernel refuses."""
        ...


class OsAffinity:
    """``sched_getaffinity`` and ``sched_setaffinity``: no subprocess needed."""

    def get(self, pid: int) -> frozenset[int]:
        """The CPUs ``pid`` may run on."""
        return frozenset(os.sched_getaffinity(pid))

    def set(self, pid: int, cpus: frozenset[int]) -> None:
        """Let ``pid`` run on ``cpus`` only."""
        os.sched_setaffinity(pid, cpus)


class VethTopology:
    """Creates and checks one run's lab topology. Cleanup belongs to the tracker."""

    def __init__(
        self,
        run_id: str,
        tracker: ResourceTracker,
        procs: ProcessRunner,
        *,
        root: Path = Path("/"),
        python: str = sys.executable,
        affinity: Affinity | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """Bind to a run. ``root`` is where ``/proc`` is read, so tests can use a fake tree."""
        self.names = TopologyNames.for_run(run_id)
        self._tracker = tracker
        self._procs = procs
        self._root = root
        self._python = python
        self._affinity = affinity if affinity is not None else OsAffinity()
        self._sleep = sleep
        self._clock = clock
        self._foreign: set[str] = set()
        self._runs_at_pin: dict[int, int | None] = {}

    def create(self, dut_cpus: Iterable[int], xdp_object: Path, xdp_program: str) -> Topology:
        """Build the topology with the program on the DUT veth and its NAPI kthread pinned.

        ``xdp_program`` from ``xdp_object`` is attached natively to the DUT veth, and the veth's
        NAPI kthread may then run on ``dut_cpus`` only.

        Raises:
            InputError: ``dut_cpus`` is empty or names a CPU this process cannot use.
            HostEnvironmentError: a command failed, for example without root.
            BackendError: the NAPI kthread did not appear or could not be pinned.
        """
        cpus = self._usable_cpus(dut_cpus)
        n = self.names
        self._add_netns(n.gen_ns)
        self._add_netns(n.dut_ns)
        self._add_veth()
        self._ip("-n", n.gen_ns, "addr", "add", f"{GEN_ADDR}/{PREFIX_LEN}", "dev", n.gen_if)
        self._ip("-n", n.dut_ns, "addr", "add", f"{DUT_ADDR}/{PREFIX_LEN}", "dev", n.dut_if)
        for ns, dev in (
            (n.gen_ns, "lo"),
            (n.dut_ns, "lo"),
            (n.gen_ns, n.gen_if),
            (n.dut_ns, n.dut_if),
        ):
            self._ip("-n", ns, "link", "set", "dev", dev, "up")
        gen_mac = self._mac(n.gen_ns, n.gen_if)
        dut_mac = self._mac(n.dut_ns, n.dut_if)
        self._attach(xdp_object, xdp_program)
        self._enable_threaded_napi()
        pids = self._wait_for_napi_threads()
        for pid in pids:
            self._pin(pid, cpus)
        topology = Topology(n, gen_mac, dut_mac, pids, cpus)
        self.check_cpus(topology)
        logger.debug("lab topology up: %s, NAPI kthreads %s on CPUs %s", n, pids, sorted(cpus))
        return topology

    def check_cpus(self, topology: Topology) -> None:
        """Confirm each NAPI kthread may run on the DUT's CPUs only, and last ran on one of them.

        The last CPU counts only once the kthread has run since it was pinned: before that it still
        names the CPU the kthread started on.

        Raises:
            BackendError: a kthread is gone, moved, or ran elsewhere: the DUT's numbers would
                include the generator's CPU (FR-LAB-003).
        """
        for pid in topology.napi_pids:
            try:
                allowed = self._affinity.get(pid)
            except OSError as err:
                raise BackendError(
                    f"the NAPI kthread {pid} of {topology.names.dut_if} is gone: "
                    f"{err.strerror or err}"
                ) from err
            if allowed != topology.dut_cpus:
                raise BackendError(
                    f"the NAPI kthread {pid} of {topology.names.dut_if} may run on CPUs "
                    f"{_cpu_list(allowed)}, not only on the DUT's {_cpu_list(topology.dut_cpus)}",
                    hint="something on the host changed its affinity (irqbalance, tuned?)",
                )
            last = self._last_cpu(pid) if self._ran_since_pin(pid) else None
            if last is not None and last not in topology.dut_cpus:
                raise BackendError(
                    f"the NAPI kthread {pid} of {topology.names.dut_if} last ran on CPU {last}, "
                    f"outside the DUT's {_cpu_list(topology.dut_cpus)}"
                )

    # --- creation steps -------------------------------------------------------------------

    def _usable_cpus(self, dut_cpus: Iterable[int]) -> frozenset[int]:
        cpus = frozenset(dut_cpus)
        if not cpus:
            raise InputError("lab.dut_cpus is empty")
        usable = self._affinity.get(0)
        missing = cpus - usable
        if missing:
            raise InputError(
                f"lab.dut_cpus names CPU {_cpu_list(missing)}, which this process cannot use "
                f"(usable: {_cpu_list(usable)})"
            )
        return cpus

    def _add_netns(self, name: str) -> None:
        def remove() -> CleanupStatus:
            if name in self._foreign:
                return "already_gone"  # this run's namespace never appeared; that one is not ours
            return self._remove("netns", "delete", name)

        self._tracker.register(
            Resource("netns", name, remove, manual_hint=f"sudo ip netns delete {name}")
        )
        done = self._procs.run(("ip", "netns", "add", name), timeout=COMMAND_TIMEOUT_S)
        if done.returncode not in (0, None) and "File exists" in done.stderr:
            self._foreign.add(name)
            raise HostEnvironmentError(
                f"network namespace {name} already exists, and this run did not make it",
                hint="a crashed run may have left it: netbench cleanup --stale",
            )
        self._checked(done)

    def _add_veth(self) -> None:
        n = self.names
        self._tracker.register(
            Resource(
                "veth",
                n.gen_if,
                lambda: self._remove("-n", n.gen_ns, "link", "delete", n.gen_if),
                manual_hint=f"sudo ip -n {n.gen_ns} link delete {n.gen_if}",
            )
        )
        # Both ends are created inside their namespaces: they never appear on the host.
        self._ip(
            "link", "add", n.gen_if, "netns", n.gen_ns, "type", "veth",
            "peer", "name", n.dut_if, "netns", n.dut_ns,
        )  # fmt: skip

    def _attach(self, xdp_object: Path, xdp_program: str) -> None:
        """Native mode only (ADR-0013). It goes with the namespace, so it needs no resource."""
        n = self.names
        # Every iproute2 takes a section, only newer ones a program name.
        section = bpfobject.only_program_section(xdp_object, xdp_program)
        which = ("program", xdp_program) if section is None else ("section", section)
        done = self._procs.run(
            ("ip", "-n", n.dut_ns, "link", "set", "dev", n.dut_if, "xdpdrv",
             "object", str(xdp_object), *which),
            timeout=COMMAND_TIMEOUT_S,
        )  # fmt: skip
        if done.returncode not in (0, None):
            detail = short_and_printable(done.stderr.strip(), _MAX_ERROR) or "no message"
            raise BackendError(
                f"cannot attach {xdp_program} from {xdp_object.name} natively to {n.dut_if}: "
                f"{detail}",
                hint="program.name must be the name of the function in the object; iproute2 5.15 "
                "also needs it to be the only function in its section",
            )
        self._checked(done)

    def _mac(self, ns: str, dev: str) -> str:
        done = self._ip("-n", ns, "-j", "link", "show", "dev", dev)
        try:
            address = json.loads(done.stdout)[0]["address"]
        except (ValueError, LookupError, TypeError, RecursionError) as err:
            raise BackendError(
                f"cannot read the MAC address of {dev} from ip: "
                f"{short_and_printable(done.stdout, _MAX_ERROR)}"
            ) from err
        if not isinstance(address, str) or not _MAC.fullmatch(address):
            raise BackendError(f"ip gave {dev} the MAC address {short_and_printable(str(address))}")
        return address

    def _enable_threaded_napi(self) -> None:
        path = f"/sys/class/net/{self.names.dut_if}/threaded"
        self._nsfile("write", path, "1")
        value = self._nsfile("read", path).stdout.strip()
        if value != "1":
            raise BackendError(
                f"threaded NAPI did not turn on for {self.names.dut_if}: {path} reads "
                f"{short_and_printable(value)!r}",
                hint="the kernel needs threaded NAPI on veth (ADR-0013)",
            )

    def _wait_for_napi_threads(self) -> tuple[int, ...]:
        deadline = self._clock() + NAPI_WAIT_S
        while True:
            pids = self._napi_threads()
            if pids or self._clock() >= deadline:
                break
            self._sleep(_POLL_S)
        if not pids:
            raise BackendError(
                f"no NAPI kthread ({self.names.napi_comm}*) appeared for {self.names.dut_if} "
                f"within {NAPI_WAIT_S:g} s of turning on threaded NAPI"
            )
        return pids

    def _napi_threads(self) -> tuple[int, ...]:
        entries = list_dir("/proc", self._root)
        if isinstance(entries, Unavailable):
            raise HostEnvironmentError(f"cannot list processes: {entries.reason}")
        pids = []
        for entry in entries:
            if entry.isdecimal():
                comm = read_text(f"/proc/{entry}/comm", self._root)
                if not isinstance(comm, Unavailable) and comm.startswith(self.names.napi_comm):
                    pids.append(int(entry))
        return tuple(sorted(pids))

    def _pin(self, pid: int, cpus: frozenset[int]) -> None:
        self._runs_at_pin[pid] = self._runs(pid)
        try:
            self._affinity.set(pid, cpus)
        except OSError as err:
            raise BackendError(
                f"cannot pin the NAPI kthread {pid} of {self.names.dut_if} to CPUs "
                f"{_cpu_list(cpus)}: {err.strerror or err}"
            ) from err

    def _runs(self, pid: int) -> int | None:
        """How many times ``pid`` has run (``/proc/<pid>/schedstat``, third field), if readable."""
        schedstat = read_text(f"/proc/{pid}/schedstat", self._root)
        if isinstance(schedstat, Unavailable):
            return None
        try:
            return int(schedstat.split()[2])
        except (IndexError, ValueError):
            return None

    def _ran_since_pin(self, pid: int) -> bool:
        before, now = self._runs_at_pin.get(pid), self._runs(pid)
        return before is not None and now is not None and now > before

    def _last_cpu(self, pid: int) -> int | None:
        """Field 39 of ``/proc/<pid>/stat``, or None if it cannot be read."""
        stat = read_text(f"/proc/{pid}/stat", self._root)
        if isinstance(stat, Unavailable):
            return None
        fields = stat.rsplit(")", 1)[-1].split()  # comm may hold spaces and parentheses
        try:
            return int(fields[36])
        except (IndexError, ValueError):
            return None

    # --- commands -------------------------------------------------------------------------

    def _ip(self, *args: str) -> ProcResult:
        done = self._procs.run(("ip", *args), timeout=COMMAND_TIMEOUT_S)
        return self._checked(done)

    def _nsfile(self, *args: str) -> ProcResult:
        # -I: no user site, no cwd on the path. -B: root writes no __pycache__ into a checkout.
        argv = ("ip", "netns", "exec", self.names.dut_ns, self._python, "-I", "-B", "-m")
        done = self._procs.run((*argv, "netbench_ci.lab.nsfile", *args), timeout=COMMAND_TIMEOUT_S)
        return self._checked(done)

    @staticmethod
    def _checked(done: ProcResult) -> ProcResult:
        command = " ".join(done.args[:6])
        if done.timed_out:
            raise HostEnvironmentError(f"{command} timed out after {COMMAND_TIMEOUT_S:g} s")
        if done.returncode != 0:
            detail = short_and_printable(done.stderr.strip(), _MAX_ERROR) or "no message"
            raise HostEnvironmentError(
                f"{command} failed (exit code {done.returncode}): {detail}",
                hint="lab mode needs root (CAP_NET_ADMIN, CAP_SYS_ADMIN): sudo netbench run …",
            )
        return done

    def _remove(self, *args: str) -> CleanupStatus:
        done = self._procs.run(("ip", *args), timeout=COMMAND_TIMEOUT_S)
        if done.timed_out:
            raise OSError(f"timed out after {COMMAND_TIMEOUT_S:g} s")
        if done.returncode == 0:
            return "removed"
        if any(text in done.stderr for text in _ALREADY_GONE):
            return "already_gone"
        raise OSError(
            short_and_printable(done.stderr.strip(), _MAX_ERROR) or f"exit {done.returncode}"
        )


def _cpu_list(cpus: Iterable[int]) -> str:
    return ",".join(str(cpu) for cpu in sorted(cpus)) or "none"
