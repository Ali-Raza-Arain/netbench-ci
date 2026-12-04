"""Check an installed wheel: the T4.7 acceptance (ADR-0008, ADR-0009).

Run it with the Python of a fresh virtual environment that has only the wheel installed
(``make wheel-check`` does that). Exit 0 when every check passes, 1 otherwise.
"""

import subprocess
import sys
import tempfile
from importlib import metadata, resources
from pathlib import Path

LICENSE = "Apache-2.0 AND (GPL-2.0-only OR BSD-2-Clause)"
LICENSE_FILES = ("LICENSE", "bpf/LICENSE", "bpf/GPL-2.0-only.txt")
SCENARIO = "builtin:micro-xdp-pass"


def problems() -> list[str]:
    """Everything wrong with the installed ``netbench-ci``, one line each."""
    found = []
    dist = metadata.distribution("netbench-ci")
    if dist.metadata["License-Expression"] != LICENSE:
        found.append(f"License-Expression is {dist.metadata['License-Expression']!r}")
    files = {Path(str(name)).as_posix() for name in dist.files or []}
    info = f"netbench_ci-{dist.version}.dist-info/licenses"
    found += [
        f"{info}/{name} is missing" for name in LICENSE_FILES if f"{info}/{name}" not in files
    ]
    builtin = Path(str(resources.files("netbench_ci") / "_builtin"))
    for pattern in ("scenarios/*.yaml", "bpf/build/*.bpf.o"):
        if not list(builtin.glob(pattern)):
            found.append(f"no {pattern} under {builtin}")
    netbench = Path(sys.executable).parent / "netbench"
    with tempfile.TemporaryDirectory() as elsewhere:  # far from any checkout
        done = subprocess.run(  # noqa: S603  (fixed arguments, no shell)
            [str(netbench), "validate", SCENARIO],
            cwd=elsewhere,
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
    if done.returncode != 0:
        found.append(
            f"netbench validate {SCENARIO} exited {done.returncode}: {done.stderr.strip()}"
        )
    return found


def main() -> int:
    """Print what is wrong, or that all is well."""
    found = problems()
    for problem in found:
        print(f"wheel check: {problem}", file=sys.stderr)
    if not found:
        print(f"wheel check: ok ({LICENSE}; {SCENARIO} validates)")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
