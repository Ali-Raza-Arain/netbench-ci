# Covers: FR-SAFE-004, FR-SAFE-005, FR-SAFE-006, NFR-REL-002, NFR-SEC-006
"""Cleanup: LIFO, idempotent, never raises, only this run's resources, and the signal policy."""

import _thread
import dataclasses
import io
import logging
import os
import signal
import subprocess
import sys
import textwrap
import threading
import time
from collections.abc import Callable, Iterator

import pytest

from netbench_ci.errors import CleanupError
from netbench_ci.exit_codes import ExitCode
from netbench_ci.resources import (
    Resource,
    ResourceTracker,
    _CleanupAborted,
    cleanup_error,
    final_exit_code,
    run_prefix,
    short_prefix,
    signal_policy,
)
from netbench_ci.results.models import ResourceOutcome

RUN_ID = "1a2b3c4d-5e6f-4a7b-8c9d-0e1f2a3b4c5d"
PIN_DIR = "/sys/fs/bpf/netbench-1a2b3c4d"


def tracker_with(*names: str, calls: list[str] | None = None) -> ResourceTracker:
    """A tracker holding one pin-dir resource per name; cleaning one appends its name to calls."""
    tracker = ResourceTracker(RUN_ID)
    for name in names:
        tracker.register(pin_dir(name, calls))
    return tracker


def pin_dir(
    name: str,
    calls: list[str] | None = None,
    action: Callable[[], object] | None = None,
) -> Resource:
    def cleanup() -> str:
        if calls is not None:
            calls.append(name)
        if action is not None:
            action()
        return "removed"

    return Resource("bpffs_pin_dir", f"{PIN_DIR}-{name}", cleanup, f"sudo rm -rf {PIN_DIR}-{name}")  # type: ignore[arg-type]


def send(signum: int = signal.SIGINT) -> None:
    os.kill(os.getpid(), signum)


# --- names (FR-SAFE-004, NFR-SEC-006) ----------------------------------------------------------


def test_run_scoped_prefixes() -> None:
    assert run_prefix(RUN_ID) == "netbench-1a2b3c4d"
    assert short_prefix(RUN_ID) == "nb1a2b3c"
    assert len(short_prefix(RUN_ID)) + 7 <= 15  # room for a suffix in a 15-character interface name


@pytest.mark.parametrize(
    ("kind", "ident"),
    [
        ("bpffs_pin_dir", PIN_DIR),
        ("bpffs_pin_dir", f"{PIN_DIR}/"),
        ("netns", "nb1a2b3cg"),
        ("veth", "nb1a2b3cd0"),
        ("tempdir", "/tmp/netbench-1a2b3c4d-xk2"),  # noqa: S108
        ("sysctl", "kernel.bpf_stats_enabled"),
    ],
)
def test_resources_of_this_run_are_accepted(kind: str, ident: str) -> None:
    ResourceTracker(RUN_ID).register(Resource(kind, ident, lambda: "removed", "by hand"))  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("kind", "ident"),
    [
        ("bpffs_pin_dir", "/sys/fs/bpf/other"),
        ("bpffs_pin_dir", "/sys/fs/bpf/netbench-ffffffff"),
        ("bpffs_pin_dir", f"{PIN_DIR}/../.."),
        ("bpffs_pin_dir", f"{PIN_DIR}/../other"),
        ("netns", "nbffffffg"),
        ("veth", "eth0"),
        ("tempdir", "/home/someone"),
    ],
)
def test_a_resource_this_run_did_not_name_is_refused(kind: str, ident: str) -> None:
    with pytest.raises(ValueError, match="prefix"):
        ResourceTracker(RUN_ID).register(Resource(kind, ident, lambda: "removed", "by hand"))  # type: ignore[arg-type]


def test_a_resource_needs_a_manual_hint() -> None:
    with pytest.raises(ValueError, match="manual hint"):
        ResourceTracker(RUN_ID).register(Resource("bpffs_pin_dir", PIN_DIR, lambda: "removed", ""))


# --- cleanup (FR-SAFE-005, FR-SAFE-006) --------------------------------------------------------


