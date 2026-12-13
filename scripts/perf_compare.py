"""Time ``netbench compare`` end to end on the largest inputs NFR-PERF-002 names.

1. One gating metric, 1,000 measured samples per side over 5 loads: budget 2 s.
2. The largest result, 16 cases, 100 samples per side over 5 loads: budget 2 s.

The inputs are built from ``tests/fixtures/results/result-v1-success.json`` with seeded random
values, so they are the same on every host. Each case is timed ``--repeat`` times as a fresh
``python -m netbench_ci compare`` process (imports included). Prints a Markdown table; it gates
nothing: the exit code is 0 even over budget, and 2 only when a comparison fails or the input
cannot be built. Needs no root and runs nothing else::

    python scripts/perf_compare.py >> "$GITHUB_STEP_SUMMARY"
"""

import argparse
import copy
import dataclasses
import json
import os
import platform
import random
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from netbench_ci.stats import summarize

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests" / "fixtures" / "results" / "result-v1-success.json"
LOADS = 5
BUDGET_S = 2.0
CURRENT_RUN_ID = "2b3c4d5e-6f70-4b8c-9d0e-1f2a3b4c5d6e"
Doc = dict[str, Any]


def build(template: Doc, cases: int, samples: int, scale: float, seed: int) -> Doc:
    """A success result with ``cases`` copies of the first case and ``samples`` values each."""
    rng = random.Random(seed)  # noqa: S311  (seeded test data, not security)
    doc = copy.deepcopy(template)
    first_case, first_packet = doc["cases"][0], doc["scenario"]["normalized"]["packets"][0]
    names = [first_case["name"]] + [f"{first_case['name']}-{i}" for i in range(1, cases)]
    doc["cases"] = []
    packets: list[Doc] = []
    sample_docs: list[Doc] = []
    per_load = samples // LOADS
    for name in names:
        packets.append({**copy.deepcopy(first_packet), "name": name})
        offsets = [rng.uniform(-0.03, 0.03) for _ in range(LOADS)]
        ns: list[float] = []
        warmup: list[float] = []
        for load, offset in enumerate(offsets):
            level = 18.0 * scale * (1 + offset)
            sample_docs.append(_sample(len(sample_docs), "warmup", name, load))
            warmup.append(level + rng.gauss(0, 0.6))
            for _ in range(per_load):
                sample_docs.append(_sample(len(sample_docs), "measure", name, load))
                ns.append(level + rng.gauss(0, 0.6))
        case = copy.deepcopy(first_case)
        case["name"] = name
        for metric in case["metrics"]:
            if metric["name"] == "prog_ns_per_packet":
                metric.update(warmup_values=warmup, values=ns, summary=_summary(ns))
            elif metric["name"] == "prog_mpps_single_core":
                mpps = [1000 / x for x in ns]
                metric.update(
                    warmup_values=[1000 / x for x in warmup], values=mpps, summary=_summary(mpps)
                )
            else:  # xdp_action
                metric.update(
                    warmup_values=metric["warmup_values"][:1] * len(warmup),
                    values=metric["values"][:1] * len(ns),
                )
        doc["cases"].append(case)
    doc["scenario"]["normalized"]["packets"] = packets
    doc["samples"] = sample_docs
    doc["run"]["overrides"].update(samples=samples, loads=LOADS)
    return doc


def _summary(values: list[float]) -> Doc:
    return dataclasses.asdict(summarize(values))


def _sample(index: int, phase: str, case: str, load: int) -> Doc:
    second = index + 1
    return {
        "index": index,
        "phase": phase,
        "case": case,
        "load": load,
        "started_at": f"2026-11-15T{10 + second // 3600:02d}:{second // 60 % 60:02d}:"
        f"{second % 60:02d}.000Z",
        "elapsed_s": 0.031,
        "status": "ok",
        "error": None,
        "raw": {
            "stdout": f"samples/{index:04d}-{phase}-{case}.stdout",
            "stderr": f"samples/{index:04d}-{phase}-{case}.stderr",
        },
    }


def time_compare(baseline: Path, current: Path, workdir: Path, repeat: int) -> list[float]:
    """Wall seconds of each ``compare`` process; raises when one did not compare."""
    argv = [sys.executable, "-m", "netbench_ci", "compare", "--baseline", str(baseline)]
    argv += ["--current", str(current), "--workdir", str(workdir), "--json"]
    seconds = []
    for _ in range(repeat):
        started = time.perf_counter()
        done = subprocess.run(  # noqa: S603  (an argument list, no shell)
            argv, capture_output=True, text=True, timeout=120, check=False
        )
        seconds.append(time.perf_counter() - started)
        if done.returncode not in (0, 1, 5):  # a verdict, whatever it is, means it compared
            first_lines = "\n".join(done.stderr.strip().splitlines()[:5])
            raise RuntimeError(f"compare exited {done.returncode}: {first_lines}")
        warnings = {w["code"] for w in json.loads(done.stdout)["warnings"]}
        if warnings & {"summary_differs", "one_load"}:
            raise RuntimeError(f"the generated input is not what it should be: {warnings}")
    return seconds


def main(argv: list[str] | None = None) -> int:
    """Build the inputs, time them and print the table. Exit 0, or 2 when a comparison failed."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repeat", type=int, default=3, help="timed runs per input (default 3)")
    args = parser.parse_args(argv)
    template = json.loads(FIXTURE.read_text())
    inputs = [
        ("1 gating metric, 1,000 samples per side, 5 loads", 1, 1000),
        ("16 cases, 100 samples per side, 5 loads", 16, 100),
    ]
    rows = []
    try:
        with tempfile.TemporaryDirectory(prefix="netbench-perf-") as tmp:
            folder = Path(tmp)
            for label, cases, samples in inputs:
                baseline = folder / f"{cases}-{samples}-baseline.json"
                current = folder / f"{cases}-{samples}-current.json"
                baseline.write_text(json.dumps(build(template, cases, samples, 1.0, seed=1)))
                later = build(template, cases, samples, 1.03, seed=2)
                later["run"]["id"] = CURRENT_RUN_ID
                current.write_text(json.dumps(later))
                seconds = time_compare(baseline, current, folder / "workdir", args.repeat)
                rows.append((label, seconds))
    except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as error:
        print(f"perf_compare: {error}", file=sys.stderr)
        return 2
    print("### `netbench compare` timing (NFR-PERF-002)\n")
    print(
        f"Python {platform.python_version()}, {os.cpu_count()} CPUs, {platform.machine()}. ", end=""
    )
    print(f"Wall time of each `python -m netbench_ci compare` process, {args.repeat} runs.\n")
    print("| input | median | slowest | budget |")
    print("| --- | --- | --- | --- |")
    for label, seconds in rows:
        slowest = max(seconds)
        verdict = "within" if slowest < BUDGET_S else "**over**"
        print(
            f"| {label} | {statistics.median(seconds):.2f} s | {slowest:.2f} s | "
            f"{verdict} {BUDGET_S:.0f} s |"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
