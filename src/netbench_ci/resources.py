"""Everything a run creates, and how to remove it again, and nothing else.

Cleanup runs last-created-first, attempts each resource once, and never raises: a failure is
recorded as an outcome with the command to fix it by hand (FR-SAFE-005, FR-SAFE-006). The tracker
accepts only resources named for this run, so it cannot remove anything else (NFR-SEC-006).
"""

import logging
import signal
from collections.abc import Callable, Generator, Iterable, Sequence
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from pathlib import PurePosixPath
from types import FrameType
from typing import Literal

from netbench_ci.errors import CleanupError
from netbench_ci.exit_codes import ExitCode, most_severe

logger = logging.getLogger(__name__)

ResourceKind = Literal["bpffs_pin_dir", "netns", "veth", "sysctl", "kernel_module", "tempdir"]
_GLOBAL_KINDS = ("sysctl", "kernel_module")
"""Not named for a run: the caller registers one only if this run changed it."""
CleanupStatus = Literal["removed", "restored", "already_gone"]
_DONE_STATUSES: tuple[CleanupStatus, ...] = ("removed", "restored", "already_gone")
_ABORTED = "cleanup aborted by a third signal"
_WAKE_INTERVAL_SECONDS = 0.1


def run_prefix(run_id: str) -> str:
    """Name prefix of everything a run creates (FR-SAFE-004)."""
    return f"netbench-{run_id[:8]}"


def short_prefix(run_id: str) -> str:
    """The prefix for length-limited names, such as 15-character interface names."""
    return f"nb{run_id[:6]}"


@dataclass(frozen=True, slots=True)
class Resource:
    """Something a run created. ``cleanup`` removes it and returns what happened."""

    kind: ResourceKind
    ident: str
    cleanup: Callable[[], CleanupStatus]
    manual_hint: str


@dataclass(frozen=True, slots=True)
class CleanupOutcome:
    """What cleanup did to one resource; the fields of ``result.cleanup.resources[]``."""

    kind: str
    id: str
    status: Literal["removed", "restored", "already_gone", "failed"]
    error: str | None
    manual_hint: str | None


class _CleanupAborted(BaseException):
    """Raised into a running cleanup callable by the third signal. Never leaves the tracker."""