def test_cleanup_runs_last_created_first() -> None:
    calls: list[str] = []
    outcomes = tracker_with("a", "b", "c", calls=calls).cleanup_all()

    assert calls == ["c", "b", "a"]
    assert [o.id for o in outcomes] == [f"{PIN_DIR}-{n}" for n in "cba"]
    assert all(o.status == "removed" and o.error is None for o in outcomes)
    assert all(o.manual_hint is None for o in outcomes)


def test_a_second_cleanup_changes_nothing() -> None:
    calls: list[str] = []
    tracker = tracker_with("a", "b", calls=calls)

    first = tracker.cleanup_all()
    second = tracker.cleanup_all()

    assert calls == ["b", "a"]
    assert second == first


def test_a_resource_registered_after_cleanup_is_still_cleaned() -> None:
    calls: list[str] = []
    tracker = tracker_with("a", calls=calls)
    tracker.cleanup_all()
    tracker.register(pin_dir("late", calls))

    outcomes = tracker.cleanup_all()

    assert calls == ["a", "late"]
    assert [o.id.rsplit("-", 1)[1] for o in outcomes] == ["a", "late"]


def test_cleanup_between_loads_cleans_what_is_pending_and_the_run_goes_on() -> None:
    # ADR-0011: each load is cleaned up before the next; the final cleanup reports them all.
    calls: list[str] = []
    tracker = tracker_with("a", "b", calls=calls)

    first = tracker.cleanup_load()

    assert calls == ["b", "a"]
    assert [o.status for o in first] == ["removed", "removed"]
    assert not tracker.cleanup_started  # so a first signal still stops the run
    tracker.register(pin_dir("a", calls))  # the next load, with the same name
    assert tracker.cleanup_load() == [first[1]]  # only this call's outcomes
    assert tracker.cleanup_all() == [*first, first[1]]
    assert calls == ["b", "a", "a"]
    assert tracker.cleanup_started


def test_a_failure_between_loads_counts_as_a_cleanup_failure() -> None:
    def busy() -> None:
        raise OSError("busy")

    tracker = ResourceTracker(RUN_ID)
    tracker.register(pin_dir("a", action=busy))

    (outcome,) = tracker.cleanup_load()

    assert outcome.status == "failed"
    assert outcome.manual_hint == f"sudo rm -rf {PIN_DIR}-a"
    assert tracker.failures == [outcome]


@pytest.mark.parametrize("status", ["removed", "restored", "already_gone"])
def test_the_status_comes_from_the_cleanup_callable(status: str) -> None:
    tracker = ResourceTracker(RUN_ID)
    tracker.register(Resource("bpffs_pin_dir", PIN_DIR, lambda: status, "by hand"))  # type: ignore[arg-type,return-value]
    assert tracker.cleanup_all()[0].status == status


@pytest.mark.parametrize(
    ("problem", "error"),
    [
        (OSError(16, "Device or resource busy"), "OSError: [Errno 16] Device or resource busy"),
        (KeyboardInterrupt(), "KeyboardInterrupt"),
        (SystemExit(3), "SystemExit: 3"),
    ],
)
def test_a_failing_cleanup_is_recorded_and_the_rest_still_run(
    problem: BaseException, error: str
) -> None:
    def fail() -> None:
        raise problem

    calls: list[str] = []
    tracker = ResourceTracker(RUN_ID)
    tracker.register(pin_dir("a", calls))
    tracker.register(pin_dir("b", calls, action=fail))
    tracker.register(pin_dir("c", calls))

    outcomes = tracker.cleanup_all()  # never raises

    assert calls == ["c", "b", "a"]
    assert [o.status for o in outcomes] == ["removed", "failed", "removed"]
    assert outcomes[1].error == error
    assert outcomes[1].manual_hint == f"sudo rm -rf {PIN_DIR}-b"
    assert tracker.failures == [outcomes[1]]


def test_a_callable_that_returns_no_status_counts_as_failed() -> None:
    tracker = ResourceTracker(RUN_ID)
    tracker.register(Resource("bpffs_pin_dir", PIN_DIR, lambda: None, "by hand"))  # type: ignore[arg-type,return-value]
    outcome = tracker.cleanup_all()[0]
    assert outcome.status == "failed"
    assert outcome.error == "cleanup returned None"


