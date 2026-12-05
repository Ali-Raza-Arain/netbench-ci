# Covers: FR-ENV-001, FR-ENV-002, FR-ENV-003, FR-ENV-004, NFR-SEC-004
"""Environment snapshot: every RESULT_SCHEMA § 2.1 field, reasons for nulls, no secrets."""

import dataclasses
import json
import os
import shutil
from pathlib import Path

import pytest
from helpers.golden import assert_golden
from helpers.tool_output import ALL_TOOLS, canned_runner, fake_which
from pydantic import ValidationError

from netbench_ci.environment import Sources, Uname, collect, finish, volatile_changes
from netbench_ci.results.models import Environment

FIXTURES = Path(__file__).parents[1] / "fixtures"
FS = FIXTURES / "fs"
GOLDEN = FIXTURES / "environment"
CASES = ["ubuntu2404-root", "ubuntu2404-nonroot", "vm-no-cpufreq", "jit-off"]
UNAME = Uname("Linux", "6.8.0-45-generic", "#45-Ubuntu SMP PREEMPT_DYNAMIC", "x86_64")
CANARY = "netbench-canary-7f3a"


def fake_sources(
    root: Path,
    *,
    tools: tuple[str, ...] = ALL_TOOLS,
    load: tuple[float, float, float] = (0.12, 0.30, 0.25),
) -> Sources:
    return Sources(
        root=root,
        procs=canned_runner(),
        which=fake_which(tools),
        uname=lambda: UNAME,
        cpu_count=lambda: 4,
        affinity=lambda: {1},
        loadavg=lambda: load,
        hostname=lambda: "bench-01",
        python_version=lambda: "3.12.3",
        python_implementation=lambda: "CPython",
    )


def copy_root(tmp_path: Path, case: str = "ubuntu2404-root") -> Path:
    return Path(shutil.copytree(FS / case, tmp_path / case))


@pytest.mark.parametrize("case", CASES)
def test_golden_snapshot_per_fake_root(case: str, update_golden: bool) -> None:
    env = collect(fake_sources(FS / case), pinned_cpu=1)
    assert_golden(GOLDEN / f"{case}.json", env.to_json() + "\n", update=update_golden)


def test_top_level_fields_follow_the_schema_table() -> None:
    document = json.loads(collect(fake_sources(FS / "ubuntu2404-root"), pinned_cpu=1).to_json())
    assert list(document) == [
        "os",
        "kernel",
        "arch",
        "cpu",
        "numa",
        "memory",
        "virtualization",
        "bpf",
        "security",
        "load_avg",
        "tools",
        "python",
        "hostname",
        "collection_errors",
        "end",
    ]


def test_values_on_a_bare_metal_root() -> None:
    env = collect(fake_sources(FS / "ubuntu2404-root"), pinned_cpu=1)

    assert env.os.distro_id == "ubuntu"
    assert env.os.distro_version == "24.04"
    assert env.kernel.release == "6.8.0-45-generic"
    assert env.cpu.model == "Intel(R) Xeon(R) Gold 6338 CPU @ 2.00GHz"
    assert env.cpu.online == "0-3"
    assert env.cpu.smt_active is True
    assert env.cpu.governors == {"performance": "0-3"}
    assert env.cpu.boost == "disabled"
    assert env.cpu.freq_mhz == 2000
    assert env.cpu.affinity == [1]
    assert env.memory.total_bytes == 65531504 * 1024
    assert env.virtualization == "none"
    assert env.bpf.jit_enable == 1
    assert env.security.mitigations == {
        "mds": "Not affected",
        "meltdown": "Not affected",
        "spectre_v1": "Mitigation",
        "spectre_v2": "Mitigation",
    }
    assert env.tools == {
        "bpftool": "7.7.0",
        "libbpf": "1.7",
        "clang": "18.1.3",
        "iproute2": "6.1.0",
        "xdp_tools": "1.4.2",
    }
    assert env.collection_errors == {}


