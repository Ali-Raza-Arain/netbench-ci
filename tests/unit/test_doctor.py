# Covers: FR-DIAG-001, FR-DIAG-002, FR-DIAG-003, FR-DIAG-004, FR-DIAG-005, FR-DIAG-006, FR-CLI-002
"""Doctor framework: statuses, required vs informational checks, exit codes, JSON and text."""

import json
import os
import re
import shutil
from collections.abc import Iterable
from pathlib import Path

import pytest
from helpers.fake_runner import FakeRunner
from helpers.tool_output import ALL_TOOLS, VERSION_PROBES, canned_runner
from pydantic import ValidationError

from netbench_ci import __version__, cli, doctor, fsread
from netbench_ci.doctor import (
    CHECKS,
    KNOWN_BACKENDS,
    Check,
    CheckContext,
    CheckResult,
    Finding,
    render_text,
    run_checks,
)

CLI_SPEC = Path(__file__).parents[2] / "docs" / "design" / "CLI_SPEC.md"
FS = Path(__file__).parents[1] / "fixtures" / "fs"
NO_CLANG = tuple(tool for tool in ALL_TOOLS if tool != "clang")


def make_ctx(
    system: str = "Linux",
    python: tuple[int, int, int] = (3, 12, 3),
    tools: Iterable[str] = ALL_TOOLS,
    root: Path = FS / "ubuntu2404-root",
    procs: FakeRunner | None = None,
) -> CheckContext:
    present = set(tools)
    return CheckContext(
        system=system,
        release="6.8.0-45-generic",
        machine="x86_64",
        python_version=python,
        which=lambda name: f"/usr/sbin/{name}" if name in present else None,
        root=root,
        procs=canned_runner() if procs is None else procs,
    )


def copy_root(tmp_path: Path, case: str = "ubuntu2404-root") -> Path:
    """A writable copy of a fake root, for one-off variations."""
    return Path(shutil.copytree(FS / case, tmp_path / case))


def by_id(report: doctor.DoctorReport) -> dict[str, CheckResult]:
    return {check.id: check for check in report.checks}


def test_healthy_linux_host_passes() -> None:
    report = run_checks(make_ctx())

    assert report.exit_code == 0
    assert {check.status for check in report.checks} == {"ok"}
    assert report.summary.ok == len(CHECKS)
    assert report.backend is None
    assert report.strict is False


def test_non_linux_fails_with_exit_3_and_skips_linux_only_checks() -> None:
    report = run_checks(make_ctx(system="Darwin"))

    checks = by_id(report)
    assert report.exit_code == 3
    assert checks["platform.linux"].status == "fail"
    assert checks["platform.linux"].remediation
    assert checks["tools.bpftool"].status == "skip"
    assert checks["tools.bpftool"].remediation


def test_old_python_fails() -> None:
    report = run_checks(make_ctx(python=(3, 10, 12)))

    assert by_id(report)["python.version"].status == "fail"
    assert report.exit_code == 3


def test_missing_backend_tool_is_only_a_warning_without_backend() -> None:
    report = run_checks(make_ctx(tools=("clang", "ip")))

    bpftool = by_id(report)["tools.bpftool"]
    assert bpftool.status == "warn"
    assert bpftool.required is False
    assert "needed for: bpf_test_run, lab_veth" in bpftool.detail
    assert report.exit_code == 0


def test_missing_backend_tool_fails_when_that_backend_is_chosen() -> None:
    report = run_checks(make_ctx(tools=("clang", "ip")), backend="bpf_test_run")

    bpftool = by_id(report)["tools.bpftool"]
    assert bpftool.status == "fail"
    assert bpftool.required is True
    assert report.exit_code == 3


@pytest.mark.parametrize(
    ("backend", "missing", "status", "exit_code"),
    [
        ("bpf_test_run", "clang", "warn", 0),
        ("bpf_test_run", "ip", "warn", 0),
        ("lab_veth", "ip", "fail", 3),
        ("lab_veth", "clang", "warn", 0),
    ],
)
def test_backend_decides_what_is_required(
    backend: str, missing: str, status: str, exit_code: int
) -> None:
    tools = [tool for tool in ALL_TOOLS if tool != missing]

    report = run_checks(make_ctx(tools=tools), backend=backend)

    assert by_id(report)[f"tools.{missing}"].status == status
    assert report.exit_code == exit_code


def test_optional_check_says_why_it_is_optional() -> None:
    clang = by_id(run_checks(make_ctx(tools=("bpftool", "ip"))))["tools.clang"]

    assert clang.status == "warn"
    assert clang.detail == "clang not found on PATH (needed only to build BPF programs)"