def test_cleanup_error_lists_every_manual_command() -> None:
    def fail() -> None:
        raise OSError("busy")

    tracker = ResourceTracker(RUN_ID)
    tracker.register(pin_dir("a", action=fail))
    tracker.register(pin_dir("b"))
    tracker.register(pin_dir("c", action=fail))

    error = cleanup_error(tracker.cleanup_all())

    assert isinstance(error, CleanupError)
    assert error.exit_code == ExitCode.CLEANUP_FAILED
    assert error.message == "cleanup failed: 2 resources may remain"
    assert error.hint == (
        f"remove them by hand:\n  sudo rm -rf {PIN_DIR}-c\n  sudo rm -rf {PIN_DIR}-a"
    )


def test_no_cleanup_error_when_all_went_well() -> None:
    assert cleanup_error(tracker_with("a").cleanup_all()) is None


# --- signal policy (FR-SAFE-005), real signals to this process ----------------------------------


@pytest.mark.parametrize("signum", [signal.SIGINT, signal.SIGTERM])
def test_first_signal_stops_the_run_then_cleanup_completes(signum: int) -> None:
    calls: list[str] = []
    tracker = tracker_with("a", "b", calls=calls)

    with signal_policy(tracker) as signals:
        with pytest.raises(KeyboardInterrupt), signals.stoppable():
            send(signum)
        outcomes = tracker.cleanup_all()

    assert signals.interrupted
    assert calls == ["b", "a"]
    assert all(o.status == "removed" for o in outcomes)
    assert final_exit_code(ExitCode.OK, signals, tracker) == ExitCode.INTERRUPTED


def test_second_signal_during_cleanup_is_logged_and_ignored(
    caplog: pytest.LogCaptureFixture,
) -> None:
    calls: list[str] = []
    tracker = ResourceTracker(RUN_ID)
    tracker.register(pin_dir("a", calls))
    tracker.register(pin_dir("b", calls, action=send))

    with caplog.at_level(logging.WARNING), signal_policy(tracker) as signals:
        with pytest.raises(KeyboardInterrupt), signals.stoppable():
            send()
        outcomes = tracker.cleanup_all()

    assert calls == ["b", "a"]
    assert all(o.status == "removed" for o in outcomes)
    assert "ignored" in caplog.text
    assert not tracker.aborted
    assert final_exit_code(ExitCode.OK, signals, tracker) == ExitCode.INTERRUPTED


def test_first_signal_during_a_normal_cleanup_does_not_stop_it() -> None:
    calls: list[str] = []
    tracker = ResourceTracker(RUN_ID)
    tracker.register(pin_dir("a", calls))
    tracker.register(pin_dir("b", calls, action=send))

    with signal_policy(tracker) as signals:
        outcomes = tracker.cleanup_all()

    assert calls == ["b", "a"]
    assert all(o.status == "removed" for o in outcomes)
    assert signals.interrupted
    assert final_exit_code(ExitCode.OK, signals, tracker) == ExitCode.INTERRUPTED


def test_a_signal_after_cleanup_cannot_stop_the_result_being_written() -> None:
    tracker = tracker_with("a")

    with signal_policy(tracker) as signals:
        tracker.cleanup_all()
        send()  # must not raise: writing the result comes next

    assert signals.interrupted


@pytest.mark.parametrize(
    "order",
    [
        (signal.SIGINT, signal.SIGINT, signal.SIGINT),
        (signal.SIGTERM, signal.SIGINT, signal.SIGTERM),
    ],
)
def test_third_signal_aborts_cleanup_with_exit_6(order: tuple[int, int, int]) -> None:
    def two_more_signals() -> None:
        send(order[1])
        send(order[2])
        pytest.fail("the third signal must stop this callable")  # pragma: no cover

    calls: list[str] = []
    tracker = ResourceTracker(RUN_ID)
    tracker.register(pin_dir("a", calls))
    tracker.register(pin_dir("b", calls))
    tracker.register(pin_dir("c", calls, action=two_more_signals))

    with signal_policy(tracker) as signals:
        with pytest.raises(KeyboardInterrupt), signals.stoppable():
            send(order[0])
        outcomes = tracker.cleanup_all()  # never raises, even when aborted

    assert calls == ["c"]  # a and b were not attempted
    assert tracker.aborted
    assert [o.status for o in outcomes] == ["failed", "failed", "failed"]
    assert all("aborted" in str(o.error) for o in outcomes)
    assert [o.manual_hint for o in outcomes] == [f"sudo rm -rf {PIN_DIR}-{n}" for n in "cba"]
    assert final_exit_code(ExitCode.OK, signals, tracker) == ExitCode.CLEANUP_FAILED


