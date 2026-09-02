"""Environment snapshot: how and where a run happened (RESULT_SCHEMA § 2.1).

Read-only. Every value comes from a real source. A value that cannot be collected is ``null``
with the reason in ``collection_errors`` (FR-ENV-002). Environment variables, credentials and the
process list are never read, and the hostname is recorded only on request (FR-ENV-003).
"""

import os
import platform
import shutil
import socket
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, NamedTuple, TypeVar

from netbench_ci import fsread, toolversions
from netbench_ci.fsread import Unavailable
from netbench_ci.procs import ProcessRunner, SubprocessRunner
from netbench_ci.results.models import (
    BpfInfo,
    CpuInfo,
    Environment,
    KernelInfo,
    MemoryInfo,
    NumaInfo,
    OsInfo,
    PythonInfo,
    ResultWarning,
    SecurityInfo,
    VolatileSnapshot,
)

T = TypeVar("T")

FREQ_CHANGE_LIMIT = 0.10
"""Relative change of ``cpu.freq_mhz`` between start and end that triggers a warning."""
LOAD_RISE_LIMIT = 1.0
"""Rise of the 1-minute load average between start and end that triggers a warning."""

_VM_VENDORS = {
    "QEMU": "qemu",
    "VMware, Inc.": "vmware",
    "innotek GmbH": "oracle",
    "Xen": "xen",
    "Amazon EC2": "amazon",
    "Google": "google",
    "Microsoft Corporation": "microsoft",
}


class Uname(NamedTuple):
    """The parts of ``os.uname()`` the snapshot records."""

    system: str
    release: str
    version: str
    machine: str


def _host_uname() -> Uname:
    u = os.uname()
    return Uname(u.sysname, u.release, u.version, u.machine)


def _host_affinity() -> set[int]:
    return os.sched_getaffinity(0)


@dataclass(frozen=True, slots=True)
class Sources:
    """Where the snapshot reads from. Tests replace any of these with fakes."""

    root: Path = fsread.ROOT
    procs: ProcessRunner = field(default_factory=SubprocessRunner)
    which: Callable[[str], str | None] = shutil.which
    uname: Callable[[], Uname] = _host_uname
    cpu_count: Callable[[], int | None] = os.cpu_count
    affinity: Callable[[], set[int]] = _host_affinity
    loadavg: Callable[[], tuple[float, float, float]] = os.getloadavg
    hostname: Callable[[], str] = socket.gethostname
    python_version: Callable[[], str] = platform.python_version
    python_implementation: Callable[[], str] = platform.python_implementation


class _Collector:
    """Turns ``Unavailable`` values into ``None`` plus a ``collection_errors`` entry."""

    def __init__(self, sources: Sources) -> None:
        self.src = sources
        self.errors: dict[str, str] = {}

    def keep(self, path: str, value: T | Unavailable) -> T | None:
        if isinstance(value, Unavailable):
            self.errors[path] = value.reason
            return None
        return value

    def fail(self, path: str, reason: str) -> None:
        self.errors[path] = reason

    def text(self, path: str, file: str) -> str | None:
        value = self.keep(path, fsread.read_text(file, self.src.root))
        return value.strip() if value is not None else None

    def integer(self, path: str, file: str) -> int | None:
        return self.keep(path, fsread.read_int(file, self.src.root))


