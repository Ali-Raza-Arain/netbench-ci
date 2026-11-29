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


def internal_modules(path: Path) -> set[str]:
    """The ``netbench_ci`` modules a file imports (``from x import y`` adds ``x``)."""
    names: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.ImportFrom) and node.module == "netbench_ci":
            names.update(f"netbench_ci.{alias.name}" for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and (node.module or "").startswith("netbench_ci."):
            names.add(str(node.module))
    return names


def test_report_computes_nothing_again() -> None:
    # T4.1: rendering only. The document holds every number a report shows.
    allowed = {"netbench_ci.results.models", "netbench_ci.issues", "netbench_ci.report.content"}
    for path in module_files("netbench_ci.report"):
        assert internal_modules(path) <= allowed


def test_scenario_imports_only_packets_issues_and_errors() -> None:
    allowed = {"netbench_ci.packets", "netbench_ci.issues", "netbench_ci.errors"}
    assert internal_modules(SRC / "scenario.py") <= allowed


def test_resources_stays_a_light_leaf() -> None:
    # Adapters and the runner rely on it during shutdown; it must not pull in pydantic or procs.
    path = SRC / "resources.py"
    assert internal_modules(path) <= {"netbench_ci.errors", "netbench_ci.exit_codes"}
    assert not {name.split(".")[0] for name in imports_of(path)} & {"pydantic", "subprocess"}


def test_safety_cannot_start_a_process_or_call_sudo() -> None:
    path = SRC / "safety.py"
    assert "netbench_ci.procs" not in internal_modules(path)
    assert "subprocess" not in {name.split(".")[0] for name in imports_of(path)}


def test_stats_is_pure() -> None:
    # ARCHITECTURE § 4 and § 6: pure functions, standard library only (ADR-0007), no I/O.
    path = SRC / "stats.py"
    assert internal_modules(path) == set()
    assert not {name.split(".")[0] for name in imports_of(path)} & {
        "pydantic", "numpy", "scipy", "subprocess", "os", "pathlib", "logging", "sys",
    }  # fmt: skip


def test_baselines_cannot_start_a_process() -> None:
    path = SRC / "baselines.py"
    assert "netbench_ci.procs" not in internal_modules(path)
    assert "subprocess" not in {name.split(".")[0] for name in imports_of(path)}


def test_workspace_imports_only_errors() -> None:
    assert internal_modules(SRC / "workspace.py") <= {"netbench_ci.errors"}


def test_issues_imports_only_errors() -> None:
    assert internal_modules(SRC / "issues.py") <= {"netbench_ci.errors"}


def test_results_io_imports_only_models_issues_and_errors() -> None:
    assert internal_modules(SRC / "results" / "io.py") <= {
        "netbench_ci.results.models",
        "netbench_ci.issues",
        "netbench_ci.errors",
    }


def test_results_models_import_no_other_netbench_module() -> None:
    assert offenders("netbench_ci.results.models", ("netbench_ci",)) == []