class ResourceTracker:
    """The resources of one run, cleaned up last-created-first."""

    def __init__(self, run_id: str) -> None:
        """Start empty; only resources named for ``run_id`` will be accepted."""
        self._prefixes = (run_prefix(run_id), short_prefix(run_id))
        self._pending: list[Resource] = []
        self._outcomes: list[CleanupOutcome] = []
        self._attempting = False
        self._cleanup_started = False
        self._aborted = False

    @property
    def cleanup_started(self) -> bool:
        """Whether ``cleanup_all`` has been called. From then on, signals never stop the run."""
        return self._cleanup_started

    @property
    def aborted(self) -> bool:
        """Whether a third signal cut cleanup short."""
        return self._aborted

    @property
    def failures(self) -> list[CleanupOutcome]:
        """The outcomes of resources that may still exist."""
        return [outcome for outcome in self._outcomes if outcome.status == "failed"]

    def register(self, resource: Resource) -> None:
        """Track a resource. Call this **before** creating it.

        A signal can stop a command after it created the resource and before anyone hears about it.
        So the cleanup callable returns ``already_gone`` if the resource never appeared. The name
        carries this run's id, so nothing else can be hit (FR-SAFE-004).

        Raises:
            ValueError: a bug in the caller: the name lacks this run's prefix, the resource has no
                manual hint, or a cleanup callable tried to register more.
        """
        if self._attempting:
            raise ValueError(f"resource {resource.ident} was registered during cleanup")
        if not resource.manual_hint:
            raise ValueError(f"resource {resource.ident} needs a manual hint")
        if resource.kind not in _GLOBAL_KINDS and not self._owned(resource.ident):
            raise ValueError(
                f"resource {resource.ident} does not carry this run's prefix "
                f"({' or '.join(self._prefixes)}), so NetBench may not clean it up"
            )
        self._pending.append(resource)

    def _owned(self, ident: str) -> bool:
        path = PurePosixPath(ident)
        return ".." not in path.parts and path.name.startswith(self._prefixes)

    def abort(self) -> None:
        """Stop cleaning: resources not cleaned yet are reported as failed, with their hints."""
        if not self._pending and not self._attempting:
            return  # everything is done, so nothing can be left behind
        self._aborted = True
        if self._attempting:
            raise _CleanupAborted(_ABORTED)

    def cleanup_all(self) -> list[CleanupOutcome]:
        """Clean up everything not attempted yet and return every outcome so far. Never raises."""
        self._cleanup_started = True
        self._clean_pending()
        return list(self._outcomes)

    def cleanup_load(self) -> list[CleanupOutcome]:
        """Clean up what one load of the program registered, between loads (ADR-0011). Never raises.

        Unlike ``cleanup_all`` the run goes on afterwards, so a first signal still stops it, and
        resources may be registered again. Returns the outcomes of this call only.
        """
        done = len(self._outcomes)
        self._clean_pending()
        return self._outcomes[done:]

    def _clean_pending(self) -> None:
        while self._pending:
            resource = self._pending.pop()
            try:
                outcome = (
                    self._failed(resource, _ABORTED) if self._aborted else self._clean(resource)
                )
            except _CleanupAborted as err:  # the signal landed as _clean was handling a failure
                outcome = self._failed(resource, str(err))
            except BaseException as err:  # "never raises" also covers what _clean itself may hit
                outcome = self._failed(resource, _describe(err))
            self._outcomes.append(outcome)

    def _clean(self, resource: Resource) -> CleanupOutcome:
        try:
            self._attempting = True
            status = resource.cleanup()
            self._attempting = False
        except BaseException as err:  # even Ctrl-C: the remaining resources must still be cleaned
            self._attempting = False
            text = _ABORTED if isinstance(err, _CleanupAborted) else _describe(err)
            logger.warning("cleanup of %s failed: %s", resource.ident, text)
            return self._failed(resource, text)
        if status not in _DONE_STATUSES:
            return self._failed(resource, f"cleanup returned {status!r}")
        logger.debug("cleanup of %s: %s", resource.ident, status)
        return CleanupOutcome(resource.kind, resource.ident, status, None, None)

    @staticmethod
    def _failed(resource: Resource, error: str) -> CleanupOutcome:
        return CleanupOutcome(resource.kind, resource.ident, "failed", error, resource.manual_hint)


def _describe(err: BaseException) -> str:
    try:
        text = str(err)
    except Exception:  # an exception whose __str__ raises must not stop the other resources
        text = ""
    return f"{type(err).__name__}: {text}" if text else type(err).__name__


@dataclass(slots=True)
class SignalState:
    """How many stop signals the run has received."""

    count: int = 0
    first_signal: str | None = None
    may_raise: bool = False

    @property
    def interrupted(self) -> bool:
        """Whether the run was asked to stop."""
        return self.count > 0

    @contextmanager
    def stoppable(self) -> Generator[None, None, None]:
        """Let the first signal raise ``KeyboardInterrupt`` inside this block, and nowhere else.

        Put this around code that may block, such as an adapter call, and catch the exception
        outside it. Everything else never sees the exception, so no signal can land between two
        statements and skip cleanup or the result. A signal that came before this block was only
        counted: check ``interrupted`` as the first thing inside it, or the block runs regardless.
        """
        self.may_raise = True
        try:
            yield
        finally:
            self.may_raise = False