def collect(
    sources: Sources | None = None,
    *,
    pinned_cpu: int | None = None,
    record_hostname: bool = False,
) -> Environment:
    """Take the start-of-run snapshot. ``pinned_cpu`` is the measurement CPU (``run.cpu``)."""
    c = _Collector(sources or Sources())
    uname = c.src.uname()
    return Environment(
        os=_os_info(c, uname),
        kernel=KernelInfo(
            release=uname.release,
            version=uname.version,
            cmdline=c.text("kernel.cmdline", "proc/cmdline"),
        ),
        arch=uname.machine,
        cpu=_cpu_info(c, pinned_cpu),
        numa=NumaInfo(nodes=c.text("numa.nodes", "sys/devices/system/node/online")),
        memory=MemoryInfo(total_bytes=_memory_total(c)),
        virtualization=_virtualization(c),
        bpf=BpfInfo(
            jit_enable=c.integer("bpf.jit_enable", "proc/sys/net/core/bpf_jit_enable"),
            jit_harden=c.integer("bpf.jit_harden", "proc/sys/net/core/bpf_jit_harden"),
            stats_enabled=c.integer("bpf.stats_enabled", "proc/sys/kernel/bpf_stats_enabled"),
            unprivileged_disabled=c.integer(
                "bpf.unprivileged_disabled", "proc/sys/kernel/unprivileged_bpf_disabled"
            ),
        ),
        security=SecurityInfo(mitigations=_mitigations(c)),
        load_avg=_load_avg(c, "load_avg"),
        tools=_tool_versions(c),
        python=PythonInfo(
            version=c.src.python_version(), implementation=c.src.python_implementation()
        ),
        hostname=c.src.hostname() if record_hostname else None,
        collection_errors=c.errors,
    )


def finish(
    env: Environment, sources: Sources | None = None, *, pinned_cpu: int | None = None
) -> Environment:
    """Add the end-of-run snapshot of the volatile fields (FR-ENV-004).

    Errors are recorded under ``end.``, for example ``end.cpu.freq_mhz``.
    """
    c = _Collector(sources or Sources())
    end = VolatileSnapshot(
        governors=_governors(c, "end.cpu.governors"),
        freq_mhz=_freq_mhz(c, "end.cpu.freq_mhz", pinned_cpu),
        load_avg=_load_avg(c, "end.load_avg"),
    )
    data = env.model_dump(by_alias=True)
    data["end"] = end.model_dump(by_alias=True)
    data["collection_errors"] = {**env.collection_errors, **c.errors}
    return Environment.model_validate(data)


def volatile_changes(env: Environment) -> list[ResultWarning]:
    """Warnings for volatile fields that changed between start and end (FR-ENV-004).

    The governor map must not change at all. The frequency may move up to 10 %, and the
    1-minute load average may rise by less than 1.0: smaller movements happen on every run.
    """
    if env.end is None:
        return []
    warnings = []
    start_gov, end_gov = env.cpu.governors, env.end.governors
    if start_gov is not None and end_gov is not None and start_gov != end_gov:
        warnings.append(
            ResultWarning(
                code="cpu_governor_changed",
                message=f"CPU governors changed during the run: {_governor_text(start_gov)} → "
                f"{_governor_text(end_gov)}",
            )
        )
    start_freq, end_freq = env.cpu.freq_mhz, env.end.freq_mhz
    if (
        start_freq
        and end_freq is not None
        and (abs(end_freq - start_freq) / start_freq > FREQ_CHANGE_LIMIT)
    ):
        warnings.append(
            ResultWarning(
                code="cpu_freq_changed",
                message=f"CPU frequency changed from {start_freq} MHz to {end_freq} MHz "
                "during the run (more than 10 %; thermal throttling?)",
            )
        )
    start_load, end_load = env.load_avg, env.end.load_avg
    if start_load and end_load and round(end_load[0] - start_load[0], 6) >= LOAD_RISE_LIMIT:
        warnings.append(
            ResultWarning(
                code="load_avg_increased",
                message=f"1-minute load average rose from {start_load[0]} to {end_load[0]} "
                "during the run (other work on the host?)",
            )
        )
    return warnings


def _governor_text(governors: dict[str, str]) -> str:
    return ", ".join(f"{governor} on {cpus}" for governor, cpus in governors.items())


# --- sections -----------------------------------------------------------------------------------


