# Covers: TESTING_STRATEGY § 4 ("Captured, not invented"), ADAPTER_SPEC § 6
"""Output captured from real tools: where it came from, and that it is what the spec says."""

import json
from pathlib import Path

import pytest
from helpers.tool_output import TOOL_OUTPUT

CAPTURED = sorted(
    path
    for path in TOOL_OUTPUT.rglob("*.txt")
    if not path.name.endswith((".synthetic.txt", ".stderr.txt"))
)
BPFTOOL = TOOL_OUTPUT / "bpftool" / "7.4.0"
REQUIRED = {"tool_version", "kernel", "distro", "captured_at", "argv"}


def stem(path: Path) -> str:
    return str(path.relative_to(TOOL_OUTPUT))


def meta_of(name: str) -> dict[str, object]:
    meta: dict[str, object] = json.loads(
        (BPFTOOL / f"{name}.txt.meta.json").read_text(encoding="utf-8")
    )
    return meta


@pytest.mark.parametrize("path", CAPTURED, ids=stem)
def test_each_capture_says_where_it_came_from(path: Path) -> None:
    meta = json.loads(path.with_name(f"{path.name}.meta.json").read_text(encoding="utf-8"))

    assert meta.keys() >= REQUIRED
    assert meta["argv"]


@pytest.mark.parametrize("path", sorted(TOOL_OUTPUT.rglob("*")), ids=stem)
def test_a_capture_names_no_person_or_machine(path: Path) -> None:
    # The repository can become public, and the sdist on PyPI (which holds the tests) is public.
    if path.is_file():
        text = path.read_text(encoding="utf-8")
        assert "/home/" not in text
        assert "ubuntu@" not in text


def test_a_run_prints_exactly_the_two_numbers_the_adapter_reads() -> None:
    for name, retval in (("prog-run.pass", 2), ("prog-run.drop", 1), ("prog-run.drop-1500", 1)):
        output = json.loads((BPFTOOL / f"{name}.txt").read_text(encoding="utf-8"))
        assert set(output) == {"retval", "duration"}
        assert output["retval"] == retval
        assert isinstance(output["duration"], int)
        assert output["duration"] > 0


@pytest.mark.parametrize(
    "name",
    [
        "prog-run.error-missing-program",
        "prog-run.error-missing-frame",
        "prog-run.error-frame-too-small",
        "prog-run.error-frame-too-big",
        "prog-run.error-not-root",
    ],
)
def test_a_failed_run_is_json_on_stdout_and_a_nonzero_exit(name: str) -> None:
    output = json.loads((BPFTOOL / f"{name}.txt").read_text(encoding="utf-8"))

    assert set(output) == {"error"}
    assert meta_of(name)["exit_code"] != 0


@pytest.mark.parametrize(
    "name",
    [
        "prog-loadall.error-bad-object",
        "prog-loadall.error-missing-object",
        "prog-loadall.error-pin-exists",
        "prog-loadall.error-not-root",
        "prog-loadall.error-no-bpffs",
    ],
)
def test_a_failed_load_is_on_stderr_with_nothing_on_stdout(name: str) -> None:
    assert (BPFTOOL / f"{name}.txt").read_text(encoding="utf-8") == ""
    assert (BPFTOOL / f"{name}.stderr.txt").read_text(encoding="utf-8").strip()
    assert meta_of(name)["exit_code"] != 0


def test_the_parse_programs_need_cap_perfmon() -> None:
    # What decided the required capabilities (ADAPTER_SPEC § 3).
    assert meta_of("caps.bpf-net_admin.loadall.xdp_pass")["exit_code"] == 0
    assert meta_of("caps.bpf-net_admin.loadall.xdp_parse_drop")["exit_code"] != 0
    assert meta_of("caps.bpf-net_admin-perfmon.loadall.xdp_parse_drop")["exit_code"] == 0
    assert meta_of("caps.sys_admin.loadall.xdp_parse_drop")["exit_code"] == 0
    assert meta_of("caps.bpf.loadall.xdp_pass")["exit_code"] != 0
    refused = BPFTOOL / "caps.bpf-net_admin.loadall.xdp_parse_drop.stderr.txt"
    assert "pointer arithmetic with it prohibited" in refused.read_text(encoding="utf-8")


def test_capabilities_are_not_enough_without_uid_0() -> None:
    for name in ("caps.nonroot.mkdir", "caps.nonroot.loadall"):
        assert "Permission denied" in (BPFTOOL / f"{name}.stderr.txt").read_text(encoding="utf-8")


def test_the_pin_name_is_the_whole_function_name() -> None:
    # Captured in T2.2, before the slow program took the name xdp_parse_drop (2026-12-04): the
    # capture still shows how bpftool treats a name over 15 characters.
    pins = (BPFTOOL / "ls-pins.xdp_parse_drop_slow.txt").read_text(encoding="utf-8").split()
    shown = json.loads((BPFTOOL / "prog-show.long-name.txt").read_text(encoding="utf-8"))

    assert pins == ["xdp_parse_drop_slow"]
    assert shown["name"] == "xdp_parse_drop_slow"


def test_a_pin_path_outside_bpffs_gets_a_mount_there() -> None:
    # Threat T11: this is why the preflight requires bpffs and the pin dir is always under it.
    meta = meta_of("prog-loadall.not-on-bpffs-mounts-it")

    assert meta["exit_code"] == 0
    assert "mounted bpffs" in str(meta["note"])
