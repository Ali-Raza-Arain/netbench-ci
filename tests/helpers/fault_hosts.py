"""Simulated hosts that remember what a run did to them, and faults to inject into a run (T6.1).

``FakeRunner`` answers a command; it does not know that ``ip netns add`` leaves a namespace behind.
These hosts do, so a test can ask after any fault what is left and whether the result admits it.
Each host also starts with things that belong to somebody else. What the commands print comes from
captured output where the run reads it.
"""

import json
import os
import re
import shutil
import signal
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from helpers.run_host import FS
from helpers.tool_output import TOOL_OUTPUT
from netbench_ci.errors import HostEnvironmentError
from netbench_ci.procs import ProcResult, check_command

MICRO_NS = 23
NAPI_NS = 900
PROG_NS = 20
_PKTGEN = TOOL_OUTPUT / "pktgen" / "6.8.0"
_SENT = 191_491
_STARTED_US, _STOPPED_US = 60379832168, 60380789613
_DUT_MAC = "5a:74:a0:aa:ee:97"


@dataclass
class Reply:
    """What a command printed and how it ended."""

    returncode: int = 0
    stdout: str = ""
    stderr: str = ""


class SimulatedHost:
    """A ``ProcessRunner`` over a fake root whose commands really change that root's state."""

    def __init__(self, root: Path) -> None:
        # Only what the privilege check reads: the environment snapshot has a root of its own.
        status = Path("proc/self/status")
        (root / status).parent.mkdir(parents=True)
        shutil.copy(FS / "ubuntu2404-root" / status, root / status)
        self.root = root
        self.now_ns = 10**9
        self.calls: list[tuple[tuple[str, ...], float]] = []
        self.fault: Fault | None = None
        self.working = False
        """True while a command runs: what it writes is not the run's own file access."""

    def run(self, args: Sequence[str], *, timeout: float, cwd: Path | None = None) -> ProcResult:
        argv = check_command(args, timeout)
        index = len(self.calls)
        self.calls.append((argv, timeout))
        self.now_ns += 1_000_000

        def do() -> Reply:
            self.working = True
            try:
                return self.command(argv)
            finally:
                self.working = False

        fault = self.fault
        if fault is None or not fault.hits(index):
            reply = do()
            return ProcResult(argv, reply.returncode, reply.stdout, reply.stderr, 0.01, False)
        return fault.inject(argv, timeout, do, self)

    def command(self, argv: tuple[str, ...]) -> Reply:
        """Do what ``argv`` does. Raises ``LookupError`` for a command nobody expected."""
        raise NotImplementedError

    def leftovers(self) -> set[str]:
        """What this run made and that is still there, by resource ident."""
        raise NotImplementedError

    def foreign_intact(self) -> bool:
        """Whether what belongs to somebody else is as it was."""
        raise NotImplementedError


class MicroHost(SimulatedHost):
    """``bpftool`` and bpffs."""

    def __init__(self, root: Path) -> None:
        super().__init__(root)
        self.bpffs = root / "sys/fs/bpf"
        self.bpffs.mkdir(parents=True)
        self.foreign = self.bpffs / "netbench-ffffffff" / "xdp_other"
        self.foreign.parent.mkdir()
        self.foreign.write_text("pin")

    def command(self, argv: tuple[str, ...]) -> Reply:
        if argv[:3] == ("bpftool", "prog", "loadall"):
            (self.root / argv[4].lstrip("/") / "xdp_parse_drop").write_text("pin")
            return Reply()
        if argv[:4] == ("bpftool", "-j", "prog", "run"):
            if not (self.root / argv[5].lstrip("/")).exists():
                return Reply(255, '{"error":"bpf obj get: No such file or directory"}')
            return Reply(stdout=json.dumps({"retval": 1, "duration": MICRO_NS}))
        raise LookupError(argv)

    def leftovers(self) -> set[str]:
        ours = [path for path in self.bpffs.iterdir() if path != self.foreign.parent]
        return {f"/sys/fs/bpf/{path.name}" for path in ours}

    def foreign_intact(self) -> bool:
        return self.foreign.exists()


class SimulatedAffinity:
    """``lab.topology.Affinity`` of the host's tasks; pid 0 is NetBench."""

    def __init__(self) -> None:
        self.cpus: dict[int, frozenset[int]] = {0: frozenset({0, 1, 2, 3})}

    def get(self, pid: int) -> frozenset[int]:
        if pid not in self.cpus:
            raise ProcessLookupError(3, "No such process")
        return self.cpus[pid]

    def set(self, pid: int, cpus: frozenset[int]) -> None:
        self.get(pid)
        self.cpus[pid] = cpus


