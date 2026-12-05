# Covers: F-08, ADR-0008
"""Sample XDP programs: sources, built objects, and parsing behavior. No root, no BPF loading.

Whether the kernel verifier accepts the programs can only be proven by loading them (T2.2).
"""

import ctypes
import re
import shutil
import struct
import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest

from netbench_ci.packets import build

ROOT = Path(__file__).parents[2]
BPF = ROOT / "bpf"
HARNESS = ROOT / "tests" / "fixtures" / "bpf" / "harness.c"
PROGRAMS = ["xdp_drop", "xdp_parse_drop", "xdp_parse_drop_slow", "xdp_pass"]
XDP_DROP, XDP_PASS = 1, 2
CLANG, MAKE = shutil.which("clang"), shutil.which("make")

needs_toolchain = pytest.mark.skipif(
    not (CLANG and MAKE and Path("/usr/include/bpf/bpf_endian.h").exists()),
    reason="needs clang, make and libbpf-dev",
)


# --- sources ------------------------------------------------------------------------------------


def test_the_expected_programs_exist() -> None:
    assert sorted(p.name.removesuffix(".bpf.c") for p in BPF.glob("*.bpf.c")) == PROGRAMS


@pytest.mark.parametrize("name", [*(f"{p}.bpf.c" for p in PROGRAMS), "xdp_parse.h", "Makefile"])
def test_every_file_has_the_dual_license_spdx_line(name: str) -> None:
    first_line = (BPF / name).read_text(encoding="utf-8").splitlines()[0]
    assert "SPDX-License-Identifier: (GPL-2.0-only OR BSD-2-Clause)" in first_line


# The slow build keeps the program name of the one it slows down, so the two can be compared.
FUNCTION = {program: program for program in PROGRAMS} | {"xdp_parse_drop_slow": "xdp_parse_drop"}


@pytest.mark.parametrize("program", PROGRAMS)
def test_section_license_and_function_name(program: str) -> None:
    source = (BPF / f"{program}.bpf.c").read_text(encoding="utf-8")
    assert source.count('SEC("xdp")') == 1
    assert 'char LICENSE[] SEC("license") = "Dual BSD/GPL";' in source
    function = FUNCTION[program]
    assert re.search(rf'SEC\("xdp"\)\nint {function}\(struct xdp_md \*ctx\)\n', source)


@pytest.mark.parametrize("program", ["xdp_parse_drop", "xdp_parse_drop_slow"])
def test_parse_programs_return_the_tested_decision(program: str) -> None:
    # The harness cannot run the program bodies, so tie them to the logic it does run.
    source = (BPF / f"{program}.bpf.c").read_text(encoding="utf-8")
    assert source.count("return ") == 1
    assert "return parse_drop_action(data, data_end);" in source


def test_the_license_split_is_explained() -> None:
    note = (BPF / "LICENSE").read_text(encoding="utf-8")
    assert "GPL-2.0-only OR BSD-2-Clause" in note
    assert "Apache-2.0" in note
    assert "GPL-2.0-only.txt" in note  # the full text ships with the code (GPLv2 section 1)
    gpl = (BPF / "GPL-2.0-only.txt").read_text(encoding="utf-8")
    assert "GNU GENERAL PUBLIC LICENSE" in gpl
    assert "Version 2, June 1991" in gpl
    assert "END OF TERMS AND CONDITIONS" in gpl
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "bpf/LICENSE" in readme


# --- built objects ------------------------------------------------------------------------------


def elf_sections(data: bytes) -> dict[str, bytes]:
    """Name → content of every section of a 64-bit little-endian ELF file."""
    shoff = struct.unpack_from("<Q", data, 0x28)[0]
    shentsize, shnum, shstrndx = struct.unpack_from("<HHH", data, 0x3A)
    headers = [struct.unpack_from("<IIQQQQ", data, shoff + i * shentsize) for i in range(shnum)]
    strings = data[headers[shstrndx][4] : headers[shstrndx][4] + headers[shstrndx][5]]
    sections = {}
    for name_offset, _, _, _, offset, size in headers:
        name = strings[name_offset : strings.index(b"\0", name_offset)].decode()
        sections[name] = data[offset : offset + size]
    return sections