def test_three_signals_before_cleanup_mean_nothing_is_attempted() -> None:
    calls: list[str] = []
    tracker = tracker_with("a", calls=calls)

    with signal_policy(tracker) as signals:
        with pytest.raises(KeyboardInterrupt), signals.stoppable():
            send()
        send()
        send()
        outcomes = tracker.cleanup_all()

    assert calls == []
    assert outcomes[0].status == "failed"
    assert outcomes[0].manual_hint == f"sudo rm -rf {PIN_DIR}-a"


def test_a_first_signal_outside_a_stoppable_block_is_only_counted() -> None:
    tracker = tracker_with("a")

    with signal_policy(tracker) as signals:
        send()  # must not raise: the runner's own code never sees KeyboardInterrupt

        assert signals.interrupted
        assert signals.first_signal == "SIGINT"
        with signals.stoppable():
            send()  # the second signal never raises either
        outcomes = tracker.cleanup_all()

    assert outcomes[0].status == "removed"


def test_a_stoppable_block_ends_with_the_flag_cleared_even_when_it_raises() -> None:
    with signal_policy(ResourceTracker(RUN_ID)) as signals:
        with pytest.raises(KeyboardInterrupt), signals.stoppable():
            send()
        send()  # the second signal: nothing to raise

    assert signals.count == 2


def test_after_a_stoppable_block_a_first_signal_no_longer_raises() -> None:
    with signal_policy(ResourceTracker(RUN_ID)) as signals:
        with signals.stoppable():
            pass
        send()  # must not raise

    assert signals.interrupted


def test_a_stoppable_block_does_not_raise_for_a_signal_taken_before_it() -> None:
    # Teardown must still run after a signal: the caller decides what to skip.
    with signal_policy(ResourceTracker(RUN_ID)) as signals:
        send()
        with signals.stoppable():
            finished = True

    assert finished


def test_previous_signal_handlers_are_restored() -> None:
    before = signal.getsignal(signal.SIGINT), signal.getsignal(signal.SIGTERM)

    with pytest.raises(RuntimeError), signal_policy(ResourceTracker(RUN_ID)):
        assert signal.getsignal(signal.SIGINT) != before[0]
        raise RuntimeError

    assert (signal.getsignal(signal.SIGINT), signal.getsignal(signal.SIGTERM)) == before


def test_an_abort_landing_while_a_failure_is_being_handled_is_still_recorded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def aborted(resource: Resource) -> None:
        raise _CleanupAborted("aborted")

    tracker = tracker_with("a")
    monkeypatch.setattr(tracker, "_clean", aborted)

    outcome = tracker.cleanup_all()[0]

    assert outcome.status == "failed"
    assert outcome.manual_hint == f"sudo rm -rf {PIN_DIR}-a"


def test_the_wake_up_timer_starts_at_the_first_signal_and_is_removed_afterwards() -> None:
    before = signal.getsignal(signal.SIGALRM)

    with signal_policy(ResourceTracker(RUN_ID)) as signals:
        assert signal.getitimer(signal.ITIMER_REAL) == (0.0, 0.0)  # never during a measurement
        with pytest.raises(KeyboardInterrupt), signals.stoppable():
            send()
        assert signal.getitimer(signal.ITIMER_REAL)[1] > 0

    assert signal.getitimer(signal.ITIMER_REAL) == (0.0, 0.0)
    assert signal.getsignal(signal.SIGALRM) == before


# --- signals that land at the worst moment -------------------------------------------------------


