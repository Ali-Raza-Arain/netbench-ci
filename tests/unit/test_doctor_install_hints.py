# Covers: FR-DIAG-001, FR-DIAG-007
"""``doctor`` names the install command of the host's distribution, and one line for everything."""

import json
import shutil
from pathlib import Path

import pytest
from helpers.tool_output import ALL_TOOLS, canned_runner

from netbench_ci.doctor import (
    CheckContext,
    distro_family,
    install_command,
    render_text,
    run_checks,
)

FS = Path(__file__).parents[1] / "fixtures" / "fs"
OS_RELEASE = {
    "ubuntu": 'ID=ubuntu\nID_LIKE=debian\nVERSION_ID="24.04"\n',
    "ubuntu2604": 'ID=ubuntu\nID_LIKE=debian\nVERSION_ID="26.04"\n',
    "ubuntu-odd": "ID=ubuntu\nVERSION_ID=rolling\n",
    "debian": "ID=debian\nVERSION_ID=12\n",
    "fedora": "ID=fedora\nVERSION_ID=41\n",
    "mint": 'ID=linuxmint\nID_LIKE="ubuntu debian"\n',
    "rocky": 'ID="rocky"\nID_LIKE="rhel centos fedora"\n',
    "arch": "ID=arch\n",
}


def host(tmp_path: Path, distro: str | None) -> Path:
    root = Path(shutil.copytree(FS / "ubuntu2404-root", tmp_path / "root"))
    release = root / "etc" / "os-release"
    if distro is None:
        release.unlink()
    else:
        release.write_text(OS_RELEASE[distro], encoding="utf-8")
    return root


def ctx(root: Path, tools: tuple[str, ...] = ALL_TOOLS) -> CheckContext:
    return CheckContext(
        system="Linux",
        release="6.8.0-45-generic",
        machine="x86_64",
        python_version=(3, 12, 3),
        which=lambda name: f"/usr/sbin/{name}" if name in tools else None,
        root=root,
        procs=canned_runner(),
    )


def without(*missing: str) -> tuple[str, ...]:
    return tuple(tool for tool in ALL_TOOLS if tool not in missing)


def remediation(root: Path, check_id: str, *missing: str) -> str | None:
    report = run_checks(ctx(root, without(*missing)))
    (found,) = [check for check in report.checks if check.id == check_id]
    return found.remediation


@pytest.mark.parametrize(
    ("distro", "family"),
    [
        ("ubuntu", "ubuntu"),
        ("debian", "debian"),
        ("fedora", "fedora"),
        ("mint", "ubuntu"),  # ID_LIKE, in its order
        ("rocky", "fedora"),
        ("arch", None),
        (None, None),
    ],
)
def test_the_family_comes_from_os_release(tmp_path: Path, distro: str | None, family: str) -> None:
    assert distro_family(host(tmp_path, distro)) == family


def test_os_release_under_usr_lib_counts_too(tmp_path: Path) -> None:
    (tmp_path / "usr" / "lib").mkdir(parents=True)
    (tmp_path / "usr" / "lib" / "os-release").write_text("ID=debian\n", encoding="utf-8")

    assert distro_family(tmp_path) == "debian"


@pytest.mark.parametrize(
    ("distro", "check_id", "tool", "expected"),
    [
        (
            "ubuntu",
            "tools.bpftool",
            "bpftool",
            "sudo apt install linux-tools-common linux-tools-$(uname -r)",
        ),
        ("ubuntu2604", "tools.bpftool", "bpftool", "sudo apt install bpftool"),
        (
            "ubuntu-odd",
            "tools.bpftool",
            "bpftool",
            "sudo apt install linux-tools-common linux-tools-$(uname -r)",
        ),
        ("debian", "tools.bpftool", "bpftool", "sudo apt install bpftool  (untested on debian)"),
        ("fedora", "tools.bpftool", "bpftool", "sudo dnf install bpftool  (untested on fedora)"),
        ("fedora", "tools.ip", "ip", "sudo dnf install iproute  (untested on fedora)"),
        (
            "fedora",
            "tools.clang",
            "clang",
            "sudo dnf install clang llvm libbpf-devel  (untested on fedora)",
        ),
        ("ubuntu", "tools.xdp_tools", "xdp-loader", "sudo apt install xdp-tools"),
        ("ubuntu", "tools.ethtool", "ethtool", "sudo apt install ethtool"),
        (
            "arch",
            "tools.bpftool",
            "bpftool",
            "install bpftool with your distribution's package manager",
        ),
        (None, "tools.ip", "ip", "install iproute2 with your distribution's package manager"),
    ],
)
def test_each_missing_tool_gets_its_distros_command(
    tmp_path: Path, distro: str | None, check_id: str, tool: str, expected: str
) -> None:
    assert remediation(host(tmp_path, distro), check_id, tool) == expected


