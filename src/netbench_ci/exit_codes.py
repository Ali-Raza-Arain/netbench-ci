"""Process exit codes, as documented in CLI_SPEC § Exit codes. Frozen once 0.2.0 ships."""

from collections.abc import Iterable
from enum import IntEnum


class ExitCode(IntEnum):
    """Every exit code ``netbench`` can return."""

    OK = 0
    REGRESSION = 1
    INVALID_INPUT = 2
    ENVIRONMENT = 3
    BACKEND_FAILURE = 4
    INCONCLUSIVE = 5
    CLEANUP_FAILED = 6
    INTERNAL_ERROR = 70
    INTERRUPTED = 130


PRECEDENCE: tuple[ExitCode, ...] = (
    ExitCode.INTERRUPTED,
    ExitCode.CLEANUP_FAILED,
    ExitCode.INTERNAL_ERROR,
    ExitCode.BACKEND_FAILURE,
    ExitCode.ENVIRONMENT,
    ExitCode.INVALID_INPUT,
    ExitCode.REGRESSION,
    ExitCode.INCONCLUSIVE,
    ExitCode.OK,
)
"""Most severe first. When several outcomes apply, the first one in this order wins."""


def most_severe(codes: Iterable[ExitCode]) -> ExitCode:
    """Return the code that wins under ``PRECEDENCE``, or ``OK`` when ``codes`` is empty."""
    return min(codes, key=PRECEDENCE.index, default=ExitCode.OK)
