"""Write or read one kernel file from inside a network namespace (ADR-0013, T5.1).

Run as ``ip netns exec <ns> <python> -I -m netbench_ci.lab.nsfile write <path> <value>``. The host's
``/sys/class/net`` and ``/proc/net`` show the host's namespace only; ``ip netns exec`` gives this
process the namespace's own views. Only the paths a lab run needs are accepted, so the helper cannot
be pointed at anything else. Standard library only: it starts once per write.

Exit codes: 0 done, 1 the kernel refused (the reason on stderr), 2 a bad command or a path that is
not allowed.
"""

import re
import sys
from collections.abc import Sequence
from pathlib import Path

ALLOWED_PATHS = (
    re.compile(r"/sys/class/net/nb[0-9a-f]{6}[ab]/threaded"),
    re.compile(r"/proc/net/pktgen/(?:pgctrl|kpktgend_[0-9]{1,4}|nb[0-9a-f]{6}[ab])"),
)
_VALUE = re.compile(r"[ -~]{1,200}")  # printable ASCII, one line
USAGE = "usage: nsfile write PATH VALUE | nsfile read PATH"


def allowed(path: str) -> bool:
    """Whether ``path`` is one of the files a lab run may touch."""
    return any(pattern.fullmatch(path) for pattern in ALLOWED_PATHS)


def _complain(text: str) -> None:
    sys.stderr.write(f"{text}\n")


def main(argv: Sequence[str]) -> int:
    """Run one command; see the module docstring."""
    args = list(argv)
    if len(args) == 3 and args[0] == "write":
        path, value = args[1], args[2]
        if not allowed(path) or not _VALUE.fullmatch(value):
            _complain(f"not allowed: {path!r} {value!r}")
            return 2
        try:
            # One write call with the newline: pktgen's pgctrl drops the last byte (ADR-0013).
            with Path(path).open("w", encoding="ascii") as handle:
                handle.write(f"{value}\n")
        except OSError as err:
            _complain(f"cannot write {path}: {err.strerror or err}")
            return 1
        return 0
    if len(args) == 2 and args[0] == "read":
        path = args[1]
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
    _complain(USAGE)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
