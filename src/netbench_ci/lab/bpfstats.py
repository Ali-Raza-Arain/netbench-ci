"""Turn BPF run-time stats on for a run, so that they can be turned off again even after a crash.

``kernel.bpf_stats_enabled`` carries no name, so nothing about the value 1 says who set it. A run
therefore leaves a marker file in ``/run/netbench`` while it has the stats on. Cleanup removes it.
Only a run killed with SIGKILL leaves one behind, and then ``netbench cleanup --stale`` knows that
the stats are NetBench's to turn off: it cleans up only what a run created. A reboot clears both:
``/run`` is a tmpfs.
"""

import re
from contextlib import suppress
from pathlib import Path

from netbench_ci.errors import HostEnvironmentError
from netbench_ci.fsread import Unavailable, list_dir, read_int
from netbench_ci.lab.counters import BPF_STATS_SYSCTL
from netbench_ci.resources import CleanupStatus, Resource, ResourceTracker

SYSCTL_NAME = "kernel.bpf_stats_enabled"
MARKER_DIR = "/run/netbench"
_MARKER = re.compile(r"bpf-stats-[0-9a-f]{8}")


def enable(run_id: str, tracker: ResourceTracker, root: Path = Path("/")) -> None:
    """Turn the stats on, and register turning them off. Leaves them alone if they are on already.

    Raises:
        HostEnvironmentError: the sysctl or the marker cannot be read or written.
    """
    old = read_int(BPF_STATS_SYSCTL, root)
    if isinstance(old, Unavailable):
        raise HostEnvironmentError(f"cannot turn on BPF run-time stats: {old.reason}")
    if old != 0:
        return  # not this run's to turn off

    marker = f"bpf-stats-{run_id[:8]}"
    tracker.register(
        Resource(
            "sysctl",
            SYSCTL_NAME,
            lambda: restore([marker], root),
            manual_hint=manual_hint([marker]),
        )
    )
    directory = _under(root, MARKER_DIR)
    try:
        directory.mkdir(mode=0o755, parents=True, exist_ok=True)
        (directory / marker).touch()  # before the sysctl: a kill in between leaves no trace unseen
    except OSError as err:
        raise HostEnvironmentError(
            f"cannot write {MARKER_DIR}/{marker}: {err.strerror or err}"
        ) from err
    try:
        _under(root, BPF_STATS_SYSCTL).write_text("1\n", encoding="ascii")
    except OSError as err:
        raise HostEnvironmentError(f"cannot set {SYSCTL_NAME}: {err.strerror or err}") from err


def markers(root: Path = Path("/")) -> list[str] | Unavailable:
    """The markers there are, by file name: each is a run that turned the stats on."""
    names = list_dir(MARKER_DIR, root)
    if isinstance(names, Unavailable):
        return names
    return [name for name in names if _MARKER.fullmatch(name)]


def restore(names: list[str], root: Path = Path("/")) -> CleanupStatus:
    """Turn the stats off, then remove the markers, so a failure leaves them for another try.

    Raises:
        OSError: the sysctl cannot be written, or a marker cannot be removed.
    """
    status: CleanupStatus = "already_gone"
    if read_int(BPF_STATS_SYSCTL, root) != 0:
        _under(root, BPF_STATS_SYSCTL).write_text("0\n", encoding="ascii")
        status = "restored"
    directory = _under(root, MARKER_DIR)
    for name in names:
        (directory / name).unlink(missing_ok=True)
    with suppress(OSError):  # another run's marker is in it, or it is gone
        directory.rmdir()
    return status


def manual_hint(names: list[str]) -> str:
    """The commands that do by hand what ``restore`` does."""
    files = " ".join(f"{MARKER_DIR}/{name}" for name in names)
    return f"sudo sysctl -w {SYSCTL_NAME}=0 && sudo rm -f {files}"


def _under(root: Path, path: str) -> Path:
    return root / path.lstrip("/")
