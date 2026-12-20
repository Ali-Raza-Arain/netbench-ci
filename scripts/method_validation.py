"""Validate the measurement method on this host: BENCHMARK_METHODOLOGY § 10 (T3.7).

1. A/A: ``netbench ab`` with the same object on both sides, N times. Expect no ``regression``.
2. Sensitivity: ``xdp_parse_drop`` against ``xdp_parse_drop_slow``, N times. Expect ``regression``
   in at least 95 % of them (19 of 20).
3. Two-run noise check (T2.10): each built-in scenario run twice. Every gating case should have
   CV within ``--max-cv`` or a standard deviation within the metric's resolution.

A/A and sensitivity runs alternate, in ABBA order of the two tests, so slow drift on the host
reaches both alike. This loads BPF programs: run it as root, in a VM or on a dedicated host, from a
checkout where ``make -C bpf`` has been run::

    sudo .venv/bin/python scripts/method_validation.py --cpu 1 --out validation

With ``--lab`` the same three parts run in lab mode (T5.4): the built-in lab scenarios, whose CPUs
are in the files, so there is no ``--cpu``. It loads pktgen, creates network namespaces and turns
``kernel.bpf_stats_enabled`` on (``--allow-sysctl``): use a disposable VM.

Everything goes to ``--out``: every comparison and result, each command's stderr, ``summary.json``
and ``summary.md`` (with a row for COMPATIBILITY.md). Exit 0 when every acceptance criterion is
met, 1 when one is not, 2 when the script cannot start or a run did not produce its document.
"""

import argparse
import datetime
import json
import math
import os
import platform
import statistics
import subprocess
import sys
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

from netbench_ci.stats import within_load_spread

ROOT = Path(__file__).resolve().parents[1]
BUILD = ROOT / "bpf" / "build"
SCENARIO = "builtin:micro-xdp-parse-drop"
FAST = BUILD / "xdp_parse_drop.bpf.o"
SLOW = BUILD / "xdp_parse_drop_slow.bpf.o"
NOISE_SCENARIOS = ("micro-xdp-pass", "micro-xdp-drop", "micro-xdp-parse-drop")
LAB_SCENARIO = "builtin:lab-xdp-parse-drop"
LAB_NOISE_SCENARIOS = ("lab-xdp-drop", "lab-xdp-parse-drop", "lab-xdp-parse-drop-max")
SENSITIVITY_SHARE = 0.95  # METHODOLOGY § 10: at least 19 of 20
TIMEOUT_S = 1800

Document = Mapping[str, Any]  # Any: parsed JSON


# --- pure parts (unit-tested) -------------------------------------------------------------------


def schedule(n: int) -> list[str]:
    """The order of the 2n comparisons: ``aa`` and ``sens`` in ABBA blocks (aa sens sens aa …)."""
    block = ("aa", "sens", "sens", "aa")
    return [block[i % 4] for i in range(2 * n)]


def gating_rows(comparison: Document) -> list[Document]:
    """The comparison's gating metric rows, one per case."""
    return [row for row in comparison.get("metrics", []) if row.get("gating")]


def tally(comparisons: Iterable[Document | None]) -> Counter[str]:
    """Overall verdicts. A run that left no comparison counts as ``missing``."""
    return Counter("missing" if doc is None else str(doc["verdict"]) for doc in comparisons)


def metric_verdicts(comparisons: Iterable[Document | None]) -> dict[str, dict[str, int]]:
    """How often each gating metric got each verdict, over every case and comparison."""
    counts: dict[str, Counter[str]] = {}
    for doc in comparisons:
        for row in gating_rows(doc or {}):
            counts.setdefault(str(row["name"]), Counter())[str(row["verdict"])] += 1
    return {name: dict(verdicts) for name, verdicts in counts.items()}


def cv_values(comparisons: Iterable[Document | None]) -> list[float]:
    """Every CV (both sides, every gating case) in the comparisons, for the A/A distribution."""
    values = []
    for doc in comparisons:
        for row in gating_rows(doc or {}):
            for side in ("baseline", "current"):
                cv = (row.get(side) or {}).get("cv_pct")
                if isinstance(cv, int | float):
                    values.append(float(cv))
    return values


