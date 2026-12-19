"""Write or read kernel files from inside a network namespace (ADR-0013, T5.1, T5.3).

Run as ``ip netns exec <ns> <python> -I -B -m netbench_ci.lab.nsfile <command> …``. The host's
``/sys/class/net`` and ``/proc/net`` show the host's namespace only; ``ip netns exec`` gives this
process the namespace's own views. Only the paths a lab run needs are accepted, so the helper cannot
be pointed at anything else. Standard library only: it starts once per command.

- ``write PATH VALUE…``: one write per value, in order.
- ``read PATH``: the file on stdout.
- ``traffic SECONDS``: start pktgen in this namespace, stop it after that time, wait for it to end.

Exit codes: 0 done, 1 the kernel refused (the reason on stderr), 2 a bad command or a path that is
not allowed.
"""

import re
import sys
import threading
from collections.abc import Sequence
from pathlib import Path

ALLOWED_PATHS = (
    re.compile(r"/sys/class/net/nb[0-9a-f]{6}[ab]/threaded"),
    re.compile(r"/proc/net/pktgen/(?:pgctrl|kpktgend_[0-9]{1,4}|nb[0-9a-f]{6}[ab])"),
)
_VALUE = re.compile(r"[ -~]{1,200}")  # printable ASCII, one line
PGCTRL = "/proc/net/pktgen/pgctrl"
MAX_TRAFFIC_S = 3600.0
STOP_WAIT_S = 10.0
_SECONDS = re.compile(r"[0-9]{1,4}(?:\.[0-9]{1,6})?")
USAGE = "usage: nsfile write PATH VALUE... | nsfile read PATH | nsfile traffic SECONDS"


def allowed(path: str) -> bool:
    """Whether ``path`` is one of the files a lab run may touch."""
    return any(pattern.fullmatch(path) for pattern in ALLOWED_PATHS)


def _complain(text: str) -> None:
    sys.stderr.write(f"{text}\n")


def _put(path: str, value: str) -> None:
    # One write call with the newline: pktgen's pgctrl drops the last byte (ADR-0013).
    with Path(path).open("w", encoding="ascii") as handle:
        handle.write(f"{value}\n")


def _write(path: str, values: Sequence[str]) -> int:
    if not allowed(path) or not all(_VALUE.fullmatch(value) for value in values):
        _complain(f"not allowed: {path!r} {' '.join(map(repr, values))}")
        return 2
    for value in values:
        try:
            _put(path, value)
        except OSError as err:
            _complain(f"cannot write {value!r} to {path}: {err.strerror or err}")
            return 1
    return 0


def _read(path: str) -> int:
    if not allowed(path):
        _complain(f"not allowed: {path!r}")
        return 2
    try:
        with Path(path).open(encoding="ascii", errors="replace") as handle:
            sys.stdout.write(handle.read())
    except OSError as err:
        _complain(f"cannot read {path}: {err.strerror or err}")
        return 1
    return 0


def _traffic(seconds: float) -> int:
    """Writing ``start`` blocks until pktgen stops, so a thread does that and this one stops it.

    A killed process also stops pktgen: the signal ends the blocked write, which tells the kernel
    threads to stop.
    """
    problems: list[str] = []

    def start() -> None:
        try:
            _put(PGCTRL, "start")
        except OSError as err:
            problems.append(f"cannot start pktgen: {err.strerror or err}")

    runner = threading.Thread(target=start, daemon=True)
    runner.start()
    runner.join(seconds)
    try:
        _put(PGCTRL, "stop")
    except OSError as err:
        problems.append(f"cannot stop pktgen: {err.strerror or err}")
    runner.join(STOP_WAIT_S)
    if runner.is_alive():
        problems.append(f"pktgen did not stop within {STOP_WAIT_S:g} s")
    for problem in problems:
        _complain(problem)
    return 1 if problems else 0


def main(argv: Sequence[str]) -> int:
    """Run one command; see the module docstring."""
    args = list(argv)
    if len(args) >= 3 and args[0] == "write":
        return _write(args[1], args[2:])
    if len(args) == 2 and args[0] == "read":
        return _read(args[1])
    if len(args) == 2 and args[0] == "traffic":
        if not _SECONDS.fullmatch(args[1]) or not 0 < float(args[1]) <= MAX_TRAFFIC_S:
            _complain(f"not a number of seconds up to {MAX_TRAFFIC_S:g}: {args[1]!r}")
            return 2
        return _traffic(float(args[1]))
    _complain(USAGE)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
