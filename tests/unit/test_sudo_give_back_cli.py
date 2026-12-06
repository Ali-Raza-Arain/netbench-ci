# Covers: F-32, CLI_SPEC § 3.3 and § Exit codes (crash log), SECURITY_MODEL T9
"""Under sudo, the files a command writes outside a run go to the user too.

``--log-file``, ``compare --output``, ``report --output`` and the exit-70 crash log. The rules of
``workspace.give_back`` (tested in ``test_workspace.py``) apply: here only that each file is handed
over, that nothing is without sudo, and that a failure is a warning that keeps the exit code.
"""

import argparse
import os
import shutil
import tempfile
from pathlib import Path

import pytest
from helpers.result_fixtures import RESULTS

from netbench_ci import cli
from netbench_ci.exit_codes import ExitCode
from netbench_ci.workspace import Owner

ME = Owner(os.getuid(), os.getgid())
RESULT = RESULTS / "result-v1-success.json"

Calls = list[tuple[int, int, int]]


def fake_sudo(monkeypatch: pytest.MonkeyPatch, owner: Owner, *, fail: bool = False) -> Calls:
    """Pretend NetBench runs under sudo for ``owner``; record each fchown as (inode, uid, gid)."""
    calls: Calls = []

    def fchown(descriptor: int, uid: int, gid: int) -> None:
        if fail:
            raise PermissionError(1, "Operation not permitted")
        calls.append((os.fstat(descriptor).st_ino, uid, gid))

    monkeypatch.setattr(cli, "sudo_owner", lambda **_: owner)
    monkeypatch.setattr(os, "fchown", fchown)
    return calls


@pytest.fixture
def sudo(monkeypatch: pytest.MonkeyPatch) -> Calls:
    return fake_sudo(monkeypatch, ME)


def given(path: Path) -> tuple[int, int, int]:
    return (path.stat().st_ino, ME.uid, ME.gid)


def test_report_output_goes_to_the_sudo_user(sudo: Calls, tmp_path: Path) -> None:
    target = tmp_path / "new" / "report.md"

    assert cli.main(["report", str(RESULT), "--format", "markdown", "--output", str(target)]) == 0

    # The file, and the directory the command made for it.
    assert sudo == [given(target), given(target.parent)]


def test_compare_output_goes_to_the_sudo_user(sudo: Calls, tmp_path: Path) -> None:
    base, current = tmp_path / "base.json", tmp_path / "current.json"
    shutil.copy(RESULT, base)
    shutil.copy(RESULT, current)
    target = tmp_path / "comparison.json"

    cli.main(
        ["compare", "--baseline", str(base), "--current", str(current), "--output", str(target)]
    )

    assert sudo == [given(target)]


def test_a_new_log_file_goes_to_the_sudo_user(sudo: Calls, tmp_path: Path) -> None:
    log = tmp_path / "netbench.log"

    assert cli.main(["schema", "result", "--log-file", str(log)]) == 0

    assert sudo == [given(log)]


def test_the_crash_log_goes_to_the_sudo_user(
    sudo: Calls, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(args: argparse.Namespace) -> int:
        raise ValueError("boom")

    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    monkeypatch.setattr(cli, "_doctor", broken)

    assert cli.main(["doctor"]) == ExitCode.INTERNAL_ERROR

    (log,) = tmp_path.glob("netbench-crash-*.log")
    assert sudo == [given(log)]
    assert log.stat().st_mode & 0o777 == 0o600


def test_nothing_changes_owner_without_sudo(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    calls = fake_sudo(monkeypatch, ME)
    monkeypatch.setattr(cli, "sudo_owner", lambda **_: None)

    assert cli.main(["report", str(RESULT), "--output", str(tmp_path / "r.txt")]) == 0
    assert cli.main(["schema", "result", "--log-file", str(tmp_path / "l.log")]) == 0

    assert calls == []


def test_an_output_outside_the_users_tree_stays_roots(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    calls = fake_sudo(monkeypatch, Owner(ME.uid + 1, ME.gid))  # tmp_path is not this user's

    assert cli.main(["report", str(RESULT), "--output", str(tmp_path / "r.txt")]) == 0

    assert calls == []
    assert "owned by root" not in capsys.readouterr().err  # by design, not a failure


def test_a_failed_hand_over_is_a_warning_and_keeps_the_exit_code(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    fake_sudo(monkeypatch, ME, fail=True)
    target = tmp_path / "r.txt"

    assert cli.main(["report", str(RESULT), "--output", str(target)]) == 0

    assert target.is_file()
    err = capsys.readouterr().err
    assert f"{target} stays owned by root" in err
    assert f"sudo chown {ME.uid}:{ME.gid} {target}" in err
