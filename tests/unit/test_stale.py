# Covers: FR-SAFE-008, ADAPTER_SPEC § 4 (resource names)
"""``netbench cleanup --stale``, on a fake tree: no root, and nothing real can be touched."""

import os
import stat
from pathlib import Path

import pytest
from helpers.fake_runner import FakeRunner
from helpers.tool_output import TOOL_OUTPUT

from netbench_ci import cli, stale
from netbench_ci.exit_codes import ExitCode

PIN = "netbench-1a2b3c4d"
NETNS = "nb1a2b3cg"
VETH = "nb1a2b3ca"
MARKER = "bpf-stats-1a2b3c4d"
STATS = "kernel.bpf_stats_enabled"
OWN_PID = 4242


def host_of(root: Path, *, euid: int = 0, procs: FakeRunner | None = None) -> stale.Host:
    return stale.Host(root=root, procs=procs or FakeRunner(), euid=euid, pid=OWN_PID)


def make_tree(root: Path) -> None:
    for directory in ("sys/fs/bpf", "run/netns", "sys/class/net", "proc"):
        (root / directory).mkdir(parents=True)


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    make_tree(tmp_path)
    return tmp_path


def add_pin_dir(root: Path, name: str = PIN) -> Path:
    path = root / "sys/fs/bpf" / name
    path.mkdir()
    (path / "xdp_parse_drop").write_text("pin", encoding="utf-8")
    return path


def add_netns(root: Path, name: str = NETNS) -> None:
    (root / "run/netns" / name).write_text("", encoding="utf-8")


def add_veth(root: Path, name: str = VETH) -> None:
    (root / "sys/class/net" / name).mkdir()


def add_process(root: Path, pid: int, *argv: str) -> None:
    (root / "proc" / str(pid)).mkdir()
    (root / "proc" / str(pid) / "cmdline").write_bytes("\0".join(argv).encode() + b"\0")


def add_stats_marker(root: Path, name: str = MARKER, *, stats: str = "1\n") -> Path:
    directory = root / "run/netbench"
    directory.mkdir(exist_ok=True)
    (directory / name).touch()
    return set_stats(root, stats)


def set_stats(root: Path, value: str) -> Path:
    sysctl = root / "proc/sys/kernel/bpf_stats_enabled"
    sysctl.parent.mkdir(parents=True, exist_ok=True)
    sysctl.write_text(value, encoding="ascii")
    return sysctl


def fill(root: Path) -> None:
    add_pin_dir(root)
    add_netns(root)
    add_veth(root)


def use_host(monkeypatch: pytest.MonkeyPatch, host: stale.Host) -> None:
    monkeypatch.setattr(stale.Host, "of_this_process", classmethod(lambda cls: host))


def idents(found: stale.Found) -> list[str]:
    return [resource.ident for resource in found.resources]


# --- what counts as stale ----------------------------------------------------------------------


def test_each_kind_is_found(tree: Path) -> None:
    fill(tree)

    found = stale.find_stale(host_of(tree))

    assert idents(found) == [f"/sys/fs/bpf/{PIN}", NETNS, VETH]
    assert [resource.kind for resource in found.resources] == ["bpffs_pin_dir", "netns", "veth"]
    assert found.unreadable == ()
    assert found.running == ()


@pytest.mark.parametrize(
    "name",
    [
        "netbench-1a2b3c4",
        "netbench-1a2b3c4dd",
        "netbench-1A2B3C4D",
        "netbench-zzzzzzzz",
        "netbench-",
        "netbench_1a2b3c4d",
        "my-netbench-1a2b3c4d",
        "other",
        "tc",
    ],
)
def test_a_pin_dir_that_a_run_would_not_create_is_left_alone(tree: Path, name: str) -> None:
    add_pin_dir(tree, name)

    assert stale.find_stale(host_of(tree)).resources == ()


