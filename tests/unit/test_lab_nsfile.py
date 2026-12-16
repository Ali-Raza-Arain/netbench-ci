# Covers: FR-LAB-001, NFR-SEC-006
"""The in-namespace file helper accepts only the lab's own files (ADR-0013, T5.1)."""

from pathlib import Path

import pytest

from netbench_ci.lab import nsfile


@pytest.mark.parametrize(
    "path",
    [
        "/sys/class/net/nb0a1b2cb/threaded",
        "/sys/class/net/nb0a1b2ca/threaded",
        "/proc/net/pktgen/pgctrl",
        "/proc/net/pktgen/kpktgend_3",
        "/proc/net/pktgen/nb0a1b2ca",
    ],
)
def test_lab_files_are_allowed(path: str) -> None:
    assert nsfile.allowed(path)


@pytest.mark.parametrize(
    "path",
    [
        "/sys/class/net/eth0/threaded",
        "/sys/class/net/nb0a1b2cb/mtu",
        "/sys/class/net/nb0a1b2cb/../eth0/threaded",
        "/sys/class/net/nb0a1b2cbX/threaded",
        "/sys/class/net/NB0A1B2CB/threaded",
        "/proc/net/pktgen/eth0",
        "/proc/sys/kernel/bpf_stats_enabled",
        "/etc/passwd",
        "sys/class/net/nb0a1b2cb/threaded",
        "/sys/class/net/nb0a1b2cb/threaded\n",
    ],
)
def test_other_files_are_refused(path: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert not nsfile.allowed(path)
    assert nsfile.main(["write", path, "1"]) == 2
    assert nsfile.main(["read", path]) == 2
    assert "not allowed" in capsys.readouterr().err


@pytest.mark.parametrize("value", ["", "1\nstart", "x" * 201, "café", "1\x1b[2J"])
def test_values_are_one_printable_line(value: str) -> None:
    assert nsfile.main(["write", "/proc/net/pktgen/pgctrl", value]) == 2


@pytest.mark.parametrize("argv", [[], ["write"], ["write", "/proc/net/pktgen/pgctrl"], ["rm", "x"]])
def test_bad_commands_print_usage(argv: list[str], capsys: pytest.CaptureFixture[str]) -> None:
    assert nsfile.main(argv) == 2
    assert "usage" in capsys.readouterr().err


def test_write_ends_with_a_newline_and_read_returns_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    target = tmp_path / "pgctrl"
    real_path = nsfile.Path
    monkeypatch.setattr(nsfile, "Path", lambda path: real_path(target))

    assert nsfile.main(["write", "/proc/net/pktgen/pgctrl", "start"]) == 0
    # pgctrl drops the last byte as a newline: "start" alone would arrive as "star" (ADR-0013).
    assert target.read_bytes() == b"start\n"
    assert nsfile.main(["read", "/proc/net/pktgen/pgctrl"]) == 0
    assert capsys.readouterr().out == "start\n"


def test_a_kernel_refusal_is_exit_1(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    real_path = nsfile.Path
    monkeypatch.setattr(nsfile, "Path", lambda path: real_path(tmp_path / "missing" / "file"))

    assert nsfile.main(["write", "/sys/class/net/nb0a1b2cb/threaded", "1"]) == 1
    assert nsfile.main(["read", "/sys/class/net/nb0a1b2cb/threaded"]) == 1
    assert "No such file or directory" in capsys.readouterr().err
