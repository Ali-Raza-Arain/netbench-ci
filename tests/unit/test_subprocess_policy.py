# Covers: NFR-SEC-005
"""Only ``procs.py`` may start processes (ARCHITECTURE § 6)."""

import ast
from pathlib import Path

SRC = Path(__file__).parents[2] / "src" / "netbench_ci"
PROCS = SRC / "procs.py"
FORBIDDEN_OS_PREFIXES = ("system", "popen", "spawn", "exec", "posix_spawn", "fork")


def modules() -> list[tuple[Path, ast.Module]]:
    paths = sorted(SRC.rglob("*.py"))
    assert PROCS in paths
    return [(path, ast.parse(path.read_text(encoding="utf-8"))) for path in paths]


def imported_names(node: ast.AST) -> list[str]:
    if isinstance(node, ast.Import):
        return [alias.name for alias in node.names]
    if isinstance(node, ast.ImportFrom) and node.module:
        return [node.module]
    return []


def test_only_procs_imports_subprocess() -> None:
    offenders = [
        f"{path.relative_to(SRC)}:{node.lineno}"
        for path, tree in modules()
        if path != PROCS
        for node in ast.walk(tree)
        if any(name.split(".")[0] == "subprocess" for name in imported_names(node))
    ]
    assert offenders == []


def test_no_os_level_process_functions_anywhere() -> None:
    offenders = []
    for path, tree in modules():
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Attribute)
                and isinstance(node.value, ast.Name)
                and node.value.id == "os"
                and node.attr.startswith(FORBIDDEN_OS_PREFIXES)
            ) or (
                isinstance(node, ast.ImportFrom)
                and node.module == "os"
                and any(alias.name.startswith(FORBIDDEN_OS_PREFIXES) for alias in node.names)
            ):
                offenders.append(f"{path.relative_to(SRC)}:{node.lineno}")
    assert offenders == []
