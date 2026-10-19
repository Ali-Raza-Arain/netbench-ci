"""Documents as plain text. Everything comes from the document: nothing is computed again.

These documents hold text from result files, which can be hostile: anything that comes from a file
is escaped and shortened before it gets into a line.
"""

import json
from typing import Any

from netbench_ci.issues import short_and_printable
from netbench_ci.results.models import Comparison, ComparisonSide, MetricComparison, Mismatch

_COLUMNS = ("case", "metric", "baseline", "current", "Δ", "Δ%", "95% CI", "threshold", "verdict")
_NOTHING = "-"
_MAX_CELL = 64
_MAX_VALUE = 120
_MAX_REASON = 300
_INDENT = " " * 15
_ALARMS = {"regression": "REGRESSION", "error": "ERROR"}
_COMPATIBILITY = {
    "compatible": "OK",
    "compatible_with_warnings": "OK with warnings",
    "incompatible": "INCOMPATIBLE",
}


def _shown_verdict(verdict: str) -> str:
    return _ALARMS.get(verdict, verdict)


def _side_line(title: str, side: ComparisonSide) -> str:
    ref = short_and_printable(side.ref, _MAX_VALUE)
    return f"{title:<15}{ref} (run {side.run_id[:8]})"


def _value(value: Any) -> str:  # Any: a compared field's JSON value
    if value is None:
        return "missing"
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    return short_and_printable(text, _MAX_VALUE)


def _mismatch_line(mismatch: Mismatch) -> str:
    field = short_and_printable(mismatch.field, _MAX_VALUE)
    line = f"{field} {_value(mismatch.baseline)} → {_value(mismatch.current)}"
    if mismatch.reason:
        line += f" ({short_and_printable(mismatch.reason, _MAX_VALUE)})"
    if mismatch.allowed:
        return f"{mismatch.severity}, allowed: {line}"
    if mismatch.severity == "strict":
        return f"strict: {line}; accept it with --allow-mismatch {field}"
    return f"{mismatch.severity}: {line}"


def _compatibility_lines(comparison: Comparison, *, verbose: bool) -> list[str]:
    compatibility = comparison.compatibility
    lines = [f"{'Compatibility':<15}{_COMPATIBILITY[compatibility.status]}"]
    lines += [
        f"{_INDENT}{_mismatch_line(mismatch)}"
        for mismatch in compatibility.mismatches
        if verbose or mismatch.severity != "info" or mismatch.allowed
    ]
    return lines


def _amount(number: float, unit: str) -> str:
    return f"{number:g} {unit}"


def _change(number: float, unit: str) -> str:
    return f"0 {unit}" if number == 0 else f"{number:+g} {unit}"


def _percent(number: float) -> str:
    return "0.0%" if number == 0 else f"{number:+.1f}%"


def _threshold(row: MetricComparison) -> str:
    if row.threshold is None:
        return _NOTHING
    return f"{row.threshold.regression_pct:g}% & {_amount(row.threshold.regression_abs, row.unit)}"


def _cells(row: MetricComparison) -> tuple[str, ...]:
    interval = row.rel_delta_ci95_pct
    cells = (
        row.case,
        row.name,
        _NOTHING if row.baseline is None else _amount(row.baseline.median, row.unit),
        _NOTHING if row.current is None else _amount(row.current.median, row.unit),
        _NOTHING if row.abs_delta is None else _change(row.abs_delta, row.unit),
        _NOTHING if row.rel_delta_pct is None else _percent(row.rel_delta_pct),
        _NOTHING if interval is None else f"[{_percent(interval[0])}, {_percent(interval[1])}]",
        _threshold(row),
        _shown_verdict(row.verdict),
    )
    return tuple(short_and_printable(cell, _MAX_CELL) for cell in cells)


def _table(rows: list[MetricComparison]) -> list[str]:
    grid = [_COLUMNS, *(_cells(row) for row in rows)]
    widths = [max(len(line[index]) for line in grid) for index in range(len(_COLUMNS))]
    return [
        "  ".join(cell.ljust(width) for cell, width in zip(line, widths, strict=True)).rstrip()
        for line in grid
    ]


def _why(rows: list[MetricComparison]) -> list[str]:
    return [
        "  " + short_and_printable(f"{row.case} {row.name}: {'; '.join(row.reasons)}", _MAX_REASON)
        for row in rows
    ]


def render_comparison(comparison: Comparison, *, verbose: bool = False) -> str:
    """``netbench compare``, ending in a newline. ``verbose`` adds what never decides anything."""
    noise = comparison.policy.noise
    rows = [row for row in comparison.metrics if verbose or row.gating or row.verdict == "error"]
    lines = [
        _side_line("Baseline", comparison.baseline),
        _side_line("Current", comparison.current),
        *_compatibility_lines(comparison, verbose=verbose),
        f"{'Noise limits':<15}CV up to {noise.max_cv_pct:g}%, at least {noise.min_samples} samples",
    ]
    if rows:
        lines += [*_table(rows), "Why", *_why(rows)]
    else:
        lines.append("No metric gates this comparison.")
    lines.append(f"Overall {_shown_verdict(comparison.verdict)} → exit {comparison.exit_code}")
    return "".join(f"{line}\n" for line in lines)
