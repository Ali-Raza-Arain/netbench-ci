# Covers: FR-CLI-001, FR-CLI-003, FR-CLI-004
"""CLI skeleton: version, entry points, help, bare command and the v0.1.0 ``doctor``."""

import argparse
import importlib
import importlib.metadata
import runpy
import sys
import tomllib
from pathlib import Path

import pytest

import netbench_ci
from netbench_ci import cli

PYPROJECT = Path(__file__).parents[2] / "pyproject.toml"


def pyproject_version() -> str:
    with PYPROJECT.open("rb") as f:
        version: str = tomllib.load(f)["project"]["version"]
    return version


def subcommands() -> list[str]:
    parser = cli.build_parser()
    actions = [a for a in parser._actions if isinstance(a, argparse._SubParsersAction)]
    return sorted(actions[0].choices)


def test_version_prints_name_and_pyproject_version(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["--version"]) == 0
    assert capsys.readouterr().out == f"netbench-ci {pyproject_version()}\n"


def test_package_version_comes_from_installed_metadata() -> None:
    assert netbench_ci.__version__ == importlib.metadata.version("netbench-ci")


def test_version_falls_back_when_metadata_is_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    def missing(name: str) -> str:
        raise importlib.metadata.PackageNotFoundError(name)

    monkeypatch.setattr(importlib.metadata, "version", missing)
    try:
        assert importlib.reload(netbench_ci).__version__ == "0+unknown"
    finally:
        monkeypatch.undo()
        importlib.reload(netbench_ci)


def test_bare_command_prints_help_to_stderr_and_returns_2(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert cli.main([]) == 2
    out, err = capsys.readouterr()
    assert out == ""
    assert "usage: netbench" in err
    assert "doctor" in err


@pytest.mark.parametrize("argv", [["--no-such-option"], ["no-such-command"]])
def test_usage_errors_return_2(argv: list[str], capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(argv) == 2
    assert "usage: netbench" in capsys.readouterr().err


def test_doctor_is_a_subcommand() -> None:
    assert "doctor" in subcommands()


@pytest.mark.parametrize("argv", [["--help"], *([name, "--help"] for name in subcommands())])
def test_every_help_returns_0_and_shows_an_example(
    argv: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(argv) == 0
    out = capsys.readouterr().out
    assert out.startswith("usage: netbench")
    assert "example" in out.lower()


def test_doctor_reports_tools_and_returns_0_on_linux(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("platform.system", lambda: "Linux")
    monkeypatch.setattr("shutil.which", lambda tool: "/fake/bin/ip" if tool == "ip" else None)

    assert cli.main(["doctor"]) == 0

    out = capsys.readouterr().out
    assert "Platform: Linux" in out
    assert "ip: /fake/bin/ip" in out
    assert "bpftool: not found" in out
    assert "clang: not found" in out


def test_doctor_on_non_linux_keeps_the_v0_1_0_exit_code(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("platform.system", lambda: "Darwin")

    # v0.1.0 behavior. T1.1 changes this to 3 (unsupported environment).
    assert cli.main(["doctor"]) == 1
    assert "requires Linux" in capsys.readouterr().out


def test_python_dash_m_behaves_like_netbench(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(sys, "argv", ["netbench", "--version"])

    with pytest.raises(SystemExit) as exc:
        runpy.run_module("netbench_ci", run_name="__main__")

    assert exc.value.code == 0
    assert capsys.readouterr().out == f"netbench-ci {pyproject_version()}\n"


def test_console_script_runs_cli_main() -> None:
    (entry_point,) = importlib.metadata.entry_points(group="console_scripts", name="netbench")
    assert entry_point.load() is cli.main
