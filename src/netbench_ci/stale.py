"""Find and remove what crashed runs left behind (FR-SAFE-008).

Only names exactly as a run creates them count: ``nb*`` would hit somebody's own ``nb-lab``
(it removes only what a run created). BPF run-time stats have no name, so a run's marker file counts
instead. Listing only reads directories. Only removal changes anything.
"""

import os
import re
import shutil
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from netbench_ci.errors import HostEnvironmentError, NetbenchError
from netbench_ci.fsread import Unavailable, list_dir, read_text
from netbench_ci.issues import printable, short_and_printable
from netbench_ci.lab import bpfstats
from netbench_ci.procs import ProcessRunner, SubprocessRunner
from netbench_ci.resources import CleanupOutcome, CleanupStatus, ResourceKind

_PIN_DIRS = "/sys/fs/bpf"
_NETNS_DIR = "/run/netns"
_INTERFACES = "/sys/class/net"
_PIN_DIR = re.compile(r"netbench-[0-9a-f]{8}")  # resources.run_prefix
_NETNS = re.compile(r"nb[0-9a-f]{6}[gd]")  # resources.short_prefix, ADAPTER_SPEC § 4
_VETH = re.compile(r"nb[0-9a-f]{6}[ab]")
_RUN_COMMANDS = {"run", "ab"}
_COMMAND_TIMEOUT_SECONDS = 30.0
_MAX_ERROR = 300
_ALREADY_GONE = ("No such file or directory", "Cannot find device")


@dataclass(frozen=True, slots=True)
class Host:
    """What this module needs from the machine, so tests can bring their own."""

    root: Path
    procs: ProcessRunner
    euid: int
    pid: int

    @classmethod
    def of_this_process(cls) -> "Host":
        """The real machine."""
        return cls(Path("/"), SubprocessRunner(), os.geteuid(), os.getpid())


@dataclass(frozen=True, slots=True)
class StaleResource:
    """Something with a name, or a marker, that only a run would give it."""

    kind: ResourceKind
    ident: str
    manual_hint: str


@dataclass(frozen=True, slots=True)
class Found:
    """What a look around found. ``unreadable`` says where it could not look."""

    resources: tuple[StaleResource, ...]
    unreadable: tuple[str, ...]
    running: tuple[int, ...]


def _is_a_run(argv: list[str]) -> bool:
    for index, arg in enumerate(argv):
        by_module = arg == "netbench_ci" and index > 0 and argv[index - 1] == "-m"
        if PurePosixPath(arg).name == "netbench" or by_module:
            return not _RUN_COMMANDS.isdisjoint(argv[index + 1 :])
    return False


def _runs_in_progress(host: Host) -> tuple[int, ...]:
    """Other ``netbench run`` or ``ab`` processes. A PID namespace or hidepid can hide one."""
    entries = list_dir("/proc", host.root)
    if isinstance(entries, Unavailable):
        return ()
    running = []
    for entry in entries:
        if entry.isdecimal() and int(entry) != host.pid:
            cmdline = read_text(f"/proc/{entry}/cmdline", host.root)
            if not isinstance(cmdline, Unavailable) and _is_a_run(cmdline.split("\0")):
                running.append(int(entry))
    return tuple(sorted(running))


def find_stale(host: Host) -> Found:
    """Look around. Changes nothing. A directory that does not exist holds nothing."""
    unreadable = []

    def readable(listed: list[str] | Unavailable) -> list[str]:
        if not isinstance(listed, Unavailable):
            return listed
        if listed.kind != "missing":
            unreadable.append(printable(listed.reason))
        return []

    def names_in(directory: str) -> list[str]:
        return readable(list_dir(directory, host.root))

    def is_real_dir(name: str) -> bool:
        path = host.root / _PIN_DIRS.lstrip("/") / name
        return path.is_dir() and not path.is_symlink()

    resources = [
        StaleResource("bpffs_pin_dir", f"{_PIN_DIRS}/{name}", f"sudo rm -rf {_PIN_DIRS}/{name}")
        for name in names_in(_PIN_DIRS)
        if _PIN_DIR.fullmatch(name) and is_real_dir(name)
    ]
    resources += [
        StaleResource("netns", name, f"sudo ip netns delete {name}")
        for name in names_in(_NETNS_DIR)
        if _NETNS.fullmatch(name)
    ]
    resources += [
        StaleResource("veth", name, f"sudo ip link delete {name}")
        for name in names_in(_INTERFACES)
        if _VETH.fullmatch(name)
    ]
    if markers := readable(bpfstats.markers(host.root)):
        hint = bpfstats.manual_hint(markers)
        resources.append(StaleResource("sysctl", bpfstats.SYSCTL_NAME, hint))
    return Found(tuple(resources), tuple(unreadable), _runs_in_progress(host))


