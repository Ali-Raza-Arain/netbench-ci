# Covers: FR-CFG-010
"""What the wheel must hold (ADR-0008, ADR-0009): build hook checks and license metadata."""

import importlib.util
import os
import tomllib
from pathlib import Path

import pytest

REPO = Path(__file__).parents[2]
_SPEC = importlib.util.spec_from_file_location("hatch_build", REPO / "hatch_build.py")
assert _SPEC is not None and _SPEC.loader is not None
hatch_build = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(hatch_build)
SOURCES = ("xdp_a.bpf.c", "xdp_b.bpf.c")


def tree(tmp_path: Path) -> Path:
    """A complete project: two sources, a header, their objects and a scenario."""
    bpf = tmp_path / "bpf"
    (bpf / "build").mkdir(parents=True)
    (bpf / "common.h").write_text("")
    for source in SOURCES:
        (bpf / source).write_text("")
        (bpf / "build" / source.replace(".c", ".o")).write_bytes(b"\x7fELF rest")
    (tmp_path / "scenarios").mkdir()
    (tmp_path / "scenarios" / "s.yaml").write_text("")
    later = (bpf / "common.h").stat().st_mtime + 10
    for built in (bpf / "build").iterdir():
        os.utime(built, (later, later))
    return tmp_path


def test_a_complete_tree_has_nothing_missing(tmp_path: Path) -> None:
    assert hatch_build.missing_objects(tree(tmp_path)) == []


def test_a_missing_object_is_named(tmp_path: Path) -> None:
    root = tree(tmp_path)
    (root / "bpf" / "build" / "xdp_b.bpf.o").unlink()

    assert hatch_build.missing_objects(root) == ["bpf/build/xdp_b.bpf.o is missing"]


def test_an_object_that_is_not_elf_is_named(tmp_path: Path) -> None:
    root = tree(tmp_path)
    (root / "bpf" / "build" / "xdp_a.bpf.o").write_bytes(b"text")

    assert hatch_build.missing_objects(root) == ["bpf/build/xdp_a.bpf.o is not an ELF object"]


@pytest.mark.parametrize("changed", ["xdp_a.bpf.c", "common.h"])
def test_an_object_older_than_a_source_or_header_is_stale(tmp_path: Path, changed: str) -> None:
    root = tree(tmp_path)
    newer = (root / "bpf" / "build" / "xdp_a.bpf.o").stat().st_mtime + 5
    os.utime(root / "bpf" / changed, (newer, newer))

    problems = hatch_build.missing_objects(root)

    assert "bpf/build/xdp_a.bpf.o is older than its sources" in problems


def test_no_sources_and_no_scenarios_are_problems_too(tmp_path: Path) -> None:
    assert hatch_build.missing_objects(tmp_path) == [
        "no bpf/*.bpf.c sources",
        "no scenarios/*.yaml",
    ]


def test_the_license_metadata_is_the_adr_0008_expression() -> None:
    project = tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))["project"]

    assert project["license"] == "Apache-2.0 AND (GPL-2.0-only OR BSD-2-Clause)"
    assert project["license-files"] == ["LICENSE", "bpf/LICENSE", "bpf/GPL-2.0-only.txt"]
    assert all((REPO / name).is_file() for name in project["license-files"])


def test_the_sdist_carries_the_objects_and_the_hook() -> None:
    hatch = tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))["tool"]["hatch"]
    sdist = hatch["build"]["targets"]["sdist"]

    assert "/hatch_build.py" in sdist["include"]
    assert sdist["artifacts"] == ["/bpf/build/*.bpf.o"]
    assert "custom" in hatch["build"]["targets"]["wheel"]["hooks"]
