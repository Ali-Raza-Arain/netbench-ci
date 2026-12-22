"""Measure what NetBench itself costs: the NFR-PERF budgets that ``perf_compare.py`` does not cover.

1. Start-up and memory of ``--version``, ``doctor`` and ``report`` (a result with 1,000 samples).
2. A run: the time NetBench spends around its commands, per sample, and its peak memory. The engine,
   the ``bpf_test_run`` adapter and the processes are real; ``bpftool`` is a script that answers at
   once, so nothing is loaded and no root is needed.

Every command is a fresh process. Prints a Markdown table; it gates nothing: the exit code is 0 even
over budget, and 2 only when something could not be measured::

    python scripts/perf_self.py >> "$GITHUB_STEP_SUMMARY"
"""

import argparse
import json
import os
import platform
import resource
import statistics
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))  # -I leaves the script's directory out

import perf_compare

SCENARIO = "builtin:micro-xdp-parse-drop"
MEMORY_MB = 200.0
OWN_MS_PER_SAMPLE = 5.0
SMALL_RUN = 10
BPFTOOL = """#!/bin/sh
if [ "$2" = loadall ]; then echo pin > "@ROOT@$4/xdp_parse_drop"; exit; fi
case "$7" in */udp-other-port.bin) action=2 ;; *) action=1 ;; esac
echo "{\\"retval\\":$action,\\"duration\\":20}"
"""
"""Pins the program, or answers a sample at once with the action the scenario expects."""


@dataclass(frozen=True)
class Cost:
    """The runs of one command."""

    seconds: list[float]
    peak_mb: float


def measure(argv: list[str], repeat: int, ok: tuple[int, ...] = (0,)) -> Cost:
    """Wall time and peak memory of ``argv``, its own children included."""
    seconds, peak = [], 0
    for _ in range(repeat):
        started = time.perf_counter()
        process = subprocess.Popen(  # noqa: S603  (an argument list, no shell)
            argv, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
        )
        _, status, usage = os.wait4(process.pid, 0)
        seconds.append(time.perf_counter() - started)
        process.returncode = os.waitstatus_to_exitcode(status)
        if process.returncode not in ok:
            raise RuntimeError(f"{' '.join(argv[1:])} exited {process.returncode}")
        peak = max(peak, usage.ru_maxrss)
    return Cost(seconds, peak / 1024)


def run_once(folder: Path, samples: int) -> None:
    """In a process of its own: one whole run with the instant ``bpftool``. Prints its cost."""
    from netbench_ci.adapters.bpf_test_run import BpfTestRunAdapter
    from netbench_ci.procs import ProcResult, SubprocessRunner
    from netbench_ci.runner import Host, RunOptions, execute, prepare
    from netbench_ci.safety import Grants
    from netbench_ci.scenario import Overrides, load_scenario, resolve_builtin

    class Adapter(BpfTestRunAdapter):
        """Without the host checks: this host may have no bpftool, and nothing is loaded."""

        def probe(self, ctx_root, procs):  # type: ignore[no-untyped-def]
            return []

    class Timed(SubprocessRunner):
        """Adds up how long the commands themselves took."""

        total = 0.0

        def run(self, args, *, timeout, cwd=None) -> ProcResult:  # type: ignore[no-untyped-def]
            done = super().run(args, timeout=timeout, cwd=cwd)
            self.total += done.elapsed_s
            return done

    root = folder / "root"
    (root / "sys/fs/bpf").mkdir(parents=True)
    (root / "proc/self").mkdir(parents=True)
    (root / "proc/self/status").write_text("Uid:\t0\t0\t0\t0\nCapEff:\t000001ffffffffff\n")
    tools = folder / "bin"
    tools.mkdir()
    (tools / "bpftool").write_text(BPFTOOL.replace("@ROOT@", str(root)))
    (tools / "bpftool").chmod(0o755)
    os.environ["PATH"] = f"{tools}:{os.environ.get('PATH', os.defpath)}"

    backends = {BpfTestRunAdapter.info.name: BpfTestRunAdapter.info}
    found = resolve_builtin(SCENARIO)
    scenario = load_scenario(
        found.path,
        backends=backends,
        overrides=Overrides(samples=samples),
        source=SCENARIO,
        builtin_root=found.root,
    )
    procs = Timed()
    host = Host(procs=procs, root=root)
    started = time.perf_counter()
    options = RunOptions(workdir=folder / "work", grants=Grants(yes=True))
    outcome = execute(prepare(scenario, Adapter(), host), options, host)
    wall = time.perf_counter() - started
    if outcome.exit_code != 0:
        raise RuntimeError(f"the run failed: {outcome.result.run.error}")
    taken = len(outcome.result.samples)
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024
    print(json.dumps({"wall": wall, "commands": procs.total, "samples": taken, "peak_mb": peak}))


