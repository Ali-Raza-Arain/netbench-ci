"""Read-only host diagnostics: a registry of checks aggregated into a doctor report.

Checks never change the host and never need root (FR-DIAG-003). A check returns a ``Finding``;
``run_checks`` decides whether it is required for the chosen backend, turns a failure of an
informational check into a warning, and computes the exit code (FR-DIAG-004, FR-DIAG-005).
"""

import logging
import platform
import re
import shutil
import sys
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Self

from netbench_ci import __version__, fsread, toolversions
from netbench_ci.exit_codes import ExitCode
from netbench_ci.fsread import Unavailable
from netbench_ci.procs import ProcessRunner, SubprocessRunner
from netbench_ci.results.models import CheckResult, DoctorReport, DoctorSummary, Status, ToolInfo

logger = logging.getLogger(__name__)

STATUSES: tuple[Status, ...] = ("ok", "warn", "fail", "skip")
ALL = "all"
"""``required_for`` value of a check that every backend needs."""
KNOWN_BACKENDS = ("bpf_test_run", "lab_veth")
"""Backends the check table knows (CLI_SPEC § 3.1), including planned ones. Which backends
``--backend`` accepts is decided by the adapter registry, not here."""


@dataclass(frozen=True, slots=True)
class CheckContext:
    """Everything a check may look at. Tests pass a fake one; nothing here changes the host."""

    system: str
    release: str
    machine: str
    python_version: tuple[int, int, int]
    which: Callable[[str], str | None]
    root: Path = Path("/")
    procs: ProcessRunner = field(default_factory=SubprocessRunner)

    @classmethod
    def from_host(cls) -> Self:
        """Describe the machine NetBench runs on."""
        major, minor, micro = sys.version_info[:3]
        return cls(
            system=platform.system(),
            release=platform.release(),
            machine=platform.machine(),
            python_version=(major, minor, micro),
            which=shutil.which,
        )


@dataclass(frozen=True, slots=True)
class Finding:
    """What one check found. Anything but ``ok`` needs a remediation (FR-DIAG-001)."""

    status: Status
    detail: str
    remediation: str | None = None


@dataclass(frozen=True, slots=True)
class Check:
    """A registered check. ``required_for`` holds backend names, or ``ALL``."""

    id: str
    title: str
    required_for: frozenset[str]
    run: Callable[[CheckContext], Finding]
    linux_only: bool = True


def run_checks(
    ctx: CheckContext,
    *,
    backend: str | None = None,
    strict: bool = False,
    checks: Sequence["Check"] | None = None,
) -> DoctorReport:
    """Run every check against ``ctx`` and build the report.

    A check is required when it is needed by every backend or by ``backend``. A failure of a
    check that is not required is reported as ``warn``. The exit code is 3 when any check
    fails, or, with ``strict``, when any check warns.
    """
    results = [evaluate(check, ctx, backend) for check in (CHECKS if checks is None else checks)]
    counts = Counter(result.status for result in results)
    failed = counts["fail"] > 0 or (strict and counts["warn"] > 0)
    return DoctorReport(
        tool=ToolInfo(version=__version__),
        backend=backend,
        strict=strict,
        checks=results,
        summary=DoctorSummary(**{status: counts[status] for status in STATUSES}),
        exit_code=int(ExitCode.ENVIRONMENT if failed else ExitCode.OK),
    )


def checks_for(backend: str, checks: Sequence[Check] | None = None) -> tuple[Check, ...]:
    """The checks that ``backend`` requires specifically (not the ones every backend needs)."""
    return tuple(c for c in (CHECKS if checks is None else checks) if backend in c.required_for)


def evaluate(check: Check, ctx: CheckContext, backend: str | None) -> CheckResult:
    """Run one check and decide its final status for ``backend`` (see ``run_checks``)."""
    required = ALL in check.required_for or backend in check.required_for
    if check.linux_only and ctx.system != "Linux":
        finding = Finding("skip", f"not checked on {ctx.system}", "run netbench doctor on Linux")
    else:
        try:
            finding = check.run(ctx)
        except Exception as err:
            logger.debug("check %s raised", check.id, exc_info=True)
            finding = Finding(
                "warn",
                f"check could not run ({type(err).__name__}: {err})",
                "this is a bug in NetBench CI; please report it",
            )
    status, detail = finding.status, finding.detail
    if status == "fail" and not required:
        status = "warn"
        if check.required_for:
            detail = f"{detail} (needed for: {', '.join(sorted(check.required_for))})"
    logger.debug("check %s: %s (%s)", check.id, status, detail)
    return CheckResult(
        id=check.id,
        title=check.title,
        status=status,
        required=required,
        detail=detail,
        remediation=finding.remediation if status != "ok" else None,
    )


