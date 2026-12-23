# Covers: NFR-PERF-001, NFR-PERF-004, NFR-PERF-005, NFR-PERF-006
"""What NetBench itself costs. No time is judged here: CI prints them (``scripts/perf_self.py``)."""

import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parents[2] / "scripts" / "perf_self.py"
OBJECT = Path(__file__).parents[2] / "bpf" / "build" / "xdp_parse_drop.bpf.o"
HEAVY = {"pydantic", "yaml", "netbench_ci.runner", "netbench_ci.results"}


def test_version_imports_nothing_heavy() -> None:
    # NFR-PERF-004 depends on this, and unlike a time it does not depend on the machine.
    code = (
        "import sys\n"
        "from netbench_ci import cli\n"
        "try:\n"
        "    cli.main(['--version'])\n"
        "except SystemExit:\n"
        "    pass\n"
        "print(*sys.modules, sep='\\n')\n"
    )
    done = subprocess.run(  # noqa: S603  (an argument list, no shell)
        [sys.executable, "-c", code], capture_output=True, text=True, timeout=60, check=True
    )

    loaded = set(done.stdout.splitlines())
    assert "netbench_ci.cli" in loaded
    assert not HEAVY & loaded


@pytest.mark.skipif(not SCRIPT.is_file(), reason="scripts/ is not shipped in the sdist")
# The CI test job does not build bpf/; its build job runs the script with the wheel instead.
@pytest.mark.skipif(not OBJECT.is_file(), reason="needs make -C bpf")
def test_the_script_measures_every_budget() -> None:
    done = subprocess.run(  # noqa: S603  (an argument list, no shell)
        [sys.executable, "-I", str(SCRIPT), "--repeat", "1", "--samples", "100"],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )

    assert done.returncode == 0, done.stderr
    rows = [line for line in done.stdout.splitlines() if line.startswith("| `")]
    assert [row.split("`")[1] for row in rows] == ["--version", "doctor", "report", "run", "run"]
    # Memory hardly depends on the machine's speed, so this one is not soft.
    assert all(row.endswith("MB, within 200 MB |") for row in rows), done.stdout
