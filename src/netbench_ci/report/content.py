"""What a report says, whatever its format. ``text`` and ``markdown`` only lay it out.

Documents hold text from result files, which can be hostile, and each format has its own dangers.
So nothing from a document gets into a report without going through ``clean``. Numbers are
formatted here and need nothing.
"""

import json
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from typing import Any

from netbench_ci.results.models import (
    BaselineEnvelope,
    Case,
    Comparison,
    ComparisonSide,
    Metric,
    MetricComparison,
    MetricSide,
    Mismatch,
    Result,
)

Clean = Callable[[str, int], str]
"""Make text from a document safe for a format, and cut it at a limit."""
Reportable = Result | BaselineEnvelope | Comparison

KINDS = ("netbench.result", "netbench.baseline", "netbench.comparison")
_COMPARISON_COLUMNS = (
    "case",
    "metric",
    "baseline",
    "current",
    "Δ",
    "Δ%",
    "95% CI",
    "threshold",
    "verdict",
)
_RESULT_COLUMNS = ("case", "metric", "status", "n", "warm-up", "median", "IQR", "CV", "outliers")
_NOTHING = "-"
_MAX_CELL = 64
_MAX_VALUE = 120
_MAX_REASON = 300
_MAX_LISTED = 100
_ALARMS = {"regression": "REGRESSION", "error": "ERROR"}
_COMPATIBILITY = {
    "compatible": "OK",
    "compatible_with_warnings": "OK with warnings",
    "incompatible": "INCOMPATIBLE",
}
_OUTLIER_NOTE = (
    "An IQR of 0 makes any step an outlier: read the outlier count together with the CV."
)


@dataclass(frozen=True, slots=True)
class Fact:
    """One labelled line about the document, with lines that belong under it."""

    label: str
    value: str
    details: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Section:
    """A titled list of lines after the table."""

    title: str
    lines: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Report:
    """Everything a report says, already safe for its format."""

    title: str
    facts: tuple[Fact, ...]
    columns: tuple[str, ...]
    rows: tuple[tuple[str, ...], ...]
    if_no_rows: str
    sections: tuple[Section, ...]
    closing: str | None
    warnings: tuple[str, ...]


def _listed(lines: Sequence[str]) -> tuple[str, ...]:
    """At most ``_MAX_LISTED`` lines: a hostile file may hold thousands."""
    if len(lines) <= _MAX_LISTED:
        return tuple(lines)
    return (*lines[:_MAX_LISTED], f"... and {len(lines) - _MAX_LISTED} more: see the JSON")


def warnings_of(document: Reportable, clean: Clean) -> tuple[str, ...]:
    """The warnings a document holds, safe for a format."""
    result = document.result if isinstance(document, BaselineEnvelope) else document
    return _listed([clean(warning.message, _MAX_REASON) for warning in result.warnings])


def _value(value: Any, clean: Clean) -> str:  # Any: a compared field's JSON value
    if value is None:
        return "missing"
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    return clean(text, _MAX_VALUE)


def _amount(number: float, unit: str) -> str:
    return f"{number:g} {unit}"


def _change(number: float, unit: str) -> str:
    return f"0 {unit}" if number == 0 else f"{number:+g} {unit}"


def _percent(number: float) -> str:
    return "0.0%" if number == 0 else f"{number:+.1f}%"


def _cv(cv_pct: float | None) -> str:
    return "n/a" if cv_pct is None else f"{cv_pct:.1f}%"


def _repeat_fact(*sides: tuple[str, int | None]) -> tuple[Fact, ...]:
    values = {repeat for _, repeat in sides}
    if values == {None}:
        return ()
    if len(values) == 1:
        return (Fact("Repeat", f"{values.pop()} per sample"),)
    shown = ", ".join(
        f"{side} {'not used' if repeat is None else repeat}" for side, repeat in sides
    )
    return (Fact("Repeat", f"{shown}, per sample"),)


def _loads_fact(result: Result) -> tuple[Fact, ...]:
    """How many fresh loads of the program took the measured samples (ADR-0011).

    An older result has no ``run.loads``, so it shows nothing. A run that stopped early shows how
    many of the planned loads it measured; a result whose samples were left out shows the plan.
    """
    planned = result.scenario.normalized["run"].get("loads")
    if type(planned) is not int:
        return ()
    seen = len({sample.load for sample in result.samples if sample.phase == "measure"})
    if seen in (0, planned):
        return (Fact("Loads", f"{planned}, each a fresh load of the program"),)
    return (Fact("Loads", f"{seen} of {planned} measured, each a fresh load of the program"),)


