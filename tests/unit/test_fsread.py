# Covers: FR-DIAG-002
"""Readers for /proc and /sys: injectable root, and never a crash on a missing or bad file."""

import os
import shutil
from pathlib import Path

import pytest

from netbench_ci.fsread import (
    CAP_BPF,
    CAP_NET_ADMIN,
    CAP_PERFMON,
    CAP_SYS_ADMIN,
    Mount,
    Unavailable,
    format_cpu_list,
    list_dir,
    parse_cpu_list,
    read_cap_eff,
    read_cpuinfo_flags,
    read_effective_uid,
    read_governors,
    read_int,
    read_mounts,
    read_text,
)

FS = Path(__file__).parents[1] / "fixtures" / "fs"
ROOT, NONROOT, VM = FS / "ubuntu2404-root", FS / "ubuntu2404-nonroot", FS / "vm-no-cpufreq"


def test_capability_bit_numbers() -> None:
    assert (CAP_NET_ADMIN, CAP_SYS_ADMIN, CAP_PERFMON, CAP_BPF) == (12, 21, 38, 39)


def test_read_text_with_or_without_leading_slash() -> None:
    assert read_text("proc/sys/kernel/osrelease", ROOT) == "6.8.0-45-generic\n"
    assert read_text("/proc/sys/kernel/osrelease", ROOT) == "6.8.0-45-generic\n"


def test_missing_file_is_unavailable_not_an_exception() -> None:
    result = read_text("proc/no/such/file", ROOT)
    assert result == Unavailable("missing", "not present: /proc/no/such/file")


def test_directory_instead_of_file_is_an_error(tmp_path: Path) -> None:
    (tmp_path / "proc").mkdir()
    result = read_text("proc", tmp_path)
    assert isinstance(result, Unavailable)
    assert result.kind == "error"


@pytest.mark.skipif(os.geteuid() == 0, reason="root can read any file")
def test_permission_denied_is_unavailable(tmp_path: Path) -> None:
    secret = tmp_path / "secret"
    secret.write_text("1\n")
    secret.chmod(0)
    result = read_text("secret", tmp_path)
    assert isinstance(result, Unavailable)
    assert result.kind == "denied"
    assert "permission denied" in result.reason


def test_read_int() -> None:
    assert read_int("proc/sys/net/core/bpf_jit_enable", ROOT) == 1
    assert read_int("proc/sys/kernel/osrelease", ROOT) == Unavailable(
        "invalid", "not an integer in /proc/sys/kernel/osrelease: '6.8.0-45-generic'"
    )


@pytest.mark.parametrize(
    ("text", "cpus"),
    [("0", [0]), ("0-3", [0, 1, 2, 3]), ("0-1,4,6-7\n", [0, 1, 4, 6, 7])],
)
def test_parse_cpu_list(text: str, cpus: list[int]) -> None:
    assert parse_cpu_list(text) == cpus


@pytest.mark.parametrize(
    ("cpus", "text"),
    [([0], "0"), ([0, 1, 2, 3], "0-3"), ([0, 1, 4, 6, 7], "0-1,4,6-7"), ([3, 1, 2], "1-3")],
)
def test_format_cpu_list_round_trips(cpus: list[int], text: str) -> None:
    assert format_cpu_list(cpus) == text
    assert parse_cpu_list(text) == sorted(cpus)


def test_list_dir(tmp_path: Path) -> None:
    (tmp_path / "d").mkdir()
    (tmp_path / "d/b").write_text("")
    (tmp_path / "d/a").write_text("")
    assert list_dir("d", tmp_path) == ["a", "b"]
    assert list_dir("nope", tmp_path) == Unavailable("missing", "not present: /nope")


@pytest.mark.parametrize("text", ["", "a", "3-1", "1,,2", "-1"])
def test_parse_cpu_list_rejects_bad_input(text: str) -> None:
    with pytest.raises(ValueError, match="CPU list"):
        parse_cpu_list(text)


def test_effective_uid_and_capabilities() -> None:
    assert read_effective_uid(ROOT) == 0
    assert read_effective_uid(NONROOT) == 1000
    assert read_cap_eff(ROOT) == 0x1FFFFFFFFFF
    assert read_cap_eff(NONROOT) == 0


def test_status_without_capeff_is_invalid(tmp_path: Path) -> None:
    (tmp_path / "proc/self").mkdir(parents=True)
    (tmp_path / "proc/self/status").write_text("Name:\tx\nUid:\t0\t0\t0\t0\n")
    result = read_cap_eff(tmp_path)
    assert isinstance(result, Unavailable)
    assert result.kind == "invalid"


def test_read_mounts_finds_bpffs_and_unescapes_spaces(tmp_path: Path) -> None:
    mounts = read_mounts(ROOT)
    assert isinstance(mounts, list)
    assert (
        Mount(
            "bpf", "/sys/fs/bpf", "bpf", ("rw", "nosuid", "nodev", "noexec", "relatime", "mode=700")
        )
        in mounts
    )

    (tmp_path / "proc").mkdir()
    (tmp_path / "proc/mounts").write_text("/dev/sdb1 /mnt/my\\040disk ext4 rw 0 0\n")
    assert read_mounts(tmp_path) == [Mount("/dev/sdb1", "/mnt/my disk", "ext4", ("rw",))]


def test_governors_of_online_cpus() -> None:
    assert read_governors(ROOT) == {
        0: "performance",
        1: "performance",
        2: "performance",
        3: "performance",
    }
    assert read_governors(NONROOT) == dict.fromkeys(range(4), "powersave")


def test_governors_without_cpufreq_are_missing() -> None:
    result = read_governors(VM)
    assert isinstance(result, Unavailable)
    assert result.kind == "missing"
    assert "cpufreq" in result.reason


def test_governors_skip_offline_cpus(tmp_path: Path) -> None:
    shutil.copytree(ROOT, tmp_path / "root")
    (tmp_path / "root/sys/devices/system/cpu/online").write_text("0,2\n")
    assert read_governors(tmp_path / "root") == {0: "performance", 2: "performance"}


def test_cpuinfo_flags() -> None:
    flags = read_cpuinfo_flags(VM)
    assert isinstance(flags, set)
    assert "hypervisor" in flags
    root_flags = read_cpuinfo_flags(ROOT)
    assert isinstance(root_flags, set)
    assert "hypervisor" not in root_flags
    assert "sse4_2" in root_flags


def test_real_host_readers_do_not_raise() -> None:
    # Smoke test on the machine running the tests: values vary, exceptions must not happen.
    for value in (read_effective_uid(), read_cap_eff(), read_mounts(), read_governors()):
        assert value is not None
