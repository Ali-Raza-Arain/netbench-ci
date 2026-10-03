"""Saved baselines: a successful result in an envelope, found by name or path (FR-BASE-*).

These files are data like any other result, and can be hostile: everything shown is escaped.
"""

import logging
import os
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

from netbench_ci import __version__
from netbench_ci.errors import HostEnvironmentError, InputError
from netbench_ci.issues import DocumentError, printable, shown
from netbench_ci.results.io import is_newer_minor, load_document, save_document
from netbench_ci.results.models import (
    BaselineEntry,
    BaselineEnvelope,
    BaselineList,
    Metric,
    Result,
    format_timestamp,
)
from netbench_ci.workspace import check_workdir, portable_path

logger = logging.getLogger(__name__)

_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
_NAME_HINT = (
    "a name has 1 to 64 letters, digits, '.', '_' or '-', and starts with a letter or digit"
)
_BASELINE_KINDS = ["netbench.baseline"]
_FAILED_RUN_HINT = "numbers from a run that failed are not compared; use a result of a good run"


def _now() -> datetime:
    return datetime.now(UTC)


def baselines_dir(workdir: Path) -> Path:
    """Where baselines are stored."""
    return workdir / "baselines"


def _path_of(name: str, workdir: Path) -> Path:
    return baselines_dir(workdir) / f"{name}.json"


def _refuse_unless_successful(result: Result, source: str) -> None:
    if result.run.status != "success":
        raise InputError(
            f"{source}: only a successful run can be a baseline; this one {result.run.status}",
            hint=_FAILED_RUN_HINT,
        )


def save_baseline(
    result_path: Path,
    name: str,
    workdir: Path,
    *,
    force: bool = False,
    now: Callable[[], datetime] = _now,
) -> tuple[BaselineEnvelope, Path]:
    """Wrap a successful result in an envelope and store it (FR-BASE-001).

    Raises:
        InputError: exit 2: a bad name, a broken or unsuitable result, or a baseline of that name
            that may not be overwritten.
        HostEnvironmentError: exit 3: the workdir may not be used, or the file cannot be written.
    """
    if not _NAME.fullmatch(name):
        raise InputError(f"invalid baseline name {shown(name)}", hint=_NAME_HINT)
    check_workdir(workdir, euid=os.geteuid(), environ=os.environ)
    source = printable(str(result_path))
    target = _path_of(name, workdir)
    if os.path.lexists(target) and not force:
        raise InputError(
            f"baseline {name} already exists: {printable(str(target))}",
            hint="pass --force to replace it, or choose another --name",
        )
    result = cast(Result, load_document(result_path, expect=["netbench.result"], source=source))
    _refuse_unless_successful(result, source)
    if is_newer_minor(result.schema_version):
        raise InputError(
            f"{source}: schema version {result.schema_version} is newer than this NetBench",
            hint="fields it does not know would be lost: use the version that wrote this result",
        )
    envelope = BaselineEnvelope(
        name=name,
        saved_at=format_timestamp(now()),
        saved_by_tool_version=__version__,
        source_path=printable(portable_path(result_path, Path.cwd())),
        result=result,
    )
    save_document(envelope, target)
    return envelope, target


def load_baseline(name: str, workdir: Path) -> BaselineEnvelope:
    """The stored baseline ``name``.

    Raises:
        InputError: exit 2: the file is missing or broken, or holds a baseline of another name.
    """
    path = _path_of(name, workdir)
    envelope = cast(
        BaselineEnvelope, load_document(path, expect=_BASELINE_KINDS, source=printable(str(path)))
    )
    if envelope.name != name:
        raise InputError(
            f"{printable(str(path))} holds the baseline {shown(envelope.name)}, not {name}",
            hint="save it again under the name you want: netbench baseline save RESULT --name NAME",
        )
    return envelope


def list_baselines(workdir: Path) -> BaselineList:
    """Every stored baseline. A broken file is listed as invalid and hides nothing (FR-BASE-002).

    Raises:
        HostEnvironmentError: exit 3: the directory exists but cannot be read.
    """
    directory = baselines_dir(workdir)
    try:
        names = sorted(
            path.stem
            for path in directory.iterdir()
            if path.suffix == ".json" and _NAME.fullmatch(path.stem) and path.is_file()
        )
    except FileNotFoundError:
        names = []
    except OSError as err:
        raise HostEnvironmentError(
            f"cannot read {printable(str(directory))}: {err.strerror or err}"
        ) from err
    return BaselineList(baselines=[_entry(name, workdir) for name in names])


