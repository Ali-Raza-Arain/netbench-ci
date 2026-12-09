"""Reports as CSV: one row per sample per case per metric. It never replaces the JSON.

A CSV often ends up in a spreadsheet, where a cell starting with ``=`` runs as a formula, and text
from a result file can be hostile. So such a cell gets a leading ``'`` (the OWASP advice). A cell
repeats per sample, so it is also shortened: a long name must not multiply into gigabytes.
"""

import csv
import io
from typing import Literal

from netbench_ci.issues import short_and_printable
from netbench_ci.results.models import BaselineEnvelope, Metric, Result

COLUMNS = (
    "run_id",
    "case",
    "metric",
    "unit",
    "phase",
    "index",
    "load",
    "value",
    "status",
    "reason",
)
_MAX_CELL = 300
_FORMULA_START = ("=", "+", "-", "@", "\uff1d", "\uff0b", "\uff0d", "\uff20")  # also full-width


def _text(value: str) -> str:
    cell = short_and_printable(value, _MAX_CELL)
    return f"'{cell}" if cell.lstrip().startswith(_FORMULA_START) else cell


def _sample_rows(result: Result, case: str, metric: Metric) -> list[tuple[str, str, str, str]]:
    """``(phase, index, load, value)``. A number is exact, and by its type it can stay negative.

    ``load`` is empty when the result cannot tell it: its samples were left out.
    """
    rows: list[tuple[str, str, str, str]] = []
    phases: tuple[tuple[Literal["warmup", "measure"], list[float | str]], ...] = (
        ("warmup", metric.warmup_values),
        ("measure", metric.values),
    )
    for phase, values in phases:
        loads = result.sample_loads(case, phase)
        known = len(loads) == len(values)
        rows += [
            (
                phase,
                str(index),
                str(loads[index]) if known else "",
                _text(value) if isinstance(value, str) else repr(float(value)),
            )
            for index, value in enumerate(values)
        ]
    return rows


def render(document: Result | BaselineEnvelope) -> str:
    """``netbench report --format csv``. A metric with no samples has one row that says why."""
    result = document.result if isinstance(document, BaselineEnvelope) else document
    out = io.StringIO(newline="")
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(COLUMNS)
    for case in result.cases:
        for metric in case.metrics:
            start = (result.run.id, _text(case.name), _text(metric.name), _text(metric.unit))
            end = (metric.status, "" if metric.reason is None else _text(metric.reason))
            samples = _sample_rows(result, case.name, metric) or [("", "", "", "")]
            writer.writerows((*start, *sample, *end) for sample in samples)
    return out.getvalue()