def test_strict_turns_warnings_into_exit_3_without_rewriting_statuses() -> None:
    report = run_checks(make_ctx(tools=("bpftool", "ip")), strict=True)

    assert by_id(report)["tools.clang"].status == "warn"
    assert report.summary.fail == 0
    assert report.strict is True
    assert report.exit_code == 3


def test_a_check_that_crashes_becomes_a_warning() -> None:
    def broken(ctx: CheckContext) -> Finding:
        raise RuntimeError("bug in check")

    checks = (Check("demo.broken", "Broken demo check", frozenset({"all"}), broken),)

    report = run_checks(make_ctx(), checks=checks)

    (result,) = report.checks
    assert result.status == "warn"
    assert "could not run" in result.detail
    assert "RuntimeError: bug in check" in result.detail
    assert report.exit_code == 0


def test_non_ok_check_result_needs_a_remediation() -> None:
    with pytest.raises(ValidationError, match="remediation"):
        CheckResult(id="x", title="X", status="warn", required=False, detail="d", remediation=None)
    CheckResult(id="x", title="X", status="ok", required=False, detail="d", remediation=None)


def test_check_ids_are_unique_and_backends_are_known() -> None:
    ids = [check.id for check in CHECKS]
    assert len(ids) == len(set(ids))
    for check in CHECKS:
        assert check.required_for <= {"all", *KNOWN_BACKENDS}


@pytest.mark.skipif(not CLI_SPEC.exists(), reason="docs/ is not shipped in the sdist")
def test_checks_match_the_cli_spec_table_in_order() -> None:
    text = CLI_SPEC.read_text(encoding="utf-8")
    section = text[text.index("### 3.1") : text.index("### 3.2")]
    rows = re.findall(r"^\| `([a-z_]+\.[a-z_]+)` \|[^|]*\| ([^|]+) \|", section, re.MULTILINE)
    assert [check.id for check in CHECKS] == [check_id for check_id, _ in rows]
    for check, (_, required_for) in zip(CHECKS, rows, strict=True):
        words = {word.strip() for word in required_for.split(",")}
        expected = words & {"all", *KNOWN_BACKENDS}
        assert check.required_for == expected, check.id


def test_json_report_follows_the_schema() -> None:
    report = run_checks(make_ctx(tools=NO_CLANG), backend="bpf_test_run")

    document = json.loads(report.to_json())

    assert list(document) == [
        "kind",
        "schema_version",
        "tool",
        "backend",
        "strict",
        "checks",
        "summary",
        "exit_code",
    ]
    assert document["kind"] == "netbench.doctor"
    assert document["schema_version"] == "1.0"
    assert document["tool"] == {"name": "netbench-ci", "version": __version__}
    assert document["backend"] == "bpf_test_run"
    assert document["summary"] == {"ok": len(CHECKS) - 1, "warn": 1, "fail": 0, "skip": 0}
    assert list(document["checks"][0]) == [
        "id",
        "title",
        "status",
        "required",
        "detail",
        "remediation",
    ]
    assert report.to_json().startswith('{\n  "kind"')


def test_text_report() -> None:
    report = run_checks(make_ctx(tools=NO_CLANG), backend="bpf_test_run")

    text = render_text(report, color=False)

    lines = text.splitlines()
    assert lines[0] == f"NetBench CI {__version__} — doctor (backend: bpf_test_run)"
    assert re.match(r"^  ok    platform\.linux +Linux 6\.8\.0-45-generic x86_64$", lines[1])
    clang = next(i for i, line in enumerate(lines) if "tools.clang" in line)
    assert lines[clang].startswith("  warn  tools.clang")
    assert lines[clang + 1].startswith("        → ")
    assert lines[-1] == f"Summary: {len(CHECKS) - 1} ok, 1 warn, 0 fail, 0 skip → exit 0"
    assert "\033[" not in text
    assert "\033[" in render_text(report, color=True)


def test_text_report_explains_strict() -> None:
    report = run_checks(make_ctx(tools=("bpftool", "ip")), strict=True)
    assert (
        render_text(report, color=False)
        .splitlines()[-1]
        .endswith("→ exit 3 (--strict: warnings count as failures)")
    )


@pytest.fixture
def fake_host(monkeypatch: pytest.MonkeyPatch) -> list[CheckContext]:
    """Make ``netbench doctor`` see a fake host; tests can change it through the list."""
    hosts = [make_ctx()]
    monkeypatch.setattr(CheckContext, "from_host", classmethod(lambda cls: hosts[0]))
    return hosts


