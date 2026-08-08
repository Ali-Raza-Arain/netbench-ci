# Covers: FR-CLI-001
"""Smoke test: the package imports and the published v0.1.0 CLI still answers ``--version``."""

import pytest

from netbench_ci import cli


def test_version_flag_prints_name_and_version(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("sys.argv", ["netbench", "--version"])

    with pytest.raises(SystemExit) as exc:
        cli.main()

    assert exc.value.code == 0
    assert capsys.readouterr().out.strip() == "netbench-ci 0.1.0"
