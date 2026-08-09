"""The only place that starts external programs: argument lists only, never a shell.

A command is a list of arguments, never a shell string. Every call has a timeout, runs in its
own session with an empty stdin and a minimal environment, and is logged at debug level with
its arguments, exit code and duration. The environment is never logged.
"""

import contextlib
import logging
import math
import os
import shlex
import signal
import subprocess
import time
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from netbench_ci.errors import HostEnvironmentError

logger = logging.getLogger(__name__)

KILL_GRACE_S = 1.0
"""How long to keep reading output after a timed-out process group was killed."""


@dataclass(frozen=True, slots=True)
class ProcResult:
    """What one command did. ``returncode`` is ``None`` when it was killed on timeout."""

    args: tuple[str, ...]
    returncode: int | None
    stdout: str
    stderr: str
    elapsed_s: float
    timed_out: bool


class ProcessRunner(Protocol):
    """Runs one command. Production code uses ``SubprocessRunner``; tests use a fake."""

    def run(self, args: Sequence[str], *, timeout: float, cwd: Path | None = None) -> ProcResult:
        """Run ``args`` and return its result. Never raises for a non-zero exit or a timeout."""
        ...


def check_command(args: Sequence[str], timeout: float) -> tuple[str, ...]:
    """Validate a command the same way for every runner and return it as a tuple.

    Raises:
        TypeError: ``args`` is a string or bytes, or one of its items is not a string.
        ValueError: ``args`` is empty, or ``timeout`` is not a positive, finite number.
    """
    if isinstance(args, str | bytes):
        raise TypeError("a command must be a list of arguments, not a string")
    argv = tuple(args)
    if not argv:
        raise ValueError("a command must not be empty")
    for arg in argv:
        if not isinstance(arg, str):
            raise TypeError(f"every argument must be a str, got {type(arg).__name__}: {arg!r}")
    if isinstance(timeout, bool) or not isinstance(timeout, int | float):
        raise ValueError(f"timeout must be a number of seconds, got {timeout!r}")
    if not (math.isfinite(timeout) and timeout > 0):
        raise ValueError(f"timeout must be positive and finite, got {timeout!r}")
    return argv


def minimal_env() -> dict[str, str]:
    """``PATH`` plus a fixed C.UTF-8 locale, so tool output is stable and nothing else leaks."""
    return {
        "PATH": os.environ.get("PATH", os.defpath),
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
    }


class SubprocessRunner:
    """Runs commands with :mod:`subprocess`. See the module docstring for the guarantees."""

    def run(self, args: Sequence[str], *, timeout: float, cwd: Path | None = None) -> ProcResult:
        """Run ``args`` and return its result.

        On timeout the whole process group is killed and the partial output is returned with
        ``timed_out=True``. If waiting is interrupted (for example by Ctrl-C), the process group
        is killed before the exception propagates, so no child outlives NetBench.

        Raises:
            HostEnvironmentError: the program does not exist or cannot be executed.
        """
        argv = check_command(args, timeout)
        start = time.perf_counter()
        try:
            proc = subprocess.Popen(  # noqa: S603  (validated argument list, no shell)
                argv,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                cwd=cwd,
                env=minimal_env(),
                start_new_session=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
        except OSError as err:
            raise HostEnvironmentError(
                f"cannot run {argv[0]}: {err.strerror or err}",
                hint=f"check that {argv[0]} is installed and on PATH",
            ) from err

        with proc:
            timed_out = False
            try:
                stdout, stderr = proc.communicate(timeout=timeout)
            except subprocess.TimeoutExpired:
                timed_out = True
                stdout, stderr = _kill_and_drain(proc)
            except BaseException:
                _kill_group(proc.pid)
                raise
        elapsed_s = time.perf_counter() - start

        returncode = None if timed_out else proc.returncode
        logger.debug(
            "ran %s: rc=%s, %.3fs%s",
            shlex.join(argv),
            returncode,
            elapsed_s,
            ", timed out" if timed_out else "",
        )
        return ProcResult(argv, returncode, stdout, stderr, elapsed_s, timed_out)


def _kill_group(pgid: int) -> None:
    # ProcessLookupError: every process in the group has already exited.
    with contextlib.suppress(ProcessLookupError):
        os.killpg(pgid, signal.SIGKILL)


def _kill_and_drain(proc: subprocess.Popen[str]) -> tuple[str, str]:
    """Kill a timed-out process group and return the output it produced."""
    _kill_group(proc.pid)
    try:
        return proc.communicate(timeout=KILL_GRACE_S)
    except subprocess.TimeoutExpired:
        # A process that left the group still holds a pipe open. Stop reading.
        logger.warning("output of %s was lost: a pipe stayed open after the kill", proc.args)
        return "", ""
