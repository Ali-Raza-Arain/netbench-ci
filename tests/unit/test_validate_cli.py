# Covers: FR-CFG-006, FR-CLI-002
"""``netbench validate``: exit 0/2, text and JSON output, and no side effects."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from netbench_ci import cli
from netbench_ci.adapters.bpf_test_run import BpfTestRunAdapter
from netbench_ci.scenario import load_scenario

FIXTURES = Path(__file__).parents[1] / "fixtures" / "scenarios"
VALID = FIXTURES / "valid/micro-parse-drop.yaml"
INVALID = FIXTURES / "invalid/many-errors.yaml"


@pytest.fixture
def no_side_effects(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Run in an empty directory where starting any process fails the test."""

    def forbidden(*args: object, **kwargs: object) -> None:
        raise AssertionError("validate must not start a process")

    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.chdir(tmp_path)
    return tmp_path


def test_valid_scenario_prints_a_summary_and_both_hashes(
    no_side_effects: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["validate", str(VALID)]) == 0

    out, err = capsys.readouterr()
    loaded = load_scenario(VALID, backends={"bpf_test_run": BpfTestRunAdapter.info})
    lines = out.splitlines()
    assert lines[0] == f"{VALID}: valid"
    assert "  name:      micro-xdp-parse-drop" in lines
    assert "  backend:   bpf_test_run" in lines
    assert "  program:   xdp_parse_drop (xdp) in ../objects/xdp_dummy.bpf.o" in lines
    packets = (
        "udp-64 (64 B, XDP_DROP), udp-1500 (1500 B, XDP_DROP), udp-other-port (64 B, XDP_PASS)"
    )
    assert f"  packets:   {packets}" in lines
    assert "  run:       3 warm-up + 10 samples, repeat 1000000, order round_robin, cpu 2" in lines
    assert "  metrics:   prog_ns_per_packet" in lines
    assert f"  config_sha256:        {loaded.config_sha256}" in lines
    assert f"  comparability_sha256: {loaded.comparability_sha256}" in lines
    assert err == ""
    assert list(no_side_effects.iterdir()) == []


def test_invalid_scenario_lists_every_error_on_stderr_and_exits_2(
    no_side_effects: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["validate", str(INVALID)]) == 2

    out, err = capsys.readouterr()
    assert out == ""
    assert err.startswith(f"error: {INVALID}: 4 errors\n")
    assert "  run.samples: 0 is less than the minimum of 1\n" in err
    assert list(no_side_effects.iterdir()) == []


def test_json_for_a_valid_scenario(
    no_side_effects: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["validate", str(VALID), "--json", "-vv"]) == 0

    out, _ = capsys.readouterr()
    document = json.loads(out)
    loaded = load_scenario(VALID, backends={"bpf_test_run": BpfTestRunAdapter.info})
    assert list(document) == [
        "kind",
        "schema_version",
        "file",
        "valid",
        "config_sha256",
        "comparability_sha256",
        "normalized",
        "warnings",
        "errors",
    ]
    assert document["kind"] == "netbench.validation"
    assert document["schema_version"] == "1.0"
    assert document["file"] == str(VALID)
    assert document["valid"] is True
    assert document["config_sha256"] == loaded.config_sha256
    assert document["normalized"] == loaded.normalized.model_dump(mode="json")
    assert document["errors"] == []


def test_json_for_an_invalid_scenario_carries_the_errors(
    no_side_effects: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["validate", str(INVALID), "--json"]) == 2

    out, err = capsys.readouterr()
    document = json.loads(out)
    assert document["valid"] is False
    assert document["normalized"] is None
    assert document["config_sha256"] is None
    assert [e["path"] for e in document["errors"]] == [
        "colour",
        "packets[0].template",
        "run.repeats",
        "run.samples",
    ]
    assert document["errors"][3] == {
        "path": "run.samples",
        "problem": "0 is less than the minimum of 1",
        "hint": "use at least 5 samples if you want regression verdicts (noise.min_samples)",
    }
    assert err == ""


def test_warnings_go_to_stderr(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = Path(shutil.copytree(FIXTURES, tmp_path / "scenarios"))
    path = root / "valid/minimal.yaml"
    path.write_text(path.read_text() + "run:\n  samples: 3\n")

    assert cli.main(["validate", str(path)]) == 0

    out, err = capsys.readouterr()
    assert f"{path}: valid" in out
    assert "warning: run.samples is 3, below noise.min_samples (5)" in err


def test_builtin_names_are_not_available_yet(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["validate", "builtin:micro-xdp-pass"]) == 2
    err = capsys.readouterr().err
    assert "built-in scenarios are not available yet" in err


def test_missing_file(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["validate", str(tmp_path / "nope.yaml")]) == 2
    assert "cannot read" in capsys.readouterr().err