def check_may_remove(found: Found, host: Host) -> None:
    """Refuse what must not happen, before anything is touched.

    Raises:
        HostEnvironmentError: exit 3: not root, or a run is in progress, so its resources would be
            pulled out from under it.
    """
    if not found.resources:
        return
    if host.euid != 0:
        raise HostEnvironmentError(
            "--yes needs root: removing these changes the host",
            hint="run: sudo netbench cleanup --stale --yes",
        )
    if found.running:
        pids = ", ".join(str(pid) for pid in found.running)
        raise HostEnvironmentError(
            f"a run is in progress (pid {pids}), so these may not be stale",
            hint="wait for it to end, or stop it, and run this again",
        )


def _remove_by_command(argv: tuple[str, ...], host: Host) -> CleanupStatus:
    done = host.procs.run(argv, timeout=_COMMAND_TIMEOUT_SECONDS)
    if done.timed_out:
        raise OSError(f"timed out after {_COMMAND_TIMEOUT_SECONDS:g} s")
    if done.returncode == 0:
        return "removed"
    if any(text in done.stderr for text in _ALREADY_GONE):
        return "already_gone"
    raise OSError(done.stderr.strip() or f"exit code {done.returncode}")


def _remove(resource: StaleResource, host: Host) -> CleanupStatus:
    if resource.kind == "netns":
        return _remove_by_command(("ip", "netns", "delete", resource.ident), host)
    if resource.kind == "veth":
        return _remove_by_command(("ip", "link", "delete", resource.ident), host)
    if resource.kind == "sysctl":
        markers = bpfstats.markers(host.root)
        return bpfstats.restore([] if isinstance(markers, Unavailable) else markers, host.root)
    try:
        shutil.rmtree(host.root / resource.ident.lstrip("/"))  # does not follow links
    except FileNotFoundError:
        return "already_gone"
    return "removed"


def remove_stale(found: Found, host: Host) -> list[CleanupOutcome]:
    """Remove each resource, in order. A failure is an outcome, and the rest still go."""
    outcomes = []
    for resource in found.resources:
        try:
            status = _remove(resource, host)
        except (OSError, NetbenchError) as err:
            text = short_and_printable(getattr(err, "strerror", None) or str(err), _MAX_ERROR)
            outcome = CleanupOutcome(
                resource.kind, resource.ident, "failed", text, resource.manual_hint
            )
        else:
            outcome = CleanupOutcome(resource.kind, resource.ident, status, None, None)
        outcomes.append(outcome)
    return outcomes


def render_found(found: Found, *, removing: bool) -> str:
    """What was found, ending in a newline."""
    if not found.resources:
        where = " in what could be read" if found.unreadable else ""
        return f"No stale resources found{where}.\n"
    lines = [f"Stale resources: {len(found.resources)}"]
    lines += [f"  {resource.kind:<14}{resource.ident}" for resource in found.resources]
    if found.running:
        pids = ", ".join(str(pid) for pid in found.running)
        lines.append(f"A run is in progress (pid {pids}), so these may be in use.")
    if not removing:
        lines.append("Nothing was removed. To remove them: sudo netbench cleanup --stale --yes")
    return "".join(f"{line}\n" for line in lines)


def render_outcomes(outcomes: list[CleanupOutcome]) -> str:
    """What removing did, one line each, ending in a newline."""
    words = {
        "removed": "removed",
        "restored": "restored",
        "already_gone": "already gone",
        "failed": "failed",
    }
    lines = []
    for outcome in outcomes:
        line = f"{words[outcome.status]:<8} {outcome.id}"
        lines.append(f"{line}: {outcome.error}" if outcome.error else line)
    return "".join(f"{line}\n" for line in lines)