class ReentrantStream(io.StringIO):
    """Refuses a write during a write, as the real stderr does when a handler logs mid-write."""

    def __init__(self, signal_on: str) -> None:
        super().__init__()
        self._signal_on = signal_on
        self._writing = False

    def write(self, text: str) -> int:
        if self._writing:
            raise RuntimeError("reentrant call")
        self._writing = True
        try:
            written = super().write(text)
            if self._signal_on in text:
                send()  # the next signal lands here, while this write is still in progress
            return written
        finally:
            self._writing = False


@pytest.fixture
def signal_during_write(monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[[str], io.StringIO]]:
    logger = logging.getLogger("netbench_ci")
    handlers: list[logging.Handler] = []

    def install(signal_on: str) -> io.StringIO:
        stream = ReentrantStream(signal_on)
        monkeypatch.setattr(sys, "stderr", stream)  # logging reports its own errors there
        handlers.append(logging.StreamHandler(stream))
        logger.addHandler(handlers[-1])
        return stream

    yield install
    for handler in handlers:
        logger.removeHandler(handler)


def test_a_first_signal_landing_inside_a_log_write_still_stops_the_run(
    signal_during_write: Callable[[str], io.StringIO],
) -> None:
    stream = signal_during_write("working")

    with (
        signal_policy(ResourceTracker(RUN_ID)) as signals,
        pytest.raises(KeyboardInterrupt),
        signals.stoppable(),
    ):
        logging.getLogger("netbench_ci.test").warning("working")

    assert signals.interrupted
    assert "Logging error" not in stream.getvalue()


def test_a_third_signal_landing_inside_the_second_signals_log_line_still_aborts(
    signal_during_write: Callable[[str], io.StringIO],
) -> None:
    stream = signal_during_write("ignored")
    survived: list[bool] = []

    def second_signal() -> None:
        send()
        survived.append(True)

    tracker = ResourceTracker(RUN_ID)
    tracker.register(pin_dir("a", action=second_signal))

    with signal_policy(tracker) as signals:
        with pytest.raises(KeyboardInterrupt), signals.stoppable():
            send()
        outcomes = tracker.cleanup_all()

    assert not survived
    assert tracker.aborted
    assert outcomes[0].status == "failed"
    assert final_exit_code(ExitCode.OK, signals, tracker) == ExitCode.CLEANUP_FAILED
    assert "Logging error" not in stream.getvalue()


def test_a_third_signal_that_does_not_wake_a_blocking_call_still_aborts() -> None:
    # interrupt_main sets Python's signal flag and sends no kernel signal, which is exactly what a
    # signal landing just before a blocking syscall leaves behind: flag set, syscall not woken.
    def second_signal_then_block() -> None:
        send()
        threading.Timer(0.05, _thread.interrupt_main, [signal.SIGINT]).start()
        time.sleep(5)

    tracker = ResourceTracker(RUN_ID)
    tracker.register(pin_dir("a", action=second_signal_then_block))
    started = time.monotonic()

    with signal_policy(tracker) as signals:
        with pytest.raises(KeyboardInterrupt), signals.stoppable():
            send()
        tracker.cleanup_all()

    assert time.monotonic() - started < 4  # the sleep was cut short, not waited out
    assert tracker.aborted


# --- misbehaving cleanup callables ---------------------------------------------------------------


class BadStrError(Exception):
    def __str__(self) -> str:
        raise ValueError("cannot be shown")


def test_an_exception_that_cannot_be_shown_does_not_stop_cleanup() -> None:
    calls: list[str] = []

    def fail() -> None:
        raise BadStrError

    tracker = ResourceTracker(RUN_ID)
    tracker.register(pin_dir("a", calls))
    tracker.register(pin_dir("b", calls, action=fail))

    outcomes = tracker.cleanup_all()

    assert calls == ["b", "a"]
    assert [o.status for o in outcomes] == ["failed", "removed"]
    assert outcomes[0].error == "BadStrError"


