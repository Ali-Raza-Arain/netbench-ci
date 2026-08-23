"""Command-line entry point for ``netbench``."""

import argparse
import logging
import os
import platform
import sys
import tempfile
import traceback
from collections.abc import Callable
from pathlib import Path

from netbench_ci import __version__
from netbench_ci.errors import NetbenchError
from netbench_ci.exit_codes import ExitCode
from netbench_ci.logsetup import LEVELS, configure_logging, use_color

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
    return parser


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


if __name__ == "__main__":
    sys.exit(main())
