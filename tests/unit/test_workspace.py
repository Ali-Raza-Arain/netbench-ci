# Covers: FR-RES-004, F-32
"""What a shared document may say about where a file is."""

import os
from pathlib import Path

import pytest

from netbench_ci.workspace import (
    Destination,
    Owner,
    destination,
    give_back,
    portable_from_here,
    portable_path,
    sudo_owner,
)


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


# --- giving files back to the user behind sudo (F-32) ---------------------------------------------
# Covers: F-32

ARABIC_1000 = "".join(map(chr, (0x661, 0x660, 0x660, 0x660)))


@pytest.mark.parametrize(
    ("euid", "environ", "expected"),
    [
        (0, {"SUDO_UID": "1000", "SUDO_GID": "1001"}, Owner(1000, 1001)),
        (1000, {"SUDO_UID": "1000", "SUDO_GID": "1001"}, None),  # not root: it owns what it made
        (0, {}, None),  # root, not through sudo
        (0, {"SUDO_UID": "1000"}, None),  # half of it
        (0, {"SUDO_GID": "1000"}, None),
        (0, {"SUDO_UID": "0", "SUDO_GID": "0"}, None),  # sudo from root
        (0, {"SUDO_UID": "", "SUDO_GID": ""}, None),
        (0, {"SUDO_UID": "-1", "SUDO_GID": "1000"}, None),
        (0, {"SUDO_UID": "1000 ", "SUDO_GID": "1000"}, None),
        (0, {"SUDO_UID": ARABIC_1000, "SUDO_GID": "1000"}, None),  # digits, not ASCII
        (0, {"SUDO_UID": "99999999999", "SUDO_GID": "1000"}, None),  # longer than an id
    ],
)
def test_files_go_back_only_to_a_plain_user_behind_sudo(
    euid: int, environ: dict[str, str], expected: Owner | None
) -> None:
    assert sudo_owner(euid=euid, environ=environ) == expected


ME = Owner(os.geteuid(), os.getegid())
as_root = pytest.mark.skipif(os.geteuid() == 0, reason="the user's tree is the test user's")


class Recorder:
    """Stands in for ``os.fchown``: notes which file each call would change."""

    def __init__(self, fail: str | None = None) -> None:
        self.changed: list[Path] = []
        self.fail = fail

    def __call__(self, descriptor: int, uid: int, gid: int) -> None:
        assert (uid, gid) == (ME.uid, ME.gid)
        path = Path(f"/proc/self/fd/{descriptor}").readlink()
        if path.name == self.fail:
            raise PermissionError(1, "Operation not permitted")
        self.changed.append(path)


def test_a_destination_resolves_dot_dot_and_lists_what_is_missing(tmp_path: Path) -> None:
    (tmp_path / "a").mkdir()

    found = destination(tmp_path / "new" / ".." / "a" / "b" / "c")

    assert found.anchor == tmp_path / "a"
    assert found.below == ("b", "c")
    info = (tmp_path / "a").stat()
    assert found.identity == (info.st_dev, info.st_ino)


def test_a_destination_resolves_links(tmp_path: Path) -> None:
    (tmp_path / "real").mkdir()
    (tmp_path / "link").symlink_to(tmp_path / "real")

    assert destination(tmp_path / "link" / "x") == destination(tmp_path / "real" / "x")


def test_a_destination_that_cannot_be_read_gives_nothing_back(tmp_path: Path) -> None:
    found = destination(tmp_path / "bad\0name")

    assert found.identity is None
    assert give_back([(found, ["x"])], ME, Recorder()) == []


def made_by_a_run(tmp_path: Path) -> tuple[Destination, Destination, Path]:
    """``work/runs/r1`` and ``work/results/x.json``, made after their destinations were seen."""
    runs, results = (
        destination(tmp_path / "work" / "runs"),
        destination(tmp_path / "work" / "results"),
    )
    run_dir = tmp_path / "work" / "runs" / "r1"
    (run_dir / "samples").mkdir(parents=True)
    (run_dir / "samples" / "0.stdout").write_text("x")
    (run_dir / "pkt").write_text("x")
    (tmp_path / "work" / "results").mkdir()
    (tmp_path / "work" / "results" / "x.json").write_text("{}")
    return runs, results, run_dir


@as_root
def test_everything_made_goes_back_children_before_parents(tmp_path: Path) -> None:
    runs, results, _ = made_by_a_run(tmp_path)
    recorder = Recorder()

    problems = give_back([(runs, ["r1"]), (results, ["x.json"])], ME, recorder)

    work = tmp_path / "work"
    assert problems == []
    assert set(recorder.changed) == {work, *work.rglob("*")}
    assert len(recorder.changed) == len(set(recorder.changed))
    for path in recorder.changed:
        for parent in path.parents:
            if parent in recorder.changed:
                assert recorder.changed.index(path) < recorder.changed.index(parent)
    assert tmp_path not in recorder.changed