def _entry(name: str, workdir: Path) -> BaselineEntry:
    try:
        envelope = load_baseline(name, workdir)
    except DocumentError as err:
        return _invalid_entry(name, str(err).splitlines()[1].strip())
    except InputError as err:
        return _invalid_entry(name, err.message)
    return BaselineEntry(
        name=name,
        status="ok",
        reason=None,
        saved_at=envelope.saved_at,
        scenario=envelope.result.scenario.name,
        backend=envelope.result.backend.name,
    )


def _invalid_entry(name: str, reason: str) -> BaselineEntry:
    return BaselineEntry(
        name=name, status="invalid", reason=reason, saved_at=None, scenario=None, backend=None
    )


@dataclass(frozen=True, slots=True)
class ResolvedBaseline:
    """What a baseline reference found: an envelope, or a plain result used as a baseline."""

    document: BaselineEnvelope | Result
    path: Path

    @property
    def name(self) -> str | None:
        """The baseline's name; a plain result has none."""
        return self.document.name if isinstance(self.document, BaselineEnvelope) else None

    @property
    def result(self) -> Result:
        """The result to compare against."""
        if isinstance(self.document, BaselineEnvelope):
            return self.document.result
        return self.document


def _is_file(path: Path) -> bool:
    try:
        return path.is_file()
    except (OSError, ValueError):  # too long, or a NUL byte
        return False


def resolve_baseline(reference: str, workdir: Path) -> ResolvedBaseline:
    """Find a baseline by name, or by the path of an envelope or a plain result (FR-BASE-003).

    A value with a ``/`` is always a path. Otherwise a stored baseline of that name wins over a
    file of that name, with a warning; ``./name`` always means the file.

    Raises:
        InputError: exit 2: nothing was found, the document is broken or of another kind, or the
            run behind it did not succeed.
    """
    if _NAME.fullmatch(reference) and _is_file(_path_of(reference, workdir)):
        if _is_file(Path(reference)):
            logger.warning(
                "%s: using the stored baseline; to use the file, write ./%s", reference, reference
            )
        return ResolvedBaseline(load_baseline(reference, workdir), _path_of(reference, workdir))
    path = Path(reference)
    if not _is_file(path):
        raise InputError(
            f"no baseline named {shown(reference)} in {printable(str(baselines_dir(workdir)))}, "
            "and no such file",
            hint="see the stored ones with: netbench baseline list",
        )
    document = cast(
        BaselineEnvelope | Result,
        load_document(
            path, expect=[*_BASELINE_KINDS, "netbench.result"], source=printable(reference)
        ),
    )
    if isinstance(document, Result):
        _refuse_unless_successful(document, printable(reference))
    return ResolvedBaseline(document, path)


def render_list_text(listing: BaselineList, workdir: Path) -> str:
    """``baseline list``: one line per baseline, ending in a newline."""
    if not listing.baselines:
        return f"no baselines in {printable(str(baselines_dir(workdir)))}\n"
    lines = []
    for entry in listing.baselines:
        if entry.status == "ok":
            line = f"{entry.name}  {entry.saved_at}  {entry.scenario}  {entry.backend}"
        else:
            line = f"{entry.name}  invalid: {entry.reason}"
        lines.append(printable(line))
    return "\n".join(lines) + "\n"


def _metric_text(metric: Metric) -> str:
    if metric.status != "available":
        return f"{metric.name}  {metric.status}: {metric.reason}"
    summary = metric.summary
    if summary is None:
        values = ", ".join(sorted({str(value) for value in metric.values}))
        return f"{metric.name}  {values}"
    cv = "n/a" if summary.cv_pct is None else f"{summary.cv_pct:.1f}%"
    return (
        f"{metric.name}  median {summary.median:g} {metric.unit}  IQR {summary.iqr:g}  CV {cv}  "
        f"n={summary.n}  warm-up {len(metric.warmup_values)}  outliers {len(summary.outliers)}"
    )


def render_text(found: ResolvedBaseline) -> str:
    """``baseline show``: what the baseline holds, ending in a newline. Rounded for display only."""
    document = found.document
    result = found.result
    lines = []
    if isinstance(document, BaselineEnvelope):
        lines.append(f"Baseline {document.name}")
        lines.append(f"  saved     {document.saved_at} by {document.saved_by_tool_version}")
        lines.append(f"  source    {document.source_path}")
    else:
        lines.append("Result (not a saved baseline)")
    lines.append(f"  scenario  {result.scenario.name} (backend {result.backend.name})")
    lines.append(f"  run       {result.run.id}, started {result.run.started_at}")
    lines.append(f"  kernel    {result.environment.kernel.release}")
    for case in result.cases:
        lines.extend(f"  case {case.name}  {_metric_text(metric)}" for metric in case.metrics)
    return "".join(f"{printable(line)}\n" for line in lines)
