"""Command-line entry point for ``netbench``."""

import argparse
import contextlib
import io
import json
import logging
import os
import platform
import sys
import tempfile
import traceback
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any, TextIO, cast

from netbench_ci import __version__
from netbench_ci.errors import HostEnvironmentError, InputError, NetbenchError
from netbench_ci.exit_codes import ExitCode, most_severe
from netbench_ci.logsetup import LEVELS, configure_logging, use_color
from netbench_ci.workspace import (
    DEFAULT_WORKDIR,
    Destination,
    Owner,
    destination,
    give_back,
    sudo_owner,
)

if TYPE_CHECKING:
    from netbench_ci.report.content import Reportable
    from netbench_ci.results.models import BaselineEnvelope, Result
    from netbench_ci.runner import RunOutcome
    from netbench_ci.scenario import LoadedScenario, Overrides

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

SCENARIO_HELP = "path of a scenario YAML file, or builtin:NAME for a scenario shipped with NetBench"

VALIDATE_EPILOG = """\
examples:
  netbench validate my-scenario.yaml
  netbench validate my-scenario.yaml --json
"""

RUN_EPILOG = """\
examples:
  netbench run my-scenario.yaml --dry-run
  sudo netbench run my-scenario.yaml --label git_sha=$(git rev-parse --short HEAD)
  sudo netbench run my-scenario.yaml --samples 20 --cpu 2 --output current.json --json
"""

AB_EPILOG = """\
examples:
  netbench ab my-scenario.yaml --a base/xdp_prog.bpf.o --b xdp_prog.bpf.o --dry-run
  sudo netbench ab my-scenario.yaml --a base/xdp_prog.bpf.o --b xdp_prog.bpf.o --cpu 2
  sudo netbench ab my-scenario.yaml --a old.o --b new.o --pairs 20 --output comparison.json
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
COMPARE_EPILOG = """\
examples:
  netbench compare --baseline main --current .netbench/results/current.json
  netbench compare --baseline ./old.json --current new.json --threshold prog_ns_per_packet=5:1.5
  netbench compare --baseline main --current new.json --allow-mismatch kernel.release --json
"""
REPORT_EPILOG = """\
examples:
  netbench report .netbench/comparison.json
  netbench report result.json --format markdown --output report.md
  netbench report .netbench/comparison.json --format markdown --github-summary
  netbench report result.json --format csv --output samples.csv
"""
CLEANUP_EPILOG = """\
examples:
  netbench cleanup --stale
  sudo netbench cleanup --stale --yes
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


class _Parser(argparse.ArgumentParser):
    """A parser whose help and usage errors look the same on every Python.

    Since 3.14 argparse colors them by itself and cannot know ``--no-color``. Subcommands use
    this class too.
    """

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.color = False


