# Covers: F-32, CLI_SPEC § 3.3 and § Exit codes (crash log), SECURITY_MODEL T9
"""Files written outside a run go to the sudo user: real ``fchown`` as root. Use a VM.

``--log-file``, ``compare --output``, ``report --output`` and the exit-70 crash log. No BPF.

sudo -E env NETBENCH_PRIVILEGED_TESTS=1 .venv/bin/pytest -m privileged tests/integration
"""

import argparse
import os
import shutil
import tempfile
from pathlib import Path

import pytest

from netbench_ci import cli
from netbench_ci.exit_codes import ExitCode

RESULT = Path(__file__).parents[1] / "fixtures" / "results" / "result-v1-success.json"
NOBODY = 65534

pytestmark = pytest.mark.privileged


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Run as root started by sudo for ``nobody``, whose tree is ``home``."""
    monkeypatch.setenv("SUDO_UID", str(NOBODY))
    monkeypatch.setenv("SUDO_GID", str(NOBODY))
    monkeypatch.delenv("CI", raising=False)
    path = tmp_path / "home"
    path.mkdir()
    os.chown(path, NOBODY, NOBODY)
    return path


def owners(*paths: Path) -> set[tuple[int, int]]:
    return {(os.lstat(path).st_uid, os.lstat(path).st_gid) for path in paths}


def test_outputs_and_the_log_file_go_to_the_user(
    home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    base, current = home / "base.json", home / "current.json"
    shutil.copy(RESULT, base)
    shutil.copy(RESULT, current)
    report, comparison, log = home / "out" / "r.md", home / "c.json", home / "netbench.log"

    assert cli.main(["report", str(RESULT), "--output", str(report), "--log-file", str(log)]) == 0
    cli.main(
        ["compare", "--baseline", str(base), "--current", str(current), "--output", str(comparison)]
    )

    err = capsys.readouterr().err
    assert owners(report, report.parent, comparison, log) == {(NOBODY, NOBODY)}, err
    assert "owned by root" not in err


def test_the_crash_log_goes_to_the_user(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(args: argparse.Namespace) -> int:
        raise ValueError("boom")

    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    monkeypatch.setattr(cli, "_doctor", broken)

    assert cli.main(["doctor"]) == ExitCode.INTERNAL_ERROR

    (log,) = tmp_path.glob("netbench-crash-*.log")
    assert owners(log) == {(NOBODY, NOBODY)}
    assert log.stat().st_mode & 0o777 == 0o600


def test_an_output_outside_the_users_tree_stays_roots(
    home: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # tmp_path is root's, like /etc or /tmp.
    report, log = tmp_path / "r.md", tmp_path / "netbench.log"

    assert cli.main(["report", str(RESULT), "--output", str(report), "--log-file", str(log)]) == 0

    assert owners(report, log) == {(0, 0)}
    assert "owned by root" not in capsys.readouterr().err
