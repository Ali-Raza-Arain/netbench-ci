# Covers: FR-SAFE-005, FR-SAFE-006, FR-RUN-010, NFR-REL-002
"""``netbench run`` as a real process, stopped by real signals. No root: the backend is fake."""

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

DRIVER = Path(__file__).parents[1] / "helpers" / "run_driver.py"
SCENARIO = """
schema_version: 1
name: fake-run
backend: fake
packets:
  - name: a
    template: ipv4_udp
run:
  warmup_samples: 1
  samples: 5
metrics: [fake_ns]
"""


def start(tmp_path: Path, *, sample_s: float, cleanup_s: float = 0) -> subprocess.Popen[str]:
    (tmp_path / "scenario.yaml").write_text(SCENARIO, encoding="utf-8")
    env = {
        **os.environ,
        "NB_SAMPLE_SECONDS": str(sample_s),
        "NB_CLEANUP_SECONDS": str(cleanup_s),
    }
    env.pop("CI", None)
    return subprocess.Popen(  # noqa: S603  (our own interpreter and driver)
        [sys.executable, str(DRIVER), "run", "scenario.yaml", "--json"],
        cwd=tmp_path,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )


def wait_for(path: Path, process: subprocess.Popen[str], timeout: float = 30) -> None:
    deadline = time.monotonic() + timeout
    while not path.exists():
        assert process.poll() is None, process.communicate()
        assert time.monotonic() < deadline, f"{path.name} never appeared"
        time.sleep(0.01)


def saved_result(tmp_path: Path) -> dict[str, object]:
    (path,) = (tmp_path / ".netbench" / "results").glob("*.json")
    document: dict[str, object] = json.loads(path.read_text(encoding="utf-8"))
    return document


@pytest.mark.parametrize("signum", [signal.SIGINT, signal.SIGTERM])
def test_one_signal_stops_the_run_cleans_up_and_saves_the_result(
    tmp_path: Path, signum: int
) -> None:
    process = start(tmp_path, sample_s=30)
    wait_for(tmp_path / "measuring", process)

    process.send_signal(signum)
    out, err = process.communicate(timeout=30)

    assert process.returncode == 130, err
    name = signal.Signals(signum).name
    assert f"error: {name} received during warm-up" in err
    assert json.loads(out) == saved_result(tmp_path)
    assert saved_result(tmp_path)["run"]["status"] == "interrupted"  # type: ignore[index]
    assert (tmp_path / "cleaned").exists()
    assert "Traceback" not in err


def test_three_signals_abort_a_blocked_cleanup_exit_6_and_still_save_the_result(
    tmp_path: Path,
) -> None:
    process = start(tmp_path, sample_s=30, cleanup_s=60)
    wait_for(tmp_path / "measuring", process)

    started = time.monotonic()
    for _ in range(3):
        process.send_signal(signal.SIGINT)
        time.sleep(0.3)
    out, err = process.communicate(timeout=30)

    assert time.monotonic() - started < 15
    assert process.returncode == 6, err  # CLI_SPEC § Exit codes: an aborted cleanup is always 6
    result = saved_result(tmp_path)
    assert json.loads(out) == result
    assert result["cleanup"]["status"] == "failed"  # type: ignore[index]
    assert not (tmp_path / "cleaned").exists()
    assert "sudo rm -rf /sys/fs/bpf/netbench-" in err  # the command to finish it by hand
    assert "Traceback" not in err


def test_a_run_left_alone_finishes_with_exit_0(tmp_path: Path) -> None:
    process = start(tmp_path, sample_s=0)

    out, err = process.communicate(timeout=60)

    assert process.returncode == 0, err
    assert json.loads(out)["run"]["status"] == "success"
    assert (tmp_path / "cleaned").exists()