def test_cli_json_is_the_only_thing_on_stdout_even_at_debug(
    fake_host: list[CheckContext], capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["doctor", "--json", "-vv"]) == 0

    out, err = capsys.readouterr()
    assert json.loads(out)["kind"] == "netbench.doctor"
    assert "debug: check platform.linux: ok" in err


def test_cli_text_and_exit_code_on_non_linux(
    fake_host: list[CheckContext], capsys: pytest.CaptureFixture[str]
) -> None:
    fake_host[0] = make_ctx(system="Darwin")

    assert cli.main(["doctor"]) == 3
    assert "fail  platform.linux" in capsys.readouterr().out


def test_cli_backend_and_strict_options(
    fake_host: list[CheckContext], capsys: pytest.CaptureFixture[str]
) -> None:
    fake_host[0] = make_ctx(tools=("clang", "ip"))

    assert cli.main(["doctor"]) == 0
    assert cli.main(["doctor", "--strict"]) == 3
    assert cli.main(["doctor", "--backend", "bpf_test_run"]) == 3
    capsys.readouterr()
    cli.main(["doctor", "--json", "--backend", "bpf_test_run"])
    assert json.loads(capsys.readouterr().out)["backend"] == "bpf_test_run"


def test_cli_unknown_backend_is_an_input_error(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["doctor", "--backend", "nope"]) == 2
    assert "error: unknown backend 'nope'" in capsys.readouterr().err


def test_doctor_only_runs_version_probes_with_a_5_s_timeout() -> None:
    ctx = make_ctx()
    run_checks(ctx)

    assert isinstance(ctx.procs, FakeRunner)
    assert {call.args for call in ctx.procs.calls} == set(VERSION_PROBES)
    assert {call.timeout for call in ctx.procs.calls} == {5}


# --- T1.2: fake roots (acceptance) -----------------------------------------------------------

# check id -> (status without --backend, status with --backend bpf_test_run); others must be ok.
EXPECTED: dict[str, tuple[dict[str, tuple[str, str]], int, int]] = {
    "ubuntu2404-root": ({}, 0, 0),
    "ubuntu2404-nonroot": (
        {"privileges.capabilities": ("warn", "fail"), "cpu.governor": ("warn", "warn")},
        0,
        3,
    ),
    "vm-no-cpufreq": (
        {
            "host.virtualization": ("warn", "warn"),
            "cpu.governor": ("skip", "skip"),
            "cpu.boost": ("skip", "skip"),
        },
        0,
        0,
    ),
    "jit-off": ({"bpf.jit": ("warn", "fail")}, 0, 3),
}


@pytest.mark.parametrize("case", sorted(EXPECTED))
def test_fake_roots_give_the_expected_statuses(case: str) -> None:
    special, exit_plain, exit_backend = EXPECTED[case]
    plain = by_id(run_checks(make_ctx(root=FS / case)))
    backend = by_id(run_checks(make_ctx(root=FS / case), backend="bpf_test_run"))

    for check_id in plain:
        expected = special.get(check_id, ("ok", "ok"))
        assert (plain[check_id].status, backend[check_id].status) == expected, check_id
    assert run_checks(make_ctx(root=FS / case)).exit_code == exit_plain
    assert run_checks(make_ctx(root=FS / case), backend="bpf_test_run").exit_code == exit_backend


def test_details_name_versions_and_values() -> None:
    checks = by_id(run_checks(make_ctx()))

    assert checks["kernel.version"].detail == "6.8.0-45-generic"
    assert checks["privileges.capabilities"].detail == "root (CAP_BPF, CAP_NET_ADMIN, CAP_PERFMON)"
    assert checks["bpf.fs"].detail == "bpffs mounted at /sys/fs/bpf"
    assert checks["bpf.jit"].detail == "bpf_jit_enable=1"
    assert checks["tools.bpftool"].detail == "7.7.0 (libbpf 1.7) at /usr/sbin/bpftool"
    assert checks["tools.clang"].detail == "18.1.3 at /usr/sbin/clang"
    assert checks["tools.ip"].detail == "iproute2 6.1.0 (libbpf 1.3.0) at /usr/sbin/ip"
    assert checks["tools.xdp_tools"].detail == "1.4.2 (xdp-loader, xdp-bench, xdp-trafficgen)"
    assert checks["tools.ethtool"].detail == "/usr/sbin/ethtool"
    assert checks["kernel.pktgen"].detail.startswith("available")
    assert checks["cpu.governor"].detail == "performance on 4/4 CPUs"
    assert checks["cpu.boost"].detail == "turbo off (intel_pstate no_turbo=1)"
    assert checks["cpu.smt"].detail == "SMT active"
    assert (
        checks["host.virtualization"].detail == "no hypervisor detected (Dell Inc. PowerEdge R650)"
    )
    assert checks["bpf.stats"].detail == "disabled (bpf_stats_enabled=0)"


