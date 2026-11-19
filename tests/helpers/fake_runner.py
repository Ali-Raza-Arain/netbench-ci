"""A ProcessRunner for tests: replays canned results and records every call."""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from netbench_ci.procs import ProcResult, check_command


@dataclass(frozen=True)
class Call:
    """One recorded call to ``FakeRunner.run``."""

    args: tuple[str, ...]
    timeout: float
    cwd: Path | None


@dataclass(frozen=True)
class _Canned:
    returncode: int | None
    stdout: str
    stderr: str
    elapsed_s: float
    timed_out: bool
    effect: Callable[[tuple[str, ...]], None] | None = None


class FakeRunner:
    """Matches a command against registered argv prefixes; the longest prefix wins.

    Commands are validated exactly like ``SubprocessRunner`` does, so a test fails on the same
    misuse (a string command, a missing or bad timeout). An unknown command raises
    ``LookupError`` instead of guessing a result.
    """

    def __init__(self) -> None:
        """Start with no canned results and no recorded calls."""
        self._canned: list[tuple[tuple[str, ...], _Canned]] = []
        self.calls: list[Call] = []

    def add(
        self,
        prefix: Sequence[str],
        *,
        returncode: int = 0,
        stdout: str = "",
        stderr: str = "",
        elapsed_s: float = 0.01,
        effect: Callable[[tuple[str, ...]], None] | None = None,
    ) -> None:
        """Answer commands starting with ``prefix`` with a finished process.

        ``effect`` runs with the command first, for what a real one leaves behind, such as pins.
        """
        canned = _Canned(returncode, stdout, stderr, elapsed_s, False, effect)
        self._canned.append((tuple(prefix), canned))

    def add_timeout(
        self, prefix: Sequence[str], *, stdout: str = "", stderr: str = "", elapsed_s: float = 1.0
    ) -> None:
        """Answer commands starting with ``prefix`` with a process killed on timeout."""
        self._canned.append((tuple(prefix), _Canned(None, stdout, stderr, elapsed_s, True)))

    def run(self, args: Sequence[str], *, timeout: float, cwd: Path | None = None) -> ProcResult:
        """Record the call and return the canned result for the longest matching prefix."""
        argv = check_command(args, timeout)
        self.calls.append(Call(argv, timeout, cwd))
        matches = [
            (prefix, canned) for prefix, canned in self._canned if argv[: len(prefix)] == prefix
        ]
        if not matches:
            raise LookupError(f"FakeRunner has no canned result for {argv}")
        _, canned = max(matches, key=lambda match: len(match[0]))
        if canned.effect is not None:
            canned.effect(argv)
        return ProcResult(
            args=argv,
            returncode=canned.returncode,
            stdout=canned.stdout,
            stderr=canned.stderr,
            elapsed_s=canned.elapsed_s,
            timed_out=canned.timed_out,
        )
