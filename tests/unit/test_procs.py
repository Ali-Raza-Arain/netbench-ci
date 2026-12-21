# Covers: NFR-SEC-005, NFR-REL-006, NFR-OBS-002
"""SubprocessRunner: argument lists only, required timeout, group kill, minimal env, logging."""

import logging
import os
import re
import subprocess
import time
from pathlib import Path

import pytest

from netbench_ci.errors import HostEnvironmentError
from netbench_ci.procs import KILL_GRACE_S, SubprocessRunner

runner = SubprocessRunner()


def assert_group_gone(pgid: int) -> None:
    """Wait up to 1 s for every process in the group to be gone (killed children get reaped)."""
    deadline = time.monotonic() + 1.0
    while True:
        try:
            os.killpg(pgid, 0)
        except ProcessLookupError:
            return
        if time.monotonic() > deadline:
            pytest.fail(f"process group {pgid} still has members")
        time.sleep(0.02)


@pytest.mark.parametrize("args", ["ls -la", b"ls -la"])
def test_string_commands_are_rejected(args: str | bytes) -> None:
    with pytest.raises(TypeError, match="list of arguments"):
        runner.run(args, timeout=1)  # type: ignore[arg-type]


def test_non_string_arguments_are_rejected(tmp_path: Path) -> None:
    with pytest.raises(TypeError, match="must be a str"):
        runner.run(["ls", tmp_path], timeout=1)  # type: ignore[list-item]


def test_empty_command_is_rejected() -> None:
    with pytest.raises(ValueError, match="empty"):
        runner.run([], timeout=1)


@pytest.mark.parametrize("timeout", [0, -1, float("inf"), float("nan")])
def test_timeout_must_be_positive_and_finite(timeout: float) -> None:
    with pytest.raises(ValueError, match="timeout"):
        runner.run(["true"], timeout=timeout)


def test_timeout_is_required() -> None:
    with pytest.raises(TypeError):
        runner.run(["true"])  # type: ignore[call-arg]


def test_captures_output_and_return_code() -> None:
    result = runner.run(["sh", "-c", "echo out; echo err >&2; exit 3"], timeout=5)

    assert result.args == ("sh", "-c", "echo out; echo err >&2; exit 3")
    assert result.returncode == 3
    assert result.stdout == "out\n"
    assert result.stderr == "err\n"
    assert result.timed_out is False
    assert result.elapsed_s > 0


def test_timeout_kills_the_whole_process_group_quickly() -> None:
    # The shell prints its PID (= process group ID), starts a background child, then becomes sleep.
    start = time.perf_counter()
    result = runner.run(["sh", "-c", "echo $$; sleep 5 & exec sleep 5"], timeout=0.2)
    elapsed = time.perf_counter() - start

    assert result.timed_out is True
    assert result.returncode is None
    assert elapsed < 1.0
    assert_group_gone(int(result.stdout))


def test_a_process_that_left_the_group_cannot_hold_the_run_up(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # setsid escapes the kill and keeps stdout open, so the output never ends by itself.
    start = time.perf_counter()
    result = runner.run(["sh", "-c", "echo lost; setsid sleep 4 & exec sleep 4"], timeout=0.3)
    elapsed = time.perf_counter() - start

    assert result.timed_out is True
    assert result.returncode is None
    assert elapsed < 0.3 + KILL_GRACE_S + 1.0
    assert "a pipe stayed open after the kill" in caplog.text


def test_interrupt_kills_the_process_group_and_reraises(monkeypatch: pytest.MonkeyPatch) -> None:
    real_communicate = subprocess.Popen.communicate
    pids: list[int] = []

    def interrupt_once(self: subprocess.Popen[str], *args: object, **kwargs: object) -> object:
        if not pids:
            pids.append(self.pid)
            raise KeyboardInterrupt
        return real_communicate(self, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(subprocess.Popen, "communicate", interrupt_once)

    with pytest.raises(KeyboardInterrupt):
        runner.run(["sh", "-c", "sleep 5 & exec sleep 5"], timeout=10)

    assert_group_gone(pids[0])


def test_environment_is_minimal_and_not_inherited(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NETBENCH_CANARY", "do-not-leak")

    result = runner.run(["env"], timeout=5)

    env = dict(line.split("=", 1) for line in result.stdout.splitlines())
    assert set(env) == {"PATH", "LANG", "LC_ALL"}
    assert env["LANG"] == env["LC_ALL"] == "C.UTF-8"


def test_stdin_is_not_inherited() -> None:
    # Point our stdin at a pipe that never closes: an inherited stdin would make `cat` hang.
    read_end, write_end = os.pipe()
    saved_stdin = os.dup(0)
    os.dup2(read_end, 0)
    try:
        result = runner.run(["cat"], timeout=2)
    finally:
        os.dup2(saved_stdin, 0)
        for fd in (saved_stdin, read_end, write_end):
            os.close(fd)

    assert result.timed_out is False
    assert result.returncode == 0
    assert result.stdout == ""


def test_runs_in_the_given_directory(tmp_path: Path) -> None:
    result = runner.run(["pwd", "-P"], timeout=5, cwd=tmp_path)
    assert result.stdout.strip() == str(tmp_path.resolve())


def test_missing_program_raises_host_environment_error() -> None:
    with pytest.raises(HostEnvironmentError, match="netbench-no-such-program"):
        runner.run(["netbench-no-such-program"], timeout=1)


def test_undecodable_output_is_replaced_not_fatal() -> None:
    result = runner.run(["printf", "\\377ok"], timeout=5)
    assert result.stdout == "�ok"


def test_debug_log_has_argv_rc_and_duration_but_no_environment(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NETBENCH_CANARY", "do-not-leak")

    with caplog.at_level(logging.DEBUG, logger="netbench_ci.procs"):
        runner.run(["sh", "-c", "exit 4"], timeout=5)

    (record,) = [r for r in caplog.records if r.name == "netbench_ci.procs"]
    message = record.getMessage()
    assert "sh -c 'exit 4'" in message
    assert "rc=4" in message
    assert re.search(r"\d+\.\d{3}s", message)
    assert "do-not-leak" not in caplog.text