# --- checks ------------------------------------------------------------------------------------

MIN_KERNEL = (5, 15)
HOST_PREP = "BENCHMARK_METHODOLOGY.md § 7"


def _cannot_read(what: str, unavailable: Unavailable) -> Finding:
    """An unreadable value is a warning with the reason, never a crash (FR-DIAG-002)."""
    return Finding(
        "warn",
        f"cannot read {what}: {unavailable.reason}",
        "check the file permissions; doctor itself never needs root",
    )


def _platform_linux(ctx: CheckContext) -> Finding:
    detail = f"{ctx.system} {ctx.release} {ctx.machine}"
    if ctx.system == "Linux":
        return Finding("ok", detail)
    return Finding(
        "fail",
        f"{detail}: XDP/eBPF needs Linux",
        "run NetBench CI on Linux (a VM is fine)",
    )


def _python_version(ctx: CheckContext) -> Finding:
    detail = ".".join(str(part) for part in ctx.python_version)
    if ctx.python_version >= (3, 11, 0):
        return Finding("ok", detail)
    return Finding("fail", f"{detail} is too old", "install Python 3.11 or newer")


def _kernel_version(ctx: CheckContext) -> Finding:
    release = fsread.read_text("proc/sys/kernel/osrelease", ctx.root)
    if isinstance(release, Unavailable):
        return _cannot_read("the kernel release", release)
    release = release.strip()
    match = re.match(r"(\d+)\.(\d+)", release)
    if not match:
        return Finding(
            "warn", f"cannot parse kernel release {release!r}", "report this kernel release"
        )
    if (int(match.group(1)), int(match.group(2))) < MIN_KERNEL:
        return Finding(
            "warn",
            f"{release} is older than 5.15 (untested)",
            "use kernel 5.15 or newer (COMPATIBILITY.md)",
        )
    return Finding("ok", release)


_CAP_NAMES = {
    fsread.CAP_BPF: "CAP_BPF",
    fsread.CAP_NET_ADMIN: "CAP_NET_ADMIN",
    fsread.CAP_PERFMON: "CAP_PERFMON",
}


def _has_bpf_capabilities(caps: int) -> bool:
    """All three, or CAP_SYS_ADMIN alone. Captured on a real kernel (ADAPTER_SPEC § 3)."""
    return bool(caps >> fsread.CAP_SYS_ADMIN & 1) or all(caps >> bit & 1 for bit in _CAP_NAMES)


def _privileges(ctx: CheckContext) -> Finding:
    caps = fsread.read_cap_eff(ctx.root)
    if isinstance(caps, Unavailable):
        return _cannot_read("the process capabilities", caps)
    uid = fsread.read_effective_uid(ctx.root)
    who = "root" if uid == 0 else "not root"

    def has(bit: int) -> bool:
        return bool(caps >> bit & 1)

    if _has_bpf_capabilities(caps):
        present = [name for bit, name in _CAP_NAMES.items() if has(bit)] or ["CAP_SYS_ADMIN"]
        return Finding("ok", f"{who} ({', '.join(present)})")
    missing = [name for bit, name in _CAP_NAMES.items() if not has(bit)]
    return Finding(
        "fail",
        f"missing {', '.join(missing)} ({who})",
        "run benchmarks with: sudo netbench run …   (doctor itself does not need root)",
    )


def _capabilities_cannot_pin(ctx: CheckContext) -> bool:
    """Whether a user with the capabilities still cannot pin: bpffs is usually mode 700."""
    caps = fsread.read_cap_eff(ctx.root)
    uid = fsread.read_effective_uid(ctx.root)
    if isinstance(caps, Unavailable) or uid == 0 or not _has_bpf_capabilities(caps):
        return False  # root can, and without the capabilities the privileges check says so
    return not fsread.is_writable("/sys/fs/bpf", ctx.root)


