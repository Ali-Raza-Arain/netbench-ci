# Covers: NFR-COMP-002, ADAPTER_SPEC § 3 (pin names)
"""Finding a program's section, for tools that know programs only by section (T6.2)."""

from pathlib import Path

import pytest
from helpers.elf import elf_object

from netbench_ci.bpfobject import only_program_section

BUILD = Path(__file__).parents[2] / "bpf" / "build"


def section(tmp_path: Path, data: bytes, program: str = "xdp_a") -> str | None:
    path = tmp_path / "object.o"
    path.write_bytes(data)
    return only_program_section(path, program)


@pytest.mark.parametrize("order", ["<", ">"], ids=["little-endian", "big-endian"])
def test_a_program_alone_in_its_section_is_found(tmp_path: Path, order: str) -> None:
    data = elf_object([("xdp_a", "xdp"), ("xdp_b", "xdp/b"), ("helper", ".text")], order=order)

    assert section(tmp_path, data) == "xdp"
    assert section(tmp_path, data, "xdp_b") == "xdp/b"


def test_a_section_with_two_functions_names_neither(tmp_path: Path) -> None:
    assert section(tmp_path, elf_object([("xdp_a", "xdp"), ("xdp_b", "xdp")])) is None


def test_an_unknown_program_has_no_section(tmp_path: Path) -> None:
    assert section(tmp_path, elf_object([("xdp_b", "xdp")])) is None


def test_a_missing_file_has_no_section(tmp_path: Path) -> None:
    assert only_program_section(tmp_path / "none.o", "xdp_a") is None


def test_a_damaged_object_is_no_crash(tmp_path: Path) -> None:
    data = elf_object([("xdp_a", "xdp")])
    for end in range(len(data)):
        assert section(tmp_path, data[:end]) in (None, "xdp")  # the last bytes are never read
    for at in range(len(data)):  # any byte can be wrong: an answer or None, never an exception
        section(tmp_path, data[:at] + b"\xff" + data[at + 1 :])


@pytest.mark.parametrize("name", ["xdp_pass", "xdp_drop", "xdp_parse_drop"])
def test_the_sample_programs_as_clang_builds_them(name: str) -> None:
    path = BUILD / f"{name}.bpf.o"
    if not path.exists():
        pytest.skip("needs make -C bpf")
    assert only_program_section(path, name) == "xdp"
