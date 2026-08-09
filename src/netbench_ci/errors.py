"""Expected failures. Library code raises them; only ``cli.main`` turns them into exit codes."""

from netbench_ci.exit_codes import ExitCode


class NetbenchError(Exception):
    """Base class: a message saying what failed and an optional hint saying what to do next.

    Raise a subclass. The base class maps to ``INTERNAL_ERROR`` because raising it directly
    means the failure was not classified.
    """

    exit_code: ExitCode = ExitCode.INTERNAL_ERROR

    def __init__(self, message: str, hint: str | None = None) -> None:
        """Store the message and the hint shown to the user."""
        super().__init__(message)
        self.message = message
        self.hint = hint


class InputError(NetbenchError):
    """Bad arguments, an invalid scenario, or an invalid or unsupported result file."""

    exit_code = ExitCode.INVALID_INPUT


class HostEnvironmentError(NetbenchError):
    """Unsupported OS or kernel, a missing tool, or a missing privilege."""

    exit_code = ExitCode.ENVIRONMENT


class BackendError(NetbenchError):
    """A backend tool failed, timed out, or gave unparsable output; or a functional check failed."""

    exit_code = ExitCode.BACKEND_FAILURE


class CleanupError(NetbenchError):
    """Cleanup failed, so resources created by this run may remain."""

    exit_code = ExitCode.CLEANUP_FAILED