def test_unavailable_fields_are_null_with_a_reason() -> None:
    env = collect(fake_sources(FS / "vm-no-cpufreq", tools=("bpftool", "ip")), pinned_cpu=1)

    assert env.virtualization == "kvm"
    assert env.cpu.governors is None
    assert env.cpu.boost is None
    assert env.cpu.freq_mhz is None
    assert env.tools["clang"] is None
    assert env.collection_errors["cpu.governors"] == "cpufreq not present (common in VMs)"
    assert env.collection_errors["cpu.freq_mhz"] == (
        "not present: /sys/devices/system/cpu/cpu1/cpufreq/scaling_cur_freq"
    )
    assert env.collection_errors["tools.clang"] == "clang not found on PATH"
    assert "cpu.boost" in env.collection_errors


def test_no_pinned_cpu_means_no_frequency() -> None:
    env = collect(fake_sources(FS / "ubuntu2404-root"))
    assert env.cpu.freq_mhz is None
    assert env.collection_errors["cpu.freq_mhz"] == "no pinned CPU (run.cpu is not set)"


@pytest.mark.skipif(os.geteuid() == 0, reason="root can read any file")
def test_permission_denied_field_is_null_with_the_reason(tmp_path: Path) -> None:
    root = copy_root(tmp_path)
    (root / "proc/sys/net/core/bpf_jit_harden").chmod(0)

    env = collect(fake_sources(root), pinned_cpu=1)

    assert env.bpf.jit_harden is None
    assert env.collection_errors["bpf.jit_harden"] == (
        "permission denied: /proc/sys/net/core/bpf_jit_harden"
    )


@pytest.mark.parametrize(
    ("clocksource", "vendor", "flag", "expected"),
    [
        ("tsc", "QEMU", True, "qemu"),
        ("kvm-clock", "QEMU", True, "kvm"),
        ("tsc", "VMware, Inc.", True, "vmware"),
        ("tsc", "innotek GmbH", True, "oracle"),
        ("tsc", "ACME", True, "unknown"),
        ("tsc", "ACME", False, "none"),
    ],
)
def test_virtualization_ids(
    tmp_path: Path, clocksource: str, vendor: str, flag: bool, expected: str
) -> None:
    root = copy_root(tmp_path, "vm-no-cpufreq")
    (root / "sys/devices/system/clocksource/clocksource0/current_clocksource").write_text(
        clocksource + "\n"
    )
    (root / "sys/class/dmi/id/sys_vendor").write_text(vendor + "\n")
    if not flag:
        cpuinfo = root / "proc/cpuinfo"
        cpuinfo.write_text(cpuinfo.read_text().replace(" hypervisor", ""))

    assert collect(fake_sources(root)).virtualization == expected


def test_hostname_only_when_asked() -> None:
    sources = fake_sources(FS / "ubuntu2404-root")
    assert collect(sources).hostname is None
    assert collect(sources, record_hostname=True).hostname == "bench-01"


def test_load_average_failure_is_recorded() -> None:
    def no_loadavg() -> tuple[float, float, float]:
        raise OSError("load average unobtainable")

    sources = dataclasses.replace(fake_sources(FS / "ubuntu2404-root"), loadavg=no_loadavg)
    env = collect(sources, pinned_cpu=1)
    assert env.load_avg is None
    assert env.collection_errors["load_avg"] == "load average unobtainable"


