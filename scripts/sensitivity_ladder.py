"""Find the smallest slowdown NetBench reports on this host: BENCHMARK_METHODOLOGY § 10 (T6.5).

Compares ``xdp_parse_drop`` with builds of it that do a little more work each
(``bpf/ladder/``), N times per build with ``netbench ab``, and prints for every build how much
slower it measured and how often the verdict was ``regression``. The builds take turns, so slow
drift on the host reaches all of them alike.

This loads BPF programs: run it as root, in a VM or on a dedicated host, from a checkout where
``make -C bpf all ladder`` has been run::

    sudo .venv/bin/python scripts/sensitivity_ladder.py --cpu 1 --out ladder

``--lab`` instead of ``--cpu`` measures in lab mode, as in ``method_validation.py``: use a
disposable VM. Everything goes to ``--out``, with ``summary.json`` and ``summary.md``. It has no
pass or fail: exit 0, or 2 when it cannot start or a comparison left no document.
"""

import argparse
import datetime
import json
import os
import statistics
import sys
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))  # -I leaves the script's directory out

import method_validation as mv

LADDER = mv.ROOT / "bpf" / "build-ladder"
PREFIX = "xdp_parse_drop_extra"
FOUND_SHARE = mv.SENSITIVITY_SHARE

Row = dict[str, Any]  # Any: becomes JSON


# --- pure parts (unit-tested) -------------------------------------------------------------------


def schedule(steps: Sequence[int], n: int) -> list[int]:
    """Every build once per round, n rounds, each second round in reverse order."""
    order: list[int] = []
    for index in range(n):
        order += reversed(steps) if index % 2 else steps
    return order


def step_rows(steps: int, comparisons: Sequence[mv.Document | None]) -> list[Row]:
    """One row per gating metric of a build, over its comparisons and their cases.

    The cost and the differences are medians. ``found`` counts the comparisons in which this metric
    was a ``regression`` in at least one case: that is what makes the overall verdict one.
    """
    by_metric: dict[str, list[list[mv.Document]]] = {}
    for doc in comparisons:
        cases: dict[str, list[mv.Document]] = {}
        for row in mv.gating_rows(doc or {}):
            cases.setdefault(str(row["name"]), []).append(row)
        for name, rows in cases.items():
            by_metric.setdefault(name, []).append(rows)
    return [
        {
            "steps": steps,
            "metric": name,
            "base": _median(_side(row, "baseline") for rows in found for row in rows),
            "added": _median(row.get("abs_delta") for rows in found for row in rows),
            "added_pct": _median(row.get("rel_delta_pct") for rows in found for row in rows),
            "found": sum(any(r["verdict"] == "regression" for r in rows) for rows in found),
            "missing": sum(doc is None for doc in comparisons),
            "n": len(comparisons),
        }
        for name, found in by_metric.items()
    ]


def smallest_found(rows: Iterable[Row], metric: str) -> Row | None:
    """The build with the smallest measured slowdown from which on every build is found.

    Found: ``regression`` in at least 95 % of its comparisons. None when the slowest build is not.
    """
    ordered = sorted(
        (row for row in rows if row["metric"] == metric and row["added_pct"] is not None),
        key=lambda row: row["added_pct"],
        reverse=True,
    )
    smallest = None
    for row in ordered:
        if row["found"] < FOUND_SHARE * row["n"]:
            break
        smallest = row
    return smallest


def render(summary: Mapping[str, Any]) -> str:
    """The summary as Markdown."""
    lines = [
        f"# Smallest slowdown found, {summary['date']}",
        "",
        f"Settings: {json.dumps(summary['settings'])}",
        "",
        "| extra steps | metric | base | measured slowdown | regression |",
        "|---|---|---|---|---|",
    ]
    for row in summary["rows"]:
        slowdown = (
            "not measured"
            if row["added"] is None or row["added_pct"] is None
            else f"{row['added']:+.2f} ns ({row['added_pct']:+.1f} %)"
        )
        base = "not measured" if row["base"] is None else f"{row['base']:.2f} ns"
        lines.append(
            f"| {row['steps']} | {row['metric']} | {base} | {slowdown} | "
            f"{row['found']} of {row['n']} |"
        )
    lines.append("")
    for metric, row in summary["smallest_found"].items():
        lines.append(
            f"- {metric}: "
            + (
                "no build was found every time from there on"
                if row is None
                else f"found from {row['added']:+.2f} ns ({row['added_pct']:+.1f} %) on"
            )
        )
    return "\n".join(lines) + "\n"