def _os_info(c: _Collector, uname: Uname) -> OsInfo:
    release = fsread.read_text("etc/os-release", c.src.root)
    if isinstance(release, Unavailable):
        release = fsread.read_text("usr/lib/os-release", c.src.root)
    fields: dict[str, str] = {}
    if isinstance(release, Unavailable):
        for name in ("distro_id", "distro_version", "pretty_name"):
            c.fail(f"os.{name}", release.reason)
    else:
        for line in release.splitlines():
            key, sep, value = line.partition("=")
            if sep:
                fields[key.strip()] = value.strip().strip("\"'")
    keys = {"distro_id": "ID", "distro_version": "VERSION_ID", "pretty_name": "PRETTY_NAME"}
    values: dict[str, str | None] = {}
    for name, key in keys.items():
        values[name] = fields.get(key)
        if values[name] is None and f"os.{name}" not in c.errors:
            c.fail(f"os.{name}", f"{key} is not set in os-release")
    return OsInfo(name=uname.system, **values)


def _cpu_info(c: _Collector, pinned_cpu: int | None) -> CpuInfo:
    count = c.src.cpu_count()
    if count is None:
        c.fail("cpu.logical_count", "os.cpu_count() could not determine the CPU count")
    smt = c.integer("cpu.smt_active", "sys/devices/system/cpu/smt/active")
    return CpuInfo(
        model=_cpu_model(c),
        logical_count=count,
        online=c.text("cpu.online", "sys/devices/system/cpu/online"),
        smt_active=None if smt is None else smt == 1,
        governors=_governors(c, "cpu.governors"),
        boost=_boost(c),
        freq_mhz=_freq_mhz(c, "cpu.freq_mhz", pinned_cpu),
        affinity=_affinity(c),
    )


def _cpu_model(c: _Collector) -> str | None:
    text = c.keep("cpu.model", fsread.read_text("proc/cpuinfo", c.src.root))
    if text is None:
        return None
    for key in ("model name", "CPU part"):  # x86, then arm64
        for line in text.splitlines():
            name, _, value = line.partition(":")
            if name.strip() == key:
                return value.strip()
    c.fail("cpu.model", "no 'model name' or 'CPU part' in /proc/cpuinfo")
    return None


def _governors(c: _Collector, path: str) -> dict[str, str] | None:
    governors = c.keep(path, fsread.read_governors(c.src.root))
    if governors is None:
        return None
    by_governor: dict[str, list[int]] = {}
    for cpu, governor in governors.items():
        by_governor.setdefault(governor, []).append(cpu)
    return {g: fsread.format_cpu_list(cpus) for g, cpus in sorted(by_governor.items())}


def _boost(c: _Collector) -> Literal["enabled", "disabled"] | None:
    root = c.src.root
    no_turbo = fsread.read_int("sys/devices/system/cpu/intel_pstate/no_turbo", root)
    if not isinstance(no_turbo, Unavailable):
        return "disabled" if no_turbo == 1 else "enabled"
    boost = fsread.read_int("sys/devices/system/cpu/cpufreq/boost", root)
    if not isinstance(boost, Unavailable):
        return "enabled" if boost == 1 else "disabled"
    if no_turbo.kind == "missing" and boost.kind == "missing":
        c.fail("cpu.boost", "boost state not exposed (no intel_pstate/no_turbo or cpufreq/boost)")
    else:
        c.fail("cpu.boost", (no_turbo if no_turbo.kind != "missing" else boost).reason)
    return None


def _freq_mhz(c: _Collector, path: str, pinned_cpu: int | None) -> int | None:
    if pinned_cpu is None:
        c.fail(path, "no pinned CPU (run.cpu is not set)")
        return None
    khz = c.integer(path, f"sys/devices/system/cpu/cpu{pinned_cpu}/cpufreq/scaling_cur_freq")
    return None if khz is None else round(khz / 1000)


def _affinity(c: _Collector) -> list[int] | None:
    try:
        return sorted(c.src.affinity())
    except OSError as err:
        c.fail("cpu.affinity", str(err))
        return None