def test_a_callable_that_registers_a_resource_fails_and_the_others_still_run() -> None:
    calls: list[str] = []
    tracker = ResourceTracker(RUN_ID)

    def registers() -> None:
        tracker.register(pin_dir("late", calls))

    tracker.register(pin_dir("a", calls))
    tracker.register(pin_dir("b", calls, action=registers))

    outcomes = tracker.cleanup_all()

    assert calls == ["b", "a"]  # each once; the late one never entered, so the loop always ends
    assert [o.id for o in outcomes] == [f"{PIN_DIR}-b", f"{PIN_DIR}-a"]
    assert [o.status for o in outcomes] == ["failed", "removed"]


def test_a_third_signal_after_everything_is_clean_aborts_nothing() -> None:
    tracker = tracker_with("a")

    with signal_policy(tracker) as signals:
        tracker.cleanup_all()
        send()
        send()
        send()

    assert not tracker.aborted
    assert final_exit_code(ExitCode.OK, signals, tracker) == ExitCode.INTERRUPTED


def test_a_third_signal_during_the_last_resource_still_stops_it() -> None:
    calls: list[str] = []

    def blocked() -> None:
        send()
        send()
        send()
        calls.append("survived")

    tracker = ResourceTracker(RUN_ID)
    tracker.register(pin_dir("a", action=blocked))

    with signal_policy(tracker):
        outcomes = tracker.cleanup_all()

    assert calls == []
    assert tracker.aborted
    assert outcomes[0].status == "failed"


# --- exit code rule ----------------------------------------------------------------------------


def failed_tracker() -> ResourceTracker:
    def fail() -> None:
        raise OSError("busy")

    tracker = ResourceTracker(RUN_ID)
    tracker.register(pin_dir("a", action=fail))
    tracker.cleanup_all()
    return tracker


class Signals:
    def __init__(self, interrupted: bool) -> None:
        self.interrupted = interrupted


@pytest.mark.parametrize(
    ("run_code", "interrupted", "make_tracker", "expected"),
    [
        (ExitCode.OK, False, tracker_with, ExitCode.OK),
        (ExitCode.OK, True, tracker_with, ExitCode.INTERRUPTED),
        (ExitCode.OK, False, failed_tracker, ExitCode.CLEANUP_FAILED),
        (ExitCode.BACKEND_FAILURE, False, tracker_with, ExitCode.BACKEND_FAILURE),
        (ExitCode.BACKEND_FAILURE, False, failed_tracker, ExitCode.CLEANUP_FAILED),
        # Ordinary precedence: 130 beats 6 (CLI_SPEC § Exit codes).
        (ExitCode.OK, True, failed_tracker, ExitCode.INTERRUPTED),
    ],
)
def test_final_exit_code(
    run_code: ExitCode,
    interrupted: bool,
    make_tracker: Callable[[], ResourceTracker],
    expected: ExitCode,
) -> None:
    assert final_exit_code(run_code, Signals(interrupted), make_tracker()) == expected  # type: ignore[arg-type]


def test_an_aborted_cleanup_is_exit_6_whatever_else_happened() -> None:
    tracker = tracker_with("a")
    tracker.abort()
    tracker.cleanup_all()
    assert final_exit_code(ExitCode.BACKEND_FAILURE, Signals(True), tracker) == (  # type: ignore[arg-type]
        ExitCode.CLEANUP_FAILED
    )


@pytest.mark.parametrize("fail", [False, True])
def test_outcomes_can_fill_the_result_document(fail: bool) -> None:
    def action() -> None:
        if fail:
            raise OSError("busy")

    tracker = ResourceTracker(RUN_ID)
    tracker.register(pin_dir("a", action=action))

    outcome = tracker.cleanup_all()[0]

    ResourceOutcome(**dataclasses.asdict(outcome))


# --- end to end: a real process, real signals from outside, cli.main's exit codes ---------------

