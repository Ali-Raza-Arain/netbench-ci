"""Wheel build hook: ship the built-in scenarios and BPF objects, or fail (ADR-0009).

A wheel gets ``scenarios/`` as ``netbench_ci/_builtin/scenarios/`` and ``bpf/build/`` as
``netbench_ci/_builtin/bpf/build/``. Every ``bpf/*.bpf.c`` must have its object, an ELF file at
least as new as its sources, or the build stops: a wheel never ships without them. Build them
first with ``make -C bpf``.

An editable install (``pip install -e``) gets nothing here: it runs from the checkout, and
``builtin:`` reads the checkout itself (SCENARIO_SPEC § 6).
"""

from pathlib import Path
from typing import Any

from hatchling.builders.hooks.plugin.interface import BuildHookInterface

ELF_MAGIC = b"\x7fELF"
BUILTIN = "netbench_ci/_builtin"


def missing_objects(root: Path) -> list[str]:
    """What is wrong with ``bpf/build`` and ``scenarios`` under ``root``, one line each."""
    problems = []
    sources = sorted((root / "bpf").glob("*.bpf.c"))
    if not sources:
        problems.append("no bpf/*.bpf.c sources")
    headers = list((root / "bpf").glob("*.h"))
    for source in sources:
        built = root / "bpf" / "build" / f"{source.name[: -len('.c')]}.o"
        if not built.is_file():
            problems.append(f"{built.relative_to(root)} is missing")
            continue
        with built.open("rb") as file:
            if file.read(4) != ELF_MAGIC:
                problems.append(f"{built.relative_to(root)} is not an ELF object")
                continue
        newest = max(path.stat().st_mtime for path in [source, *headers])
        if built.stat().st_mtime < newest:
            problems.append(f"{built.relative_to(root)} is older than its sources")
    if not list((root / "scenarios").glob("*.yaml")):
        problems.append("no scenarios/*.yaml")
    return problems


class CustomBuildHook(BuildHookInterface):  # type: ignore[misc]  # hatchling has no type hints here
    """Adds ``_builtin/`` to a standard wheel after checking it is complete."""

    def initialize(self, version: str, build_data: dict[str, Any]) -> None:
        """Called by hatchling before it builds the wheel."""
        if version == "editable":
            return
        root = Path(self.root)
        problems = missing_objects(root)
        if problems:
            raise RuntimeError(
                "the wheel needs the built-in data (ADR-0009): "
                + "; ".join(problems)
                + ". Build the objects first: make -C bpf"
            )
        build_data["force_include"][str(root / "scenarios")] = f"{BUILTIN}/scenarios"
        build_data["force_include"][str(root / "bpf" / "build")] = f"{BUILTIN}/bpf/build"