def _bpf_fs(ctx: CheckContext) -> Finding:
    mounts = fsread.read_mounts(ctx.root)
    if isinstance(mounts, Unavailable):
        return _cannot_read("the mount table", mounts)
    if any(m.target == "/sys/fs/bpf" and m.fstype == "bpf" for m in mounts):
        if _capabilities_cannot_pin(ctx):
            return Finding(
                "fail",
                "bpffs is mounted at /sys/fs/bpf, but this user cannot write there",
                "run benchmarks with: sudo netbench run …",
            )
        return Finding("ok", "bpffs mounted at /sys/fs/bpf")
    return Finding(
        "fail", "bpffs is not mounted at /sys/fs/bpf", "sudo mount -t bpf bpf /sys/fs/bpf"
    )


def _bpf_jit(ctx: CheckContext) -> Finding:
    value = fsread.read_int("proc/sys/net/core/bpf_jit_enable", ctx.root)
    if isinstance(value, Unavailable):
        return _cannot_read("bpf_jit_enable", value)
    if value == 1:
        return Finding("ok", "bpf_jit_enable=1")
    if value == 2:
        return Finding("ok", "bpf_jit_enable=2 (JIT on, with debug output)")
    return Finding(
        "fail",
        f"bpf_jit_enable={value}: programs would run in the interpreter",
        "sudo sysctl -w net.core.bpf_jit_enable=1",
    )


def _probe(ctx: CheckContext, argv: list[str]) -> str | None:
    return toolversions.probe(ctx.procs, argv)


def _version_unknown(path: str) -> Finding:
    return Finding(
        "warn",
        f"found at {path}, but version not detected",
        "check that the tool runs: try it with --version",
    )


def _tools_bpftool(ctx: CheckContext) -> Finding:
    path = ctx.which("bpftool")
    if not path:
        return Finding("fail", "bpftool not found on PATH", install_hint(ctx, "tools.bpftool"))
    output = _probe(ctx, ["bpftool", "-j", "version"])
    parsed = toolversions.parse_bpftool_version(output) if output is not None else None
    if parsed is None:
        return _version_unknown(path)
    version, libbpf = parsed
    libbpf_text = f" (libbpf {libbpf})" if libbpf else ""
    return Finding("ok", f"{version}{libbpf_text} at {path}")


def _tools_clang(ctx: CheckContext) -> Finding:
    path = ctx.which("clang")
    if not path:
        return Finding(
            "fail",
            "clang not found on PATH (needed only to build BPF programs)",
            install_hint(ctx, "tools.clang"),
        )
    output = _probe(ctx, ["clang", "--version"])
    version = toolversions.parse_clang_version(output) if output is not None else None
    return Finding("ok", f"{version} at {path}") if version else _version_unknown(path)


def _tools_ip(ctx: CheckContext) -> Finding:
    path = ctx.which("ip")
    if not path:
        return Finding("fail", "ip (iproute2) not found on PATH", install_hint(ctx, "tools.ip"))
    output = _probe(ctx, ["ip", "-V"])
    parsed = toolversions.parse_iproute2_version(output) if output is not None else None
    if parsed is None:
        return _version_unknown(path)
    version, libbpf = parsed
    libbpf_text = f" (libbpf {libbpf})" if libbpf else ""
    return Finding("ok", f"iproute2 {version}{libbpf_text} at {path}")


_XDP_TOOLS = ("xdp-loader", "xdp-bench", "xdp-trafficgen")


def _tools_xdp_tools(ctx: CheckContext) -> Finding:
    missing = [tool for tool in _XDP_TOOLS if not ctx.which(tool)]
    if missing:
        hint = install_hint(ctx, "tools.xdp_tools")
        return Finding("fail", f"missing: {', '.join(missing)}", hint)
    output = _probe(ctx, ["xdp-loader", "--version"])
    version = toolversions.parse_xdp_tools_version(output) if output is not None else None
    if version is None:
        return _version_unknown(str(ctx.which("xdp-loader")))
    return Finding("ok", f"{version} ({', '.join(_XDP_TOOLS)})")


def _tools_ethtool(ctx: CheckContext) -> Finding:
    path = ctx.which("ethtool")
    if path:
        return Finding("ok", path)
    return Finding("fail", "ethtool not found on PATH", install_hint(ctx, "tools.ethtool"))