def rows(folder: Path, repeat: int, large_run: int) -> list[str]:
    """The table's rows."""
    netbench = [sys.executable, "-m", "netbench_ci"]
    template = json.loads(perf_compare.FIXTURE.read_text())
    result = folder / "result.json"
    result.write_text(json.dumps(perf_compare.build(template, 1, 1000, 1.0, seed=1)))
    table = []
    for label, argv, budget, ok in (
        ("`--version`", [*netbench, "--version"], 0.3, (0,)),
        ("`doctor`", [*netbench, "doctor"], 2.0, (0, 3)),
        ("`report`, 1,000 samples", [*netbench, "report", str(result)], 1.0, (0,)),
    ):
        cost = measure(argv, repeat, ok)
        slowest = max(cost.seconds)
        table.append(
            f"| {label} | {statistics.median(cost.seconds):.2f} s | {slowest:.2f} s | "
            f"{_within(slowest < budget)} {budget:g} s | {_memory(cost.peak_mb)} |"
        )
    for samples in (SMALL_RUN, large_run):
        own = folder / f"run-{samples}"
        own.mkdir()
        argv = [sys.executable, __file__, "--run-once", str(own), "--samples", str(samples)]
        output = folder / f"{samples}.json"
        with output.open("w") as handle:
            process = subprocess.Popen(argv, stdout=handle, stderr=subprocess.PIPE)  # noqa: S603
            _, errors = process.communicate(timeout=120)
        if process.returncode != 0:
            raise RuntimeError(errors.decode(errors="replace").strip()[-500:])
        seen = json.loads(output.read_text())
        own_ms = 1000 * (seen["wall"] - seen["commands"]) / seen["samples"]
        table.append(
            f"| `run`, {seen['samples']} samples | {seen['wall']:.2f} s, commands "
            f"{seen['commands']:.2f} s | {own_ms:.2f} ms per sample | "
            f"{_within(own_ms < OWN_MS_PER_SAMPLE)} {OWN_MS_PER_SAMPLE:g} ms | "
            f"{_memory(seen['peak_mb'])} |"
        )
    return table


def _within(yes: bool) -> str:
    return "within" if yes else "**over**"


def _memory(peak_mb: float) -> str:
    return f"{peak_mb:.0f} MB, {_within(peak_mb < MEMORY_MB)} {MEMORY_MB:.0f} MB"


def main(argv: list[str] | None = None) -> int:
    """Measure and print the table. Exit 0, or 2 when something could not be measured."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repeat", type=int, default=5, help="runs of each command (default 5)")
    parser.add_argument("--run-once", type=Path, help=argparse.SUPPRESS)
    parser.add_argument(
        "--samples",
        type=int,
        default=1000,
        help="samples per case of the larger run (default 1000)",
    )
    args = parser.parse_args(argv)
    if args.run_once:
        run_once(args.run_once, args.samples)
        return 0
    try:
        with tempfile.TemporaryDirectory(prefix="netbench-perf-") as tmp:
            table = rows(Path(tmp), args.repeat, args.samples)
    except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as error:
        print(f"perf_self: {error}", file=sys.stderr)
        return 2
    print("### What NetBench itself costs (NFR-PERF-001, 002, 004, 005, 006)\n")
    print(f"Python {platform.python_version()}, {os.cpu_count()} CPUs, {platform.machine()}.\n")
    print("| command | median | slowest, or NetBench's own time | budget | peak memory |")
    print("| --- | --- | --- | --- | --- |")
    print("\n".join(table))
    return 0


if __name__ == "__main__":
    sys.exit(main())
