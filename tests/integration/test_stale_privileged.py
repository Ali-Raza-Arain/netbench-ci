# Covers: FR-SAFE-008
"""``cleanup --stale --yes`` on real resources. Root only: run it in a disposable VM.

sudo -E env NETBENCH_PRIVILEGED_TESTS=1 .venv/bin/pytest -m privileged tests/integration
"""

import subprocess
from pathlib import Path

import pytest

from netbench_ci import cli
from netbench_ci.exit_codes import ExitCode

PIN_DIR = Path("/sys/fs/bpf/netbench-ffffffff")
NETNS = "nbffffffg"
VETH = "nbffffffa"
PEER = "nbffffffb"


def ip(*args: str, check: bool = True) -> None:
    subprocess.run(["ip", *args], check=check, capture_output=True, timeout=30)  # noqa: S603, S607


def remove_all() -> None:
    ip("netns", "delete", NETNS, check=False)
    ip("link", "delete", VETH, check=False)
    if PIN_DIR.exists():
        PIN_DIR.rmdir()


@pytest.mark.privileged
def test_listing_keeps_them_and_yes_removes_them(capsys: pytest.CaptureFixture[str]) -> None:
    remove_all()
    try:
        PIN_DIR.mkdir(mode=0o700)
        ip("netns", "add", NETNS)
        ip("link", "add", VETH, "type", "veth", "peer", "name", PEER)

        assert cli.main(["cleanup", "--stale"]) == ExitCode.OK
        out = capsys.readouterr().out
        assert str(PIN_DIR) in out
        assert NETNS in out
        assert PIN_DIR.is_dir()
        assert Path("/run/netns", NETNS).exists()

        # The peer goes with the first end: its own delete must count as already gone.
        assert cli.main(["cleanup", "--stale", "--yes"]) == ExitCode.OK
        assert not PIN_DIR.exists()
        assert not Path("/run/netns", NETNS).exists()
        assert not Path("/sys/class/net", VETH).exists()
        assert not Path("/sys/class/net", PEER).exists()
        assert f"already gone {PEER}" in capsys.readouterr().out
    finally:
        remove_all()