@contextmanager
def signal_policy(
    tracker: ResourceTracker | Sequence[ResourceTracker],
    signals: Iterable[int] = (signal.SIGINT, signal.SIGTERM),
) -> Generator[SignalState, None, None]:
    """Apply FR-SAFE-005 inside the block. SIGINT and SIGTERM count together.

    ``tracker`` can be several, for runs that share one session (``netbench ab``). A third signal
    aborts the cleanup of all of them.

    - First: stops the run: raises ``KeyboardInterrupt`` inside ``SignalState.stoppable``. Anywhere
      else it is only counted, and the run stops at its next check of ``interrupted``.
    - Second: logged and ignored.
    - Third: aborts cleanup, even a cleanup callable that is blocked.

    A signal that lands just before a blocking call starts does not wake that call, so Python would
    only run this handler when the call ends. From the first signal on, a timer wakes the process
    often enough that later signals are always handled. It stays off until then so it cannot disturb
    a measurement. The first signal itself can still be seen late: when the blocking call ends (all
    of them have timeouts, see ``procs``) or when another signal arrives.

    The caller runs ``tracker.cleanup_all()`` inside the block, so cleanup stays protected.
    """
    trackers = (tracker,) if isinstance(tracker, ResourceTracker) else tuple(tracker)
    state = SignalState()

    def handler(signum: int, frame: FrameType | None) -> None:
        name = signal.Signals(signum).name
        state.count += 1
        count = state.count  # a nested signal can raise state.count while this one is handled
        if count == 1:
            state.first_signal = name
            signal.setitimer(signal.ITIMER_REAL, _WAKE_INTERVAL_SECONDS, _WAKE_INTERVAL_SECONDS)
            if any(each.cleanup_started for each in trackers):
                _log_in_handler(
                    logging.WARNING, "received %s during cleanup: cleanup continues", name
                )
                return
            _log_in_handler(logging.WARNING, "received %s: stopping the run and cleaning up", name)
            if state.may_raise:
                raise KeyboardInterrupt
            return
        if count == 2:
            _log_in_handler(
                logging.WARNING, "received %s again: ignored while cleanup finishes", name
            )
            return
        _log_in_handler(
            logging.ERROR, "received %s a third time: aborting cleanup, resources may remain", name
        )
        for each in trackers:
            each.abort()

    previous_alarm = signal.signal(signal.SIGALRM, lambda *_: None)
    previous = {signum: signal.signal(signum, handler) for signum in signals}
    try:
        yield state
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        for signum, old_handler in previous.items():
            signal.signal(signum, old_handler)
        signal.signal(signal.SIGALRM, previous_alarm)


def _log_in_handler(level: int, message: str, name: str) -> None:
    """Log from a signal handler, which must go on to act even if the line cannot be written.

    A handler can run in the middle of another log write to the same stream. The nested write then
    raises, and so does logging's own error report, because it writes to stderr too.
    """
    with suppress(Exception):
        logger.log(level, message, name)


def final_exit_code(run_code: ExitCode, signals: SignalState, tracker: ResourceTracker) -> ExitCode:
    """The exit code of a finished run.

    An aborted cleanup is always 6: resources left behind are what the user must act on
    (FR-SAFE-005). Everything else follows the precedence in CLI_SPEC § Exit codes.
    """
    if tracker.aborted:
        return ExitCode.CLEANUP_FAILED
    codes = [run_code]
    if signals.interrupted:
        codes.append(ExitCode.INTERRUPTED)
    if tracker.failures:
        codes.append(ExitCode.CLEANUP_FAILED)
    return most_severe(codes)


def cleanup_error(outcomes: Sequence[CleanupOutcome]) -> CleanupError | None:
    """The exit-6 error with every manual removal command (FR-SAFE-006), or None if all is well."""
    hints = [outcome.manual_hint for outcome in outcomes if outcome.status == "failed"]
    if not hints:
        return None
    count = len(hints)
    return CleanupError(
        f"cleanup failed: {count} resource{'' if count == 1 else 's'} may remain",
        hint="\n  ".join(["remove them by hand:", *(str(hint) for hint in hints)]),
    )
