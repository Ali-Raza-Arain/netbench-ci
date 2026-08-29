# Covers: ARCHITECTURE § 6 (dependency rules), ADAPTER_SPEC § 1 rule 5
"""Import rules between modules, checked on the source tree."""

import ast
from pathlib import Path

SRC = Path(__file__).parents[2] / "src" / "netbench_ci"


def imports_of(path: Path) -> set[str]:
    """Absolute module names imported by a file (``from x import y`` adds ``x`` and ``x.y``)."""
    names: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module)
            names.update(f"{node.module}.{alias.name}" for alias in node.names)
    return names


def module_files(package: str) -> list[Path]:
    path = SRC.joinpath(*package.split(".")[1:])
    return sorted(path.rglob("*.py")) if path.is_dir() else [path.with_suffix(".py")]


def offenders(package: str, forbidden: tuple[str, ...]) -> list[str]:
    return [
        f"{path.relative_to(SRC)} imports {name}"
        for path in module_files(package)
        for name in sorted(imports_of(path))
        if name.startswith(forbidden)
    ]


def test_nothing_imports_cli_except_main() -> None:
    bad = [
        str(path.relative_to(SRC))
        for path in SRC.rglob("*.py")
        if path.name not in {"cli.py", "__main__.py"}
        and any(n.startswith("netbench_ci.cli") for n in imports_of(path))
    ]
    assert bad == []


def test_doctor_does_not_import_adapters() -> None:
    # adapters reuse the doctor checks, so the reverse import would be a cycle.
    assert offenders("netbench_ci.doctor", ("netbench_ci.adapters",)) == []


def test_adapters_never_import_stats_compare_or_report() -> None:
    forbidden = ("netbench_ci.stats", "netbench_ci.compare", "netbench_ci.report")
    assert offenders("netbench_ci.adapters", forbidden) == []


def test_scenario_imports_only_packets_and_errors() -> None:
    imported = {n for n in imports_of(SRC / "scenario.py") if n.startswith("netbench_ci")}
    allowed = {
        "netbench_ci",
        "netbench_ci.packets",
        "netbench_ci.errors",
        "netbench_ci.errors.InputError",
    }
    assert imported <= allowed


def test_results_models_import_no_other_netbench_module() -> None:
    assert offenders("netbench_ci.results.models", ("netbench_ci",)) == []
