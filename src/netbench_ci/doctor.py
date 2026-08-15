"""Read-only host diagnostics: a registry of checks aggregated into a doctor report.

Checks never change the host and never need root (FR-DIAG-003). A check returns a ``Finding``;
``run_checks`` decides whether it is required for the chosen backend, turns a failure of an
informational check into a warning, and computes the exit code (FR-DIAG-004, FR-DIAG-005).
"""

import logging
import platform
import shutil
import sys
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, model_validator

from netbench_ci import __version__
from netbench_ci.exit_codes import ExitCode
from netbench_ci.procs import ProcessRunner, SubprocessRunner

logger = logging.getLogger(__name__)

Status = Literal["ok", "warn", "fail", "skip"]
STATUSES: tuple[Status, ...] = ("ok", "warn", "fail", "skip")
ALL = "all"
"""``required_for`` value of a check that every backend needs."""
KNOWN_BACKENDS = ("bpf_test_run", "lab_veth")
"""Backends ``--backend`` accepts. T1.4 replaces this with the adapter registry."""
SCHEMA_VERSION = "1.0"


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


class CheckResult(BaseModel):
    """One line of the doctor report."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str
    title: str
    status: Status
    required: bool
    detail: str
    remediation: str | None

    @model_validator(mode="after")
    def _remediation_unless_ok(self) -> Self:
        if self.status != "ok" and not self.remediation:
            raise ValueError(f"check {self.id}: status {self.status} needs a remediation")
        return self


class ToolInfo(BaseModel):
    """The program that wrote a document."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: Literal["netbench-ci"] = "netbench-ci"
    version: str


class Summary(BaseModel):
    """How many checks ended in each status."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    ok: int
    warn: int
    fail: int
    skip: int


class DoctorReport(BaseModel):
    """``netbench doctor --json`` (RESULT_SCHEMA § Doctor report)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: Literal["netbench.doctor"] = "netbench.doctor"
    schema_version: str = SCHEMA_VERSION
    tool: ToolInfo
    backend: str | None
    strict: bool
    checks: tuple[CheckResult, ...]
    summary: Summary
    exit_code: int

    def to_json(self) -> str:
        """Serialize in model field order with 2-space indentation (RESULT_SCHEMA § 1)."""
        return self.model_dump_json(indent=2)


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
    results = tuple(
        _run_one(check, ctx, backend) for check in (CHECKS if checks is None else checks)
    )
    counts = Counter(result.status for result in results)
    failed = counts["fail"] > 0 or (strict and counts["warn"] > 0)
    return DoctorReport(
        tool=ToolInfo(version=__version__),
        backend=backend,
        strict=strict,
        checks=results,
        summary=Summary(**{status: counts[status] for status in STATUSES}),
        exit_code=int(ExitCode.ENVIRONMENT if failed else ExitCode.OK),
    )


def _run_one(check: Check, ctx: CheckContext, backend: str | None) -> CheckResult:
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


def _tool_present(name: str, remediation: str, note: str = "") -> Callable[[CheckContext], Finding]:
    def check(ctx: CheckContext) -> Finding:
        path = ctx.which(name)
        if path:
            return Finding("ok", path)
        return Finding("fail", f"{name} not found on PATH{note}", remediation)

    return check


CHECKS: tuple[Check, ...] = (
    Check(
        "platform.linux",
        "Operating system is Linux",
        frozenset({ALL}),
        _platform_linux,
        linux_only=False,
    ),
    Check(
        "python.version",
        "Python 3.11 or newer",
        frozenset({ALL}),
        _python_version,
        linux_only=False,
    ),
    Check(
        "tools.bpftool",
        "bpftool is installed",
        frozenset({"bpf_test_run", "lab_veth"}),
        _tool_present(
            "bpftool",
            "sudo apt install linux-tools-common linux-tools-$(uname -r)  (or: sudo apt install "
            "bpftool)",
        ),
    ),
    Check(
        "tools.clang",
        "clang is installed (only to build BPF programs)",
        frozenset(),
        _tool_present(
            "clang",
            "sudo apt install clang llvm libbpf-dev",
            note=" (needed only to build BPF programs)",
        ),
    ),
    Check(
        "tools.ip",
        "iproute2 (ip) is installed",
        frozenset({"lab_veth"}),
        _tool_present("ip", "sudo apt install iproute2"),
    ),
)
"""Every check, in report order. T1.2 adds the rest of CLI_SPEC § 3.1."""


# --- text output ---------------------------------------------------------------------------------

_STATUS_COLORS = {"ok": "\033[32m", "warn": "\033[33m", "fail": "\033[31m", "skip": "\033[2m"}
_RESET = "\033[0m"


def render_text(report: DoctorReport, *, color: bool) -> str:
    """Human-readable report in the layout of CLI_SPEC § 3.1. Ends with a newline."""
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
    summary = ", ".join(f"{getattr(report.summary, s)} {s}" for s in STATUSES)
    footer = f"Summary: {summary} → exit {report.exit_code}"
    if report.strict:
        footer += " (--strict: warnings count as failures)"
    lines.append(footer)
    return "\n".join(lines) + "\n"