def _cpu_governor(ctx: CheckContext) -> Finding:
    governors = fsread.read_governors(ctx.root)
    if isinstance(governors, Unavailable):
        if governors.kind == "missing":
            return Finding("skip", governors.reason, "nothing to set on this host")
        return _cannot_read("the CPU governors", governors)
    total = len(governors)
    others = Counter(g for g in governors.values() if g != "performance")
    if not others:
        return Finding("ok", f"performance on {total}/{total} CPUs")
    spread = ", ".join(f"{g} on {n}/{total} CPUs" for g, n in sorted(others.items()))
    return Finding(
        "warn",
        f"not performance: {spread}",
        f"results will be noisier; sudo cpupower frequency-set -g performance ({HOST_PREP})",
    )


def _cpu_boost(ctx: CheckContext) -> Finding:
    no_turbo = fsread.read_int("sys/devices/system/cpu/intel_pstate/no_turbo", ctx.root)
    if not isinstance(no_turbo, Unavailable):
        state = "off" if no_turbo == 1 else "on"
        return Finding("ok", f"turbo {state} (intel_pstate no_turbo={no_turbo})")
    boost = fsread.read_int("sys/devices/system/cpu/cpufreq/boost", ctx.root)
    if not isinstance(boost, Unavailable):
        state = "on" if boost == 1 else "off"
        return Finding("ok", f"boost {state} (cpufreq boost={boost})")
    if no_turbo.kind == "missing" and boost.kind == "missing":
        return Finding("skip", "boost state is not exposed on this host", "nothing to set")
    unreadable = no_turbo if no_turbo.kind != "missing" else boost
    return _cannot_read("the turbo/boost state", unreadable)


def _cpu_smt(ctx: CheckContext) -> Finding:
    active = fsread.read_int("sys/devices/system/cpu/smt/active", ctx.root)
    if isinstance(active, Unavailable):
        if active.kind == "missing":
            return Finding("skip", "SMT state is not exposed on this host", "nothing to set")
        return _cannot_read("the SMT state", active)
    return Finding("ok", "SMT active" if active == 1 else "SMT inactive")


def _host_virtualization(ctx: CheckContext) -> Finding:
    flags = fsread.read_cpuinfo_flags(ctx.root)
    if isinstance(flags, Unavailable):
        return _cannot_read("/proc/cpuinfo", flags)
    hypervisor = fsread.read_text("sys/hypervisor/type", ctx.root)
    vendor = fsread.read_text("sys/class/dmi/id/sys_vendor", ctx.root)
    product = fsread.read_text("sys/class/dmi/id/product_name", ctx.root)
    vendor_text = "" if isinstance(vendor, Unavailable) else vendor.strip()
    product_text = "" if isinstance(product, Unavailable) else product.strip()
    if product_text.startswith(vendor_text):
        vendor_text = ""  # e.g. vendor "ACME", product "ACME Server 1"
    machine = " ".join(part for part in (vendor_text, product_text) if part)
    machine_text = f" ({machine})" if machine else ""
    if "hypervisor" in flags or not isinstance(hypervisor, Unavailable):
        return Finding(
            "warn",
            f"virtual machine{machine_text}",
            f"VM results are noisier; use bare metal for gating ({HOST_PREP})",
        )
    return Finding("ok", f"no hypervisor detected{machine_text}")


def _bpf_stats(ctx: CheckContext) -> Finding:
    value = fsread.read_int("proc/sys/kernel/bpf_stats_enabled", ctx.root)
    if isinstance(value, Unavailable):
        if value.kind == "missing":
            return Finding("skip", "kernel.bpf_stats_enabled is not present", "nothing to set")
        return _cannot_read("bpf_stats_enabled", value)
    if value == 0:
        return Finding("ok", "disabled (bpf_stats_enabled=0)")
    return Finding("ok", f"enabled (bpf_stats_enabled={value}): adds overhead to every BPF program")


def _pktgen(ctx: CheckContext) -> Finding:
    """The generator of lab mode (ADR-0013). Only looks: a run loads the module itself."""
    if not isinstance(fsread.list_dir("sys/module/pktgen", ctx.root), Unavailable):
        return Finding("ok", "loaded")
    release = fsread.read_text("proc/sys/kernel/osrelease", ctx.root)
    if isinstance(release, Unavailable):
        return _cannot_read("the kernel release", release)
    modules = fsread.read_text(f"lib/modules/{release.strip()}/modules.dep", ctx.root)
    if isinstance(modules, Unavailable):
        return _cannot_read("the list of kernel modules", modules)
    if re.search(r"(?:^|/)pktgen\.ko[.a-z0-9]*:", modules, re.MULTILINE):
        return Finding("ok", "available; a lab run loads it, and unloads it afterwards")
    return Finding(
        "fail",
        f"this kernel ({release.strip()}) has no pktgen module",
        install_hint(ctx, "kernel.pktgen"),
    )


