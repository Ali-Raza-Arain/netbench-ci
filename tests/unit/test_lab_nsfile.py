# Covers: FR-LAB-001, NFR-SEC-006
"""The in-namespace file helper accepts only the lab's own files (ADR-0013, T5.1)."""

import threading
import time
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


# --- several values, and traffic (T5.3) ---------------------------------------------------


def test_each_value_is_its_own_write_and_the_first_refusal_stops(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    written: list[str] = []

    def put(_: str, value: str) -> None:
        if value == "bogus 1":
            raise OSError(22, "Invalid argument")
        written.append(value)

    monkeypatch.setattr(nsfile, "_put", put)
    device = "/proc/net/pktgen/nb0a1b2ca"

    assert nsfile.main(["write", device, "count 0", "bogus 1", "delay 0"]) == 1
    assert written == ["count 0"]
    assert "'bogus 1'" in capsys.readouterr().err


class FakePgctrl:
    """``start`` blocks until ``stop``, as pktgen's does."""

    def __init__(self, *, refuse: bool = False, deaf: bool = False) -> None:
        self.stopped = threading.Event()
        self.writes: list[str] = []
        self.refuse, self.deaf = refuse, deaf

    def put(self, path: str, value: str) -> None:
        assert path == "/proc/net/pktgen/pgctrl"
        self.writes.append(value)
        if value == "start":
            if self.refuse:
                raise OSError(1, "Operation not permitted")
            self.stopped.wait(5)
        elif not self.deaf:
            self.stopped.set()


def test_traffic_starts_pktgen_and_stops_it_after_the_time(monkeypatch: pytest.MonkeyPatch) -> None:
    pgctrl = FakePgctrl()
    monkeypatch.setattr(nsfile, "_put", pgctrl.put)
    began = time.monotonic()

    assert nsfile.main(["traffic", "0.2"]) == 0

    assert time.monotonic() - began >= 0.2
    assert pgctrl.writes == ["start", "stop"]


def test_traffic_that_cannot_start_or_stop_is_exit_1(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(nsfile, "_put", FakePgctrl(refuse=True).put)
    assert nsfile.main(["traffic", "0.1"]) == 1
    assert "cannot start pktgen: Operation not permitted" in capsys.readouterr().err

    deaf = FakePgctrl(deaf=True)
    monkeypatch.setattr(nsfile, "_put", deaf.put)
    monkeypatch.setattr(nsfile, "STOP_WAIT_S", 0.05)
    assert nsfile.main(["traffic", "0.01"]) == 1
    assert "did not stop" in capsys.readouterr().err
    deaf.stopped.set()


@pytest.mark.parametrize("seconds", ["0", "-1", "3601", "1e3", "nan", "inf", "", "1;ls"])
def test_a_bad_time_is_refused(seconds: str) -> None:
    assert nsfile.main(["traffic", seconds]) == 2