def _memory_total(c: _Collector) -> int | None:
    text = c.keep("memory.total_bytes", fsread.read_text("proc/meminfo", c.src.root))
    if text is None:
        return None
    for line in text.splitlines():
        key, _, value = line.partition(":")
        parts = value.split()
        if key == "MemTotal" and parts and parts[0].isdigit():
            return int(parts[0]) * 1024  # /proc/meminfo reports kB (KiB)
    c.fail("memory.total_bytes", "no MemTotal line in /proc/meminfo")
    return None


def _virtualization(c: _Collector) -> str | None:
    root = c.src.root
    flags = c.keep("virtualization", fsread.read_cpuinfo_flags(root))
    if flags is None:
        return None
    hypervisor_type = fsread.read_text("sys/hypervisor/type", root)
    if "hypervisor" not in flags and isinstance(hypervisor_type, Unavailable):
        return "none"
    clocksource = fsread.read_text(
        "sys/devices/system/clocksource/clocksource0/current_clocksource", root
    )
    if not isinstance(clocksource, Unavailable) and clocksource.strip() == "kvm-clock":
        return "kvm"
    if not isinstance(hypervisor_type, Unavailable) and hypervisor_type.strip():
        return hypervisor_type.strip()
    vendor = fsread.read_text("sys/class/dmi/id/sys_vendor", root)
    if not isinstance(vendor, Unavailable):
        return _VM_VENDORS.get(vendor.strip(), "unknown")
    return "unknown"


def _mitigations(c: _Collector) -> dict[str, str] | None:
    directory = "sys/devices/system/cpu/vulnerabilities"
    names = c.keep("security.mitigations", fsread.list_dir(directory, c.src.root))
    if names is None:
        return None
    mitigations = {}
    for name in names:
        status = fsread.read_text(f"{directory}/{name}", c.src.root)
        if isinstance(status, Unavailable):
            c.fail(f"security.mitigations.{name}", status.reason)
            continue
        mitigations[name] = status.split(":", 1)[0].strip()
    return mitigations


def _load_avg(c: _Collector, path: str) -> list[float] | None:
    try:
        return list(c.src.loadavg())
    except OSError as err:
        c.fail(path, str(err))
        return None


def _tool_versions(c: _Collector) -> dict[str, str | None]:
    tools: dict[str, str | None] = {}

    def probe(tool: str, argv: list[str]) -> str | None:
        if not c.src.which(argv[0]):
            c.fail(f"tools.{tool}", f"{argv[0]} not found on PATH")
            return None
        output = toolversions.probe(c.src.procs, argv)
        if output is None:
            c.fail(f"tools.{tool}", f"`{' '.join(argv)}` failed")
        return output

    bpftool = probe("bpftool", ["bpftool", "-j", "version"])
    parsed = toolversions.parse_bpftool_version(bpftool) if bpftool is not None else None
    tools["bpftool"], tools["libbpf"] = parsed if parsed else (None, None)
    if bpftool is not None and parsed is None:
        c.fail("tools.bpftool", "no version in `bpftool -j version` output")
    if tools["libbpf"] is None:
        c.fail("tools.libbpf", c.errors.get("tools.bpftool", "bpftool reported no libbpf version"))

    clang = probe("clang", ["clang", "--version"])
    tools["clang"] = toolversions.parse_clang_version(clang) if clang is not None else None
    if clang is not None and tools["clang"] is None:
        c.fail("tools.clang", "no version in `clang --version` output")

    ip = probe("iproute2", ["ip", "-V"])
    parsed_ip = toolversions.parse_iproute2_version(ip) if ip is not None else None
    tools["iproute2"] = parsed_ip[0] if parsed_ip else None
    if ip is not None and parsed_ip is None:
        c.fail("tools.iproute2", "no version in `ip -V` output")

    xdp = probe("xdp_tools", ["xdp-loader", "--version"])
    tools["xdp_tools"] = toolversions.parse_xdp_tools_version(xdp) if xdp is not None else None
    if xdp is not None and tools["xdp_tools"] is None:
        c.fail("tools.xdp_tools", "no version in `xdp-loader --version` output")
    return tools
