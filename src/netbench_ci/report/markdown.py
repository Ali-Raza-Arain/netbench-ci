"""Reports as GitHub-flavored Markdown, for a CI job summary.

A result file can come from a pull request, and its text ends up in a page people trust. Every
ASCII punctuation mark in it except the hyphen is backslash-escaped, so it renders as written:
no image, link, autolink, mention, HTML, math or broken table (CommonMark § 2.4).
"""

import re

from netbench_ci.issues import short_and_printable
from netbench_ci.report.content import Report, Reportable, report_of

_PUNCTUATION = re.compile(r"([!-,./:-@\[-`{-~])")


def _clean(text: str, limit: int) -> str:
    return _PUNCTUATION.sub(r"\\\1", short_and_printable(text, limit))


def _row(cells: tuple[str, ...]) -> str:
    return f"| {' | '.join(cells)} |"


def _laid_out(report: Report) -> str:
    lines = [f"## {report.title}", ""]
    for fact in report.facts:
        lines.append(f"- **{fact.label}:** {fact.value}")
        lines += [f"  - {detail}" for detail in fact.details]
    lines.append("")
    if report.rows:
        lines += [
            _row(report.columns),
            _row(("---",) * len(report.columns)),
            *(_row(row) for row in report.rows),
        ]
    else:
        lines.append(report.if_no_rows)
    lines.append("")
    sections = [*((s.title, s.lines) for s in report.sections)]
    if report.warnings:
        sections.append(("Warnings", report.warnings))
    for title, section_lines in sections:
        lines += [f"### {title}", "", *(f"- {line}" for line in section_lines), ""]
    if report.closing is not None:
        lines += [f"**{report.closing}**", ""]
    return "\n".join(lines).rstrip("\n") + "\n"


def render(document: Reportable, *, verbose: bool = False) -> str:
    """``netbench report --format markdown``."""
    return _laid_out(report_of(document, _clean, verbose=verbose))
