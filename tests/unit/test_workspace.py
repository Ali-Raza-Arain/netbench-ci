# Covers: FR-RES-004
"""What a shared document may say about where a file is."""

from pathlib import Path

import pytest

from netbench_ci.workspace import portable_from_here, portable_path


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("/work/repo/bpf/x.o", "bpf/x.o"),
        ("/work/repo/x.o", "x.o"),
        ("/work/other/x.o", "x.o"),
        ("/home/you/secret-project/x.o", "x.o"),
        ("/work/repo/../other/x.o", "x.o"),
    ],
)
def test_inside_the_directory_a_relative_path_outside_only_the_name(
    path: str, expected: str
) -> None:
    assert portable_path(Path(path), Path("/work/repo")) == expected


def test_a_relative_path_counts_from_the_working_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)

    assert portable_path(Path("a/b.json"), tmp_path) == "a/b.json"
    assert portable_path(Path("../b.json"), tmp_path) == "b.json"


def test_a_symlink_to_the_working_directory_does_not_confuse_it(tmp_path: Path) -> None:
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    link.symlink_to(real)

    assert portable_path(real / "x.o", link) == "x.o"


def test_portable_from_here_names_only_the_file_if_the_working_directory_was_removed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def removed() -> str:
        raise FileNotFoundError(2, "No such file or directory")

    monkeypatch.setattr("os.getcwd", removed)

    assert portable_from_here(Path("/home/someone/secret/result.json")) == "result.json"