def test_vendor_is_not_repeated_when_the_product_name_contains_it(tmp_path: Path) -> None:
    root = copy_root(tmp_path)
    (root / "sys/class/dmi/id/sys_vendor").write_text("ACME\n")
    (root / "sys/class/dmi/id/product_name").write_text("ACME Server 1\n")

    check = by_id(run_checks(make_ctx(root=root)))["host.virtualization"]
    assert check.detail == "no hypervisor detected (ACME Server 1)"


def test_nonroot_capabilities_detail_and_remediation() -> None:
    caps = by_id(run_checks(make_ctx(root=FS / "ubuntu2404-nonroot"), backend="bpf_test_run"))[
        "privileges.capabilities"
    ]
    assert caps.detail == "missing CAP_BPF, CAP_NET_ADMIN, CAP_PERFMON (not root)"
    assert caps.remediation is not None
    assert "sudo netbench run" in caps.remediation


def with_identity(root: Path, uid: int, *capabilities: int) -> None:
    """Set the effective user and capabilities in a fake ``/proc/self/status``."""
    status = root / "proc/self/status"
    bits = sum(1 << capability for capability in capabilities)
    text = re.sub(r"(?m)^CapEff:.*$", f"CapEff:\\t{bits:016x}", status.read_text())
    status.write_text(re.sub(r"(?m)^Uid:.*$", f"Uid:\\t{uid}\\t{uid}\\t{uid}\\t{uid}", text))


@pytest.mark.parametrize(
    ("capabilities", "missing"),
    [
        ((fsread.CAP_BPF, fsread.CAP_NET_ADMIN), "CAP_PERFMON"),
        ((fsread.CAP_BPF, fsread.CAP_PERFMON), "CAP_NET_ADMIN"),
        ((fsread.CAP_NET_ADMIN, fsread.CAP_PERFMON), "CAP_BPF"),
    ],
)
def test_all_three_capabilities_are_needed(
    tmp_path: Path, capabilities: tuple[int, ...], missing: str
) -> None:
    # Captured: without CAP_PERFMON the verifier refuses packet pointer arithmetic.
    root = copy_root(tmp_path)
    with_identity(root, 0, *capabilities)

    check = by_id(run_checks(make_ctx(root=root), backend="bpf_test_run"))[
        "privileges.capabilities"
    ]

    assert check.status == "fail"
    assert check.detail == f"missing {missing} (root)"


def test_cap_sys_admin_alone_is_enough(tmp_path: Path) -> None:
    root = copy_root(tmp_path)
    with_identity(root, 0, fsread.CAP_SYS_ADMIN)

    check = by_id(run_checks(make_ctx(root=root), backend="bpf_test_run"))[
        "privileges.capabilities"
    ]

    assert check.status == "ok"


THREE = (fsread.CAP_BPF, fsread.CAP_NET_ADMIN, fsread.CAP_PERFMON)


@pytest.mark.skipif(os.geteuid() == 0, reason="root writes anywhere")
def test_capabilities_without_uid_0_cannot_pin_in_a_root_only_bpffs(tmp_path: Path) -> None:
    # Captured: mkdir and pinning get Permission denied, since bpffs is mode 700 for root.
    root = copy_root(tmp_path)
    with_identity(root, 1000, *THREE)
    (root / "sys/fs/bpf").mkdir(parents=True, exist_ok=True)
    (root / "sys/fs/bpf").chmod(0o500)
    try:
        checks = by_id(run_checks(make_ctx(root=root), backend="bpf_test_run"))
    finally:
        (root / "sys/fs/bpf").chmod(0o700)

    assert checks["privileges.capabilities"].status == "ok"
    assert checks["bpf.fs"].status == "fail"
    assert "cannot write" in checks["bpf.fs"].detail
    assert checks["bpf.fs"].remediation is not None
    assert "sudo" in checks["bpf.fs"].remediation


