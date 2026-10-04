# Covers: FR-BASE-001, FR-BASE-002, FR-BASE-003, FR-RES-002, FR-RUN-009
"""Saving, listing, showing and finding baselines, through the library and the command."""

import json
import os
import shutil
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from helpers.result_fixtures import RESULTS

from netbench_ci import cli
from netbench_ci.baselines import (
    list_baselines,
    load_baseline,
    render_list_text,
    render_text,
    resolve_baseline,
    save_baseline,
)
from netbench_ci.errors import HostEnvironmentError, InputError
from netbench_ci.exit_codes import ExitCode
from netbench_ci.issues import DocumentError
from netbench_ci.results import io
from netbench_ci.results.models import BaselineEnvelope, Result

SUCCESS = RESULTS / "result-v1-success.json"
FAILED = RESULTS / "result-v1-failed.json"
INTERRUPTED = RESULTS / "result-v1-interrupted.json"
NEWER_MINOR = RESULTS / "result-v1-newer-minor.json"
STAMP = "2026-11-02T10:00:00.000Z"


def now() -> datetime:
    return datetime(2026, 11, 2, 10, 0, tzinfo=UTC)


def save(workdir: Path, name: str = "main", result: Path = SUCCESS, **kwargs: Any) -> Path:
    return save_baseline(result, name, workdir, now=now, **kwargs)[1]


@pytest.fixture
def workdir(tmp_path: Path) -> Path:
    return tmp_path / "work"


# --- save (FR-BASE-001) ------------------------------------------------------------------------


def test_save_wraps_the_result_unchanged(workdir: Path) -> None:
    path = save(workdir)

    assert path == workdir / "baselines" / "main.json"
    envelope = io.load_document(path, expect=["netbench.baseline"])
    assert isinstance(envelope, BaselineEnvelope)
    assert envelope.name == "main"
    assert envelope.saved_at == STAMP
    assert envelope.saved_by_tool_version
    assert envelope.result == io.load_document(SUCCESS)
    stored = json.loads(path.read_text(encoding="utf-8"))["result"]
    assert stored == json.loads(SUCCESS.read_text(encoding="utf-8"))