# --- comparison --------------------------------------------------------------------------------


def shown_verdict(verdict: str) -> str:
    """A verdict as a word that stands out without color (NFR-UX-004)."""
    return _ALARMS.get(verdict, verdict)


def _side_fact(title: str, side: ComparisonSide, clean: Clean) -> Fact:
    return Fact(title, f"{clean(side.ref, _MAX_VALUE)} (run {side.run_id[:8]})")


def _mismatch_line(mismatch: Mismatch, clean: Clean) -> str:
    field = clean(mismatch.field, _MAX_VALUE)
    line = f"{field} {_value(mismatch.baseline, clean)} → {_value(mismatch.current, clean)}"
    if mismatch.reason:
        line += f" ({clean(mismatch.reason, _MAX_VALUE)})"
    if mismatch.allowed:
        return f"{mismatch.severity}, allowed: {line}"
    if mismatch.severity == "strict":
        return f"strict: {line}; accept it with --allow-mismatch {field}"
    return f"{mismatch.severity}: {line}"


def _compatibility_fact(comparison: Comparison, clean: Clean, *, verbose: bool) -> Fact:
    compatibility = comparison.compatibility
    return Fact(
        "Compatibility",
        _COMPATIBILITY[compatibility.status],
        _listed(
            [
                _mismatch_line(mismatch, clean)
                for mismatch in compatibility.mismatches
                if verbose or mismatch.severity != "info" or mismatch.allowed
            ]
        ),
    )


def _threshold_cell(row: MetricComparison, unit: str) -> str:
    if row.threshold is None:
        return _NOTHING
    return f"{row.threshold.regression_pct:g}% & {_amount(row.threshold.regression_abs, unit)}"


def _comparison_row(row: MetricComparison, clean: Clean) -> tuple[str, ...]:
    unit = clean(row.unit, _MAX_CELL)
    interval = row.rel_delta_ci95_pct
    return (
        clean(row.case, _MAX_CELL),
        clean(row.name, _MAX_CELL),
        _NOTHING if row.baseline is None else _amount(row.baseline.median, unit),
        _NOTHING if row.current is None else _amount(row.current.median, unit),
        _NOTHING if row.abs_delta is None else _change(row.abs_delta, unit),
        _NOTHING if row.rel_delta_pct is None else _percent(row.rel_delta_pct),
        _NOTHING if interval is None else f"[{_percent(interval[0])}, {_percent(interval[1])}]",
        _threshold_cell(row, unit),
        shown_verdict(row.verdict),
    )


def _side_sample(side: MetricSide | None, unit: str) -> str:
    if side is None:
        return "no numbers"
    return (
        f"n={side.n}, warm-up {side.warmup_count}, IQR {_amount(side.iqr, unit)}, "
        f"CV {_cv(side.cv_pct)}, outliers {side.outlier_count}"
    )


def _samples_lines(rows: Iterable[MetricComparison], clean: Clean) -> tuple[str, ...]:
    lines = []
    note = False
    for row in rows:
        if row.baseline is None and row.current is None:
            continue
        unit = clean(row.unit, _MAX_CELL)
        lines.append(
            f"{clean(row.case, _MAX_CELL)} {clean(row.name, _MAX_CELL)}: "
            f"baseline {_side_sample(row.baseline, unit)}; "
            f"current {_side_sample(row.current, unit)}"
        )
        note = note or any(
            side is not None and side.iqr == 0 and side.outlier_count > 0
            for side in (row.baseline, row.current)
        )
    return (*lines, _OUTLIER_NOTE) if note else tuple(lines)


def _method_lines(named: Iterable[tuple[str, str]], clean: Clean) -> tuple[str, ...]:
    methods = dict(named)
    return _listed([clean(f"{name}: {method}", _MAX_REASON) for name, method in methods.items()])