def distribution(values: Sequence[float]) -> dict[str, float | int | None]:
    """Count, min, median, max and the share over 5 %; ``None`` when there are no values."""
    if not values:
        return {"n": 0, "min": None, "median": None, "max": None, "over_5_pct": None}
    over = sum(1 for value in values if value > 5.0)
    return {
        "n": len(values),
        "min": round(min(values), 2),
        "median": round(statistics.median(values), 2),
        "max": round(max(values), 2),
        "over_5_pct": round(100.0 * over / len(values), 1),
    }


def shift(comparison: Document | None) -> float | None:
    """How much worse B is than A, in %, averaged over the gating cases (negative: better).

    In an A/A comparison this should scatter around 0. Always positive means the side measured
    as B (the second object loaded) is slower; a random sign with a steady size means each load
    of a program has its own offset (T4.4 finding).
    """
    worse = []
    for row in gating_rows(comparison or {}):
        delta = row.get("rel_delta_pct")
        if not isinstance(delta, int | float):
            continue
        worse.append(-delta if row.get("direction") == "higher_is_better" else delta)
    return round(statistics.fmean(worse), 2) if worse else None


def shift_signs(shifts: Iterable[float | None]) -> dict[str, int]:
    """How often B came out worse, better or equal; ``unknown``: nothing to compare."""
    counts = {"b_worse": 0, "b_better": 0, "equal": 0, "unknown": 0}
    for value in shifts:
        if value is None:
            counts["unknown"] += 1
        elif value > 0:
            counts["b_worse"] += 1
        elif value < 0:
            counts["b_better"] += 1
        else:
            counts["equal"] += 1
    return counts


def _gate_spread(
    result: Document, case: str, metric: Document
) -> tuple[float | None, float | None]:
    """The CV and stdev the noise gate judges: within the loads when there are several (ADR-0012).

    The same rule as ``compare``: the loads come from the measured samples, used only with one
    sample per value. Otherwise, the stored summary.
    """
    summary = metric.get("summary") or {}
    values = metric.get("values") or []
    loads = [
        s.get("load", 0)
        for s in result.get("samples", [])
        if s.get("case") == case and s.get("phase") == "measure"
    ]
    if len(loads) == len(values) and 1 < len(set(loads)) < len(loads):
        stdev, cv = within_load_spread(values, loads)
        return cv, stdev
    return summary.get("cv_pct"), summary.get("stdev")


def noise_rows(result: Document, max_cv: float) -> list[dict[str, Any]]:
    """Each gating case of a result: its CV, stdev, resolution, and whether it is quiet enough.

    Quiet: CV at most ``max_cv``, or stdev at most the resolution (ADR-0007 amendment), both
    within the loads (ADR-0012). A metric without numbers is not quiet, and says why.
    """
    rows = []
    for case in result.get("cases", []):
        for metric in case.get("metrics", []):
            if metric.get("derived") or metric.get("direction") == "informational":
                continue
            summary = metric.get("summary") or {}
            cv, stdev = _gate_spread(result, str(case.get("name")), metric)
            resolution = metric.get("resolution")
            quiet = (isinstance(cv, int | float) and cv <= max_cv) or (
                isinstance(stdev, int | float)
                and isinstance(resolution, int | float)
                and stdev <= resolution
            )
            rows.append(
                {
                    "case": case.get("name"),
                    "metric": metric.get("name"),
                    "status": metric.get("status"),
                    "median": summary.get("median"),
                    "cv_pct": None if cv is None else round(cv, 2),
                    "stdev": None if stdev is None else round(stdev, 3),
                    "resolution": resolution,
                    "quiet": bool(quiet) and metric.get("status") == "available",
                }
            )
    return rows


def acceptance(
    aa: Counter[str], sens: Counter[str], n: int, noise: Sequence[Mapping[str, Any]]
) -> dict[str, bool]:
    """The T3.7 criteria, and ADR-0011 § 7. Any missing run fails the test it belongs to.

    An A/A ``improvement`` is as false as a ``regression``: the built-ins set ``improvement_pct``.
    """
    needed = math.ceil(SENSITIVITY_SHARE * n)
    return {
        "aa_no_regression": aa["regression"] == 0 and aa["missing"] == 0,
        "aa_no_improvement": aa["improvement"] == 0 and aa["missing"] == 0,
        "sensitivity_detects": sens["regression"] >= needed and sens["missing"] == 0,
        "noise_two_runs_quiet": bool(noise) and all(row["quiet"] for row in noise),
    }


