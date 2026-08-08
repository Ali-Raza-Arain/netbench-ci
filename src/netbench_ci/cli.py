"""Command-line entry point for ``netbench``."""

import argparse
import platform
import shutil
import sys
from collections.abc import Callable

from netbench_ci import __version__

Handler = Callable[[argparse.Namespace], int]

MAIN_EPILOG = """\
examples:
  netbench doctor
  netbench --version
"""

DOCTOR_EPILOG = """\
example:
  netbench doctor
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
    commands = parser.add_subparsers(dest="command", title="commands", metavar="COMMAND")

    doctor = commands.add_parser(
        "doctor",
        help="basic environment check (read-only)",
        description="Show the platform, the Python version and whether clang, ip and bpftool "
        "are on PATH.",
        epilog=DOCTOR_EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    doctor.set_defaults(handler=_doctor)
    return parser


def main(argv: list[str] | None = None) -> int:
    """Run ``netbench`` with ``argv`` (default: ``sys.argv[1:]``) and return the exit code."""
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        # argparse exits by itself: 0 after --help or --version, 2 on a usage error.
        return exc.code if isinstance(exc.code, int) else 2

    if args.command is None:
        # Help goes to stderr: this is a usage error, and stdout is reserved for results.
        parser.print_help(sys.stderr)
        return 2

    handler: Handler = args.handler
    return handler(args)


def _doctor(args: argparse.Namespace) -> int:
    """Print the v0.1.0 environment check. T1.1 replaces it with the structured doctor."""
    print(f"Platform: {platform.system()} {platform.release()}")
    print(f"Python: {platform.python_version()}")

    if platform.system() != "Linux":
        print("Warning: XDP benchmarking requires Linux.")
        return 1

    for tool in ["clang", "ip", "bpftool"]:
        print(f"{tool}: {shutil.which(tool) or 'not found'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