def comparison_report(
    comparison: Comparison, clean: Clean, *, verbose: bool = False, samples: bool = False
) -> Report:
    """A comparison. ``verbose`` adds what never decides anything; ``samples``, METHODOLOGY § 8."""
    noise = comparison.policy.noise
    rows = [row for row in comparison.metrics if verbose or row.gating or row.verdict == "error"]
    facts = [
        _side_fact("Baseline", comparison.baseline, clean),
        _side_fact("Current", comparison.current, clean),
        _compatibility_fact(comparison, clean, verbose=verbose),
        Fact(
            "Noise limits",
            f"CV within a load up to {noise.max_cv_pct:g}%, at least {noise.min_samples} samples",
        ),
    ]
    sections = []
    if rows:
        why = [
            clean(f"{row.case} {row.name}: {'; '.join(row.reasons)}", _MAX_REASON) for row in rows
        ]
        sections.append(Section("Why", tuple(why)))
    if samples:
        facts += _repeat_fact(
            ("baseline", comparison.baseline.repeat), ("current", comparison.current.repeat)
        )
        lines = _samples_lines(rows, clean)
        if lines:
            sections.append(Section("Samples", lines))
            named = [(row.name, row.method) for row in rows]
            sections.append(Section("Method", _method_lines(named, clean)))
    verdict = shown_verdict(comparison.verdict)
    return Report(
        title=f"NetBench comparison: {verdict}",
        facts=tuple(facts),
        columns=_COMPARISON_COLUMNS,
        rows=tuple(_comparison_row(row, clean) for row in rows),
        if_no_rows="No metric gates this comparison.",
        sections=tuple(sections),
        closing=f"Overall {verdict} → exit {comparison.exit_code}",
        warnings=_listed([clean(item.message, _MAX_REASON) for item in comparison.warnings]),
    )


# --- result ------------------------------------------------------------------------------------


def _result_row(case: Case, metric: Metric, clean: Clean) -> tuple[str, ...]:
    head = (
        clean(case.name, _MAX_CELL),
        clean(metric.name, _MAX_CELL),
        metric.status,
    )
    if metric.status != "available":
        return (*head, *[_NOTHING] * 6)
    counts = (str(len(metric.values)), str(len(metric.warmup_values)))
    summary = metric.summary
    if summary is None:
        observed = ", ".join(sorted({str(value) for value in metric.values}))
        return (*head, *counts, clean(observed, _MAX_CELL), _NOTHING, _NOTHING, _NOTHING)
    unit = clean(metric.unit, _MAX_CELL)
    return (
        *head,
        *counts,
        _amount(summary.median, unit),
        _amount(summary.iqr, unit),
        _cv(summary.cv_pct),
        str(len(summary.outliers)),
    )


def _environment_fact(result: Result, clean: Clean) -> Fact:
    environment = result.environment
    parts = (
        f"kernel {_value(environment.kernel.release, clean)}",
        _value(environment.arch, clean),
        f"CPU {_value(environment.cpu.model, clean)}",
        f"JIT {_value(environment.bpf.jit_enable, clean)}",
        f"virtualization {_value(environment.virtualization, clean)}",
    )
    return Fact("Environment", ", ".join(parts))


def _checks_fact(result: Result, clean: Clean) -> tuple[Fact, ...]:
    checks = [(case.name, check) for case in result.cases for check in case.checks]
    if not checks:
        return ()
    other = [item for item in checks if item[1].status != "pass"]
    if not other:
        return (Fact("Checks", f"all pass ({len(checks)})"),)
    counts = [
        f"{sum(check.status == status for _, check in checks)} {status}"
        for status in ("fail", "skip", "pass")
        if any(check.status == status for _, check in checks)
    ]
    lines = [
        clean(
            f"{name} {check.id}: {check.status}, expected {check.expected or 'nothing'}, "
            f"observed {', '.join(check.observed) or 'nothing'}",
            _MAX_REASON,
        )
        for name, check in other
    ]
    return (Fact("Checks", ", ".join(counts), _listed(lines)),)


def _cleanup_fact(result: Result, clean: Clean) -> Fact:
    lines = []
    for resource in result.cleanup.resources:
        if resource.status == "failed":
            line = f"{clean(resource.kind, _MAX_VALUE)} {clean(resource.id, _MAX_VALUE)}: failed"
            if resource.error:
                line += f": {clean(resource.error, _MAX_REASON)}"
            if resource.manual_hint:
                line += f"; fix it with: {clean(resource.manual_hint, _MAX_REASON)}"
            lines.append(line)
    return Fact("Cleanup", result.cleanup.status, _listed(lines))


