"""What ``netbench run`` prints around the plan and after the run (CLI_SPEC § 3.3)."""

from collections.abc import Sequence

from netbench_ci.issues import short_and_printable
from netbench_ci.results.models import Case, CaseCheck, Metric, PlanReport, Result

_MAX_NAME = 64
_MAX_REASON = 300


def render_header(plan: PlanReport) -> str:
    """The first line of a run: what runs, on which backend."""
    scenario = short_and_printable(plan.scenario, _MAX_NAME)
    backend = short_and_printable(plan.backend, _MAX_NAME)
    version = short_and_printable(plan.tool.version, _MAX_NAME)
    return f"NetBench CI {version} — run {scenario} (backend {backend})\n"


def _amount(number: float, unit: str) -> str:
    return f"{number:g} {unit}"


def _metric_text(metric: Metric) -> str:
    if metric.status != "available":
        return f"{metric.status}: {short_and_printable(metric.reason or 'no reason', _MAX_REASON)}"
    summary = metric.summary
    unit = short_and_printable(metric.unit, _MAX_NAME)
    if summary is None:
        observed = ", ".join(sorted({str(value) for value in metric.values}))
        return f"{short_and_printable(observed, _MAX_REASON)}  n={len(metric.values)}"
    cv = "n/a" if summary.cv_pct is None else f"{summary.cv_pct:.1f}%"
    return (
        f"median {_amount(summary.median, unit)}  IQR {_amount(summary.iqr, unit)}  "
        f"CV {cv}  n={len(metric.values)}"
    )


def _check_text(check: CaseCheck) -> str:
    seen = short_and_printable(", ".join(check.observed) or "none", _MAX_REASON)
    expected = short_and_printable(check.expected or "", _MAX_NAME)
    if check.status == "pass":
        return f"action {expected} ✓"
    if check.status == "fail":
        return f"action {seen} ✗ (expected {expected})"
    if check.expected is not None:
        return f"action not checked (expected {expected})"
    return f"action {seen}" if check.observed else ""


def _case_lines(case: Case, primary: Sequence[str]) -> list[tuple[str, str, str]]:
    """``(case, metric, text)`` rows. The action check goes on the case's first row."""
    name = short_and_printable(case.name, _MAX_NAME)
    checks = "  ".join(filter(None, (_check_text(check) for check in case.checks)))
    rows = [
        (name, short_and_printable(metric.name, _MAX_NAME), _metric_text(metric))
        for metric in case.metrics
        if metric.name in primary
    ]
    if not rows:
        return [(name, "", checks)]
    if checks:
        first = rows[0]
        rows[0] = (first[0], first[1], f"{first[2]}  {checks}")
    return rows


def _cleanup_text(result: Result) -> str:
    resources = result.cleanup.resources
    if result.cleanup.status == "not_needed":
        return "Cleanup not needed"
    total = f"{len(resources)} resource{'' if len(resources) == 1 else 's'}"
    if result.cleanup.status == "ok":
        return f"Cleanup ok ({total})"
    failed = sum(resource.status == "failed" for resource in resources)
    return f"Cleanup FAILED ({failed} of {total})"


def render_summary(
    result: Result,
    *,
    primary: Sequence[str],
    planned_warmup: int,
    planned_samples: int,
    result_path: str | None,
) -> str:
    """The lines after the plan: samples taken, one line per case and metric, cleanup, file.

    Args:
        result: the run's result.
        primary: the metrics the scenario selected. Only these get a line.
        planned_warmup: warm-up samples the plan had, over all cases.
        planned_samples: measured samples the plan had, over all cases.
        result_path: where the result was written, None if it could not be.
    """
    warmup = sum(sample.phase == "warmup" for sample in result.samples)
    measured = len(result.samples) - warmup
    lines = [f"Warm-up {warmup}/{planned_warmup} · Measure {measured}/{planned_samples}"]
    rows = [row for case in result.cases for row in _case_lines(case, primary)]
    if rows:
        case_width = max(len(row[0]) for row in rows)
        metric_width = max(len(row[1]) for row in rows)
        lines += [
            f"  case {case:<{case_width}}  {metric:<{metric_width}}  {text}".rstrip()
            for case, metric, text in rows
        ]
    lines.append(_cleanup_text(result))
    shown_path = "not saved" if result_path is None else short_and_printable(result_path, 4096)
    lines.append(f"Result {shown_path}")
    return "".join(f"{line}\n" for line in lines)
