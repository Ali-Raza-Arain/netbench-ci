"""Command-line entry point for ``netbench``."""

import argparse
import json
import logging
import os
import platform
import sys
import tempfile
import traceback
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

from netbench_ci import __version__
from netbench_ci.errors import InputError, NetbenchError
from netbench_ci.exit_codes import ExitCode
from netbench_ci.logsetup import LEVELS, configure_logging, use_color
from netbench_ci.workspace import DEFAULT_WORKDIR

if TYPE_CHECKING:
    from netbench_ci.scenario import LoadedScenario

Handler = Callable[[argparse.Namespace], int]

logger = logging.getLogger(__name__)

MAIN_EPILOG = """\
examples:
  netbench doctor
  netbench -vv doctor --log-file netbench.log
  netbench --version
"""

DOCTOR_EPILOG = """\
examples:
  netbench doctor
  netbench doctor --backend bpf_test_run --strict
  netbench doctor --json
"""


VALIDATE_EPILOG = """\
examples:
  netbench validate my-scenario.yaml
  netbench validate my-scenario.yaml --json
"""

SCHEMA_EPILOG = """\
examples:
  netbench schema result
  netbench schema scenario > scenario.schema.json
"""
BASELINE_EPILOG = """\
examples:
  netbench baseline save .netbench/results/current.json --name main
  netbench baseline list
  netbench baseline show main
"""
BASELINE_SAVE_EPILOG = """\
examples:
  netbench baseline save .netbench/results/current.json --name main
  netbench baseline save .netbench/results/current.json --name main --force
"""
BASELINE_LIST_EPILOG = """\
examples:
  netbench baseline list
  netbench baseline list --json
"""
BASELINE_SHOW_EPILOG = """\
examples:
  netbench baseline show main
  netbench baseline show ./some-result.json --json
"""
SCHEMA_KINDS = (
    "result",
    "baseline",
    "comparison",
    "scenario",
    "doctor",
    "validation",
    "plan",
    "baseline_list",
)
JSON_SCHEMA_DIALECT = "https://json-schema.org/draft/2020-12/schema"


