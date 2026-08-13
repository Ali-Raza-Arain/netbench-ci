"""CLI logging: a console handler on stderr, an optional debug log file, and the run id.

Logs never go to stdout, so a ``--json`` document stays the only thing there at any verbosity.
"""

import logging
import os
import sys
from collections.abc import Generator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
from pathlib import Path
from typing import TextIO

from netbench_ci.errors import InputError

LOGGER_NAME = "netbench_ci"
LEVELS = {
    "error": logging.ERROR,
    "warning": logging.WARNING,
    "info": logging.INFO,
    "debug": logging.DEBUG,
}

_COLORS = {
    logging.DEBUG: "\033[2m",
    logging.WARNING: "\033[33m",
    logging.ERROR: "\033[31m",
    logging.CRITICAL: "\033[31m",
}
_RESET = "\033[0m"

_run_id: ContextVar[str | None] = ContextVar("netbench_run_id", default=None)


@contextmanager
def run_id_context(run_id: str) -> Generator[None, None, None]:
    """Tag every log line written inside this block with ``[run_id]`` (NFR-OBS-001)."""
    token = _run_id.set(run_id)
    try:
        yield
    finally:
        _run_id.reset(token)


def console_level(verbose: int, log_level: str | None) -> int:
    """Console level from ``-v`` (info), ``-vv`` (debug) and ``--log-level``.

    The default is warning. When both options are given, the more verbose one wins, so
    ``--log-level error`` alone makes the console quieter than the default.
    """
    levels = []
    if verbose:
        levels.append(logging.INFO if verbose == 1 else logging.DEBUG)
    if log_level:
        levels.append(LEVELS[log_level])
    return min(levels, default=logging.WARNING)


def use_color(stream: TextIO, *, disabled: bool, env: Mapping[str, str] | None = None) -> bool:
    """Whether to color output written to ``stream``.

    No color with ``--no-color``, a non-empty ``NO_COLOR`` (https://no-color.org), ``TERM=dumb``,
    or when ``stream`` is not a terminal.
    """
    env = os.environ if env is None else env
    if disabled or env.get("NO_COLOR") or env.get("TERM") == "dumb":
        return False
    isatty = getattr(stream, "isatty", None)
    return bool(isatty and isatty())


class _Formatter(logging.Formatter):
    """``level [run_id]: message``. The file format adds an ISO UTC time and the logger name."""

    def __init__(self, *, color: bool, detailed: bool) -> None:
        super().__init__()
        self.color = color
        self.detailed = detailed

    def format(self, record: logging.LogRecord) -> str:
        level = record.levelname.lower()
        if self.color and record.levelno in _COLORS:
            level = f"{_COLORS[record.levelno]}{level}{_RESET}"
        run_id = _run_id.get()
        prefix = f"{level} [{run_id}]" if run_id else level
        if self.detailed:
            when = datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds")
            prefix = f"{when} {prefix} {record.name}"
        line = f"{prefix}: {record.getMessage()}"
        if record.exc_info:
            line += "\n" + self.formatException(record.exc_info)
        return line


@contextmanager
def configure_logging(
    *,
    verbose: int = 0,
    log_level: str | None = None,
    log_file: Path | None = None,
    no_color: bool = False,
    stream: TextIO | None = None,
) -> Generator[None, None, None]:
    """Attach console and file handlers to the ``netbench_ci`` logger for the duration.

    The handlers are removed and closed on exit, so repeated calls (tests) never stack them.

    Raises:
        InputError: ``log_file`` cannot be opened for appending.
    """
    stream = sys.stderr if stream is None else stream
    console = logging.StreamHandler(stream)
    console.setLevel(console_level(verbose, log_level))
    console.setFormatter(_Formatter(color=use_color(stream, disabled=no_color), detailed=False))
    handlers: list[logging.Handler] = [console]

    if log_file is not None:
        try:
            file_handler = logging.FileHandler(log_file, mode="a", encoding="utf-8")
        except OSError as err:
            raise InputError(
                f"cannot open log file {log_file}: {err.strerror or err}",
                hint="pass a path in an existing, writable directory",
            ) from err
        file_handler.setLevel(logging.DEBUG)
        file_handler.setFormatter(_Formatter(color=False, detailed=True))
        handlers.append(file_handler)

    logger = logging.getLogger(LOGGER_NAME)
    previous_level = logger.level
    logger.setLevel(min(handler.level for handler in handlers))
    for handler in handlers:
        logger.addHandler(handler)
    try:
        yield
    finally:
        for handler in handlers:
            logger.removeHandler(handler)
            handler.close()
        logger.setLevel(previous_level)
