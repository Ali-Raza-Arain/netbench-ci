# Covers: NFR-SEC-005 (test seam: the fake validates commands exactly like the real runner)
"""FakeRunner replays canned results, records calls and fails loudly on unknown commands."""

from pathlib import Path

import pytest
from helpers.fake_runner import Call, FakeRunner


def test_returns_the_canned_result_and_records_the_call(tmp_path: Path) -> None:
    fake = FakeRunner()
    fake.add(["bpftool", "-j", "version"], stdout='{"version": "7.4.0"}\n')

    result = fake.run(["bpftool", "-j", "version"], timeout=5, cwd=tmp_path)

    assert result.args == ("bpftool", "-j", "version")
    assert result.returncode == 0
    assert result.stdout == '{"version": "7.4.0"}\n'
    assert result.timed_out is False
    assert fake.calls == [Call(args=("bpftool", "-j", "version"), timeout=5, cwd=tmp_path)]


def test_the_longest_matching_prefix_wins() -> None:
    fake = FakeRunner()
    fake.add(["bpftool"], returncode=1, stderr="generic failure\n")
    fake.add(["bpftool", "-j", "version"], stdout="specific\n")

    assert fake.run(["bpftool", "-j", "version"], timeout=1).stdout == "specific\n"
    assert fake.run(["bpftool", "prog", "show"], timeout=1).returncode == 1


def test_a_canned_timeout_looks_like_a_real_one() -> None:
    fake = FakeRunner()
    fake.add_timeout(["sleep"], stdout="partial")

    result = fake.run(["sleep", "5"], timeout=0.1)

    assert result.timed_out is True
    assert result.returncode is None
    assert result.stdout == "partial"


def test_an_unknown_command_fails_loudly() -> None:
    with pytest.raises(LookupError, match="no canned result"):
        FakeRunner().run(["ip", "link", "show"], timeout=1)


def test_invalid_commands_are_rejected_and_not_recorded() -> None:
    fake = FakeRunner()
    fake.add(["ip"])

    with pytest.raises(TypeError):
        fake.run("ip link", timeout=1)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        fake.run(["ip"], timeout=0)

    assert fake.calls == []