PROGRAM = textwrap.dedent(
    f"""
    import sys
    import time
    from netbench_ci import cli
    from netbench_ci.exit_codes import ExitCode
    from netbench_ci.resources import (
        Resource, ResourceTracker, cleanup_error, final_exit_code, signal_policy,
    )

    def blocked_cleanup():
        print("cleaning", flush=True)
        time.sleep(60)
        return "removed"

    def fake_run(args):
        tracker = ResourceTracker({RUN_ID!r})
        blocked = len(sys.argv) > 1
        tracker.register(Resource(
            "netns", "nb1a2b3cg", lambda: "removed", "sudo ip netns del nb1a2b3cg",
        ))
        tracker.register(Resource(
            "bpffs_pin_dir", {PIN_DIR!r},
            blocked_cleanup if blocked else (lambda: "removed"),
            "sudo rm -rf {PIN_DIR}",
        ))
        with signal_policy(tracker) as signals:
            try:
                print("running", flush=True)
                with signals.stoppable():
                    while not signals.interrupted:
                        time.sleep(0.05)
            except KeyboardInterrupt:
                pass
            outcomes = tracker.cleanup_all()
        code = final_exit_code(ExitCode.OK, signals, tracker)
        if code == ExitCode.CLEANUP_FAILED:
            raise cleanup_error(outcomes)
        return code

    cli._doctor = fake_run
    sys.exit(cli.main(["doctor"]))
    """
)


def start(*arguments: str) -> subprocess.Popen[str]:
    # Fixed argv with our own interpreter; no shell.
    return subprocess.Popen(  # noqa: S603
        [sys.executable, "-c", PROGRAM, *arguments],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )


def wait_for_line(stream: object, text: str) -> None:
    for line in stream:  # type: ignore[attr-defined]
        if text in line:
            return
    pytest.fail(f"never saw {text!r}")  # pragma: no cover


@pytest.mark.parametrize("signum", [signal.SIGINT, signal.SIGTERM])
def test_a_process_exits_130_after_one_signal_and_cleans_up(signum: int) -> None:
    process = start()
    try:
        wait_for_line(process.stdout, "running")
        process.send_signal(signum)
        _, err = process.communicate(timeout=20)
    finally:
        process.kill()

    assert process.returncode == 130
    assert "stopping the run" in err
    assert "may remain" not in err


@pytest.mark.parametrize("signum", [signal.SIGINT, signal.SIGTERM])
def test_a_process_exits_6_and_prints_leftovers_after_three_signals(signum: int) -> None:
    started = time.monotonic()
    process = start("--blocked-cleanup")
    try:
        wait_for_line(process.stdout, "running")
        process.send_signal(signum)
        wait_for_line(process.stdout, "cleaning")
        # Identical pending signals merge, so send the next one only after the last was handled.
        process.send_signal(signum)
        wait_for_line(process.stderr, "ignored")
        process.send_signal(signum)
        _, err = process.communicate(timeout=20)
    finally:
        process.kill()

    assert process.returncode == 6
    assert time.monotonic() - started < 30  # the blocked cleanup was really stopped
    assert "error: cleanup failed: 2 resources may remain" in err
    assert f"sudo rm -rf {PIN_DIR}" in err
    assert "sudo ip netns del nb1a2b3cg" in err
    assert "Traceback" not in err


def test_one_policy_covers_several_trackers_and_a_third_signal_aborts_them_all() -> None:
    # netbench ab: two runs, two trackers, one session (FR-AB-001 with FR-SAFE-005).
    other_id = "9f8e7d6c-5b4a-4c3d-8e2f-1a0b9c8d7e6f"
    calls: list[str] = []
    first = ResourceTracker(RUN_ID)
    first.register(pin_dir("a", calls))
    second = ResourceTracker(other_id)
    second.register(
        Resource(  # type: ignore[arg-type]
            "bpffs_pin_dir",
            "/sys/fs/bpf/netbench-9f8e7d6c",
            lambda: (calls.append("b"), send(), send())[0] or "removed",
            "sudo rm -rf /sys/fs/bpf/netbench-9f8e7d6c",
        )
    )

    with signal_policy([first, second]) as signals:
        with pytest.raises(KeyboardInterrupt), signals.stoppable():
            send()
        later = second.cleanup_all()  # the second and third signal land in here
        earlier = first.cleanup_all()

    assert calls == ["b"]  # the first tracker was aborted too: its resource was not attempted
    assert first.aborted and second.aborted
    assert [o.status for o in later + earlier] == ["failed", "failed"]
    assert final_exit_code(ExitCode.OK, signals, first) == ExitCode.CLEANUP_FAILED
