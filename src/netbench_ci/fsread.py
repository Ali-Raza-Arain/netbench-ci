"""Read-only readers for ``/proc`` and ``/sys``.

Every reader takes ``root`` (default ``/``) so tests can point it at a fake tree under
``tests/fixtures/fs/``. A reader never raises for a missing or unreadable file and never guesses:
it returns ``Unavailable`` with a kind and a reason (FR-DIAG-002). Reasons name the logical path
(``/proc/...``), not the fake root, so they read the same on every machine.
"""

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

ROOT = Path("/")

CAP_NET_ADMIN = 12
CAP_SYS_ADMIN = 21
CAP_PERFMON = 38
CAP_BPF = 39

UnavailableKind = Literal["missing", "denied", "invalid", "error"]


@dataclass(frozen=True, slots=True)
class Unavailable:
    """Why a value could not be read.

    ``missing``: the file does not exist (often: the feature is absent). ``denied``: no
    permission. ``invalid``: the content could not be parsed. ``error``: any other I/O error.
    """

    kind: UnavailableKind
    reason: str


@dataclass(frozen=True, slots=True)
class Mount:
    """One line of ``/proc/mounts``."""

    source: str
    target: str
    fstype: str
    options: tuple[str, ...]


def _logical(path: str) -> str:
    return "/" + path.lstrip("/")


def read_text(path: str, root: Path = ROOT) -> str | Unavailable:
    """Read a whole file below ``root``. ``path`` may start with ``/``."""
    try:
        return (root / path.lstrip("/")).read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        return Unavailable("missing", f"not present: {_logical(path)}")
    except PermissionError:
        return Unavailable("denied", f"permission denied: {_logical(path)}")
    except OSError as err:
        return Unavailable("error", f"cannot read {_logical(path)}: {err.strerror or err}")


def list_dir(path: str, root: Path = ROOT) -> list[str] | Unavailable:
    """Sorted entry names of a directory below ``root``."""
    try:
        return sorted(entry.name for entry in (root / path.lstrip("/")).iterdir())
    except FileNotFoundError:
        return Unavailable("missing", f"not present: {_logical(path)}")
    except PermissionError:
        return Unavailable("denied", f"permission denied: {_logical(path)}")
    except OSError as err:
        return Unavailable("error", f"cannot list {_logical(path)}: {err.strerror or err}")


def is_writable(path: str, root: Path = ROOT) -> bool:
    """Whether this process, with its effective IDs, may create entries in a directory."""
    return os.access(root / path.lstrip("/"), os.W_OK | os.X_OK, effective_ids=True)


def read_int(path: str, root: Path = ROOT) -> int | Unavailable:
    """Read a file that holds one integer, such as a sysctl."""
    text = read_text(path, root)
    if isinstance(text, Unavailable):
        return text
    try:
        return int(text.strip())
    except ValueError:
        return Unavailable("invalid", f"not an integer in {_logical(path)}: {text.strip()!r}")


def parse_cpu_list(text: str) -> list[int]:
    """Parse a kernel CPU list such as ``0-3,8,10-11``.

    Raises:
        ValueError: the text is not a valid CPU list.
    """
    cpus: list[int] = []
    for part in text.strip().split(","):
        match = re.fullmatch(r"(\d+)(?:-(\d+))?", part)
        if not match:
            raise ValueError(f"not a CPU list: {text.strip()!r}")
        first = int(match.group(1))
        last = int(match.group(2)) if match.group(2) else first
        if last < first:
            raise ValueError(f"not a CPU list: {text.strip()!r}")
        cpus.extend(range(first, last + 1))
    return cpus


def format_cpu_list(cpus: list[int]) -> str:
    """Inverse of ``parse_cpu_list``: ``[0, 1, 2, 5]`` → ``"0-2,5"``."""
    ordered = sorted(set(cpus))
    parts: list[str] = []
    start = 0
    for i, cpu in enumerate(ordered):
        if i + 1 < len(ordered) and ordered[i + 1] == cpu + 1:
            continue
        first = ordered[start]
        parts.append(str(first) if first == cpu else f"{first}-{cpu}")
        start = i + 1
    return ",".join(parts)


def read_cpu_list(path: str, root: Path = ROOT) -> list[int] | Unavailable:
    """Read a file in kernel CPU-list format, such as ``/sys/devices/system/cpu/online``."""
    text = read_text(path, root)
    if isinstance(text, Unavailable):
        return text
    try:
        return parse_cpu_list(text)
    except ValueError as err:
        return Unavailable("invalid", f"{err} in {_logical(path)}")


def _status_field(name: str, root: Path) -> str | Unavailable:
    text = read_text("proc/self/status", root)
    if isinstance(text, Unavailable):
        return text
    for line in text.splitlines():
        key, _, value = line.partition(":")
        if key == name:
            return value.strip()
    return Unavailable("invalid", f"no {name} line in /proc/self/status")


def read_effective_uid(root: Path = ROOT) -> int | Unavailable:
    """Effective user ID of this process (second field of ``Uid:`` in ``/proc/self/status``)."""
    value = _status_field("Uid", root)
    if isinstance(value, Unavailable):
        return value
    fields = value.split()
    if len(fields) < 2 or not fields[1].isdigit():
        return Unavailable("invalid", f"unexpected Uid line: {value!r}")
    return int(fields[1])


def read_cap_eff(root: Path = ROOT) -> int | Unavailable:
    """Effective capability bit mask of this process (``CapEff:`` in ``/proc/self/status``)."""
    value = _status_field("CapEff", root)
    if isinstance(value, Unavailable):
        return value
    try:
        return int(value, 16)
    except ValueError:
        return Unavailable("invalid", f"unexpected CapEff value: {value!r}")


def _unescape_mount_field(field: str) -> str:
    return re.sub(r"\\([0-7]{3})", lambda match: chr(int(match.group(1), 8)), field)


def read_mounts(root: Path = ROOT) -> list[Mount] | Unavailable:
    r"""Parse ``/proc/mounts``. Octal escapes such as ``\040`` (space) are decoded."""
    text = read_text("proc/mounts", root)
    if isinstance(text, Unavailable):
        return text
    mounts = []
    for line in text.splitlines():
        fields = line.split()
        if len(fields) < 4:
            continue
        source, target, fstype, options = (_unescape_mount_field(f) for f in fields[:4])
        mounts.append(Mount(source, target, fstype, tuple(options.split(","))))
    return mounts


def read_governors(root: Path = ROOT) -> dict[int, str] | Unavailable:
    """Scaling governor (cpufreq) of every online CPU that has one.

    Returns ``Unavailable("missing", …)`` when no online CPU exposes cpufreq (common in VMs).
    """
    online = read_cpu_list("sys/devices/system/cpu/online", root)
    if isinstance(online, Unavailable):
        return online
    governors = {}
    for cpu in online:
        value = read_text(f"sys/devices/system/cpu/cpu{cpu}/cpufreq/scaling_governor", root)
        if isinstance(value, Unavailable):
            if value.kind == "missing":
                continue
            return value
        governors[cpu] = value.strip()
    if not governors:
        return Unavailable("missing", "cpufreq not present (common in VMs)")
    return governors


def read_cpuinfo_flags(root: Path = ROOT) -> set[str] | Unavailable:
    """All CPU feature flags listed in ``/proc/cpuinfo`` (x86 ``flags`` lines)."""
    text = read_text("proc/cpuinfo", root)
    if isinstance(text, Unavailable):
        return text
    flags: set[str] = set()
    for line in text.splitlines():
        key, _, value = line.partition(":")
        if key.strip() == "flags":
            flags.update(value.split())
    return flags