# --- install hints (FR-DIAG-007) ------------------------------------------------------------------

_TESTED_DISTROS = frozenset({"ubuntu"})
"""os-release IDs whose install commands were run for real. Others say "untested"."""
_INSTALLER = {
    "ubuntu": "sudo apt install",
    "debian": "sudo apt install",
    "fedora": "sudo dnf install",
}
_PACKAGES: dict[str, dict[str, tuple[str, ...]]] = {
    "tools.bpftool": {
        "ubuntu": ("linux-tools-common", "linux-tools-$(uname -r)"),
        "debian": ("bpftool",),
        "fedora": ("bpftool",),
    },
    "tools.clang": {
        "ubuntu": ("clang", "llvm", "libbpf-dev"),
        "debian": ("clang", "llvm", "libbpf-dev"),
        "fedora": ("clang", "llvm", "libbpf-devel"),
    },
    "tools.ip": {"ubuntu": ("iproute2",), "debian": ("iproute2",), "fedora": ("iproute",)},
    "tools.xdp_tools": {
        "ubuntu": ("xdp-tools",),
        "debian": ("xdp-tools",),
        "fedora": ("xdp-tools",),
    },
    "tools.ethtool": {"ubuntu": ("ethtool",), "debian": ("ethtool",), "fedora": ("ethtool",)},
    "kernel.pktgen": {"ubuntu": ("linux-modules-extra-$(uname -r)",)},
}
"""Packages that provide what a check found missing, per distribution family."""
_UBUNTU_BPFTOOL_PACKAGE = (26, 4)
"""The first Ubuntu LTS with ``bpftool`` in a package of its own. Before it, linux-tools has it."""
_BY_PACKAGE_MANAGER = "with your distribution's package manager"
_GENERIC = {
    "tools.bpftool": f"install bpftool {_BY_PACKAGE_MANAGER}",
    "tools.clang": f"install clang, llvm and the libbpf headers {_BY_PACKAGE_MANAGER}",
    "tools.ip": f"install iproute2 {_BY_PACKAGE_MANAGER}",
    "tools.xdp_tools": f"install xdp-tools {_BY_PACKAGE_MANAGER}",
    "tools.ethtool": f"install ethtool {_BY_PACKAGE_MANAGER}",
    "kernel.pktgen": "install the kernel's full set of modules (pktgen is often packaged apart)",
}


def distro_family(root: Path) -> str | None:
    """``ubuntu``, ``debian`` or ``fedora`` from os-release (``ID``, then ``ID_LIKE``), or None."""
    fields = _os_release(root)
    for name in (fields.get("ID", ""), *fields.get("ID_LIKE", "").split()):
        if name in _INSTALLER:
            return name
    return None


def _os_release(root: Path) -> dict[str, str]:
    text = fsread.read_text("etc/os-release", root)
    if isinstance(text, Unavailable):
        text = fsread.read_text("usr/lib/os-release", root)
    if isinstance(text, Unavailable):
        return {}
    fields = {}
    for line in text.splitlines():
        key, sep, value = line.partition("=")
        if sep:
            fields[key.strip()] = value.strip().strip("\"'").lower()
    return fields


def _packages(root: Path, check_id: str) -> tuple[str, ...]:
    """The packages for ``check_id`` on this host's distribution, or none when it is unknown."""
    fields = _os_release(root)
    if check_id == "tools.bpftool" and fields.get("ID") == "ubuntu":
        version = re.fullmatch(r"(\d{1,4})\.(\d{1,4})", fields.get("VERSION_ID", ""), re.ASCII)
        if version and (int(version[1]), int(version[2])) >= _UBUNTU_BPFTOOL_PACKAGE:
            return ("bpftool",)
    return _PACKAGES.get(check_id, {}).get(distro_family(root) or "", ())


def install_hint(ctx: CheckContext, check_id: str) -> str:
    """The remediation for a missing tool or module: an install command when the distro is known."""
    family = distro_family(ctx.root)
    command = _install(family, _packages(ctx.root, check_id))
    if family is None or command is None:
        return _GENERIC[check_id]
    distro = _os_release(ctx.root).get("ID", family)
    return command if distro in _TESTED_DISTROS else f"{command}  (untested on {distro})"