def build_parser() -> argparse.ArgumentParser:
    """Build the ``netbench`` parser with one subparser per command."""
    parser: argparse.ArgumentParser = _Parser(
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
    validate.add_argument("scenario", metavar="SCENARIO", help=SCENARIO_HELP)
    validate.add_argument("--json", action="store_true", help="print the result as JSON")
    _add_global_options(validate, suppress_defaults=True)
    validate.set_defaults(handler=_validate)
    _add_run_command(commands)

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
    _add_compare_command(commands)
    _add_ab_command(commands)
    _add_report_command(commands)
    _add_cleanup_command(commands)
    return parser


def _add_run_command(
    commands: "argparse._SubParsersAction[argparse.ArgumentParser]",
) -> None:
    run = commands.add_parser(
        "run",
        help="run a scenario and save the result",
        description="Validate a scenario, print its plan, run it, clean up and save the result. "
        "--dry-run stops after the plan: it changes nothing and needs no root. Exit 0 success, "
        "2 invalid input, 3 environment or privileges, 4 backend failure or failed check, "
        "6 cleanup failure, 130 interrupted.",
        epilog=RUN_EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    run.add_argument("scenario", metavar="SCENARIO", help=SCENARIO_HELP)
    run.add_argument(
        "--dry-run", action="store_true", help="print the plan only; changes nothing, needs no root"
    )
    run.add_argument(
        "--output",
        type=Path,
        metavar="PATH",
        help="where to save the result (default: <workdir>/results/<scenario>-<time>-<id>.json)",
    )
    run.add_argument(
        "--json",
        action="store_true",
        help="print the result as JSON (with --dry-run, the plan); text goes to stderr",
    )
    run.add_argument(
        "--samples",
        dest="samples",
        type=int,
        metavar="N",
        help="override run.samples: measured samples per case",
    )
    _add_session_options(run, result="the result")
    _add_global_options(run, suppress_defaults=True)
    run.set_defaults(handler=_run)


def _add_session_options(parser: argparse.ArgumentParser, *, result: str) -> None:
    """The options ``run`` and ``ab`` share: overrides, labels and grants (CLI_SPEC § 3.3)."""
    for flag, dest, what in (
        ("--loads", "loads", "run.loads: fresh loads of the program the samples come from"),
        ("--warmup", "warmup_samples", "run.warmup_samples: warm-up samples per case and load"),
        ("--repeat", "repeat", "run.repeat: packets per sample"),
        ("--cpu", "cpu", "run.cpu: the CPU to pin the run to"),
    ):
        parser.add_argument(flag, dest=dest, type=int, metavar="N", help=f"override {what}")
    parser.add_argument(
        "--label",
        action="append",
        default=[],
        metavar="KEY=VALUE",
        help=f"attach metadata to {result}, e.g. git_sha=abc123 (repeatable)",
    )
    parser.add_argument(
        "--record-hostname", action="store_true", help=f"record this host's name in {result}"
    )
    parser.add_argument(
        "--allow-live-interface",
        action="store_true",
        help="allow attaching to an existing interface (the scenario must allow it too)",
    )
    parser.add_argument(
        "--allow-sysctl", action="store_true", help="allow planned sysctl changes (restored after)"
    )
    parser.add_argument(
        "--yes",
        action="store_true",
        help="confirm the plan without asking; never replaces an --allow-* flag",
    )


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


def _add_compare_command(
    commands: "argparse._SubParsersAction[argparse.ArgumentParser]",
) -> None:
    compare = commands.add_parser(
        "compare",
        help="compare a result against a baseline and give a verdict",
        description="Check that two results can be compared, then judge every metric that gates. "
        "Runs nothing, and writes a file only with --output. Exit 0 pass or improvement, "
        "1 regression, 2 invalid input, 4 comparison error, 5 inconclusive.",
        epilog=COMPARE_EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    compare.add_argument(
        "--baseline", required=True, metavar="NAME|PATH", help="a baseline name or a file path"
    )
    compare.add_argument(
        "--current", required=True, type=Path, metavar="PATH", help="the result to judge"
    )
    _add_comparison_options(compare)
    compare.add_argument("--json", action="store_true", help="print the comparison as JSON")
    _add_global_options(compare, suppress_defaults=True)
    compare.set_defaults(handler=_compare)


def _add_comparison_options(parser: argparse.ArgumentParser) -> None:
    """The options ``compare`` and ``ab`` share (CLI_SPEC § 3.5)."""
    parser.add_argument(
        "--allow-mismatch",
        action="append",
        default=[],
        metavar="FIELD",
        help="accept a difference in this field, e.g. kernel.release; it stays reported",
    )
    parser.add_argument(
        "--threshold",
        action="append",
        default=[],
        metavar="METRIC=PCT[:ABS]",
        help="override a metric's regression threshold, or default's",
    )
    parser.add_argument(
        "--allow-inconclusive",
        action="store_true",
        help="exit 0, with a warning, when the result is inconclusive",
    )
    parser.add_argument(
        "--output", type=Path, metavar="PATH", help="also write the comparison JSON to PATH"
    )


def _add_ab_command(
    commands: "argparse._SubParsersAction[argparse.ArgumentParser]",
) -> None:
    ab = commands.add_parser(
        "ab",
        help="run two builds of a program interleaved (ABBA) and compare them",
        description="Run one scenario with two program objects in one session, samples in ABBA "
        "order so drift affects both alike, save both results and compare B against A. "
        "--dry-run prints both plans: it changes nothing and needs no root. Exit 0 pass or "
        "improvement, 1 regression, 2 invalid input, 3 environment or privileges, 4 backend "
        "failure or failed check, 5 inconclusive, 6 cleanup failure, 130 interrupted.",
        epilog=AB_EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    ab.add_argument("scenario", metavar="SCENARIO", help=SCENARIO_HELP)
    ab.add_argument(
        "--a", required=True, type=Path, metavar="OBJ_A", help="the baseline object file (A)"
    )
    ab.add_argument(
        "--b", required=True, type=Path, metavar="OBJ_B", help="the candidate object file (B)"
    )
    ab.add_argument(
        "--pairs",
        dest="samples",
        type=int,
        metavar="N",
        help="measured samples per case for each object (overrides run.samples)",
    )
    ab.add_argument(
        "--dry-run",
        action="store_true",
        help="print both plans only; changes nothing, needs no root",
    )
    ab.add_argument(
        "--json",
        action="store_true",
        help="print the comparison as JSON (with --dry-run, both plans); text goes to stderr",
    )
    _add_session_options(ab, result="both results")
    _add_comparison_options(ab)
    _add_global_options(ab, suppress_defaults=True)
    ab.set_defaults(handler=_ab)


def _add_report_command(
    commands: "argparse._SubParsersAction[argparse.ArgumentParser]",
) -> None:
    report = commands.add_parser(
        "report",
        help="render a result, baseline or comparison for people",
        description="Render a document as text, Markdown or CSV. It computes nothing again. Exit "
        "0 when rendered, whatever the verdict inside; `compare` is the gate.",
        epilog=REPORT_EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    report.add_argument("file", metavar="FILE", type=Path, help="a result, baseline or comparison")
    report.add_argument(
        "--format",
        choices=("text", "markdown", "csv"),
        default="text",
        help="default: text; csv has one row per sample, so it needs a result or baseline",
    )
    report.add_argument(
        "--github-summary",
        action="store_true",
        help="also append Markdown to the file named by $GITHUB_STEP_SUMMARY",
    )
    report.add_argument("--output", type=Path, metavar="PATH", help="also write the report to PATH")
    _add_global_options(report, suppress_defaults=True)
    report.set_defaults(handler=_report)


def _add_cleanup_command(
    commands: "argparse._SubParsersAction[argparse.ArgumentParser]",
) -> None:
    cleanup = commands.add_parser(
        "cleanup",
        help="list what crashed runs left behind, and remove it with --yes",
        description="List pin dirs, network namespaces and veths with the names a run gives them. "
        "Changes nothing without --yes. Exit 0 nothing left, or all removed; 3 not root with "
        "--yes, a run in progress, or a place that could not be read; 6 a removal failed.",
        epilog=CLEANUP_EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    cleanup.add_argument(
        "--stale", action="store_true", required=True, help="look for what crashed runs left"
    )
    cleanup.add_argument("--yes", action="store_true", help="remove them (needs root)")
    _add_global_options(cleanup, suppress_defaults=True)
    cleanup.set_defaults(handler=_cleanup)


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
    if isinstance(sys.stdout, io.TextIOWrapper):
        # A locale without these characters gets them escaped. It must not change an exit code.
        sys.stdout.reconfigure(errors="backslashreplace")
    try:
        return _main(argv)
    finally:
        # Python flushes stderr again at exit, and a failure there would be exit 120.
        try:
            sys.stderr.flush()
        except OSError:
            _discard(sys.stderr)


def _main(argv: list[str] | None) -> int:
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
    # For the result: how it was started, never where from (an interpreter path can name a home).
    args.arguments = list(sys.argv[1:] if argv is None else argv)

    log_place = _before_write(args.log_file)
    try:
        with configure_logging(
            verbose=args.verbose,
            log_level=args.log_level,
            log_file=args.log_file,
            no_color=args.no_color,
        ):
            if args.log_file is not None:
                _give_written(args.log_file, log_place)  # now, so a crash later changes nothing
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
        _print_err("interrupted")
        return ExitCode.INTERRUPTED
    except Exception as err:
        _report_bug(err)
        return ExitCode.INTERNAL_ERROR


def _report_bug(err: BaseException) -> None:
    """Show a bug: one line, and the path of a crash log with the traceback. Never raises.

    The text can come from a backend, so it is escaped and shortened (SECURITY_MODEL T15).
    """
    from netbench_ci.issues import short_and_printable  # light: imports only errors

    # Debug level: the console shows it only at -vv; a --log-file always gets it.
    logger.debug("unexpected error", exc_info=err)
    log = _write_crash_log(err)
    try:
        text = str(err)
    except Exception:  # its __str__ is broken too
        text = "its message cannot be shown"
    report = "this is a bug in NetBench CI. Please report it"
    _print_error(
        short_and_printable(f"internal error ({type(err).__name__}: {text})", 1000),
        f"{report} with the crash log: {log}"
        if log
        else f"{report} (the crash log could not be written)",
    )


def _discard(stream: TextIO) -> None:
    """Point a standard stream at /dev/null: Python flushes it again at exit."""
    os.dup2(os.open(os.devnull, os.O_WRONLY), stream.fileno())


def _print_out(text: str) -> None:
    """Print to stdout. A reader that went away (``| head``) must not change the exit code.

    Raises:
        HostEnvironmentError: exit 3: stdout cannot be written for any other reason.
    """
    try:
        print(text, end="", flush=True)
    except OSError as err:
        _discard(sys.stdout)
        if not isinstance(err, BrokenPipeError):
            raise HostEnvironmentError(
                f"cannot write to standard output: {err.strerror or err}"
            ) from err


def _print_utf8(text: str) -> None:
    """Print output for programs. It is UTF-8 whatever the locale says (RESULT_SCHEMA § 1)."""
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")
    _print_out(text)


def _print_json(text: str) -> None:
    """Print one JSON document."""
    _print_utf8(f"{text}\n")


def _print_err(text: str) -> None:
    """Print to stderr. Not being able to must not change the exit code."""
    with contextlib.suppress(OSError):
        print(text, file=sys.stderr)


def _print_error(message: str, hint: str | None) -> None:
    _print_err(f"error: {message}")
    if hint:
        _print_err(f"hint: {hint}")


def _write_crash_log(err: BaseException) -> Path | None:
    """Write the traceback to a new private temp file (mode 0600, random name) and return it."""
    try:
        fd, name = tempfile.mkstemp(prefix="netbench-crash-", suffix=".log")
        owner = sudo_owner(euid=os.geteuid(), environ=os.environ)
        if owner is not None:  # the user attaches it to a report: no root needed to read it
            with contextlib.suppress(OSError):
                os.fchown(fd, owner.uid, owner.gid)  # the file mkstemp made, whatever its name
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
    ctx = doctor.CheckContext.from_host()
    report = doctor.run_checks(ctx, backend=args.backend, strict=args.strict)
    if args.json:
        _print_json(report.to_json())
    else:
        color = use_color(sys.stdout, disabled=args.no_color)
        install = doctor.install_command(report, ctx.root)
        _print_out(doctor.render_text(report, color=color, install=install))
    return report.exit_code


def _load_scenario(
    name: str, overrides: "Overrides | None" = None, program_object: Path | None = None
) -> "LoadedScenario":
    """Load a scenario named on the command line: a file path or ``builtin:<name>``.

    ``program_object`` replaces ``program.object`` (``netbench ab --a/--b``).

    Raises:
        ScenarioError: exit 2: the scenario is invalid, or no built-in scenario has that name.
        HostEnvironmentError: exit 3: built-in scenarios cannot be used on this install or host.
    """
    from netbench_ci.adapters import registry  # lazy imports: pydantic is slow to import
    from netbench_ci.issues import printable
    from netbench_ci.scenario import is_builtin, load_scenario, resolve_builtin

    source = printable(name)  # a file name need not be valid UTF-8
    backends = {backend: registry.get_adapter(backend).info for backend in registry.available()}
    if is_builtin(name):
        found = resolve_builtin(name)
        return load_scenario(
            found.path,
            backends=backends,
            overrides=overrides,
            source=source,
            builtin_root=found.root,
            program_object=program_object,
        )
    return load_scenario(
        Path(name),
        backends=backends,
        overrides=overrides,
        source=source,
        program_object=program_object,
    )


def _validate(args: argparse.Namespace) -> int:
    """Validate a scenario file; print a summary and both hashes, or every error."""
    from netbench_ci.issues import printable  # lazy imports: pydantic is slow to import
    from netbench_ci.results.models import ValidationIssue, ValidationReport
    from netbench_ci.scenario import ScenarioError

    source = printable(args.scenario)
    try:
        loaded = _load_scenario(args.scenario)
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
        _print_json(report.to_json())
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
        _print_json(report.to_json())
    else:
        _print_out(_validation_text(loaded))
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
    if n.lab is not None and n.traffic is not None:
        rate = "max rate" if n.traffic.rate_pps is None else f"{n.traffic.rate_pps} pps"
        lines.append(
            f"  lab:       {n.lab.topology}, {n.lab.xdp_mode} XDP, DUT on CPU "
            f"{','.join(map(str, n.lab.dut_cpus))}, {n.traffic.generator} on CPU "
            f"{n.lab.generator_cpus[0]}, {rate}, {n.lab.duration_s:g} s per sample"
        )
    repeat = "" if n.lab is not None else f"repeat {n.run.repeat}, "
    cpu = f", cpu {n.run.cpu}" if n.run.cpu is not None else ""
    lines.append(
        f"  run:       {n.run.warmup_samples} warm-up + {n.run.samples} samples "
        f"over {n.run.loads} load{'' if n.run.loads == 1 else 's'}, "
        f"{repeat}order {n.run.order}{cpu}"
    )
    lines.append(f"  metrics:   {', '.join(n.metrics)}")
    lines.append(f"  config_sha256:        {loaded.config_sha256}")
    lines.append(f"  comparability_sha256: {loaded.comparability_sha256}")
    return "\n".join(lines) + "\n"


def _parse_labels(given: list[str]) -> dict[str, str]:
    """``--label KEY=VALUE`` options, split at the first ``=``. The runner checks what they hold.

    Raises:
        InputError: exit 2: an option without ``=``, or a key given twice.
    """
    from netbench_ci.issues import short_and_printable  # lazy imports: pydantic is slow to import

    labels: dict[str, str] = {}
    for item in given:
        key, separator, value = item.partition("=")
        if not separator:
            # Not echoed: what was meant as a value may be something that should not be in a log.
            raise InputError("--label needs KEY=VALUE", hint="for example: --label git_sha=abc123")
        if key in labels:
            raise InputError(
                f"--label {short_and_printable(key, 64)} is given twice", hint="give each key once"
            )
        labels[key] = value
    return labels


def _inputs_of(loaded: "LoadedScenario") -> list[Path]:
    """The files a run reads: the scenario, the object and the packet files."""
    base = loaded.path.parent
    packets = [base / packet.file for packet in loaded.normalized.packets if packet.file]
    return [loaded.path, *([loaded.object_path] if loaded.object_path else []), *packets]


def _print_err_block(text: str) -> None:
    """Print lines that end in a newline to stderr."""
    _print_err(text.removesuffix("\n"))


def _run(args: argparse.Namespace) -> int:
    """Run a scenario: plan, refusals, run, cleanup, result (CLI_SPEC § 3.3, ADR-0010)."""
    from netbench_ci import runner, safety  # lazy imports: pydantic is slow to import
    from netbench_ci.adapters import registry
    from netbench_ci.issues import printable
    from netbench_ci.report.run_text import render_header
    from netbench_ci.scenario import Overrides

    labels = _parse_labels(args.label)
    runner.check_labels(labels)
    overrides = Overrides(
        samples=args.samples,
        loads=args.loads,
        warmup_samples=args.warmup_samples,
        repeat=args.repeat,
        cpu=args.cpu,
    )
    loaded = _load_scenario(args.scenario, overrides)
    if args.output is not None and _is_one_of(args.output, *_inputs_of(loaded)):
        raise InputError(
            f"--output {printable(str(args.output))} is a file the scenario reads",
            hint="choose another path, so the input is not overwritten",
        )
    host = runner.Host.of_this_process()
    prepared = runner.prepare(loaded, registry.get_adapter(loaded.normalized.backend), host)
    shown = [*loaded.warnings, *(warning.message for warning in prepared.warnings)]
    for warning in shown:
        logger.warning("%s", warning)
    plan = render_header(prepared.report) + safety.render_plan_text(prepared.report)
    if args.dry_run:
        _print_json(prepared.report.to_json()) if args.json else _print_out(plan)
        return ExitCode.OK
    # With --json, stdout holds only the result. The plan is still shown before anything happens.
    show = _print_err_block if args.json else _print_out
    show(plan)
    options = runner.RunOptions(
        workdir=args.workdir,
        output=args.output,
        labels=labels,
        argv=["netbench", *args.arguments],
        record_hostname=args.record_hostname,
        grants=safety.Grants(
            allow_sysctl=args.allow_sysctl,
            allow_live_interface=args.allow_live_interface,
            yes=args.yes,
        ),
        ask=safety.prompter(sys.stdin, sys.stderr, os.environ),
    )
    outcome = runner.execute(prepared, options, host)
    return _after_run(args, loaded, outcome, set(shown))


def _after_run(
    args: argparse.Namespace,
    loaded: "LoadedScenario",
    outcome: "RunOutcome",
    shown: set[str],
    *,
    print_result: bool = True,
) -> int:
    """Show how the run ended. The result is saved already, so nothing here may hide its code.

    With ``--json``, the summary goes to stderr and, if ``print_result``, the result to stdout.
    """
    from netbench_ci.issues import short_and_printable  # lazy imports: pydantic is slow to import
    from netbench_ci.report.run_text import render_summary

    result = outcome.result
    run = loaded.normalized.run
    cases = len(loaded.normalized.packets)
    summary = render_summary(
        result,
        primary=loaded.normalized.metrics,
        planned_warmup=run.warmup_samples * run.loads * cases,
        planned_samples=run.samples * cases,
        result_path=None if outcome.result_path is None else str(outcome.result_path),
    )
    codes = [outcome.exit_code]
    if args.json:
        _print_err_block(summary)
        if print_result:
            codes.append(_code_of_step(lambda: _print_json(result.to_json())))
    else:
        codes.append(_code_of_step(lambda: _print_out(summary)))
    for warning in result.warnings:
        if warning.message not in shown:
            logger.warning("%s", short_and_printable(warning.message, 300))
    cause = result.run.error
    # The first error is the cause. A bug after it is shown too, and gets its crash log.
    if cause is not None and not (outcome.unexpected is not None and cause.type == "InternalError"):
        _print_error(cause.message, cause.hint)
    if outcome.unexpected is not None:
        _report_bug(outcome.unexpected)
    for error in (outcome.cleanup_error, outcome.save_error):
        if error is not None:
            _print_error(error.message, error.hint)
    return most_severe(codes)


def _ab(args: argparse.Namespace) -> int:
    """Run A and B interleaved, save both results, compare B with A (CLI_SPEC § 3.8)."""
    from netbench_ci import runner, safety  # lazy imports: pydantic is slow to import
    from netbench_ci.adapters import registry
    from netbench_ci.compare.comparison import check_comparison_options
    from netbench_ci.issues import printable
    from netbench_ci.report.run_text import render_header
    from netbench_ci.results.io import check_writable
    from netbench_ci.scenario import Overrides

    labels = _parse_labels(args.label)
    runner.check_labels(labels)
    for flag, path in (("--a", args.a), ("--b", args.b)):
        if not path.is_file():
            raise InputError(
                f"{flag} {printable(str(path))}: no such file",
                hint="build both objects first, for example with make -C bpf",
            )
    overrides = Overrides(
        samples=args.samples,
        loads=args.loads,
        warmup_samples=args.warmup_samples,
        repeat=args.repeat,
        cpu=args.cpu,
    )
    sides = (
        _load_scenario(args.scenario, overrides, program_object=args.a),
        _load_scenario(args.scenario, overrides, program_object=args.b),
    )
    normalized = sides[0].normalized
    adapters = (registry.get_adapter(normalized.backend), registry.get_adapter(normalized.backend))
    # A typo must fail now, not after the whole session.
    check_comparison_options(
        {
            spec.name
            for spec in adapters[0].info.metrics
            if spec.name in normalized.metrics
            and not spec.derived
            and spec.direction != "informational"
        },
        set(normalized.thresholds),
        allow_mismatch=args.allow_mismatch,
        written_thresholds=args.threshold,
    )
    if args.output is not None:
        if _is_one_of(args.output, *_inputs_of(sides[0]), *_inputs_of(sides[1])):
            raise InputError(
                f"--output {printable(str(args.output))} is a file the scenario reads",
                hint="choose another path, so the input is not overwritten",
            )
        check_writable(args.output)
    host = runner.Host.of_this_process()
    prepared = runner.prepare_ab(sides[0], sides[1], adapters, host)
    shown: list[str] = []
    for warning in [
        *sides[0].warnings,
        *(warning.message for side in (prepared.a, prepared.b) for warning in side.warnings),
    ]:
        if warning not in shown:
            shown.append(warning)
            logger.warning("%s", warning)
    reports = (prepared.a.report, prepared.b.report)
    if args.dry_run and args.json:
        _print_json(
            json.dumps([json.loads(report.to_json()) for report in reports], indent=2,
                       ensure_ascii=False)
        )  # fmt: skip
        return ExitCode.OK
    plan = render_header(reports[0]) + "".join(
        f"\nRun {name}: {printable(str(path))}\n" + safety.render_plan_text(report)
        for name, path, report in zip(runner.AB_SIDES, (args.a, args.b), reports, strict=True)
    )
    if args.dry_run:
        _print_out(plan)
        return ExitCode.OK
    show = _print_err_block if args.json else _print_out
    show(plan)
    options = runner.RunOptions(
        workdir=args.workdir,
        labels=labels,
        argv=["netbench", *args.arguments],
        record_hostname=args.record_hostname,
        grants=safety.Grants(
            allow_sysctl=args.allow_sysctl,
            allow_live_interface=args.allow_live_interface,
            yes=args.yes,
        ),
        ask=safety.prompter(sys.stdin, sys.stderr, os.environ),
    )
    outcomes = runner.execute_ab(prepared, options, host)
    codes: list[ExitCode] = []
    for name, loaded, outcome in zip(runner.AB_SIDES, sides, outcomes, strict=True):
        show(f"\nRun {name}:")
        codes.append(ExitCode(_after_run(args, loaded, outcome, set(shown), print_result=False)))
    return most_severe([*codes, _compare_ab(args, outcomes)])


def _compare_ab(args: argparse.Namespace, outcomes: "tuple[RunOutcome, RunOutcome]") -> ExitCode:
    """Compare B with A when both runs succeeded. The verdict's exit code, as ``compare``."""
    from netbench_ci.compare.comparison import compare_results  # lazy imports: pydantic
    from netbench_ci.issues import printable
    from netbench_ci.report.text import render_comparison
    from netbench_ci.results.io import save_document
    from netbench_ci.runner import AB_SIDES
    from netbench_ci.workspace import portable_from_here

    failed = [
        name
        for name, outcome in zip(AB_SIDES, outcomes, strict=True)
        if outcome.result.run.status != "success"
    ]
    if failed:
        _print_err(f"No comparison: run {' and '.join(failed)} did not succeed.")
        return ExitCode.OK  # the runs' own codes say why

    def ref(name: str, outcome: "RunOutcome") -> str:
        if outcome.result_path is None:
            return f"run {name} {outcome.result.run.id} (not saved)"
        return printable(portable_from_here(outcome.result_path))

    comparison = compare_results(
        outcomes[0].result,
        outcomes[1].result,
        baseline_ref=ref("a", outcomes[0]),
        current_ref=ref("b", outcomes[1]),
        allow_mismatch=args.allow_mismatch,
        thresholds=args.threshold,
        allow_inconclusive=args.allow_inconclusive,
    )
    for warning in comparison.warnings:
        logger.warning("%s", warning.message)

    def show() -> None:
        if args.json:
            _print_json(comparison.to_json())
        else:
            verbose = args.verbose > 0
            _print_out("\n" + render_comparison(comparison, verbose=verbose, samples=verbose))

    codes = [ExitCode(comparison.exit_code), _code_of_step(show)]
    if args.output is not None:
        output = args.output
        codes.append(
            _code_of_step(
                lambda: _write_for_user(output, lambda: save_document(comparison, output))
            )
        )
    return most_severe(codes)


def _schema(args: argparse.Namespace) -> int:
    """Print the JSON Schema of a document (what NetBench writes) or a scenario (what you write)."""
    if args.kind == "scenario":
        from netbench_ci.scenario import Scenario  # lazy imports: pydantic is slow to import

        schema = Scenario.model_json_schema()
    else:
        from netbench_ci.results.models import DOCUMENT_MODELS

        schema = DOCUMENT_MODELS[f"netbench.{args.kind}"].model_json_schema(mode="serialization")
    _print_json(
        json.dumps({"$schema": JSON_SCHEMA_DIALECT, **schema}, indent=2, ensure_ascii=False)
    )
    return ExitCode.OK


def _baseline_save(args: argparse.Namespace) -> int:
    """Store a successful result as a baseline."""
    from netbench_ci.baselines import save_baseline  # lazy imports: pydantic is slow to import
    from netbench_ci.issues import printable

    _, path = save_baseline(args.result, args.name, args.workdir, force=args.force)
    _print_out(f"Baseline {args.name} saved: {printable(str(path))}\n")
    return ExitCode.OK


def _baseline_list(args: argparse.Namespace) -> int:
    """List the stored baselines as text or JSON."""
    from netbench_ci.baselines import list_baselines, render_list_text  # lazy imports: pydantic

    listing = list_baselines(args.workdir)
    if args.json:
        _print_json(listing.to_json())
    else:
        _print_out(render_list_text(listing, args.workdir))
    return ExitCode.OK


def _baseline_show(args: argparse.Namespace) -> int:
    """Show a baseline, found by name or path, as text or JSON."""
    from netbench_ci.baselines import render_text, resolve_baseline  # lazy imports: pydantic

    found = resolve_baseline(args.reference, args.workdir)
    if args.json:
        _print_json(found.document.to_json())
    else:
        _print_out(render_text(found))
    return ExitCode.OK


def _is_one_of(path: Path, *others: Path) -> bool:
    """Whether ``path`` leads to one of ``others``. Handles links, loops and a removed cwd."""
    try:
        return os.path.realpath(path) in {os.path.realpath(other) for other in others}
    except OSError:
        return False


def _before_write(path: Path | None) -> tuple[Owner, Destination] | None:
    """Under sudo, the user and how ``path``'s directory looks before NetBench writes there.

    None when the file needs no new owner. Only reads (CLI_SPEC § 3.3, F-32).
    """
    owner = sudo_owner(euid=os.geteuid(), environ=os.environ)
    if path is None or owner is None:
        return None
    return owner, destination(path.parent)


def _give_written(path: Path, before: tuple[Owner, Destination] | None) -> None:
    """Give the file NetBench wrote at ``path`` to the user behind sudo. Never raises.

    The rules of ``workspace.give_back``: only in the user's own tree, only what this process
    made, never through a link. What stays root's is a warning; the exit code does not change.
    """
    if before is None:
        return
    from netbench_ci.issues import printable  # light: imports only errors

    owner, place = before
    try:
        problems = give_back([(place, [path.name])], owner, os.fchown)
    except Exception as err:  # a bug: the file is written, and that must not be lost now
        logger.debug("giving %s back failed", path, exc_info=True)
        problems = [f"{type(err).__name__}: {err}"]
    if problems:
        logger.warning(
            "%s stays owned by root: %s; fix it with: sudo chown %d:%d %s",
            printable(str(path)),
            printable("; ".join(problems)),
            owner.uid,
            owner.gid,
            printable(str(path)),
        )


def _write_for_user(path: Path, write: Callable[[], None]) -> None:
    """Run ``write``, which makes the file at ``path``, then give that file to the sudo user."""
    before = _before_write(path)
    write()
    _give_written(path, before)


def _code_of_step(step: Callable[[], None]) -> ExitCode:
    """Run a step after the verdict. If it fails, it must not hide the verdict or the next step."""
    try:
        step()
    except HostEnvironmentError as err:
        _print_error(err.message, err.hint)
        return err.exit_code
    return ExitCode.OK


def _compare(args: argparse.Namespace) -> int:
    """Compare a result with a baseline. The exit code is the verdict's (CLI_SPEC § 3.5)."""
    from netbench_ci.baselines import resolve_baseline  # lazy imports: pydantic is slow to import
    from netbench_ci.compare.comparison import compare_results
    from netbench_ci.issues import printable
    from netbench_ci.report.text import render_comparison
    from netbench_ci.results.io import check_writable, load_document, save_document
    from netbench_ci.workspace import portable_from_here

    if args.output is not None:
        check_writable(args.output)
    found = resolve_baseline(args.baseline, args.workdir)
    if args.output is not None and _is_one_of(args.output, found.path, args.current):
        raise InputError(
            f"--output {printable(str(args.output))} is one of the files being compared",
            hint="choose another path, so the input is not overwritten",
        )
    current = load_document(
        args.current, expect=["netbench.result"], source=printable(str(args.current))
    )
    comparison = compare_results(
        found.result,
        cast("Result", current),
        baseline_ref=found.name or printable(portable_from_here(found.path)),
        current_ref=printable(portable_from_here(args.current)),
        allow_mismatch=args.allow_mismatch,
        thresholds=args.threshold,
        allow_inconclusive=args.allow_inconclusive,
    )
    for warning in comparison.warnings:
        logger.warning("%s", warning.message)

    def show() -> None:
        if args.json:
            _print_json(comparison.to_json())
        else:
            verbose = args.verbose > 0
            _print_out(render_comparison(comparison, verbose=verbose, samples=verbose))

    codes = [ExitCode(comparison.exit_code), _code_of_step(show)]
    if args.output is not None:
        output = args.output
        codes.append(
            _code_of_step(
                lambda: _write_for_user(output, lambda: save_document(comparison, output))
            )
        )
    return most_severe(codes)


def _step_summary_file() -> Path:
    name = os.environ.get("GITHUB_STEP_SUMMARY")
    if not name:
        raise HostEnvironmentError(
            "--github-summary: GITHUB_STEP_SUMMARY is not set",
            hint="GitHub Actions sets it in a job. Elsewhere, write Markdown with --output",
        )
    return Path(name)


def _report(args: argparse.Namespace) -> int:
    """Render a document. It computes nothing again (FR-RPT-004)."""
    from netbench_ci.issues import printable, short_and_printable  # lazy imports: pydantic
    from netbench_ci.report import csv_export, markdown, text
    from netbench_ci.report.content import KINDS, warnings_of
    from netbench_ci.results.io import append_text, check_writable, load_document, write_atomic
    from netbench_ci.results.models import Comparison

    summary = _step_summary_file() if args.github_summary else None
    if args.output is not None:
        check_writable(args.output)
        if _is_one_of(args.output, args.file):
            raise InputError(
                f"--output {printable(str(args.output))} is the file being rendered",
                hint="choose another path, so the input is not overwritten",
            )
    document = cast(
        "Reportable", load_document(args.file, expect=KINDS, source=printable(str(args.file)))
    )
    if args.format == "csv" and isinstance(document, Comparison):
        raise InputError(
            f"{printable(str(args.file))}: a comparison holds no samples, so it has no CSV",
            hint="export the result or baseline it came from, or use --format text or markdown",
        )
    for warning in warnings_of(document, short_and_printable):
        logger.warning("%s", warning)
    verbose = args.verbose > 0
    if args.format == "csv":
        rendered = csv_export.render(cast("Result | BaselineEnvelope", document))
        show = _print_utf8
    else:
        renderer = markdown if args.format == "markdown" else text
        rendered = renderer.render(document, verbose=verbose)
        show = _print_out
    codes = [_code_of_step(lambda: show(rendered))]
    if args.output is not None:
        output = args.output
        data = rendered.encode("utf-8")
        codes.append(
            _code_of_step(lambda: _write_for_user(output, lambda: write_atomic(output, data)))
        )
    if summary is not None:
        summarized = f"\n\n{markdown.render(document, verbose=verbose)}"
        codes.append(_code_of_step(lambda: append_text(summary, summarized)))
    return most_severe(codes)


def _cleanup(args: argparse.Namespace) -> int:
    """List what crashed runs left. Remove it only with ``--yes`` (FR-SAFE-008)."""
    from netbench_ci import stale  # lazy imports: keep the commands that need none of this fast
    from netbench_ci.resources import cleanup_error

    host = stale.Host.of_this_process()
    found = stale.find_stale(host)
    _print_out(stale.render_found(found, removing=args.yes))
    if args.yes:
        stale.check_may_remove(found, host)
        outcomes = stale.remove_stale(found, host)
        _print_out(stale.render_outcomes(outcomes))
        error = cleanup_error(outcomes)
        if error is not None:
            raise error
    if found.unreadable:
        raise HostEnvironmentError(
            "could not check everything:\n  " + "\n  ".join(found.unreadable),
            hint="run it as root to see them: sudo netbench cleanup --stale",
        )
    return ExitCode.OK


if __name__ == "__main__":
    sys.exit(main())