def build_parser() -> argparse.ArgumentParser:
    """Build the ``netbench`` parser with one subparser per command."""
    parser = argparse.ArgumentParser(
        prog="netbench",
        description="Reproducible XDP/eBPF performance regression testing for Linux.",
        epilog=MAIN_EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--version", action="version", version=f"netbench-ci {__version__}")
    _add_global_options(parser, suppress_defaults=False)
    commands = parser.add_subparsers(dest="command", title="commands", metavar="COMMAND")

    doctor = commands.add_parser(
        "doctor",
        help="check whether this host can run benchmarks (read-only, no root needed)",
        description="Read-only checks of this host. Exit 0 when no check fails, 3 otherwise.",
        epilog=DOCTOR_EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    doctor.add_argument(
        "--backend",
        metavar="NAME",
        help="treat this backend's requirements as required, e.g. bpf_test_run "
        "(default: only the basics)",
    )
    doctor.add_argument("--strict", action="store_true", help="count warnings as failures")
    doctor.add_argument("--json", action="store_true", help="print the report as JSON")
    _add_global_options(doctor, suppress_defaults=True)
    doctor.set_defaults(handler=_doctor)

    validate = commands.add_parser(
        "validate",
        help="check a scenario file without running anything",
        description="Load, validate and normalize a scenario. Runs nothing and writes nothing. "
        "Exit 0 when valid, 2 when not (every error is listed).",
        epilog=VALIDATE_EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    validate.add_argument("scenario", metavar="SCENARIO", help="path of a scenario YAML file")
    validate.add_argument("--json", action="store_true", help="print the result as JSON")
    _add_global_options(validate, suppress_defaults=True)
    validate.set_defaults(handler=_validate)

    schema = commands.add_parser(
        "schema",
        help="print the JSON Schema of a NetBench document or of a scenario file",
        description="Print a JSON Schema generated from the models. Runs nothing and writes "
        "nothing. The schema checks the shape; netbench also enforces rules that span fields.",
        epilog=SCHEMA_EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    schema.add_argument("kind", choices=SCHEMA_KINDS, help="which schema to print")
    _add_global_options(schema, suppress_defaults=True)
    schema.set_defaults(handler=_schema)
    _add_baseline_commands(commands)
    return parser


def _add_baseline_commands(
    commands: "argparse._SubParsersAction[argparse.ArgumentParser]",
) -> None:
    baseline = commands.add_parser(
        "baseline",
        help="save, list and show baselines to compare against",
        description="A baseline is a successful result, saved under a name.",
        epilog=BASELINE_EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    _add_global_options(baseline, suppress_defaults=True)
    actions = baseline.add_subparsers(
        dest="baseline_action", title="actions", metavar="ACTION", required=True
    )

    save = actions.add_parser(
        "save",
        help="store a successful result under a name",
        description="Store a successful result in <workdir>/baselines/NAME.json. Exit 2 if the "
        "result did not succeed, or if NAME exists and --force is not given.",
        epilog=BASELINE_SAVE_EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    save.add_argument("result", metavar="RESULT", type=Path, help="path of a result file")
    save.add_argument("--name", required=True, metavar="NAME", help="name of the baseline")
    save.add_argument("--force", action="store_true", help="replace a baseline of that name")
    _add_global_options(save, suppress_defaults=True)
    save.set_defaults(handler=_baseline_save)

    listing = actions.add_parser(
        "list",
        help="list the stored baselines",
        description="List the baselines in <workdir>/baselines. Writes nothing. A broken file is "
        "listed as invalid, with the reason.",
        epilog=BASELINE_LIST_EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    listing.add_argument("--json", action="store_true", help="print the list as JSON")
    _add_global_options(listing, suppress_defaults=True)
    listing.set_defaults(handler=_baseline_list)

    show = actions.add_parser(
        "show",
        help="show what a baseline holds",
        description="Show a stored baseline, or the baseline or result file at a path. Writes "
        "nothing. A value with a / is always a path; ./NAME means a file, not a stored baseline.",
        epilog=BASELINE_SHOW_EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    show.add_argument("reference", metavar="NAME|PATH", help="a baseline name or a file path")
    show.add_argument("--json", action="store_true", help="print the document as JSON")
    _add_global_options(show, suppress_defaults=True)
    show.set_defaults(handler=_baseline_show)


def _add_global_options(parser: argparse.ArgumentParser, *, suppress_defaults: bool) -> None:
    """Add the options accepted both before and after the command name.

    Subparsers get ``SUPPRESS`` defaults so they never overwrite a value given before the command.
    """

    def default(value: object) -> object:
        return argparse.SUPPRESS if suppress_defaults else value

    group = parser.add_argument_group("global options")
    group.add_argument(
        "-v",
        "--verbose",
        action="count",
        default=default(0),
        help="more logging on stderr; repeat for debug (-vv)",
    )
    group.add_argument(
        "--log-level",
        choices=list(LEVELS),
        default=default(None),
        help="console log level (default: warning); the more verbose of this and -v wins",
    )
    group.add_argument(
        "--log-file",
        type=Path,
        metavar="PATH",
        default=default(None),
        help="also append a debug log to PATH",
    )
    group.add_argument(
        "--no-color",
        action="store_true",
        default=default(False),
        help="disable ANSI colors (same as setting NO_COLOR)",
    )
    group.add_argument(
        "--workdir",
        type=Path,
        metavar="DIR",
        default=default(DEFAULT_WORKDIR),
        help="root for runtime data (default: ./.netbench)",
    )


def main(argv: list[str] | None = None) -> int:
    """Run ``netbench`` with ``argv`` (default: ``sys.argv[1:]``) and return the exit code.

    This is the only place that maps errors to exit codes. A traceback is never printed: an
    unexpected exception is written to a crash log whose path is shown instead.
    """
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        # argparse exits by itself: 0 after --help or --version, 2 on a usage error.
        return exc.code if isinstance(exc.code, int) else ExitCode.INVALID_INPUT

    if args.command is None:
        # Help goes to stderr: this is a usage error, and stdout is reserved for results.
        parser.print_help(sys.stderr)
        return ExitCode.INVALID_INPUT

    try:
        with configure_logging(
            verbose=args.verbose,
            log_level=args.log_level,
            log_file=args.log_file,
            no_color=args.no_color,
        ):
            return _dispatch(args)
    except NetbenchError as err:  # the log file could not be opened
        _print_error(err.message, err.hint)
        return err.exit_code


def _dispatch(args: argparse.Namespace) -> int:
    """Run the command's handler and map whatever it raises to an exit code."""
    handler: Handler = args.handler
    try:
        return handler(args)
    except NetbenchError as err:
        _print_error(err.message, err.hint)
        return err.exit_code
    except KeyboardInterrupt:
        print("interrupted", file=sys.stderr)
        return ExitCode.INTERRUPTED
    except Exception as err:
        # Debug level: the console shows it only at -vv; a --log-file always gets it.
        logger.debug("unexpected error", exc_info=True)
        log = _write_crash_log(err)
        report = "this is a bug in NetBench CI. Please report it"
        _print_error(
            f"internal error ({type(err).__name__}: {err})",
            f"{report} with the crash log: {log}"
            if log
            else f"{report} (the crash log could not be written)",
        )
        return ExitCode.INTERNAL_ERROR


def _print_error(message: str, hint: str | None) -> None:
    print(f"error: {message}", file=sys.stderr)
    if hint:
        print(f"hint: {hint}", file=sys.stderr)


def _write_crash_log(err: BaseException) -> Path | None:
    """Write the traceback to a new private temp file (mode 0600, random name) and return it."""
    try:
        fd, name = tempfile.mkstemp(prefix="netbench-crash-", suffix=".log")
        with os.fdopen(fd, "w", encoding="utf-8") as log:
            log.write(f"netbench-ci {__version__} on Python {platform.python_version()}\n")
            log.write("".join(traceback.format_exception(err)))
    except OSError:
        return None
    return Path(name)


def _doctor(args: argparse.Namespace) -> int:
    """Run the read-only host checks and print the report as text or JSON."""
    from netbench_ci import doctor  # lazy imports: pydantic is slow to import
    from netbench_ci.adapters import registry

    if args.backend is not None:
        registry.get_adapter(args.backend)  # InputError listing the names if unknown
    report = doctor.run_checks(
        doctor.CheckContext.from_host(), backend=args.backend, strict=args.strict
    )
    if args.json:
        print(report.to_json())
    else:
        print(
            doctor.render_text(report, color=use_color(sys.stdout, disabled=args.no_color)), end=""
        )
    return report.exit_code


def _validate(args: argparse.Namespace) -> int:
    """Validate a scenario file; print a summary and both hashes, or every error."""
    from netbench_ci.adapters import registry  # lazy imports: pydantic is slow to import
    from netbench_ci.issues import printable
    from netbench_ci.results.models import ValidationIssue, ValidationReport
    from netbench_ci.scenario import ScenarioError, load_scenario

    source = printable(args.scenario)  # a file name need not be valid UTF-8
    if source.startswith("builtin:"):
        raise InputError(
            "built-in scenarios are not available yet", hint="pass the path of a scenario file"
        )
    backends = {name: registry.get_adapter(name).info for name in registry.available()}
    try:
        loaded = load_scenario(Path(args.scenario), backends=backends, source=source)
    except ScenarioError as err:
        if not args.json:
            raise
        errors = [ValidationIssue(path=i.path, problem=i.problem, hint=i.hint) for i in err.issues]
        report = ValidationReport(
            file=source,
            valid=False,
            config_sha256=None,
            comparability_sha256=None,
            normalized=None,
            warnings=[],
            errors=errors,
        )
        print(report.to_json())
        return err.exit_code

    for warning in loaded.warnings:
        logger.warning(warning)
    if args.json:
        report = ValidationReport(
            file=source,
            valid=True,
            config_sha256=loaded.config_sha256,
            comparability_sha256=loaded.comparability_sha256,
            normalized=loaded.normalized.model_dump(mode="json"),
            warnings=list(loaded.warnings),
            errors=[],
        )
        print(report.to_json())
    else:
        print(_validation_text(loaded), end="")
    return ExitCode.OK


def _validation_text(loaded: "LoadedScenario") -> str:
    n = loaded.normalized
    lines = [f"{loaded.source}: valid", f"  name:      {n.name}", f"  backend:   {n.backend}"]
    if n.program is not None:
        lines.append(f"  program:   {n.program.name} ({n.program.type}) in {n.program.object}")
    packets = ", ".join(
        f"{p.name} ({p.size} B{', ' + p.expect_action if p.expect_action else ''})"
        for p in n.packets
    )
    lines.append(f"  packets:   {packets}")
    cpu = f", cpu {n.run.cpu}" if n.run.cpu is not None else ""
    lines.append(
        f"  run:       {n.run.warmup_samples} warm-up + {n.run.samples} samples, "
        f"repeat {n.run.repeat}, order {n.run.order}{cpu}"
    )
    lines.append(f"  metrics:   {', '.join(n.metrics)}")
    lines.append(f"  config_sha256:        {loaded.config_sha256}")
    lines.append(f"  comparability_sha256: {loaded.comparability_sha256}")
    return "\n".join(lines) + "\n"


def _schema(args: argparse.Namespace) -> int:
    """Print the JSON Schema of a document (what NetBench writes) or a scenario (what you write)."""
    if args.kind == "scenario":
        from netbench_ci.scenario import Scenario  # lazy imports: pydantic is slow to import

        schema = Scenario.model_json_schema()
    else:
        from netbench_ci.results.models import DOCUMENT_MODELS

        schema = DOCUMENT_MODELS[f"netbench.{args.kind}"].model_json_schema(mode="serialization")
    print(json.dumps({"$schema": JSON_SCHEMA_DIALECT, **schema}, indent=2, ensure_ascii=False))
    return ExitCode.OK


def _baseline_save(args: argparse.Namespace) -> int:
    """Store a successful result as a baseline."""
    from netbench_ci.baselines import save_baseline  # lazy imports: pydantic is slow to import
    from netbench_ci.issues import printable

    _, path = save_baseline(args.result, args.name, args.workdir, force=args.force)
    print(f"Baseline {args.name} saved: {printable(str(path))}")
    return ExitCode.OK


def _baseline_list(args: argparse.Namespace) -> int:
    """List the stored baselines as text or JSON."""
    from netbench_ci.baselines import list_baselines, render_list_text  # lazy imports: pydantic

    listing = list_baselines(args.workdir)
    if args.json:
        print(listing.to_json())
    else:
        print(render_list_text(listing, args.workdir), end="")
    return ExitCode.OK


def _baseline_show(args: argparse.Namespace) -> int:
    """Show a baseline, found by name or path, as text or JSON."""
    from netbench_ci.baselines import render_text, resolve_baseline  # lazy imports: pydantic

    found = resolve_baseline(args.reference, args.workdir)
    if args.json:
        print(found.document.to_json())
    else:
        print(render_text(found), end="")
    return ExitCode.OK


if __name__ == "__main__":
    sys.exit(main())
