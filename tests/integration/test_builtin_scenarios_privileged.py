# Covers: FR-CFG-010, FR-RUN-009, FR-SAFE-005, NFR-REL-002
"""The shipped scenarios on a real kernel, through ``netbench run``: the M2 exit checks (T2.10).

Root only: use a VM.

make -C bpf
sudo -E env NETBENCH_PRIVILEGED_TESTS=1 .venv/bin/pytest -m privileged tests/integration

``builtin:`` runs against a ``_builtin`` tree laid out like the wheel (SCENARIO_SPEC § 6), with
the objects built from this checkout. "Two consecutive runs have CV ≤ 5%" depends on the host, so
it is checked by hand (T2.10), not here.
"""

import json
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import jsonschema
import pytest

from netbench_ci import cli, scenario
from netbench_ci.exit_codes import ExitCode

REPO = Path(__file__).parents[2]
BUILD = REPO / "bpf" / "build"
BPFFS = Path("/sys/fs/bpf")
NAMES = sorted(path.stem for path in (REPO / "scenarios").glob("micro-*.yaml"))
LAB = sorted(path.stem for path in (REPO / "scenarios").glob("lab-*.yaml"))
SHORT = ["--warmup", "1", "--samples", "3", "--repeat", "100000"]

pytestmark = [
    pytest.mark.privileged,
    pytest.mark.skipif(not BUILD.is_dir(), reason="build the sample programs first: make -C bpf"),
]


def ours() -> list[str]:
    return sorted(entry.name for entry in BPFFS.iterdir() if entry.name.startswith("netbench-"))


def loaded_xdp_programs() -> list[str]:
    done = subprocess.run(
        ["bpftool", "-j", "prog", "show"],  # noqa: S607
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )
    return [p.get("name") for p in json.loads(done.stdout) if p.get("type") == "xdp"]


def packaged(tmp_path: Path) -> Path:
    """The wheel's ``_builtin`` layout: the shipped scenarios and the objects built here."""
    root = tmp_path / "_builtin"
    shutil.copytree(REPO / "scenarios", root / "scenarios")
    shutil.copytree(BUILD, root / "bpf" / "build")
    return root


@pytest.fixture
def root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    built = packaged(tmp_path)
    monkeypatch.setattr(scenario, "packaged_builtin_root", lambda: built)
    return built


def run(tmp_path: Path, name: str) -> tuple[int, dict[str, object], str]:
    """``netbench run builtin:<name>``: the exit code, the saved result and its text."""
    output = tmp_path / f"{name}.json"
    argv = ["run", f"builtin:{name}", *SHORT, "--workdir", str(tmp_path / "work")]
    code = cli.main([*argv, "--output", str(output)])
    text = output.read_text(encoding="utf-8")
    return code, json.loads(text), text


@pytest.mark.parametrize("name", NAMES)
def test_a_shipped_scenario_gives_a_schema_valid_result(
    tmp_path: Path, root: Path, name: str, capsys: pytest.CaptureFixture[str]
) -> None:
    before = ours()

    code, document, text = run(tmp_path, name)

    assert code == ExitCode.OK, document["run"]
    capsys.readouterr()  # the run's own text; the schema comes next
    assert cli.main(["schema", "result"]) == 0
    jsonschema.Draft202012Validator(json.loads(capsys.readouterr().out)).validate(document)
    assert document["scenario"]["file"] == f"builtin:{name}"  # type: ignore[index]
    program = document["program"]
    assert program["object_path"] == f"bpf/build/{program['name']}.bpf.o"  # type: ignore[index]
    assert str(root) not in text
    for case in document["cases"]:  # type: ignore[attr-defined]
        assert [check["status"] for check in case["checks"]] == ["pass"]
        (cost,) = (m for m in case["metrics"] if m["name"] == "prog_ns_per_packet")
        assert cost["status"] == "available"
        assert all(value > 0 for value in cost["values"])
    assert document["cleanup"]["status"] == "ok"  # type: ignore[index]
    assert ours() == before


def test_a_wrong_expected_action_is_exit_4(tmp_path: Path, root: Path) -> None:
    # xdp_pass passes every packet; this copy expects the first one to be dropped.
    text = (root / "scenarios/micro-xdp-pass.yaml").read_text(encoding="utf-8")
    wrong = text.replace("name: micro-xdp-pass", "name: wrong-action").replace(
        "expect_action: XDP_PASS", "expect_action: XDP_DROP", 1
    )
    (root / "scenarios/wrong-action.yaml").write_text(wrong, encoding="utf-8")
    before = ours()

    code, document, _ = run(tmp_path, "wrong-action")

    assert code == ExitCode.BACKEND_FAILURE
    statuses = {case["name"]: case["checks"][0]["status"] for case in document["cases"]}  # type: ignore[attr-defined]
    assert statuses == {"udp-64": "fail", "udp-1500": "pass"}
    assert ours() == before


def test_sigint_mid_run_is_exit_130_and_leaves_nothing(tmp_path: Path) -> None:
    root = packaged(tmp_path)
    before = ours()
    env = {key: value for key, value in os.environ.items() if key != "CI"}
    # Samples of several seconds each, so the signal lands while a program is loaded.
    process = subprocess.Popen(  # noqa: S603  (our own interpreter and module)
        [
            sys.executable,
            "-m",
            "netbench_ci",
            "run",
            str(root / "scenarios/micro-xdp-parse-drop.yaml"),
            "--samples",
            "50",
            "--repeat",
            "50000000",
            "--workdir",
            str(tmp_path / "work"),
        ],
        cwd=tmp_path,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    deadline = time.monotonic() + 60
    while ours() == before:
        assert process.poll() is None, process.communicate()
        assert time.monotonic() < deadline, "the run never pinned its program"
        time.sleep(0.05)
    time.sleep(1)  # inside a sample

    process.send_signal(signal.SIGINT)
    _, err = process.communicate(timeout=120)

    assert process.returncode == ExitCode.INTERRUPTED, err
    assert "SIGINT received" in err
    assert ours() == before
    assert "xdp_parse_drop" not in loaded_xdp_programs()
    (saved,) = (tmp_path / "work" / "results").glob("*.json")
    assert json.loads(saved.read_text(encoding="utf-8"))["run"]["status"] == "interrupted"


@pytest.mark.skipif(
    not {1, 2} <= os.sched_getaffinity(0), reason="the built-in lab scenarios use CPUs 1 and 2"
)
@pytest.mark.parametrize("name", LAB)
def test_a_lab_scenario_runs_as_shipped(tmp_path: Path, root: Path, name: str) -> None:
    output = tmp_path / "result.json"
    argv = ["run", f"builtin:{name}", "--samples", "2", "--loads", "1", "--allow-sysctl", "--yes"]

    code = cli.main([*argv, "--workdir", str(tmp_path / "work"), "--output", str(output)])

    document = json.loads(output.read_text(encoding="utf-8"))
    assert code == ExitCode.OK, document["run"]
    assert document["scenario"]["file"] == f"builtin:{name}"
    (case,) = document["cases"]
    gating = {m["name"]: m["status"] for m in case["metrics"] if m["direction"] != "informational"}
    assert gating == dict.fromkeys(document["scenario"]["normalized"]["metrics"], "available")
    assert document["cleanup"]["status"] == "ok"