def matrix_row(environment: Document, aa: Counter[str], sens: Counter[str], n: int) -> str:
    """A row for the tested matrix in COMPATIBILITY.md. ``By`` is left for the owner to fill in."""
    os_info, cpu, tools = environment["os"], environment["cpu"], environment["tools"]
    cells = [
        datetime.date.today().isoformat(),
        f"{os_info.get('distro_id')} {os_info.get('distro_version')}",
        str(environment["kernel"].get("release")),
        f"{cpu.get('model')} ({cpu.get('logical_count')} logical)",
        str(environment.get("virtualization")),
        str(environment["python"].get("version")),
        f"{tools.get('bpftool')} / {tools.get('libbpf')}",
        f"{aa['regression']} of {n}",
        f"{sens['regression']} of {n}",
        "",
    ]
    return "| " + " | ".join(cells) + " |"


# --- running (needs root) -----------------------------------------------------------------------


def netbench(argv: Sequence[str], log: Path) -> int:
    """Run ``python -m netbench_ci`` with an argument list; keep its stderr in ``log``."""
    done = subprocess.run(  # noqa: S603  (an argument list, no shell)
        [sys.executable, "-m", "netbench_ci", *argv],
        capture_output=True,
        text=True,
        timeout=TIMEOUT_S,
        check=False,
    )
    log.write_text(done.stderr, encoding="utf-8")
    return done.returncode


def load(path: Path) -> Document | None:
    """The JSON document at ``path``, or None if the run left none (or a broken one)."""
    try:
        document: Document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return document