@as_root
def test_a_directory_that_was_there_keeps_its_owner(tmp_path: Path) -> None:
    (tmp_path / "work").mkdir()
    runs, _, run_dir = made_by_a_run(tmp_path)
    recorder = Recorder()

    give_back([(runs, ["r1"])], ME, recorder)

    assert tmp_path / "work" / "runs" in recorder.changed
    assert run_dir in recorder.changed
    assert tmp_path / "work" not in recorder.changed


@as_root
def test_outside_the_users_tree_nothing_changes_owner(tmp_path: Path) -> None:
    runs, _, _ = made_by_a_run(tmp_path)
    recorder = Recorder()
    someone_else = Owner(ME.uid + 1, ME.gid)

    def refuse(descriptor: int, uid: int, gid: int) -> None:
        raise AssertionError("nothing may change owner")

    assert give_back([(runs, ["r1"])], someone_else, refuse) == []
    assert recorder.changed == []


@as_root
def test_an_anchor_replaced_during_the_run_is_left_alone(tmp_path: Path) -> None:
    (tmp_path / "out").mkdir()
    seen = destination(tmp_path / "out")
    (tmp_path / "out").rename(tmp_path / "old")
    (tmp_path / "out").mkdir()
    (tmp_path / "out" / "x.json").write_text("{}")
    recorder = Recorder()

    problems = give_back([(seen, ["x.json"])], ME, recorder)

    assert recorder.changed == []
    assert problems == [f"{tmp_path / 'out'}: replaced during the run, so left alone"]


@as_root
def test_a_created_directory_swapped_for_a_link_is_not_followed(tmp_path: Path) -> None:
    # The review's attack: `--output out/passwd`, and `out` becomes a link to /etc mid-run.
    elsewhere = tmp_path / "etc"
    elsewhere.mkdir()
    (elsewhere / "passwd").write_text("root:x:0:0")
    seen = destination(tmp_path / "out")
    (tmp_path / "out").symlink_to(elsewhere)
    recorder = Recorder()

    problems = give_back([(seen, ["passwd"])], ME, recorder)

    assert recorder.changed == []
    assert len(problems) == 1
    assert problems[0].startswith(f"{tmp_path / 'out'}: ")


@as_root
def test_a_link_inside_is_neither_followed_nor_changed(tmp_path: Path) -> None:
    runs, _, run_dir = made_by_a_run(tmp_path)
    (tmp_path / "secret").write_text("x")
    (run_dir / "link").symlink_to(tmp_path / "secret")
    recorder = Recorder()

    assert give_back([(runs, ["r1"])], ME, recorder) == []

    assert run_dir / "link" not in recorder.changed
    assert tmp_path / "secret" not in recorder.changed


@as_root
def test_a_file_with_other_hard_links_is_left_alone(tmp_path: Path) -> None:
    runs, _, run_dir = made_by_a_run(tmp_path)
    (tmp_path / "shadow").write_text("x")
    os.link(tmp_path / "shadow", run_dir / "pkt2")
    recorder = Recorder()

    problems = give_back([(runs, ["r1"])], ME, recorder)

    assert problems == [f"{run_dir / 'pkt2'}: has other hard links, so left alone"]
    assert tmp_path / "shadow" not in recorder.changed
    assert run_dir in recorder.changed


@as_root
def test_a_fifo_is_skipped_without_blocking(tmp_path: Path) -> None:
    runs, _, run_dir = made_by_a_run(tmp_path)
    os.mkfifo(run_dir / "fifo")
    recorder = Recorder()

    assert give_back([(runs, ["r1"])], ME, recorder) == []

    assert run_dir / "fifo" not in recorder.changed


@as_root
def test_what_this_process_did_not_make_is_left_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runs, results, _ = made_by_a_run(tmp_path)
    monkeypatch.setattr(os, "geteuid", lambda: ME.uid + 1)
    recorder = Recorder()

    problems = give_back([(runs, ["r1"]), (results, ["x.json"])], ME, recorder)

    assert recorder.changed == []
    assert problems == [f"{tmp_path / 'work'}: not made by this run, so left alone"] * 2


@as_root
def test_a_name_that_was_never_made_is_not_a_problem(tmp_path: Path) -> None:
    runs, results, _ = made_by_a_run(tmp_path)

    assert give_back([(runs, ["gone"]), (results, ["gone.json"])], ME, Recorder()) == []


@as_root
def test_a_failed_change_is_reported_and_the_rest_goes_on(tmp_path: Path) -> None:
    runs, _, run_dir = made_by_a_run(tmp_path)
    recorder = Recorder(fail="pkt")

    problems = give_back([(runs, ["r1"])], ME, recorder)

    assert problems == [f"{run_dir / 'pkt'}: Operation not permitted"]
    assert run_dir in recorder.changed


@as_root
def test_the_real_fchown_works_on_what_this_process_made(tmp_path: Path) -> None:
    runs, results, _ = made_by_a_run(tmp_path)

    assert give_back([(runs, ["r1"]), (results, ["x.json"])], ME) == []