def run_make(directory: Path) -> None:
    assert MAKE is not None
    # Fixed argv, resolved tool; no shell.
    subprocess.run(  # noqa: S603
        [MAKE, "-s", "-C", str(directory)], check=True, capture_output=True, text=True, timeout=120
    )


@pytest.fixture(scope="module")
def built(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A private copy of bpf/ with its objects built, so the repository stays untouched."""
    copy = Path(
        shutil.copytree(
            BPF, tmp_path_factory.mktemp("first") / "bpf", ignore=shutil.ignore_patterns("build")
        )
    )
    run_make(copy)
    return copy / "build"


@needs_toolchain
@pytest.mark.parametrize("program", PROGRAMS)
def test_object_is_a_little_endian_bpf_elf(built: Path, program: str) -> None:
    data = (built / f"{program}.bpf.o").read_bytes()
    assert data[:4] == b"\x7fELF"
    assert data[4:6] == bytes([2, 1])  # 64-bit, little-endian (ADR-0008: bpfel)
    assert struct.unpack_from("<H", data, 0x12)[0] == 247  # EM_BPF


@needs_toolchain
@pytest.mark.parametrize("program", PROGRAMS)
def test_object_has_the_sections_a_loader_needs(built: Path, program: str) -> None:
    sections = elf_sections((built / f"{program}.bpf.o").read_bytes())
    assert sections["xdp"]
    assert sections["license"] == b"Dual BSD/GPL\0"
    assert ".BTF" in sections
    assert f"\0{FUNCTION[program]}\0".encode() in sections[".strtab"]


@needs_toolchain
def test_the_slow_program_really_has_more_code(built: Path) -> None:
    def code_size(program: str) -> int:
        return len(elf_sections((built / f"{program}.bpf.o").read_bytes())["xdp"])

    assert code_size("xdp_pass") < code_size("xdp_parse_drop") < code_size("xdp_parse_drop_slow")


@needs_toolchain
def test_objects_do_not_depend_on_the_build_directory(built: Path, tmp_path: Path) -> None:
    other = Path(
        shutil.copytree(BPF, tmp_path / "elsewhere", ignore=shutil.ignore_patterns("build"))
    )
    run_make(other)
    for program in PROGRAMS:
        data = (other / "build" / f"{program}.bpf.o").read_bytes()
        assert data == (built / f"{program}.bpf.o").read_bytes(), program
        assert str(tmp_path).encode() not in data  # a build path can contain a user name


# --- parsing behavior (host build of bpf/xdp_parse.h) -------------------------------------------

Decide = Callable[[bytes], int]


@pytest.fixture(scope="module")
def library(tmp_path_factory: pytest.TempPathFactory) -> ctypes.CDLL:
    assert CLANG is not None
    output = tmp_path_factory.mktemp("harness") / "harness.so"
    # Fixed argv, resolved tool; no shell.
    subprocess.run(  # noqa: S603
        [
            CLANG,
            "-O1",
            "-shared",
            "-fPIC",
            "-Wall",
            "-Werror",
            f"-I{BPF}",
            str(HARNESS),
            "-o",
            str(output),
        ],
        check=True,
        capture_output=True,
        text=True,
        timeout=120,
    )
    lib = ctypes.CDLL(str(output))
    for function in (lib.parse_drop, lib.parse_drop_slow):
        function.restype = ctypes.c_int
        function.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    return lib


def call(function: Callable[[int, int], int], frame: bytes) -> int:
    buffer = ctypes.create_string_buffer(frame, max(len(frame), 1))
    start = ctypes.addressof(buffer)
    return function(start, start + len(frame))


@pytest.fixture(params=["parse_drop", "parse_drop_slow"])
def decide(library: ctypes.CDLL, request: pytest.FixtureRequest) -> Decide:
    function = getattr(library, request.param)
    return lambda frame: call(function, frame)


def patched(frame: bytes, offset: int, value: bytes) -> bytes:
    return frame[:offset] + value + frame[offset + len(value) :]


def ipv4_udp(dst_port: int = 9, **fields: object) -> bytes:
    return build("ipv4_udp", 64, {"dst_port": dst_port, **fields})


def with_ipv4_options(dst_port: int, options: bytes) -> bytes:
    """A frame with IHL 6: four option bytes between the IPv4 and UDP headers."""
    frame = ipv4_udp(dst_port)
    return patched(frame[:34] + options + frame[34:], 14, b"\x46")


CASES = {
    "ipv4 udp to port 9": (ipv4_udp(9), XDP_DROP),
    "ipv4 udp to port 53": (ipv4_udp(53), XDP_PASS),
    "ipv4 udp from port 9 to 53": (ipv4_udp(53, src_port=9), XDP_PASS),
    "ipv4 udp to port 2304 (9 byte-swapped)": (ipv4_udp(2304), XDP_PASS),
    "ipv4 udp 1500 bytes": (build("ipv4_udp", 1500, {"dst_port": 9}), XDP_DROP),
    "ipv6 udp to port 9": (build("ipv6_udp", 80, {"dst_port": 9}), XDP_DROP),
    "ipv6 udp to port 53": (build("ipv6_udp", 80, {"dst_port": 53}), XDP_PASS),
    "ipv4 tcp to port 9": (build("ipv4_tcp", 64, {"dst_port": 9}), XDP_PASS),
    "ipv6 tcp to port 9": (build("ipv6_tcp", 80, {"dst_port": 9}), XDP_PASS),
    "arp": (patched(ipv4_udp(9), 12, b"\x08\x06"), XDP_PASS),
    "vlan tag": (patched(ipv4_udp(9), 12, b"\x81\x00"), XDP_PASS),
    "ipv4 version field is not 4": (patched(ipv4_udp(9), 14, b"\x65"), XDP_PASS),
    "ihl below 5": (patched(ipv4_udp(9), 14, b"\x44"), XDP_PASS),
    "ipv4 options, port 9 after them": (with_ipv4_options(9, bytes(4)), XDP_DROP),
    "ipv4 options that look like port 9": (with_ipv4_options(53, b"\0\0\0\x09"), XDP_PASS),
    "ihl 15 reaches past the frame": (patched(ipv4_udp(9), 14, b"\x4f"), XDP_PASS),
    "first fragment (MF set)": (patched(ipv4_udp(9), 20, b"\x20\x00"), XDP_DROP),
    "don't fragment": (patched(ipv4_udp(9), 20, b"\x40\x00"), XDP_DROP),
    "later fragment": (patched(ipv4_udp(9), 20, b"\x00\x01"), XDP_PASS),
    "ipv6 extension header": (
        patched(build("ipv6_udp", 80, {"dst_port": 9}), 20, b"\x00"),
        XDP_PASS,
    ),
    "empty frame": (b"", XDP_PASS),
}


@needs_toolchain
@pytest.mark.parametrize(("frame", "action"), CASES.values(), ids=CASES.keys())
def test_parse_programs_return_the_expected_action(
    decide: Decide, frame: bytes, action: int
) -> None:
    assert decide(frame) == action


@needs_toolchain
@pytest.mark.parametrize(
    ("frame", "headers"),
    [
        (build("ipv4_udp", 62, {"dst_port": 9}), 42),
        (build("ipv6_udp", 82, {"dst_port": 9}), 62),
        (with_ipv4_options(9, bytes(4)), 46),
    ],
    ids=["ipv4", "ipv6", "ipv4 with options"],
)
def test_a_frame_is_dropped_only_when_the_whole_udp_header_is_there(
    decide: Decide, frame: bytes, headers: int
) -> None:
    for length in range(len(frame) + 1):
        expected = XDP_DROP if length >= headers else XDP_PASS
        assert decide(frame[:length]) == expected, length