def run_all(args: argparse.Namespace) -> int:
    """Run both tests and the noise check, write the summary, and return the exit code."""
    out: Path = args.out
    for sub in ("ab", "noise", "logs"):
        (out / sub).mkdir(parents=True, exist_ok=True)
    work = ["--workdir", str(out / "work")]
    mode = ["--allow-sysctl", "--yes"] if args.lab else ["--cpu", str(args.cpu)]
    common = [*mode, *work]

    found: dict[str, list[Document | None]] = {"aa": [], "sens": []}
    codes: dict[str, list[int]] = {"aa": [], "sens": []}
    for index, test in enumerate(schedule(args.n)):
        number = len(found[test]) + 1
        name = f"{test}-{number:02d}"
        b = args.fast if test == "aa" else args.slow
        target = out / "ab" / f"{name}.json"
        argv = ["ab", args.scenario, "--a", str(args.fast), "--b", str(b)]
        code = netbench(
            [*argv, "--pairs", str(args.pairs), "--output", str(target), *common],
            out / "logs" / f"{name}.log",
        )
        document = load(target)
        found[test].append(document)
        codes[test].append(code)
        verdict = "missing" if document is None else document["verdict"]
        print(f"[{index + 1}/{2 * args.n}] {name}: {verdict} (exit {code})", flush=True)

    noise: list[dict[str, Any]] = []
    environment: Document | None = None
    for scenario in LAB_NOISE_SCENARIOS if args.lab else NOISE_SCENARIOS:
        for attempt in (1, 2):
            target = out / "noise" / f"{scenario}-{attempt}.json"
            code = netbench(
                ["run", f"builtin:{scenario}", "--output", str(target), *common],
                out / "logs" / f"noise-{scenario}-{attempt}.log",
            )
            result = load(target)
            if result is None:
                noise.append({"scenario": scenario, "run": attempt, "quiet": False, "exit": code})
                continue
            environment = environment or result["environment"]
            for row in noise_rows(result, args.max_cv):
                noise.append({"scenario": scenario, "run": attempt, **row})
            print(f"noise {scenario} run {attempt}: exit {code}", flush=True)

    aa, sens = tally(found["aa"]), tally(found["sens"])
    met = acceptance(aa, sens, args.n, noise)
    shifts = [shift(doc) for doc in found["aa"]]
    summary = {
        "date": datetime.date.today().isoformat(),
        "settings": {
            "n": args.n,
            "pairs": args.pairs,
            "cpu": args.cpu,
            "scenario": args.scenario,
            "max_cv_pct": args.max_cv,
            "python": platform.python_version(),
        },
        "aa": {
            "verdicts": dict(aa),
            "metric_verdicts": metric_verdicts(found["aa"]),
            "exit_codes": codes["aa"],
        },
        "sensitivity": {
            "verdicts": dict(sens),
            "metric_verdicts": metric_verdicts(found["sens"]),
            "exit_codes": codes["sens"],
        },
        "aa_shift_pct": shifts,
        "aa_shift_signs": shift_signs(shifts),
        "aa_cv_pct": distribution(cv_values(found["aa"])),
        "sensitivity_cv_pct": distribution(cv_values(found["sens"])),
        "noise": noise,
        "acceptance": met,
        "matrix_row": None if environment is None else matrix_row(environment, aa, sens, args.n),
    }
    (out / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    (out / "summary.md").write_text(render(summary), encoding="utf-8")
    print(render(summary))
    if aa["missing"] or sens["missing"] or environment is None:
        return 2
    return 0 if all(met.values()) else 1


def render(summary: Mapping[str, Any]) -> str:
    """The summary as Markdown, for the task note and COMPATIBILITY.md."""
    n = summary["settings"]["n"]
    lines = [
        f"# Method validation, {summary['date']}",
        "",
        f"Settings: {json.dumps(summary['settings'])}",
        "",
        f"- A/A verdicts (n={n}): {summary['aa']['verdicts']}",
        f"- Sensitivity verdicts (n={n}): {summary['sensitivity']['verdicts']}",
        f"- A/A verdicts per metric: {summary['aa']['metric_verdicts']}",
        f"- Sensitivity verdicts per metric: {summary['sensitivity']['metric_verdicts']}",
        f"- A/A shift of B vs A, % worse (per comparison): {summary['aa_shift_pct']}",
        f"- A/A shift signs: {summary['aa_shift_signs']}",
        f"- A/A CV % (both sides, every case): {summary['aa_cv_pct']}",
        f"- Sensitivity CV %: {summary['sensitivity_cv_pct']}",
        f"- Acceptance: {summary['acceptance']}",
        "",
        "| scenario | run | case | median | CV % | stdev | resolution | quiet |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for row in summary["noise"]:
        lines.append(
            f"| {row['scenario']} | {row['run']} | {row.get('case')} | {row.get('median')} | "
            f"{row.get('cv_pct')} | {row.get('stdev')} | {row.get('resolution')} | {row['quiet']} |"
        )
    if summary["matrix_row"]:
        lines += ["", "COMPATIBILITY.md row:", "", summary["matrix_row"]]
    return "\n".join(lines) + "\n"


def main(argv: Sequence[str] | None = None) -> int:
    """Check the arguments and the host, then run everything (see the module docstring)."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    where = parser.add_mutually_exclusive_group(required=True)
    where.add_argument("--cpu", type=int, help="CPU to pin every run to")
    where.add_argument("--lab", action="store_true", help="validate lab mode (lab_veth)")
    parser.add_argument("--out", type=Path, required=True, help="directory for every output")
    parser.add_argument("--n", type=int, default=20, help="comparisons per test (default 20)")
    parser.add_argument("--pairs", type=int, default=10, help="ab --pairs (default 10)")
    parser.add_argument("--max-cv", type=float, default=5.0, help="noise check CV limit, %%")
    parser.add_argument(
        "--scenario", help=f"for A/A and sensitivity (default {SCENARIO}, or {LAB_SCENARIO})"
    )
    parser.add_argument("--fast", type=Path, default=FAST, help="object for A/A and side A")
    parser.add_argument("--slow", type=Path, default=SLOW, help="object for side B")
    args = parser.parse_args(argv)
    args.scenario = args.scenario or (LAB_SCENARIO if args.lab else SCENARIO)
    if os.geteuid() != 0:
        print("method_validation: run as root (it loads BPF programs); use a VM", file=sys.stderr)
        return 2
    missing = [str(path) for path in (args.fast, args.slow) if not path.is_file()]
    if missing:
        print(f"method_validation: missing {', '.join(missing)}: run make -C bpf", file=sys.stderr)
        return 2
    if args.n < 1 or args.pairs < 1:
        print("method_validation: --n and --pairs must be at least 1", file=sys.stderr)
        return 2
    return run_all(args)


if __name__ == "__main__":
    sys.exit(main())
