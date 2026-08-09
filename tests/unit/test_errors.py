# Covers: FR-CI-001
"""``cli.main`` maps every error to its exit code and never prints a traceback by default."""

import argparse
import tempfile
from collections.abc import Callable
from pathlib import Path

import pytest

from netbench_ci import cli
from netbench_ci.errors import (
    BackendError,
    CleanupError,
    HostEnvironmentError,
    InputError,
    NetbenchError,
)
from netbench_ci.exit_codes import ExitCode


@pytest.fixture
def crash_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Keep crash logs out of the real temp dir."""
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    return tmp_path


def make_handler(exc: BaseException) -> Callable[[argparse.Namespace], int]:
    """A command handler that raises ``exc``, to stand in for a real command."""

    def handler(args: argparse.Namespace) -> int:
        raise exc

    return handler


@pytest.mark.parametrize(
    ("error_class", "code"),
    [
        (InputError, ExitCode.INVALID_INPUT),
        (HostEnvironmentError, ExitCode.ENVIRONMENT),
        (BackendError, ExitCode.BACKEND_FAILURE),
        (CleanupError, ExitCode.CLEANUP_FAILED),
        (NetbenchError, ExitCode.INTERNAL_ERROR),
    ],
)
def test_error_classes_carry_their_exit_code(
    error_class: type[NetbenchError], code: ExitCode
) -> None:
    err = error_class("what failed", hint="what to do")
    assert err.exit_code is code
    assert err.message == "what failed"
    assert err.hint == "what to do"
    assert str(err) == "what failed"


@pytest.mark.parametrize(
    ("error_class", "code"),
    [
        (InputError, 2),
        (HostEnvironmentError, 3),
        (BackendError, 4),
        (CleanupError, 6),
    ],
)
def test_main_prints_error_and_hint_and_returns_the_code(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    error_class: type[NetbenchError],
    code: int,
) -> None:
    monkeypatch.setattr(
        cli, "_doctor", make_handler(error_class("bpffs is not mounted", "mount it"))
    )

    assert cli.main(["doctor"]) == code

    out, err = capsys.readouterr()
    assert out == ""
    assert err == "error: bpffs is not mounted\nhint: mount it\n"


def test_hint_line_is_omitted_when_there_is_no_hint(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(cli, "_doctor", make_handler(InputError("bad scenario")))

    assert cli.main(["doctor"]) == 2
    assert capsys.readouterr().err == "error: bad scenario\n"


def test_keyboard_interrupt_returns_130(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(cli, "_doctor", make_handler(KeyboardInterrupt()))

    assert cli.main(["doctor"]) == 130
    err = capsys.readouterr().err
    assert "interrupted" in err
    assert "Traceback" not in err


def test_unexpected_exception_returns_70_with_crash_log_path(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], crash_dir: Path
) -> None:
    monkeypatch.setattr(cli, "_doctor", make_handler(ValueError("boom")))

    assert cli.main(["doctor"]) == 70

    err = capsys.readouterr().err
    assert "Traceback" not in err
    assert "error: internal error (ValueError: boom)" in err
    (log,) = crash_dir.glob("netbench-crash-*.log")
    assert err.rstrip("\n").endswith(f"with the crash log: {log}")
    assert log.stat().st_mode & 0o777 == 0o600
    content = log.read_text(encoding="utf-8")
    assert "Traceback" in content
    assert "ValueError: boom" in content


def test_unexpected_exception_still_returns_70_when_the_crash_log_fails(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def no_space(*args: object, **kwargs: object) -> tuple[int, str]:
        raise OSError("no space left on device")

    monkeypatch.setattr(cli, "_doctor", make_handler(RuntimeError("boom")))
    monkeypatch.setattr(tempfile, "mkstemp", no_space)

    assert cli.main(["doctor"]) == 70

    err = capsys.readouterr().err
    assert "Traceback" not in err
    assert "error: internal error (RuntimeError: boom)" in err
    assert "crash log could not be written" in err


def test_successful_command_returns_0(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("platform.system", lambda: "Linux")
    assert cli.main(["doctor"]) == ExitCode.OK