def _result_facts(result: Result, clean: Clean) -> list[Fact]:
    run = result.run
    scenario = clean(result.scenario.name, _MAX_VALUE)
    backend = clean(result.backend.name, _MAX_VALUE)
    facts = [
        Fact("Result", f"{scenario} (backend {backend}), {run.status} → exit {run.exit_code}"),
        Fact("Run", f"{run.id}, started {run.started_at}, finished {run.finished_at}"),
        Fact("Written by", f"netbench-ci {clean(result.tool.version, _MAX_VALUE)}"),
    ]
    if run.error is not None:
        error = clean(f"{run.error.type}: {run.error.message}", _MAX_REASON)
        details = () if run.error.hint is None else (clean(run.error.hint, _MAX_REASON),)
        facts.append(Fact("Error", error, details))
    if result.program is not None:
        program = result.program
        facts.append(
            Fact(
                "Program",
                f"{clean(program.name, _MAX_VALUE)} ({clean(program.type, _MAX_VALUE)}), "
                f"sha256 {program.object_sha256[:12]}",
            )
        )
    facts.append(_environment_fact(result, clean))
    if result.labels:
        labels = ", ".join(f"{key}={value}" for key, value in sorted(result.labels.items()))
        facts.append(Fact("Labels", clean(labels, _MAX_REASON)))
    facts += _repeat_fact(("run", result.scenario.normalized["run"].get("repeat")))
    facts += _loads_fact(result)
    facts += _checks_fact(result, clean)
    facts.append(_cleanup_fact(result, clean))
    return facts


def result_report(result: Result, clean: Clean) -> Report:
    """A result, as stored. FR-RPT-004: its summaries are shown, not computed again."""
    pairs = [(case, metric) for case in result.cases for metric in case.metrics]
    why = [
        clean(f"{case.name} {metric.name}: {metric.status}: {metric.reason}", _MAX_REASON)
        for case, metric in pairs
        if metric.status != "available"
    ]
    sections = []
    if why:
        sections.append(Section("Why", tuple(why)))
    if pairs:
        methods = [(metric.name, metric.method) for _, metric in pairs]
        sections.append(Section("Method", _method_lines(methods, clean)))
    if any(
        metric.summary is not None and metric.summary.iqr == 0 and metric.summary.outliers
        for _, metric in pairs
    ):
        sections.append(Section("Note", (_OUTLIER_NOTE,)))
    return Report(
        title=f"NetBench result: {result.run.status}",
        facts=tuple(_result_facts(result, clean)),
        columns=_RESULT_COLUMNS,
        rows=tuple(_result_row(case, metric, clean) for case, metric in pairs),
        if_no_rows="This run measured nothing.",
        sections=tuple(sections),
        closing=None,
        warnings=warnings_of(result, clean),
    )


def baseline_report(envelope: BaselineEnvelope, clean: Clean) -> Report:
    """A saved baseline: where it came from, then its result."""
    inner = result_report(envelope.result, clean)
    saved = Fact(
        "Baseline",
        f"{clean(envelope.name, _MAX_VALUE)}, saved {envelope.saved_at} by "
        f"{clean(envelope.saved_by_tool_version, _MAX_VALUE)}, "
        f"from {clean(envelope.source_path, _MAX_VALUE)}",
    )
    return Report(
        title=f"NetBench baseline: {clean(envelope.name, _MAX_VALUE)}",
        facts=(saved, *inner.facts),
        columns=inner.columns,
        rows=inner.rows,
        if_no_rows=inner.if_no_rows,
        sections=inner.sections,
        closing=None,
        warnings=inner.warnings,
    )


def report_of(document: Reportable, clean: Clean, *, verbose: bool = False) -> Report:
    """The whole report of a document (METHODOLOGY § 8)."""
    if isinstance(document, Comparison):
        return comparison_report(document, clean, verbose=verbose, samples=True)
    if isinstance(document, BaselineEnvelope):
        return baseline_report(document, clean)
    return result_report(document, clean)