def test_a_relative_of_ubuntu_gets_its_commands_marked_untested(tmp_path: Path) -> None:
    assert remediation(host(tmp_path, "mint"), "tools.ip", "ip") == (
        "sudo apt install iproute2  (untested on linuxmint)"
    )


def test_a_missing_pktgen_names_a_package_only_where_one_is_known(tmp_path: Path) -> None:
    root = host(tmp_path, "ubuntu")
    shutil.rmtree(root / "sys" / "module" / "pktgen", ignore_errors=True)
    modules = root / "lib" / "modules" / "6.8.0-45-generic" / "modules.dep"
    modules.parent.mkdir(parents=True, exist_ok=True)
    modules.write_text("kernel/net/core/other.ko:\n", encoding="utf-8")
    (root / "proc" / "sys" / "kernel" / "osrelease").write_text(
        "6.8.0-45-generic\n", encoding="utf-8"
    )

    assert remediation(root, "kernel.pktgen") == "sudo apt install linux-modules-extra-$(uname -r)"
    (root / "etc" / "os-release").write_text(OS_RELEASE["debian"], encoding="utf-8")
    assert remediation(root, "kernel.pktgen") == (
        "install the kernel's full set of modules (pktgen is often packaged apart)"
    )


# --- one line for everything ---------------------------------------------------------------------


def test_one_line_installs_what_some_backend_needs(tmp_path: Path) -> None:
    root = host(tmp_path, "ubuntu")
    report = run_checks(ctx(root, without("bpftool", "ip", "clang", "xdp-loader", "ethtool")))

    # Optional tools (clang, xdp-tools, ethtool) keep their own hint and stay out of it.
    assert install_command(report, root) == (
        "sudo apt install linux-tools-common linux-tools-$(uname -r) iproute2"
    )


def test_the_line_uses_the_bpftool_package_of_ubuntu_26_04(tmp_path: Path) -> None:
    root = host(tmp_path, "ubuntu2604")
    report = run_checks(ctx(root, without("bpftool", "ip")))

    assert install_command(report, root) == "sudo apt install bpftool iproute2"


def test_with_a_backend_only_its_needs_count(tmp_path: Path) -> None:
    root = host(tmp_path, "fedora")
    report = run_checks(ctx(root, without("bpftool", "ip")), backend="bpf_test_run")

    assert install_command(report, root) == "sudo dnf install bpftool"


def test_a_tool_with_an_unknown_version_has_nothing_to_install(tmp_path: Path) -> None:
    root = host(tmp_path, "ubuntu")
    runner = canned_runner()
    runner.add(["bpftool", "-j", "version"], returncode=1, stderr="Error: oops\n")
    report = run_checks(
        CheckContext(
            system="Linux",
            release="6.8.0-45-generic",
            machine="x86_64",
            python_version=(3, 12, 3),
            which=lambda name: f"/usr/sbin/{name}",
            root=root,
            procs=runner,
        )
    )

    assert install_command(report, root) is None


@pytest.mark.parametrize("distro", ["arch", None])
def test_no_line_when_the_distro_is_unknown(tmp_path: Path, distro: str | None) -> None:
    root = host(tmp_path, distro)

    assert install_command(run_checks(ctx(root, without("bpftool"))), root) is None


def test_the_line_is_text_only(tmp_path: Path) -> None:
    root = host(tmp_path, "ubuntu")
    report = run_checks(ctx(root, without("ip")))
    line = install_command(report, root)

    text = render_text(report, color=False, install=line)

    assert text.splitlines()[-2] == "Install what is missing: sudo apt install iproute2"
    assert "Install what is missing" not in render_text(report, color=False)
    assert "Install what is missing" not in json.dumps(report.to_json())