@pytest.mark.parametrize(
    "name",
    [
        "nb-lab",
        "nbd0",
        "nb1a2b3c",
        "nb1a2b3cx",
        "nb1a2b3cgg",
        "nb1A2B3Cg",
        "nb1a2b3ca",
        "xnb1a2b3cg",
    ],
)
def test_a_namespace_that_a_run_would_not_create_is_left_alone(tree: Path, name: str) -> None:
    add_netns(tree, name)

    assert stale.find_stale(host_of(tree)).resources == ()


@pytest.mark.parametrize(
    "name",
    ["eth0", "docker0", "nb-lab", "nbd0", "nb1a2b3c", "nb1a2b3cg", "nb1a2b3cd", "veth1a2b3c"],
)
def test_an_interface_that_a_run_would_not_create_is_left_alone(tree: Path, name: str) -> None:
    add_veth(tree, name)

    assert stale.find_stale(host_of(tree)).resources == ()


def test_a_link_or_file_with_a_pin_dir_name_is_not_one(tree: Path, tmp_path: Path) -> None:
    outside = tmp_path / "precious"
    outside.mkdir()
    (tree / "sys/fs/bpf" / PIN).symlink_to(outside)
    (tree / "sys/fs/bpf" / "netbench-00000000").write_text("x", encoding="utf-8")

    assert stale.find_stale(host_of(tree)).resources == ()


def test_a_directory_that_does_not_exist_holds_nothing(tmp_path: Path) -> None:
    # No bpffs, or no namespace was ever created.
    found = stale.find_stale(host_of(tmp_path))

    assert found.resources == ()
    assert found.unreadable == ()


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads anything")
def test_a_directory_that_cannot_be_read_is_not_empty(tree: Path) -> None:
    (tree / "sys/fs/bpf").chmod(0)
    try:
        found = stale.find_stale(host_of(tree))
    finally:
        (tree / "sys/fs/bpf").chmod(stat.S_IRWXU)

    assert len(found.unreadable) == 1
    assert "/sys/fs/bpf" in found.unreadable[0]


# --- a run in progress -------------------------------------------------------------------------


@pytest.mark.parametrize(
    "argv",
    [
        ("netbench", "run", "s.yaml"),
        ("/usr/local/bin/netbench", "-v", "run", "s.yaml"),
        ("/usr/bin/python3", "/usr/local/bin/netbench", "ab", "s.yaml"),
        ("python3", "-m", "netbench_ci", "run", "s.yaml"),
        ("sudo", "netbench", "run", "s.yaml"),
    ],
)
def test_a_run_in_progress_is_noticed(tree: Path, argv: tuple[str, ...]) -> None:
    add_process(tree, 77, *argv)

    assert stale.find_stale(host_of(tree)).running == (77,)


@pytest.mark.parametrize(
    "argv",
    [
        ("netbench", "doctor"),
        ("netbench", "compare", "--baseline", "a", "--current", "b"),
        ("make", "run"),
        ("bash", "-c", "run netbenchmark"),
        ("python3", "-m", "pytest", "run"),
        ("python3", "-m"),
    ],
)
def test_anything_else_is_not_a_run(tree: Path, argv: tuple[str, ...]) -> None:
    add_process(tree, 77, *argv)

    assert stale.find_stale(host_of(tree)).running == ()


def test_this_process_is_not_a_run_and_odd_entries_are_skipped(tree: Path) -> None:
    add_process(tree, OWN_PID, "netbench", "run", "s.yaml")
    (tree / "proc/self").mkdir()
    (tree / "proc/meminfo").write_text("x", encoding="utf-8")
    (tree / "proc/88").mkdir()  # gone between listing and reading

    assert stale.find_stale(host_of(tree)).running == ()


# --- the command: listing changes nothing ------------------------------------------------------


