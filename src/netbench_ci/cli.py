"""Command-line entry point for ``netbench``."""

import argparse
import platform
import shutil
import sys


def main() -> None:
    """Parse the command line and run the requested command."""
    parser = argparse.ArgumentParser(
        prog="netbench",
        description="XDP/eBPF performance regression testing for Linux",
    )
    parser.add_argument(
        "--version",
        action="version",
        version="netbench-ci 0.1.0",
    )
    parser.add_argument(
        "command",
        nargs="?",
        choices=["doctor"],
        default="doctor",
    )
    args = parser.parse_args()

    if args.command == "doctor":
        print(f"Platform: {platform.system()} {platform.release()}")
        print(f"Python: {platform.python_version()}")

        if platform.system() != "Linux":
            print("Warning: XDP benchmarking requires Linux.")
            sys.exit(1)

        for tool in ["clang", "ip", "bpftool"]:
            print(f"{tool}: {shutil.which(tool) or 'not found'}")


if __name__ == "__main__":
    main()