class LabHost(SimulatedHost):
    """``ip``, ``modprobe``, ``bpftool prog show`` and ``lab.nsfile``, with their state."""

    FOREIGN_NS = "nbffffffg"

    def __init__(self, root: Path) -> None:
        super().__init__(root)
        self.namespaces = {self.FOREIGN_NS}
        self.veth: str | None = None
        self.module = root / "sys/module/pktgen"
        self.module.parent.mkdir(parents=True, exist_ok=True)
        self.sysctl = root / "proc/sys/kernel/bpf_stats_enabled"
        self.sysctl.parent.mkdir(parents=True, exist_ok=True)
        self.sysctl.write_text("0\n")
        self.packets = 0
        self.kthread: int | None = None
        self.next_pid = 4242
        self.added = False
        self.device = (_PKTGEN / "device.configured.txt").read_text()
        self.affinity = SimulatedAffinity()

    # --- commands ---

    def command(self, argv: tuple[str, ...]) -> Reply:
        if argv == ("modprobe", "pktgen"):
            self.module.mkdir(exist_ok=True)
            return Reply()
        if argv == ("modprobe", "-r", "pktgen"):
            if len(self.namespaces) > 1:
                return Reply(1, stderr="modprobe: FATAL: Module pktgen is in use.")
            self.module.rmdir()
            return Reply()
        if argv[0] == "bpftool":
            stats = {"run_cnt": self.packets, "run_time_ns": self.packets * PROG_NS}
            return Reply(stdout=json.dumps({"id": 535, **(stats if self.packets else {})}))
        if argv[:3] == ("ip", "netns", "exec"):
            if argv[3] not in self.namespaces:
                return Reply(1, stderr=f'Cannot open network namespace "{argv[3]}"')
            return self._nsfile(argv[argv.index("netbench_ci.lab.nsfile") + 1 :])
        if argv[0] == "ip":
            return self._ip(argv[1:])
        raise LookupError(argv)

    def _ip(self, args: tuple[str, ...]) -> Reply:
        gone = Reply(1, stderr="Cannot find device")
        if args[:2] == ("netns", "add"):
            if args[2] in self.namespaces:
                return Reply(1, stderr="Cannot create namespace file: File exists")
            self.namespaces.add(args[2])
            return Reply()
        if args[:2] == ("netns", "delete"):
            if args[2] not in self.namespaces:
                return Reply(1, stderr="Cannot remove namespace file: No such file or directory")
            self.namespaces.remove(args[2])
            self._drop_veth()
            return Reply()
        if args[:2] == ("link", "add"):
            self.veth = args[2]
            return Reply()
        if args[0] == "-n":
            if args[1] not in self.namespaces:
                return Reply(1, stderr=f'Cannot open network namespace "{args[1]}": No such file')
            rest = args[2:]
            if rest[:2] == ("link", "delete"):
                if self.veth is None:
                    return gone
                self._drop_veth()
                return Reply()
            if rest[0] == "-j":
                return gone if self.veth is None else Reply(stdout=self._link(rest[-1]))
            if rest[0] in ("addr", "link"):
                return Reply()
        raise LookupError(args)

    def _link(self, dev: str) -> str:
        counts = {"packets": self.packets, "dropped": 0}
        link = {"ifname": dev, "address": _DUT_MAC, "stats64": {"rx": counts, "tx": counts}}
        return json.dumps([{**link, "xdp": {"prog": {"id": 535}}}])

    def _drop_veth(self) -> None:
        self.veth = None
        self.packets = 0
        self.added = False
        if self.kthread is not None:
            shutil.rmtree(self.root / f"proc/{self.kthread}")
            del self.affinity.cpus[self.kthread]
            self.kthread = None

    def _nsfile(self, args: tuple[str, ...]) -> Reply:
        if args[0] == "traffic":
            self.now_ns += 1_200_000_000
            self.packets += _SENT
            self._show_kthread()
            self.device = self._after_traffic()
            return Reply()
        path = args[1]
        if args[0] == "write":
            if path.endswith("/threaded") and self.kthread is None:
                self.kthread, self.next_pid = self.next_pid, self.next_pid + 1
                self.affinity.cpus[self.kthread] = self.affinity.cpus[0]
                self._show_kthread()
            if args[2].startswith("add_device"):
                self.added = True
            return Reply()
        if path.endswith("/threaded"):
            return Reply(stdout="1\n")
        if "/kpktgend_" in path:
            ours = str(self.veth) if self.added else ""
            return Reply(stdout=f"Running: \nStopped: {ours} \nResult: OK\n")
        return Reply(stdout=self.device)

    def _show_kthread(self) -> None:
        assert self.kthread is not None
        assert self.veth is not None
        task = self.root / f"proc/{self.kthread}"
        task.mkdir(exist_ok=True)
        (task / "comm").write_text(f"napi/{self.veth[:-1]}b-8213\n")
        tail = " ".join(["S", *["0"] * 35, "2", *["0"] * 13])
        (task / "stat").write_text(f"{self.kthread} (napi) {tail}\n")
        (task / "schedstat").write_text(f"{1000 + self.packets * NAPI_NS} 0 {5 + self.packets}\n")

    def _after_traffic(self) -> str:
        """The captured device, with times that move on: a result is never read twice."""
        offset = self.now_ns // 1000
        text = (_PKTGEN / "device.fixed-rate.txt").read_text()
        for moment in (_STARTED_US, _STOPPED_US):
            text = text.replace(str(moment), str(moment + offset))
        return text

    def leftovers(self) -> set[str]:
        found = self.namespaces - {self.FOREIGN_NS}
        if self.veth is not None:
            found |= {self.veth}
        if self.module.exists():
            found |= {"pktgen"}
        if self.sysctl.read_text() != "0\n" or list(self.root.glob("run/netbench/*")):
            found |= {"kernel.bpf_stats_enabled"}
        return found

    def foreign_intact(self) -> bool:
        return self.FOREIGN_NS in self.namespaces


