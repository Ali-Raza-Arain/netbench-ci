"""Reports as plain text, for a terminal or a log."""

from netbench_ci.issues import short_and_printable
from netbench_ci.report.content import Report, Reportable, comparison_report, report_of
from netbench_ci.results.models import Comparison

_LABEL_WIDTH = 15


def _table(report: Report) -> list[str]:
    grid = [report.columns, *report.rows]
    widths = [max(len(line[index]) for line in grid) for index in range(len(report.columns))]
    return [
        "  ".join(cell.ljust(width) for cell, width in zip(line, widths, strict=True)).rstrip()
        for line in grid
    ]


def _laid_out(report: Report) -> str:
    lines = []
    for fact in report.facts:
        lines.append(f"{fact.label:<{_LABEL_WIDTH}}{fact.value}")
        lines += [f"{'':<{_LABEL_WIDTH}}{detail}" for detail in fact.details]
    lines += _table(report) if report.rows else [report.if_no_rows]
    for section in report.sections:
        lines.append(section.title)
        lines += [f"  {line}" for line in section.lines]
    if report.closing is not None:
        lines.append(report.closing)
    return "".join(f"{line}\n" for line in lines)


def render_comparison(
    comparison: Comparison, *, verbose: bool = False, samples: bool = False
) -> str:
    """``netbench compare``. ``verbose`` adds what never decides anything; ``samples``, the rest."""
    return _laid_out(
        comparison_report(comparison, short_and_printable, verbose=verbose, samples=samples)
    )


def render(document: Reportable, *, verbose: bool = False) -> str:
    """``netbench report`` as text. Warnings are not in it: they go to stderr (CLI_SPEC § 1)."""
    return _laid_out(report_of(document, short_and_printable, verbose=verbose))