def _side(row: mv.Document, side: str) -> Any:  # Any: a JSON value
    return (row.get(side) or {}).get("median")


def _median(values: Iterable[Any]) -> float | None:
    numbers = [value for value in values if isinstance(value, int | float)]
    return round(statistics.median(numbers), 3) if numbers else None


# --- running (needs root) -----------------------------------------------------------------------


def run_all(args: argparse.Namespace) -> int:
    """Run every comparison, write the summary, and return the exit code."""
    out: Path = args.out
    for sub in ("ab", "logs"):
        (out / sub).mkdir(parents=True, exist_ok=True)
    mode = ["--allow-sysctl", "--yes"] if args.lab else ["--cpu", str(args.cpu)]
    scenario = mv.LAB_SCENARIO if args.lab else mv.SCENARIO

    found: dict[int, list[mv.Document | None]] = {steps: [] for steps in args.steps}
    order = schedule(args.steps, args.n)
    for index, steps in enumerate(order):
        name = f"extra{steps}-{len(found[steps]) + 1:02d}"
        target = out / "ab" / f"{name}.json"
        argv = ["ab", scenario, "--a", str(mv.FAST), "--b", str(_object(steps))]
        code = mv.netbench(
            [*argv, "--output", str(target), "--workdir", str(out / "work"), *mode],
            out / "logs" / f"{name}.log",
        )
        document = mv.load(target)
        found[steps].append(document)
        verdict = "missing" if document is None else document["verdict"]
        print(f"[{index + 1}/{len(order)}] {name}: {verdict} (exit {code})", flush=True)

    rows = [row for steps in args.steps for row in step_rows(steps, found[steps])]
    summary = {
        "date": datetime.date.today().isoformat(),
        "settings": {"n": args.n, "cpu": args.cpu, "scenario": scenario, "steps": args.steps},
        "verdicts": {str(steps): dict(mv.tally(docs)) for steps, docs in found.items()},
        "rows": rows,
        "smallest_found": {
            metric: smallest_found(rows, metric)
            for metric in dict.fromkeys(row["metric"] for row in rows)
        },
    }
    (out / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    (out / "summary.md").write_text(render(summary), encoding="utf-8")
    print(render(summary))
    return 2 if any(doc is None for docs in found.values() for doc in docs) else 0


def _object(steps: int) -> Path:
    return LADDER / f"{PREFIX}{steps}.bpf.o"


def main(argv: Sequence[str] | None = None) -> int:
    """Check the arguments and the host, then run everything (see the module docstring)."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    where = parser.add_mutually_exclusive_group(required=True)
    where.add_argument("--cpu", type=int, help="CPU to pin every run to")
    where.add_argument("--lab", action="store_true", help="measure in lab mode (lab_veth)")
    parser.add_argument("--out", type=Path, required=True, help="directory for every output")
    parser.add_argument("--n", type=int, default=20, help="comparisons per build (default 20)")
    parser.add_argument(
        "--steps", type=int, nargs="+", help="builds to use (default: all in bpf/build-ladder)"
    )
    args = parser.parse_args(argv)
    if os.geteuid() != 0:
        print("sensitivity_ladder: run as root (it loads BPF programs); use a VM", file=sys.stderr)
        return 2
    built = LADDER.glob(f"{PREFIX}*.bpf.o")
    args.steps = args.steps or sorted(
        int(path.name.removeprefix(PREFIX).removesuffix(".bpf.o")) for path in built
    )
    missing = [str(p) for p in (mv.FAST, *map(_object, args.steps)) if not p.is_file()]
    if missing or not args.steps:
        print(
            f"sensitivity_ladder: missing {', '.join(missing) or LADDER}: "
            "run make -C bpf all ladder",
            file=sys.stderr,
        )
        return 2
    if args.n < 1:
        print("sensitivity_ladder: --n must be at least 1", file=sys.stderr)
        return 2
    return run_all(args)


if __name__ == "__main__":
    sys.exit(main())
