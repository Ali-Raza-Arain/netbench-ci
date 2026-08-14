# Covers: FR-CLI-005, NFR-OBS-001, NFR-OBS-002, NFR-OBS-003
"""Log options: verbosity, log file, colors, run_id, and stdout purity at any verbosity."""

import argparse
import io
import json
import logging
import re
from pathlib import Path

import pytest

from netbench_ci import cli
from netbench_ci.errors import InputError
from netbench_ci.logsetup import (
    configure_logging,
    console_level,
    run_id_context,
    use_color,
)
from netbench_ci.procs import SubprocessRunner

log = logging.getLogger("netbench_ci.test")
DOCUMENT = {"status": "ok", "checks": 3}


def chatty_command(args: argparse.Namespace) -> int:
    """Stand-in for a data command: logs at every level and prints one JSON document."""
    log.debug("debug detail")
    log.info("info detail")
    log.warning("warning detail")
    log.error("error detail")
    print(json.dumps(DOCUMENT))
    return 0


@pytest.fixture
def chatty(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli, "_doctor", chatty_command)


class FakeTTY(io.StringIO):
    def isatty(self) -> bool:
        return True


@pytest.mark.parametrize(
    ("verbose", "log_level", "expected"),
    [
        (0, None, logging.WARNING),
        (1, None, logging.INFO),
        (2, None, logging.DEBUG),
        (5, None, logging.DEBUG),
        (0, "error", logging.ERROR),
        (0, "debug", logging.DEBUG),
        (2, "error", logging.DEBUG),
        (1, "debug", logging.DEBUG),
    ],
)
def test_console_level_the_more_verbose_setting_wins(
    verbose: int, log_level: str | None, expected: int
) -> None:
    assert console_level(verbose, log_level) == expected


@pytest.mark.parametrize(
    ("stream", "disabled", "env", "expected"),
    [
        (FakeTTY(), False, {}, True),
        (FakeTTY(), True, {}, False),
        (FakeTTY(), False, {"NO_COLOR": "1"}, False),
        (FakeTTY(), False, {"NO_COLOR": ""}, True),
        (FakeTTY(), False, {"TERM": "dumb"}, False),
        (io.StringIO(), False, {}, False),
    ],
)
def test_use_color(
    stream: io.StringIO, disabled: bool, env: dict[str, str], expected: bool
) -> None:
    assert use_color(stream, disabled=disabled, env=env) is expected


@pytest.mark.parametrize(
    ("argv", "shown", "hidden"),
    [
        (["doctor"], ["warning detail", "error detail"], ["info detail", "debug detail"]),
        (["-v", "doctor"], ["info detail"], ["debug detail"]),
        (["-vv", "doctor"], ["debug detail"], []),
        (["doctor", "-vv"], ["debug detail"], []),
        (["doctor", "--log-level", "error"], ["error detail"], ["warning detail"]),
        (["--log-level", "debug", "doctor"], ["debug detail"], []),
    ],
)
def test_verbosity_controls_stderr_and_stdout_stays_pure_json(
    chatty: None,
    capsys: pytest.CaptureFixture[str],
    argv: list[str],
    shown: list[str],
    hidden: list[str],
) -> None:
    assert cli.main(argv) == 0

    out, err = capsys.readouterr()
    assert json.loads(out) == DOCUMENT
    for text in shown:
        assert text in err
    for text in hidden:
        assert text not in err


def test_log_file_gets_debug_lines_regardless_of_console_level(
    chatty: None, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    log_file = tmp_path / "netbench.log"

    assert cli.main(["doctor", "--log-file", str(log_file)]) == 0

    content = log_file.read_text(encoding="utf-8")
    assert "debug detail" in content
    assert re.search(
        r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}\+00:00 debug netbench_ci\.test", content, re.M
    )
    assert "debug detail" not in capsys.readouterr().err


def test_log_file_is_appended_not_overwritten(chatty: None, tmp_path: Path) -> None:
    log_file = tmp_path / "netbench.log"
    log_file.write_text("earlier run\n", encoding="utf-8")

    cli.main(["doctor", "--log-file", str(log_file)])

    assert log_file.read_text(encoding="utf-8").startswith("earlier run\n")


def test_unopenable_log_file_is_an_input_error(
    chatty: None, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    missing_dir = tmp_path / "no-such-dir" / "netbench.log"

    assert cli.main(["doctor", "--log-file", str(missing_dir)]) == 2

    out, err = capsys.readouterr()
    assert out == ""
    assert err.startswith(f"error: cannot open log file {missing_dir}")


def test_crash_traceback_goes_to_log_file_but_not_console(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    def broken(args: argparse.Namespace) -> int:
        raise ValueError("boom")

    monkeypatch.setattr(cli, "_doctor", broken)
    monkeypatch.setattr("tempfile.tempdir", str(tmp_path))
    log_file = tmp_path / "netbench.log"

    assert cli.main(["doctor", "--log-file", str(log_file)]) == 70

    assert "Traceback" not in capsys.readouterr().err
    assert "Traceback" in log_file.read_text(encoding="utf-8")


def test_external_commands_are_logged_at_debug(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def runs_true(args: argparse.Namespace) -> int:
        SubprocessRunner().run(["true"], timeout=5)
        return 0

    monkeypatch.setattr(cli, "_doctor", runs_true)

    assert cli.main(["-vv", "doctor"]) == 0
    assert "ran true: rc=0" in capsys.readouterr().err


def test_main_leaves_no_handlers_behind(chatty: None, tmp_path: Path) -> None:
    logger = logging.getLogger("netbench_ci")
    before = list(logger.handlers), logger.level

    cli.main(["-vv", "doctor", "--log-file", str(tmp_path / "netbench.log")])

    assert (list(logger.handlers), logger.level) == before


def emit_warning(stream: io.StringIO, **options: object) -> str:
    with configure_logging(stream=stream, **options):  # type: ignore[arg-type]
        log.warning("careful")
    return stream.getvalue()


def test_colors_on_a_tty_and_never_with_no_color() -> None:
    assert "\033[" in emit_warning(FakeTTY())
    assert "\033[" not in emit_warning(FakeTTY(), no_color=True)
    assert emit_warning(io.StringIO()) == "warning: careful\n"


def test_run_id_appears_in_log_lines_during_a_run() -> None:
    stream = io.StringIO()
    with configure_logging(stream=stream):
        with run_id_context("1a2b3c4d"):
            log.warning("inside")
        log.warning("outside")

    assert stream.getvalue() == "warning [1a2b3c4d]: inside\nwarning: outside\n"


def test_configure_logging_raises_input_error_for_a_bad_log_file(tmp_path: Path) -> None:
    bad = tmp_path / "missing" / "x.log"
    with (
        pytest.raises(InputError, match="cannot open log file"),
        configure_logging(log_file=bad, stream=io.StringIO()),
    ):
        pass