def test_environment_variables_never_appear(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NETBENCH_CANARY", CANARY)

    fake = collect(fake_sources(FS / "ubuntu2404-root"), pinned_cpu=1, record_hostname=True)
    real = collect(pinned_cpu=0)

    assert CANARY not in fake.to_json()
    assert CANARY not in real.to_json()


def test_a_null_field_without_a_reason_is_rejected() -> None:
    document = json.loads(collect(fake_sources(FS / "ubuntu2404-root"), pinned_cpu=1).to_json())
    document["memory"]["total_bytes"] = None

    with pytest.raises(ValidationError, match=r"memory\.total_bytes"):
        Environment.model_validate(document)


def test_end_snapshot_holds_the_volatile_fields(tmp_path: Path) -> None:
    root = copy_root(tmp_path)
    start = collect(fake_sources(root), pinned_cpu=1)

    end = finish(start, fake_sources(root, load=(0.5, 0.4, 0.3)), pinned_cpu=1)

    assert end.end is not None
    assert end.end.governors == {"performance": "0-3"}
    assert end.end.load_avg == [0.5, 0.4, 0.3]
    assert end.end.freq_mhz == 2000
    assert json.loads(end.to_json())["end"] == {
        "cpu.governors": {"performance": "0-3"},
        "cpu.freq_mhz": 2000,
        "load_avg": [0.5, 0.4, 0.3],
    }


def test_end_snapshot_errors_use_the_end_prefix() -> None:
    sources = fake_sources(FS / "vm-no-cpufreq")
    env = finish(collect(sources, pinned_cpu=1), sources, pinned_cpu=1)
    assert env.end is not None
    assert env.end.governors is None
    assert env.collection_errors["end.cpu.governors"] == "cpufreq not present (common in VMs)"


def test_no_warnings_when_nothing_changed() -> None:
    sources = fake_sources(FS / "ubuntu2404-root")
    env = finish(collect(sources, pinned_cpu=1), sources, pinned_cpu=1)
    assert volatile_changes(env) == []
    assert volatile_changes(collect(sources, pinned_cpu=1)) == []  # no end snapshot yet


def test_governor_change_warns(tmp_path: Path) -> None:
    root = copy_root(tmp_path)
    start = collect(fake_sources(root), pinned_cpu=1)
    (root / "sys/devices/system/cpu/cpu3/cpufreq/scaling_governor").write_text("powersave\n")

    warnings = volatile_changes(finish(start, fake_sources(root), pinned_cpu=1))

    assert [w.code for w in warnings] == ["cpu_governor_changed"]
    assert "powersave" in warnings[0].message


@pytest.mark.parametrize(("end_khz", "warns"), [("1850000", False), ("1750000", True)])
def test_frequency_change_above_10_percent_warns(tmp_path: Path, end_khz: str, warns: bool) -> None:
    root = copy_root(tmp_path)
    start = collect(fake_sources(root), pinned_cpu=1)
    (root / "sys/devices/system/cpu/cpu1/cpufreq/scaling_cur_freq").write_text(end_khz + "\n")

    codes = [w.code for w in volatile_changes(finish(start, fake_sources(root), pinned_cpu=1))]

    assert codes == (["cpu_freq_changed"] if warns else [])


def test_a_value_unreadable_at_the_end_gives_a_reason_not_a_warning(tmp_path: Path) -> None:
    root = copy_root(tmp_path)
    start = collect(fake_sources(root), pinned_cpu=1)
    for cpufreq in (root / "sys/devices/system/cpu").glob("cpu[0-9]*/cpufreq"):
        shutil.rmtree(cpufreq)

    env = finish(start, fake_sources(root), pinned_cpu=1)

    assert env.end is not None
    assert env.end.governors is None
    assert env.end.freq_mhz is None
    assert {"end.cpu.governors", "end.cpu.freq_mhz"} <= set(env.collection_errors)
    assert volatile_changes(env) == []


@pytest.mark.parametrize(("end_load", "warns"), [(1.0, False), (1.2, True)])
def test_load_rise_of_one_or_more_warns(end_load: float, warns: bool) -> None:
    root = FS / "ubuntu2404-root"
    start = collect(fake_sources(root, load=(0.2, 0.2, 0.2)), pinned_cpu=1)

    end = finish(start, fake_sources(root, load=(end_load, 0.3, 0.2)), pinned_cpu=1)

    codes = [w.code for w in volatile_changes(end)]
    assert codes == (["load_avg_increased"] if warns else [])


# --- edge cases: every gap gets a reason ------------------------------------------------------


def test_os_release_fallback_and_missing_keys(tmp_path: Path) -> None:
    root = copy_root(tmp_path)
    (root / "etc/os-release").unlink()
    (root / "usr/lib").mkdir(parents=True)
    (root / "usr/lib/os-release").write_text("ID=debian\n")

    env = collect(fake_sources(root))

    assert env.os.distro_id == "debian"
    assert env.collection_errors["os.distro_version"] == "VERSION_ID is not set in os-release"


def test_no_os_release_at_all(tmp_path: Path) -> None:
    root = copy_root(tmp_path)
    (root / "etc/os-release").unlink()

    env = collect(fake_sources(root))

    assert env.os.distro_id is None
    assert env.collection_errors["os.pretty_name"] == "not present: /usr/lib/os-release"


@pytest.mark.parametrize(
    ("cpuinfo", "model"),
    [("processor\t: 0\nCPU part\t: 0xd0c\n", "0xd0c"), ("processor\t: 0\n", None)],
)
def test_cpu_model_on_arm64_or_missing(tmp_path: Path, cpuinfo: str, model: str | None) -> None:
    root = copy_root(tmp_path)
    (root / "proc/cpuinfo").write_text(cpuinfo)

    env = collect(fake_sources(root))

    assert env.cpu.model == model
    if model is None:
        assert (
            env.collection_errors["cpu.model"] == "no 'model name' or 'CPU part' in /proc/cpuinfo"
        )


def test_meminfo_without_memtotal(tmp_path: Path) -> None:
    root = copy_root(tmp_path)
    (root / "proc/meminfo").write_text("MemFree: 1 kB\n")
    env = collect(fake_sources(root))
    assert env.collection_errors["memory.total_bytes"] == "no MemTotal line in /proc/meminfo"


def test_cpu_count_and_affinity_failures() -> None:
    def no_affinity() -> set[int]:
        raise OSError("sched_getaffinity failed")

    sources = dataclasses.replace(
        fake_sources(FS / "ubuntu2404-root"), cpu_count=lambda: None, affinity=no_affinity
    )
    env = collect(sources)
    assert env.collection_errors["cpu.logical_count"] == (
        "os.cpu_count() could not determine the CPU count"
    )
    assert env.collection_errors["cpu.affinity"] == "sched_getaffinity failed"


def test_boost_from_cpufreq_boost(tmp_path: Path) -> None:
    root = copy_root(tmp_path)
    (root / "sys/devices/system/cpu/intel_pstate/no_turbo").unlink()
    (root / "sys/devices/system/cpu/cpufreq").mkdir(parents=True)
    (root / "sys/devices/system/cpu/cpufreq/boost").write_text("1\n")
    assert collect(fake_sources(root)).cpu.boost == "enabled"


def test_tool_that_fails_or_prints_no_version() -> None:
    runner = canned_runner(without=("bpftool", "ip"))
    runner.add(["bpftool", "-j", "version"], returncode=1)
    runner.add(["ip", "-V"], stdout="unexpected\n")
    sources = dataclasses.replace(fake_sources(FS / "ubuntu2404-root"), procs=runner)

    env = collect(sources)

    assert env.tools["bpftool"] is None
    assert env.collection_errors["tools.bpftool"] == "`bpftool -j version` failed"
    assert env.collection_errors["tools.libbpf"] == "`bpftool -j version` failed"
    assert env.collection_errors["tools.iproute2"] == "no version in `ip -V` output"


def test_unreadable_mitigation_file_is_reported(tmp_path: Path) -> None:
    root = copy_root(tmp_path)
    spectre = root / "sys/devices/system/cpu/vulnerabilities/spectre_v2"
    spectre.unlink()
    spectre.mkdir()

    env = collect(fake_sources(root))

    assert env.security.mitigations is not None
    assert "spectre_v2" not in env.security.mitigations
    assert env.collection_errors["security.mitigations.spectre_v2"].startswith("cannot read")