def install_command(
    report: DoctorReport, root: Path, checks: Sequence["Check"] | None = None
) -> str | None:
    """One command that installs every missing package the report's backend needs, or None.

    Only checks some backend needs count (with ``--backend``, only that backend's), and only when
    their remediation is the install hint: a tool that is present but whose version is unknown
    has nothing to install. Optional tools keep their own hint.
    """
    family = distro_family(root)
    if family is None:
        return None
    by_id = {check.id: check for check in (CHECKS if checks is None else checks)}
    packages: list[str] = []
    for result in report.checks:
        check = by_id.get(result.id)
        needed = result.required if report.backend else bool(check and check.required_for)
        own = _packages(root, result.id)
        hint = _install(family, own)
        if result.status == "ok" or not needed or hint is None:
            continue
        if result.remediation is not None and result.remediation.startswith(hint):
            packages += [package for package in own if package not in packages]
    return _install(family, tuple(packages))


def _install(family: str | None, packages: tuple[str, ...]) -> str | None:
    if family is None or not packages:
        return None
    return f"{_INSTALLER[family]} {' '.join(packages)}"


_BPF_BACKENDS = frozenset({"bpf_test_run", "lab_veth"})

CHECKS: tuple[Check, ...] = (
    Check("platform.linux", "Operating system is Linux", frozenset({ALL}), _platform_linux, False),
    Check("python.version", "Python 3.11 or newer", frozenset({ALL}), _python_version, False),
    Check("kernel.version", "Kernel 5.15 or newer", frozenset({ALL}), _kernel_version),
    Check("privileges.capabilities", "Privileges to load BPF", _BPF_BACKENDS, _privileges),
    Check("bpf.fs", "bpffs mounted", frozenset({"bpf_test_run"}), _bpf_fs),
    Check("bpf.jit", "BPF JIT enabled", _BPF_BACKENDS, _bpf_jit),
    Check("tools.bpftool", "bpftool installed", _BPF_BACKENDS, _tools_bpftool),
    Check("tools.clang", "clang installed (only to build programs)", frozenset(), _tools_clang),
    Check("tools.ip", "iproute2 installed", frozenset({"lab_veth"}), _tools_ip),
    Check("tools.xdp_tools", "xdp-tools installed", frozenset(), _tools_xdp_tools),
    Check("kernel.pktgen", "pktgen available", frozenset({"lab_veth"}), _pktgen),
    Check("tools.ethtool", "ethtool installed", frozenset(), _tools_ethtool),
    Check("cpu.governor", "CPU governor is performance", frozenset(), _cpu_governor),
    Check("cpu.boost", "Turbo/boost state", frozenset(), _cpu_boost),
    Check("cpu.smt", "SMT state", frozenset(), _cpu_smt),
    Check("host.virtualization", "Bare metal or VM", frozenset(), _host_virtualization),
    Check("bpf.stats", "BPF run-time stats", frozenset(), _bpf_stats),
)
"""Every check, in the order of the CLI_SPEC § 3.1 table."""


# --- text output ---------------------------------------------------------------------------------

_STATUS_COLORS = {"ok": "\033[32m", "warn": "\033[33m", "fail": "\033[31m", "skip": "\033[2m"}
_RESET = "\033[0m"


def render_text(report: DoctorReport, *, color: bool, install: str | None = None) -> str:
    """Human-readable report in the layout of CLI_SPEC § 3.1. Ends with a newline.

    ``install``: one command for everything missing (``install_command``), printed before the
    summary. Text only: the JSON report has each check's remediation.
    """
    title = f"NetBench CI {report.tool.version} — doctor"
    if report.backend:
        title += f" (backend: {report.backend})"
    width = max((len(check.id) for check in report.checks), default=0)
    lines = [title]
    for check in report.checks:
        status = f"{check.status:<5}"
        if color:
            status = f"{_STATUS_COLORS[check.status]}{status}{_RESET}"
        lines.append(f"  {status} {check.id:<{width}}  {check.detail}")
        if check.remediation:
            lines.append(f"        → {check.remediation}")
    if install:
        lines.append(f"Install what is missing: {install}")
    summary = ", ".join(f"{getattr(report.summary, s)} {s}" for s in STATUSES)
    footer = f"Summary: {summary} → exit {report.exit_code}"
    if report.strict:
        footer += " (--strict: warnings count as failures)"
    lines.append(footer)
    return "\n".join(lines) + "\n"