def test_capabilities_without_uid_0_are_fine_if_bpffs_allows_it(tmp_path: Path) -> None:
    root = copy_root(tmp_path)
    with_identity(root, 1000, *THREE)
    (root / "sys/fs/bpf").mkdir(parents=True, exist_ok=True)
    (root / "sys/fs/bpf").chmod(0o700)

    assert by_id(run_checks(make_ctx(root=root), backend="bpf_test_run"))["bpf.fs"].status == "ok"


def test_without_the_capabilities_bpffs_is_not_blamed_too(tmp_path: Path) -> None:
    # One cause, one failing line: the capabilities check says what to do.
    root = copy_root(tmp_path)
    with_identity(root, 1000)

    checks = by_id(run_checks(make_ctx(root=root), backend="bpf_test_run"))

    assert checks["privileges.capabilities"].status == "fail"
    assert checks["bpf.fs"].status == "ok"


def test_unreadable_value_is_a_warning_with_a_reason_never_a_crash(tmp_path: Path) -> None:
    root = copy_root(tmp_path)
    jit = root / "proc/sys/net/core/bpf_jit_enable"
    jit.unlink()
    jit.mkdir()  # reading a directory fails with an OSError, whoever runs the test

    for backend in (None, "bpf_test_run"):
        check = by_id(run_checks(make_ctx(root=root), backend=backend))["bpf.jit"]
        assert check.status == "warn"
        assert "cannot read" in check.detail


def test_bpffs_not_mounted_fails_for_bpf_test_run(tmp_path: Path) -> None:
    root = copy_root(tmp_path)
    mounts = root / "proc/mounts"
    mounts.write_text(
        "".join(line for line in mounts.read_text().splitlines(True) if " bpf " not in line)
    )

    check = by_id(run_checks(make_ctx(root=root), backend="bpf_test_run"))["bpf.fs"]
    assert check.status == "fail"
    assert check.remediation == "sudo mount -t bpf bpf /sys/fs/bpf"


def test_old_kernel_is_a_warning(tmp_path: Path) -> None:
    root = copy_root(tmp_path)
    (root / "proc/sys/kernel/osrelease").write_text("5.10.0-28-amd64\n")

    check = by_id(run_checks(make_ctx(root=root)))["kernel.version"]
    assert check.status == "warn"
    assert "older than 5.15" in check.detail


def test_mixed_governors_are_counted(tmp_path: Path) -> None:
    root = copy_root(tmp_path)
    for cpu in (2, 3):
        (root / f"sys/devices/system/cpu/cpu{cpu}/cpufreq/scaling_governor").write_text(
            "powersave\n"
        )

    check = by_id(run_checks(make_ctx(root=root)))["cpu.governor"]
    assert check.status == "warn"
    assert check.detail == "not performance: powersave on 2/4 CPUs"


@pytest.mark.parametrize("timed_out", [False, True])
def test_tool_present_but_version_unreadable_is_a_warning(timed_out: bool) -> None:
    runner = canned_runner(without=("bpftool",))
    if timed_out:
        runner.add_timeout(["bpftool", "-j", "version"])
    else:
        runner.add(["bpftool", "-j", "version"], returncode=1, stderr="Error: oops\n")

    check = by_id(run_checks(make_ctx(procs=runner)))["tools.bpftool"]
    assert check.status == "warn"
    assert "version not detected" in check.detail


def test_missing_xdp_tools_are_listed() -> None:
    check = by_id(run_checks(make_ctx(tools=("bpftool", "clang", "ip", "ethtool", "xdp-loader"))))[
        "tools.xdp_tools"
    ]
    assert check.status == "warn"  # optional: lab mode sends with the kernel's pktgen (ADR-0013)
    assert check.detail == "missing: xdp-bench, xdp-trafficgen"
    assert check.remediation == "sudo apt install xdp-tools"


def test_pktgen_is_loaded_available_or_missing(tmp_path: Path) -> None:
    root = copy_root(tmp_path)

    def check() -> CheckResult:
        return by_id(run_checks(make_ctx(root=root), backend="lab_veth"))["kernel.pktgen"]

    (modules,) = root.glob("lib/modules/*/modules.dep")
    modules.write_text("kernel/net/core/not-pktgen.ko.zst:\n")
    assert check().status == "fail"
    assert "modules-extra" in str(check().remediation)
    modules.unlink()
    assert check().status == "warn"  # cannot tell
    (root / "sys/module/pktgen").mkdir(parents=True)
    assert check().detail == "loaded"


def test_doctor_on_the_real_host_never_crashes() -> None:
    # Smoke test on the machine running the tests: read-only probes only, results vary.
    report = run_checks(CheckContext.from_host())
    assert {check.id for check in report.checks} == {check.id for check in CHECKS}