# --- faults ------------------------------------------------------------------------------------


Do = Callable[[], Reply]
Injector = Callable[[tuple[str, ...], float, Do, SimulatedHost], ProcResult]


def _timed_out(argv: tuple[str, ...], timeout: float, host: SimulatedHost) -> ProcResult:
    host.now_ns += int(timeout * 1e9)
    return ProcResult(argv, None, "", "", timeout, True)


def _hangs(argv: tuple[str, ...], timeout: float, do: Do, host: SimulatedHost) -> ProcResult:
    return _timed_out(argv, timeout, host)


def _hangs_when_done(
    argv: tuple[str, ...], timeout: float, do: Do, host: SimulatedHost
) -> ProcResult:
    do()
    return _timed_out(argv, timeout, host)


def _fails(argv: tuple[str, ...], timeout: float, do: Do, host: SimulatedHost) -> ProcResult:
    return ProcResult(argv, 1, "", "injected failure", 0.01, False)


def _is_killed(argv: tuple[str, ...], timeout: float, do: Do, host: SimulatedHost) -> ProcResult:
    do()
    return ProcResult(argv, -9, "", "", 0.01, False)


def _is_missing(argv: tuple[str, ...], timeout: float, do: Do, host: SimulatedHost) -> ProcResult:
    raise HostEnvironmentError(f"cannot run {argv[0]}: No such file or directory")


def _prints(text: str) -> Injector:
    def inject(argv: tuple[str, ...], timeout: float, do: Do, host: SimulatedHost) -> ProcResult:
        reply = do()
        return ProcResult(argv, reply.returncode, text, reply.stderr, 0.01, False)

    return inject


def _interrupted(*, done: bool) -> Injector:
    """A real SIGINT, before or after the command's work. It replies only if nothing was raised."""

    def inject(argv: tuple[str, ...], timeout: float, do: Do, host: SimulatedHost) -> ProcResult:
        reply = do() if done else None
        os.kill(os.getpid(), signal.SIGINT)
        reply = reply or do()
        return ProcResult(argv, reply.returncode, reply.stdout, reply.stderr, 0.01, False)

    return inject


BREAKING: dict[str, Injector] = {
    "hangs": _hangs,
    "hangs after its work": _hangs_when_done,
    "fails": _fails,
    "is killed after its work": _is_killed,
    "is missing": _is_missing,
}
"""The command did not end well, so the run may never use it as if it had."""

GARBLING: dict[str, Injector] = {
    "prints nothing": _prints(""),
    "prints text": _prints("\x1b[31mnot what you expect\x00\ufffd"),
    "prints an empty object": _prints("{}"),
    "prints a list of null": _prints("[null]"),
    "prints endless nesting": _prints("[" * 200_000),
    "prints a huge number": _prints('{"retval": 1, "duration": ' + "9" * 5000 + "}"),
}
"""The command worked, but printed what nobody expects. Harmless where nobody reads it."""

INTERRUPTING: dict[str, Injector] = {
    "is interrupted": _interrupted(done=False),
    "is interrupted after its work": _interrupted(done=True),
}


@dataclass(frozen=True)
class Fault:
    """``inject`` replaces command number ``at``, and all later ones too if ``lasting``."""

    at: int
    inject: Injector
    lasting: bool = False

    def hits(self, index: int) -> bool:
        return index == self.at or (self.lasting and index > self.at)


@dataclass
class FileFaults:
    """Makes the run's own file changes fail: number ``at``, or none, which only counts them."""

    host: SimulatedHost
    at: int | None = None
    lasting: bool = False
    seen: list[str] = field(default_factory=list)

    METHODS = ("mkdir", "write_text", "write_bytes", "touch", "unlink", "rmdir", "iterdir")

    @contextmanager
    def active(self, monkeypatch: Any) -> Iterator[None]:
        with monkeypatch.context() as patch:
            for name in self.METHODS:
                patch.setattr(Path, name, self._wrapped(name, getattr(Path, name)))
            yield

    def _wrapped(self, name: str, real: Callable[..., Any]) -> Callable[..., Any]:
        def call(path: Path, *args: Any, **kwargs: Any) -> Any:
            if self.host.working:
                return real(path, *args, **kwargs)
            index = len(self.seen)
            self.seen.append(f"{name} {re.sub('.*/(?=[^/]+/[^/]+$)', '', str(path))}")
            if self.at is not None and (index == self.at or (self.lasting and index > self.at)):
                raise OSError(28, "No space left on device", str(path))
            return real(path, *args, **kwargs)

        return call