def test_listing_removes_nothing_and_says_how(
    tree: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    fill(tree)
    procs = FakeRunner()
    use_host(monkeypatch, host_of(tree, euid=1000, procs=procs))

    assert cli.main(["cleanup", "--stale"]) == ExitCode.OK

    out = capsys.readouterr().out
    assert f"/sys/fs/bpf/{PIN}" in out
    assert NETNS in out
    assert VETH in out
    assert "Nothing was removed" in out
    assert "--yes" in out
    assert (tree / "sys/fs/bpf" / PIN / "xdp_parse_drop").exists()
    assert (tree / "run/netns" / NETNS).exists()
    assert procs.calls == []


def test_nothing_found_says_so(
    tree: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    use_host(monkeypatch, host_of(tree))

    assert cli.main(["cleanup", "--stale"]) == ExitCode.OK
    assert "No stale resources found." in capsys.readouterr().out


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads anything")
def test_what_could_not_be_read_is_exit_3_and_never_nothing_found(
    tree: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    add_netns(tree)
    use_host(monkeypatch, host_of(tree, euid=1000))
    (tree / "sys/fs/bpf").chmod(0)
    try:
        code = cli.main(["cleanup", "--stale"])
    finally:
        (tree / "sys/fs/bpf").chmod(stat.S_IRWXU)

    captured = capsys.readouterr()
    assert code == ExitCode.ENVIRONMENT
    assert NETNS in captured.out
    assert "/sys/fs/bpf" in captured.err
    assert "sudo" in captured.err


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads anything")
def test_empty_but_unreadable_does_not_claim_nothing_is_there(
    tree: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    use_host(monkeypatch, host_of(tree, euid=1000))
    (tree / "sys/fs/bpf").chmod(0)
    try:
        code = cli.main(["cleanup", "--stale"])
    finally:
        (tree / "sys/fs/bpf").chmod(stat.S_IRWXU)

    assert code == ExitCode.ENVIRONMENT
    assert "No stale resources found." not in capsys.readouterr().out


def test_stale_is_required(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["cleanup"]) == ExitCode.INVALID_INPUT
    assert cli.main(["cleanup", "--yes"]) == ExitCode.INVALID_INPUT


def test_help_has_an_example(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["cleanup", "--help"]) == 0
    assert "example" in capsys.readouterr().out.lower()


def test_the_real_host_can_be_listed_without_changing_it(
    capsys: pytest.CaptureFixture[str],
) -> None:
    # Read-only, so it is safe anywhere. 3 where bpffs cannot be read, as a normal user usually.
    assert cli.main(["cleanup", "--stale"]) in (ExitCode.OK, ExitCode.ENVIRONMENT)


# --- removing ----------------------------------------------------------------------------------


def runner_for_all(
    answer: tuple[str, ...] = ("ip", "netns", "delete", "not asked for"), stderr: str = ""
) -> FakeRunner:
    """Every command succeeds, except ``answer``. The first canned result of a prefix wins."""
    procs = FakeRunner()
    procs.add(answer, returncode=1, stderr=stderr)
    procs.add(["ip", "netns", "delete"])
    procs.add(["ip", "link", "delete"])
    return procs


def test_yes_removes_each_kind(
    tree: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    fill(tree)
    procs = runner_for_all()
    use_host(monkeypatch, host_of(tree, procs=procs))

    assert cli.main(["cleanup", "--stale", "--yes"]) == ExitCode.OK

    assert not (tree / "sys/fs/bpf" / PIN).exists()
    assert [call.args for call in procs.calls] == [
        ("ip", "netns", "delete", NETNS),
        ("ip", "link", "delete", VETH),
    ]
    assert all(call.timeout > 0 for call in procs.calls)
    out = capsys.readouterr().out
    assert f"removed  /sys/fs/bpf/{PIN}" in out
    assert f"removed  {NETNS}" in out


def test_pins_nested_or_linked_do_not_escape(
    tree: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    outside = tmp_path / "precious"
    outside.mkdir()
    (outside / "keep").write_text("keep", encoding="utf-8")
    path = add_pin_dir(tree)
    (path / "sub").mkdir()
    (path / "sub" / "map").write_text("pin", encoding="utf-8")
    (path / "link").symlink_to(outside)
    use_host(monkeypatch, host_of(tree))

    assert cli.main(["cleanup", "--stale", "--yes"]) == ExitCode.OK

    assert not path.exists()
    assert (outside / "keep").read_text(encoding="utf-8") == "keep"


def test_only_what_matches_is_removed(
    tree: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fill(tree)
    mine = add_pin_dir(tree, "someone-elses")
    add_netns(tree, "nb-lab")
    procs = runner_for_all()
    use_host(monkeypatch, host_of(tree, procs=procs))

    assert cli.main(["cleanup", "--stale", "--yes"]) == ExitCode.OK

    assert mine.exists()
    assert ("ip", "netns", "delete", "nb-lab") not in [call.args for call in procs.calls]


def test_yes_needs_root_and_touches_nothing(
    tree: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    fill(tree)
    procs = runner_for_all()
    use_host(monkeypatch, host_of(tree, euid=1000, procs=procs))

    assert cli.main(["cleanup", "--stale", "--yes"]) == ExitCode.ENVIRONMENT

    assert (tree / "sys/fs/bpf" / PIN).exists()
    assert procs.calls == []
    assert "root" in capsys.readouterr().err


def test_a_run_in_progress_is_never_cleaned_under_it(
    tree: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    fill(tree)
    add_process(tree, 77, "netbench", "run", "s.yaml")
    procs = runner_for_all()
    use_host(monkeypatch, host_of(tree, procs=procs))

    assert cli.main(["cleanup", "--stale", "--yes"]) == ExitCode.ENVIRONMENT

    captured = capsys.readouterr()
    assert "77" in captured.err
    assert (tree / "sys/fs/bpf" / PIN).exists()
    assert procs.calls == []


def test_a_listing_warns_about_a_run_in_progress(
    tree: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    fill(tree)
    add_process(tree, 77, "netbench", "run", "s.yaml")
    use_host(monkeypatch, host_of(tree))

    assert cli.main(["cleanup", "--stale"]) == ExitCode.OK

    out = capsys.readouterr().out
    assert "in progress" in out
    assert "77" in out


@pytest.mark.parametrize(
    ("command", "fixture"),
    [
        (("ip", "netns", "delete"), "ip-netns-delete.missing.stderr.txt"),
        (("ip", "link", "delete"), "ip-link-delete.missing.stderr.txt"),
    ],
)
def test_what_went_away_by_itself_is_no_failure(
    tree: Path,
    command: tuple[str, ...],
    fixture: str,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Deleting a namespace also deletes the veth inside it.
    fill(tree)
    stderr = (TOOL_OUTPUT / "iproute2/6.1.0" / fixture).read_text(encoding="utf-8")
    procs = runner_for_all(command, stderr)
    use_host(monkeypatch, host_of(tree, procs=procs))

    assert cli.main(["cleanup", "--stale", "--yes"]) == ExitCode.OK
    assert "already gone" in capsys.readouterr().out


def test_a_failed_removal_is_exit_6_with_the_command_and_the_rest_go_on(
    tree: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    fill(tree)
    procs = runner_for_all(("ip", "netns", "delete"), "Device or resource busy")
    use_host(monkeypatch, host_of(tree, procs=procs))

    assert cli.main(["cleanup", "--stale", "--yes"]) == ExitCode.CLEANUP_FAILED

    captured = capsys.readouterr()
    assert f"sudo ip netns delete {NETNS}" in captured.err
    assert f"failed   {NETNS}: Device or resource busy" in captured.out
    assert f"removed  /sys/fs/bpf/{PIN}" in captured.out
    assert ("ip", "link", "delete", VETH) in [call.args for call in procs.calls]


def test_a_command_that_hangs_is_a_failed_removal(
    tree: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    add_netns(tree)
    procs = FakeRunner()
    procs.add_timeout(["ip", "netns", "delete"])
    use_host(monkeypatch, host_of(tree, procs=procs))

    assert cli.main(["cleanup", "--stale", "--yes"]) == ExitCode.CLEANUP_FAILED
    assert "timed out" in capsys.readouterr().out


def test_a_pin_dir_that_cannot_be_removed_is_a_failed_removal(
    tree: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    add_pin_dir(tree)
    use_host(monkeypatch, host_of(tree))

    def refused(path: Path) -> None:
        raise PermissionError(1, "Operation not permitted")

    monkeypatch.setattr(stale.shutil, "rmtree", refused)

    assert cli.main(["cleanup", "--stale", "--yes"]) == ExitCode.CLEANUP_FAILED

    captured = capsys.readouterr()
    assert "Operation not permitted" in captured.out
    assert f"sudo rm -rf /sys/fs/bpf/{PIN}" in captured.err


def test_nothing_to_remove_with_yes_is_quiet_and_fine(
    tree: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    use_host(monkeypatch, host_of(tree))

    assert cli.main(["cleanup", "--stale", "--yes"]) == ExitCode.OK
    assert "No stale resources found." in capsys.readouterr().out


def test_a_tool_that_is_missing_is_a_failed_removal(
    tree: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    add_netns(tree)
    procs = FakeRunner()

    def missing(*args: object, **kwargs: object) -> None:
        raise FileNotFoundError(2, "No such file or directory: ip")

    monkeypatch.setattr(procs, "run", missing)
    use_host(monkeypatch, host_of(tree, procs=procs))

    assert cli.main(["cleanup", "--stale", "--yes"]) == ExitCode.CLEANUP_FAILED


# --- BPF run-time stats, known by the marker a run leaves -----------------------------------------


def test_stats_a_killed_run_left_on_are_listed_and_turned_off(
    tree: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    sysctl = add_stats_marker(tree)
    use_host(monkeypatch, host_of(tree))

    assert cli.main(["cleanup", "--stale"]) == ExitCode.OK
    assert f"sysctl        {STATS}" in capsys.readouterr().out
    assert sysctl.read_text() == "1\n"  # listing changes nothing

    assert cli.main(["cleanup", "--stale", "--yes"]) == ExitCode.OK
    assert f"restored {STATS}" in capsys.readouterr().out
    assert sysctl.read_text() == "0\n"
    assert not (tree / "run/netbench").exists()


@pytest.mark.parametrize("name", [None, "bpf-stats-1A2B3C4D", "bpf-stats-1a2b3c4d.bak", "other"])
def test_stats_without_a_runs_marker_are_somebody_elses(tree: Path, name: str | None) -> None:
    set_stats(tree, "1\n")
    if name is not None:
        add_stats_marker(tree, name)

    assert stale.find_stale(host_of(tree)).resources == ()


def test_only_the_markers_of_runs_are_removed(
    tree: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    add_stats_marker(tree)
    add_stats_marker(tree, "bpf-stats-00000000")
    sysctl = add_stats_marker(tree, "other")
    use_host(monkeypatch, host_of(tree))

    assert cli.main(["cleanup", "--stale", "--yes"]) == ExitCode.OK

    assert "Stale resources: 1" in capsys.readouterr().out  # one sysctl, whoever turned it on
    assert [p.name for p in (tree / "run/netbench").iterdir()] == ["other"]
    assert sysctl.read_text() == "0\n"


def test_stats_that_are_off_again_only_lose_their_marker(
    tree: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    add_stats_marker(tree, stats="0\n")
    use_host(monkeypatch, host_of(tree))

    assert cli.main(["cleanup", "--stale", "--yes"]) == ExitCode.OK

    assert f"already gone {STATS}" in capsys.readouterr().out
    assert not (tree / "run/netbench").exists()


def test_stats_that_cannot_be_turned_off_keep_their_marker(
    tree: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    sysctl = add_stats_marker(tree)
    sysctl.unlink()
    sysctl.mkdir()  # cannot be written, even by root
    use_host(monkeypatch, host_of(tree))

    assert cli.main(["cleanup", "--stale", "--yes"]) == ExitCode.CLEANUP_FAILED

    assert (
        f"sudo sysctl -w {STATS}=0 && sudo rm -f /run/netbench/{MARKER}" in capsys.readouterr().err
    )
    assert (tree / "run/netbench" / MARKER).exists()


def test_the_stats_of_a_run_in_progress_are_left_on(
    tree: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    sysctl = add_stats_marker(tree)
    add_process(tree, 77, "netbench", "run", "lab.yaml")
    use_host(monkeypatch, host_of(tree))

    assert cli.main(["cleanup", "--stale", "--yes"]) == ExitCode.ENVIRONMENT
    assert sysctl.read_text() == "1\n"