def test_source_path_is_relative_to_the_working_directory(
    workdir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    copy = tmp_path / "results" / "a.json"
    copy.parent.mkdir()
    shutil.copy(SUCCESS, copy)
    monkeypatch.chdir(tmp_path)

    envelope, _ = save_baseline(copy, "main", workdir, now=now)

    assert envelope.source_path == "results/a.json"
    assert str(tmp_path) not in envelope.source_path


def test_a_source_outside_the_working_directory_leaks_no_path(
    workdir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A relative path from here to there would spell out the home directory: ../../home/you/x.json
    elsewhere = tmp_path / "somewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)

    envelope, _ = save_baseline(SUCCESS, "main", workdir, now=now)

    assert envelope.source_path == SUCCESS.name


def test_a_source_path_that_is_not_utf8_cannot_lose_the_baseline(
    workdir: Path, tmp_path: Path
) -> None:
    odd = Path(os.fsdecode(os.fsencode(tmp_path) + b"/caf\xe9.json"))
    shutil.copy(SUCCESS, odd)

    path = save_baseline(odd, "main", workdir, now=now)[1]

    assert isinstance(io.load_document(path), BaselineEnvelope)


@pytest.mark.parametrize("result", [FAILED, INTERRUPTED], ids=["failed", "interrupted"])
def test_only_a_successful_result_can_become_a_baseline(workdir: Path, result: Path) -> None:
    with pytest.raises(InputError, match="only a successful run") as caught:
        save(workdir, result=result)

    assert caught.value.exit_code == ExitCode.INVALID_INPUT
    assert not (workdir / "baselines" / "main.json").exists()


def test_a_result_of_a_newer_minor_version_is_refused(workdir: Path) -> None:
    # Loading drops the fields this version does not know, and the envelope promises "unchanged".
    with pytest.raises(InputError, match="newer") as caught:
        save(workdir, result=NEWER_MINOR)

    assert caught.value.hint
    assert not (workdir / "baselines" / "main.json").exists()


@pytest.mark.parametrize(
    "fixture", ["baseline-v1.json", "doctor-v1.json", "result-v2-unknown-major.json"]
)
def test_only_a_result_document_can_be_saved(workdir: Path, fixture: str) -> None:
    with pytest.raises(DocumentError):
        save(workdir, result=RESULTS / fixture)


def test_a_missing_or_broken_result_is_exit_2(workdir: Path, tmp_path: Path) -> None:
    broken = tmp_path / "broken.json"
    broken.write_text("{ not json", encoding="utf-8")

    for path in (tmp_path / "missing.json", broken):
        with pytest.raises(InputError) as caught:
            save(workdir, result=path)
        assert caught.value.exit_code == ExitCode.INVALID_INPUT


def test_an_existing_baseline_is_not_overwritten_without_force(workdir: Path) -> None:
    path = save(workdir)
    before = path.read_bytes()

    with pytest.raises(InputError, match="already exists") as caught:
        save_baseline(SUCCESS, "main", workdir, now=lambda: datetime(2030, 1, 1, tzinfo=UTC))

    assert caught.value.exit_code == ExitCode.INVALID_INPUT
    assert "--force" in str(caught.value.hint)
    assert path.read_bytes() == before


def test_force_overwrites(workdir: Path) -> None:
    path = save(workdir)

    envelope, again = save_baseline(
        SUCCESS, "main", workdir, force=True, now=lambda: datetime(2030, 1, 1, tzinfo=UTC)
    )

    assert again == path
    assert envelope.saved_at == "2030-01-01T00:00:00.000Z"
    assert io.load_document(path) == envelope


def test_force_never_writes_a_result_that_may_not_be_saved(workdir: Path) -> None:
    path = save(workdir)
    before = path.read_bytes()

    with pytest.raises(InputError):
        save(workdir, result=FAILED, force=True)

    assert path.read_bytes() == before


@pytest.mark.parametrize(
    "name",
    ["main", "A", "9", "main-1.2_rc", "x" * 64],
)
def test_good_names(workdir: Path, name: str) -> None:
    assert save(workdir, name=name) == workdir / "baselines" / f"{name}.json"


@pytest.mark.parametrize(
    "name",
    ["", ".hidden", "-x", "_x", "../evil", "a/b", "/etc/x", "a b", "x" * 65, "main\n", "caf\u00e9"],
)
def test_bad_names_are_refused_and_nothing_is_written(workdir: Path, name: str) -> None:
    with pytest.raises(InputError, match="baseline name") as caught:
        save(workdir, name=name)

    assert caught.value.exit_code == ExitCode.INVALID_INPUT
    assert caught.value.hint
    assert not workdir.exists()


def test_a_workdir_owned_by_another_user_is_refused(
    workdir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workdir.mkdir()
    someone_else = os.geteuid() + 1
    monkeypatch.setattr(os, "geteuid", lambda: someone_else)

    with pytest.raises(HostEnvironmentError, match="owned by"):
        save(workdir)


def test_a_workdir_that_cannot_be_written_is_exit_3(tmp_path: Path) -> None:
    blocker = tmp_path / "file"
    blocker.write_text("x", encoding="utf-8")

    with pytest.raises(HostEnvironmentError) as caught:
        save(blocker / "work")

    assert caught.value.exit_code == ExitCode.ENVIRONMENT


# --- list (FR-BASE-002) ------------------------------------------------------------------------


def test_listing_nothing_creates_nothing(workdir: Path) -> None:
    listing = list_baselines(workdir)

    assert listing.kind == "netbench.baseline_list"
    assert listing.baselines == []
    assert not workdir.exists()
    assert "no baselines" in render_list_text(listing, workdir)


def test_the_list_is_sorted_and_says_what_each_one_is(
    workdir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    save(workdir, name="alpha")
    save(workdir, name="zeta")
    real = Path.iterdir
    # Directories come back in no particular order, so make it the wrong one.
    monkeypatch.setattr(Path, "iterdir", lambda self: iter(sorted(real(self), reverse=True)))

    listing = list_baselines(workdir)

    assert [entry.name for entry in listing.baselines] == ["alpha", "zeta"]
    entry = listing.baselines[0]
    assert entry.status == "ok"
    assert entry.reason is None
    assert entry.saved_at == STAMP
    assert entry.scenario == "micro-xdp-parse-drop"
    assert entry.backend == "bpf_test_run"
    text = render_list_text(listing, workdir)
    assert "alpha" in text
    assert "micro-xdp-parse-drop" in text


@pytest.mark.parametrize(
    ("content", "reason"),
    [
        ("{ not json", "JSON"),
        ('{"kind": "netbench.doctor", "schema_version": "1.0"}', "expected netbench.baseline"),
    ],
    ids=["not json", "another document"],
)
def test_a_broken_file_is_listed_as_invalid_and_hides_nothing(
    workdir: Path, content: str, reason: str
) -> None:
    save(workdir, name="good")
    (workdir / "baselines" / "bad.json").write_text(content, encoding="utf-8")

    listing = list_baselines(workdir)

    assert [(entry.name, entry.status) for entry in listing.baselines] == [
        ("bad", "invalid"),
        ("good", "ok"),
    ]
    assert reason in str(listing.baselines[0].reason)
    assert "\n" not in str(
        listing.baselines[0].reason
    )  # one line: the problem, not the whole error
    assert listing.baselines[0].saved_at is None
    assert "invalid" in render_list_text(listing, workdir)


def test_a_copied_file_with_another_name_inside_is_invalid(workdir: Path) -> None:
    path = save(workdir, name="main")
    shutil.copy(path, path.with_name("copy.json"))

    entries = {entry.name: entry for entry in list_baselines(workdir).baselines}

    assert entries["copy"].status == "invalid"
    assert "main" in str(entries["copy"].reason)
    assert entries["main"].status == "ok"
    with pytest.raises(InputError, match="main"):
        load_baseline("copy", workdir)


def test_files_that_are_not_baselines_are_left_out(workdir: Path) -> None:
    save(workdir)
    directory = workdir / "baselines"
    (directory / "notes.txt").write_text("x", encoding="utf-8")
    (directory / ".main.json.abcd.tmp").write_text("x", encoding="utf-8")
    (directory / ".hidden.json").write_text("x", encoding="utf-8")
    (directory / "sub.json").mkdir()

    assert [entry.name for entry in list_baselines(workdir).baselines] == ["main"]


def test_a_baselines_path_that_is_a_file_is_exit_3(workdir: Path) -> None:
    workdir.mkdir()
    (workdir / "baselines").write_text("x", encoding="utf-8")

    with pytest.raises(HostEnvironmentError) as caught:
        list_baselines(workdir)

    assert caught.value.exit_code == ExitCode.ENVIRONMENT


# --- finding a baseline (FR-BASE-003) ----------------------------------------------------------


def test_a_name_finds_the_stored_baseline(workdir: Path) -> None:
    path = save(workdir)

    found = resolve_baseline("main", workdir)

    assert found.name == "main"
    assert found.path == path
    assert found.result == io.load_document(SUCCESS)
    assert isinstance(found.document, BaselineEnvelope)


def test_a_path_can_name_an_envelope_anywhere(workdir: Path, tmp_path: Path) -> None:
    moved = tmp_path / "elsewhere.json"
    shutil.copy(save(workdir), moved)

    found = resolve_baseline(str(moved), workdir)

    assert found.name == "main"
    assert isinstance(found.document, BaselineEnvelope)


def test_a_path_can_name_a_plain_result(workdir: Path) -> None:
    found = resolve_baseline(str(SUCCESS), workdir)

    assert found.name is None
    assert isinstance(found.document, Result)
    assert found.result == io.load_document(SUCCESS)


@pytest.mark.parametrize("result", [FAILED, INTERRUPTED], ids=["failed", "interrupted"])
def test_a_plain_result_that_failed_is_refused_as_a_baseline(workdir: Path, result: Path) -> None:
    # FR-RUN-009: numbers from a failed run are not compared.
    with pytest.raises(InputError, match="only a successful run"):
        resolve_baseline(str(result), workdir)


def test_a_name_wins_over_a_file_of_that_name_and_says_so(
    workdir: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    save(workdir)
    monkeypatch.chdir(tmp_path)
    shutil.copy(SUCCESS, tmp_path / "main")

    found = resolve_baseline("main", workdir)

    assert found.name == "main"
    assert "./main" in caplog.text


def test_dot_slash_always_means_the_file(
    workdir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    save(workdir)
    monkeypatch.chdir(tmp_path)
    shutil.copy(SUCCESS, tmp_path / "main")

    found = resolve_baseline("./main", workdir)

    assert found.name is None
    assert isinstance(found.document, Result)


@pytest.mark.parametrize("reference", ["nope", "./nope.json", "a/b/c", "x" * 5000, ""])
def test_a_reference_that_finds_nothing_says_where_it_looked(workdir: Path, reference: str) -> None:
    with pytest.raises(InputError) as caught:
        resolve_baseline(reference, workdir)

    assert caught.value.exit_code == ExitCode.INVALID_INPUT
    assert "baseline list" in str(caught.value.hint)


def test_a_document_of_another_kind_is_refused(workdir: Path) -> None:
    with pytest.raises(DocumentError):
        resolve_baseline(str(RESULTS / "doctor-v1.json"), workdir)


def test_a_broken_stored_baseline_is_refused(workdir: Path) -> None:
    save(workdir)
    (workdir / "baselines" / "main.json").write_text("{ not json", encoding="utf-8")

    with pytest.raises(DocumentError):
        resolve_baseline("main", workdir)


# --- the text ----------------------------------------------------------------------------------


def test_show_tells_what_the_baseline_holds(workdir: Path) -> None:
    text = render_text(resolve_baseline(str(save(workdir)), workdir))

    assert text.startswith("Baseline main\n")
    assert "micro-xdp-parse-drop" in text
    assert "bpf_test_run" in text
    assert STAMP in text
    assert "prog_ns_per_packet" in text
    assert "median 18 ns" in text
    assert "n=5" in text
    assert "outliers" in text
    assert "XDP_DROP" in text


def test_show_of_a_plain_result_says_it_is_one() -> None:
    text = render_text(resolve_baseline(str(SUCCESS), Path("unused")))

    assert text.startswith("Result (not a saved baseline)\n")


def hostile_result(tmp_path: Path) -> Path:
    document = json.loads(SUCCESS.read_text(encoding="utf-8"))
    document["scenario"]["name"] = "evil\x1b[2K\nhidden"
    document["cases"][0]["name"] = "case\x1b[2K"
    path = tmp_path / "hostile.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    return path


def test_show_escapes_what_a_hostile_file_holds(workdir: Path, tmp_path: Path) -> None:
    text = render_text(resolve_baseline(str(hostile_result(tmp_path)), workdir))

    assert "\x1b" not in text
    assert "evil\\x1b[2K\\nhidden" in text
    assert "hidden\n" not in text


def test_list_escapes_what_a_hostile_file_holds(workdir: Path, tmp_path: Path) -> None:
    save(workdir, result=hostile_result(tmp_path))

    text = render_list_text(list_baselines(workdir), workdir)

    assert "\x1b" not in text
    assert text.count("\n") == 1


def test_a_metric_without_numbers_shows_why(workdir: Path, tmp_path: Path) -> None:
    document = json.loads(SUCCESS.read_text(encoding="utf-8"))
    metric = document["cases"][0]["metrics"][1]
    metric.update(status="unsupported", reason="not on this kernel", values=[], summary=None)
    metric["warmup_values"] = []
    path = tmp_path / "partial.json"
    path.write_text(json.dumps(document), encoding="utf-8")

    text = render_text(resolve_baseline(str(path), workdir))

    assert "unsupported: not on this kernel" in text


# --- the command -------------------------------------------------------------------------------


def run_cli(*argv: str) -> int:
    return cli.main(list(argv))


def test_the_commands_work_end_to_end(workdir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    home = str(workdir)

    assert run_cli("baseline", "save", str(SUCCESS), "--name", "main", "--workdir", home) == 0
    assert "main" in capsys.readouterr().out

    assert run_cli("baseline", "list", "--workdir", home) == 0
    assert "main" in capsys.readouterr().out

    assert run_cli("baseline", "show", "main", "--workdir", home) == 0
    assert "Baseline main" in capsys.readouterr().out


def test_workdir_works_before_the_command_too(
    workdir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run_cli("--workdir", str(workdir), "baseline", "save", str(SUCCESS), "--name", "a") == 0
    capsys.readouterr()
    assert run_cli("--workdir", str(workdir), "baseline", "show", "a") == 0


def test_the_default_workdir_is_dot_netbench(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)

    assert run_cli("baseline", "save", str(SUCCESS), "--name", "main") == 0

    assert (tmp_path / ".netbench" / "baselines" / "main.json").is_file()


def test_save_refusing_a_failed_result_is_exit_2_with_a_message(
    workdir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = run_cli("baseline", "save", str(FAILED), "--name", "x", "--workdir", str(workdir))

    assert code == ExitCode.INVALID_INPUT
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.startswith("error: ")


def test_force_is_a_flag_of_save(workdir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    home = str(workdir)
    assert run_cli("baseline", "save", str(SUCCESS), "--name", "m", "--workdir", home) == 0
    assert run_cli("baseline", "save", str(SUCCESS), "--name", "m", "--workdir", home) == 2
    assert (
        run_cli("baseline", "save", str(SUCCESS), "--name", "m", "--force", "--workdir", home) == 0
    )


def test_save_needs_a_name(capsys: pytest.CaptureFixture[str]) -> None:
    assert run_cli("baseline", "save", str(SUCCESS)) == ExitCode.INVALID_INPUT


def test_bare_baseline_is_a_usage_error(capsys: pytest.CaptureFixture[str]) -> None:
    assert run_cli("baseline") == ExitCode.INVALID_INPUT


@pytest.mark.parametrize("action", ["save", "list", "show"])
def test_every_baseline_command_has_help_with_an_example(
    action: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run_cli("baseline", action, "--help") == 0
    out = capsys.readouterr().out
    assert f"netbench baseline {action}" in out
    assert "example" in out.lower()


def test_list_json_is_exactly_one_document(
    workdir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    home = str(workdir)
    run_cli("baseline", "save", str(SUCCESS), "--name", "main", "--workdir", home)
    capsys.readouterr()

    assert run_cli("baseline", "list", "--json", "--workdir", home) == 0

    document = json.loads(capsys.readouterr().out)
    assert document["kind"] == "netbench.baseline_list"
    assert document["baselines"][0]["name"] == "main"


def test_show_json_prints_the_document_as_it_was_loaded(
    workdir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    home = str(workdir)
    run_cli("baseline", "save", str(SUCCESS), "--name", "main", "--workdir", home)
    capsys.readouterr()

    assert run_cli("baseline", "show", "main", "--json", "--workdir", home) == 0
    assert json.loads(capsys.readouterr().out)["kind"] == "netbench.baseline"

    assert run_cli("baseline", "show", str(SUCCESS), "--json", "--workdir", home) == 0
    assert json.loads(capsys.readouterr().out)["kind"] == "netbench.result"


def test_show_of_nothing_is_exit_2(workdir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert run_cli("baseline", "show", "nope", "--workdir", str(workdir)) == ExitCode.INVALID_INPUT


def test_list_and_show_change_nothing_and_start_no_process(
    workdir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    home = str(workdir)
    run_cli("baseline", "save", str(SUCCESS), "--name", "main", "--workdir", home)
    before = {path: path.stat().st_mtime_ns for path in workdir.rglob("*")}

    def forbidden(*args: object, **kwargs: object) -> None:
        raise AssertionError("must not start a process")

    monkeypatch.setattr(subprocess, "Popen", forbidden)

    assert run_cli("baseline", "list", "--workdir", home) == 0
    assert run_cli("baseline", "show", "main", "--workdir", home) == 0

    assert {path: path.stat().st_mtime_ns for path in workdir.rglob("*")} == before
