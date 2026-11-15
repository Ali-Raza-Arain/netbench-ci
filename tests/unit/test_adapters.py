# Covers: FR-EXT-001, FR-EXT-002, FR-EXT-003
"""Adapter contract, registry, and the bpf_test_run adapter's info, probe and tool versions."""

import re
from pathlib import Path

import pytest
from helpers.fake_runner import FakeRunner
from helpers.tool_output import canned_runner

from netbench_ci import cli, doctor
from netbench_ci.adapters import registry
from netbench_ci.adapters.base import Adapter, AdapterInfo, Direction
from netbench_ci.adapters.bpf_test_run import BpfTestRunAdapter
from netbench_ci.errors import InputError

FS = Path(__file__).parents[1] / "fixtures" / "fs"
METRICS = Path(__file__).parents[2] / "docs" / "design" / "METRICS.md"


def test_registry_lists_the_in_tree_backends() -> None:
    assert registry.available() == ["bpf_test_run"]


def test_get_adapter_returns_an_instance() -> None:
    adapter = registry.get_adapter("bpf_test_run")
    assert isinstance(adapter, BpfTestRunAdapter)
    assert isinstance(adapter, Adapter)


@pytest.mark.parametrize("name", ["nope", "lab_veth", ""])
def test_unknown_backend_is_an_input_error_listing_the_names(name: str) -> None:
    with pytest.raises(InputError) as exc:
        registry.get_adapter(name)
    assert f"unknown backend {name!r}" in exc.value.message
    assert exc.value.hint == "available backends: bpf_test_run"


def test_an_incomplete_adapter_cannot_be_created() -> None:
    class Incomplete(Adapter):
        info = BpfTestRunAdapter.info

    with pytest.raises(TypeError, match="abstract"):
        Incomplete()  # type: ignore[abstract]


def test_direction_values_match_the_spec() -> None:
    assert [d.value for d in Direction] == [
        "lower_is_better",
        "higher_is_better",
        "informational",
    ]


def test_bpf_test_run_info() -> None:
    info = BpfTestRunAdapter.info
    assert isinstance(info, AdapterInfo)
    assert info.name == "bpf_test_run"
    assert info.required_tools == ("bpftool",)
    assert info.required_capabilities == frozenset({"CAP_BPF", "CAP_NET_ADMIN", "CAP_PERFMON"})
    assert info.min_kernel == "5.15"


@pytest.mark.skipif(not METRICS.exists(), reason="docs/ is not shipped in the sdist")
def test_bpf_test_run_metrics_match_the_metrics_catalog() -> None:
    text = METRICS.read_text(encoding="utf-8")
    section = text[text.index("## 3. Micro mode") : text.index("## 4.")]
    rows = re.findall(r"^\| `(\w+)` \| (\w+) \| (\w+) \| (yes|no) \|", section, re.MULTILINE)
    assert [
        (m.name, m.unit, m.direction.value, "yes" if m.derived else "no")
        for m in BpfTestRunAdapter.info.metrics
    ] == rows


@pytest.mark.parametrize(
    ("case", "failing"),
    [
        ("ubuntu2404-root", set()),
        ("ubuntu2404-nonroot", {"privileges.capabilities"}),
        ("jit-off", {"bpf.jit"}),
    ],
)
def test_probe_reuses_the_doctor_checks_as_required(case: str, failing: set[str]) -> None:
    results = BpfTestRunAdapter().probe(FS / case, canned_runner())

    assert [r.id for r in results] == [c.id for c in doctor.checks_for("bpf_test_run")]
    assert all(r.required for r in results)
    assert {r.id for r in results if r.status == "fail"} == failing


def test_probe_checks_are_exactly_the_ones_the_doctor_requires_for_the_backend() -> None:
    expected = {"tools.bpftool", "bpf.fs", "bpf.jit", "privileges.capabilities"}
    assert {c.id for c in doctor.checks_for("bpf_test_run")} == expected


def test_tool_versions() -> None:
    assert BpfTestRunAdapter().tool_versions(canned_runner()) == {
        "bpftool": "7.7.0",
        "libbpf": "1.7",
    }


def test_tool_versions_are_none_when_bpftool_fails() -> None:
    runner = FakeRunner()
    runner.add(["bpftool"], returncode=1)
    assert BpfTestRunAdapter().tool_versions(runner) == {"bpftool": None, "libbpf": None}


def test_run_phases_are_not_implemented_before_t2_6() -> None:
    with pytest.raises(NotImplementedError, match=r"T2\.6"):
        BpfTestRunAdapter().plan(object(), "run-1")


def test_registered_backends_are_known_to_the_doctor_check_table() -> None:
    assert set(registry.available()) <= set(doctor.KNOWN_BACKENDS)


def test_doctor_cli_rejects_an_unknown_backend_with_the_list(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert cli.main(["doctor", "--backend", "lab_veth"]) == 2

    out, err = capsys.readouterr()
    assert out == ""
    assert err == "error: unknown backend 'lab_veth'\nhint: available backends: bpf_test_run\n"
