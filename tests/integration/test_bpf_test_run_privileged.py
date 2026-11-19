# Covers: FR-EXT-001, FR-EXT-004, FR-RUN-007, FR-RUN-009, FR-SAFE-004, FR-SAFE-005, ADAPTER_SPEC § 3
"""The ``bpf_test_run`` adapter on a real kernel, through the run engine. Root only: use a VM.

make -C bpf
sudo -E env NETBENCH_PRIVILEGED_TESTS=1 .venv/bin/pytest -m privileged tests/integration
"""

import json
import subprocess
from pathlib import Path

import pytest

from netbench_ci.adapters.bpf_test_run import BpfTestRunAdapter
from netbench_ci.exit_codes import ExitCode
from netbench_ci.runner import RunOptions, execute, prepare
from netbench_ci.scenario import load_scenario

BUILD = Path(__file__).parents[2] / "bpf" / "build"
BPFFS = Path("/sys/fs/bpf")

pytestmark = [
    pytest.mark.privileged,
    pytest.mark.skipif(not BUILD.is_dir(), reason="build the sample programs first: make -C bpf"),
]


def scenario_file(tmp_path: Path, program: str, *, name: str | None = None) -> Path:
    path = tmp_path / "scenario.yaml"
    path.write_text(
        f"""schema_version: 1
name: privileged-{program.replace("_", "-")}
backend: bpf_test_run
program:
  object: {BUILD / f"{program}.bpf.o"}
  name: {name or program}
packets:
  - name: v4-udp-9
    template: ipv4_udp
    fields: {{dst_port: 9}}
    expect_action: XDP_DROP
  - name: v4-udp-53
    template: ipv4_udp
    fields: {{dst_port: 53}}
    expect_action: XDP_PASS
  - name: v6-udp-9
    template: ipv6_udp
    size: 1500
    fields: {{dst_port: 9}}
    expect_action: XDP_DROP
run:
  warmup_samples: 1
  samples: 3
  repeat: 100000
""",
        encoding="utf-8",
    )
    return path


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


def run(tmp_path: Path, program: str, **kwargs: str) -> tuple[ExitCode, object]:
    loaded = load_scenario(
        scenario_file(tmp_path, program, **kwargs),
        backends={"bpf_test_run": BpfTestRunAdapter.info},
    )
    prepared = prepare(loaded, BpfTestRunAdapter())
    outcome = execute(prepared, RunOptions(workdir=tmp_path / "work"))
    return outcome.exit_code, outcome.result


def test_a_real_run_measures_every_packet_and_leaves_nothing(tmp_path: Path) -> None:
    before = ours()

    code, result = run(tmp_path, "xdp_parse_drop")

    assert code == ExitCode.OK, result.run.error  # type: ignore[attr-defined]
    for case in result.cases:  # type: ignore[attr-defined]
        assert case.checks[0].status == "pass"
        cost = next(m for m in case.metrics if m.name == "prog_ns_per_packet")
        assert cost.status == "available"
        assert len(cost.values) == 3
        assert all(value > 0 for value in cost.values)
    assert result.cleanup.status == "ok"  # type: ignore[attr-defined]
    assert ours() == before
    assert "xdp_parse_drop" not in loaded_xdp_programs()


def test_a_program_whose_action_differs_fails_the_run(tmp_path: Path) -> None:
    # xdp_drop drops the port 53 packet, which the scenario expects to pass.
    code, result = run(tmp_path, "xdp_drop")

    assert code == ExitCode.BACKEND_FAILURE
    statuses = {case.name: case.checks[0].status for case in result.cases}  # type: ignore[attr-defined]
    assert statuses["v4-udp-53"] == "fail"
    assert ours() == []


def test_a_program_name_not_in_the_object_cleans_up(tmp_path: Path) -> None:
    code, result = run(tmp_path, "xdp_pass", name="not_there")

    assert code == ExitCode.BACKEND_FAILURE
    assert "found: xdp_pass" in result.run.error.message  # type: ignore[attr-defined]
    assert ours() == []
    assert "xdp_pass" not in loaded_xdp_programs()
