# Covers: FR-CFG-001, FR-CFG-002, FR-CFG-003, FR-CFG-004, FR-CFG-005,
#         FR-CFG-007, FR-CFG-008, FR-CFG-009
"""Scenario loading: all errors at once, normalization, overrides and stable hashes."""

import hashlib
import json
import shutil
from pathlib import Path

import pytest
from helpers.golden import assert_golden

from netbench_ci.adapters.bpf_test_run import BpfTestRunAdapter
from netbench_ci.adapters.lab_veth import LabVethAdapter
from netbench_ci.errors import InputError
from netbench_ci.packets import build
from netbench_ci.scenario import (
    MAX_FILE_BYTES,
    Overrides,
    ScenarioError,
    canonical_json,
    load_scenario,
)

FIXTURES = Path(__file__).parents[1] / "fixtures" / "scenarios"
VALID = sorted((FIXTURES / "valid").glob("*.yaml"))
INVALID = sorted((FIXTURES / "invalid").glob("*.yaml"))
BACKENDS = {"bpf_test_run": BpfTestRunAdapter.info, "lab_veth": LabVethAdapter.info}


def load(path: Path, **kwargs: object) -> object:
    return load_scenario(path, backends=BACKENDS, **kwargs)  # type: ignore[arg-type]


def copy_fixtures(tmp_path: Path) -> Path:
    """A writable copy of the fixture tree, so relative paths keep working."""
    return Path(shutil.copytree(FIXTURES, tmp_path / "scenarios"))


# --- valid scenarios --------------------------------------------------------------------------


@pytest.mark.parametrize("path", VALID, ids=lambda p: p.stem)
def test_valid_scenarios_load(path: Path, update_golden: bool) -> None:
    loaded = load_scenario(path, backends=BACKENDS)

    hashes = {
        "config_sha256": loaded.config_sha256,
        "comparability_sha256": loaded.comparability_sha256,
    }
    assert_golden(
        path.with_suffix(".hashes.json"), json.dumps(hashes, indent=2) + "\n", update=update_golden
    )


def test_defaults_are_filled() -> None:
    loaded = load_scenario(FIXTURES / "valid/minimal.yaml", backends=BACKENDS)
    n = loaded.normalized

    assert n.description == ""
    assert n.program.type == "xdp"
    assert n.packets[0].size == 64
    assert n.packets[0].fields == {
        "src_mac": "02:00:00:00:00:01",
        "dst_mac": "02:00:00:00:00:02",
        "src_ip": "10.0.0.1",
        "dst_ip": "10.0.0.2",
        "src_port": 12345,
        "dst_port": 9,
        "ttl": 64,
        "payload_byte": 0,
    }
    assert n.run.model_dump() == {
        "warmup_samples": 3,
        "samples": 10,
        "loads": 5,
        "repeat": 1_000_000,
        "sample_timeout_s": 30.0,
        "cpu": None,
        "order": "round_robin",
    }
    assert n.metrics == ["prog_ns_per_packet"]
    assert n.thresholds["default"].model_dump() == {
        "regression_pct": 5.0,
        "regression_abs": 0.0,
        "improvement_pct": None,
    }
    assert n.noise.model_dump() == {"max_cv_pct": 5.0, "min_samples": 5}
    assert n.safety.allow_live_interface is False


def test_packet_bytes_and_sha256() -> None:
    loaded = load_scenario(FIXTURES / "valid/raw-file-and-ipv6-tcp.yaml", backends=BACKENDS)

    from_file = (FIXTURES / "packets/udp-64.bin").read_bytes()
    assert loaded.packet_bytes["from-file"] == from_file
    assert loaded.normalized.packets[0].sha256 == hashlib.sha256(from_file).hexdigest()
    assert len(loaded.packet_bytes["syn-ack-v6"]) == 96
    assert loaded.normalized.packets[0].file == "../packets/udp-64.bin"  # as written


def test_paths_resolve_against_the_scenario_file_not_the_cwd(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    loaded = load_scenario(FIXTURES / "valid/minimal.yaml", backends=BACKENDS)

    assert loaded.object_path == (FIXTURES / "objects/xdp_dummy.bpf.o").resolve()
    assert loaded.normalized.program.object == "../objects/xdp_dummy.bpf.o"
    object_bytes = (FIXTURES / "objects/xdp_dummy.bpf.o").read_bytes()
    assert loaded.normalized.program.object_sha256 == hashlib.sha256(object_bytes).hexdigest()


def test_samples_below_min_samples_is_a_warning_not_an_error(tmp_path: Path) -> None:
    root = copy_fixtures(tmp_path)
    path = root / "valid/minimal.yaml"
    path.write_text(path.read_text() + "run:\n  samples: 3\n")

    loaded = load_scenario(path, backends=BACKENDS)

    assert loaded.warnings == (
        "run.samples is 3, below noise.min_samples (5): compare will report inconclusive",
    )


def test_ipv6_tcp_without_size_gets_its_header_length(tmp_path: Path) -> None:
    root = copy_fixtures(tmp_path)
    path = root / "valid/minimal.yaml"
    rewrite(path, "template: ipv4_udp", "template: ipv6_tcp")

    loaded = load_scenario(path, backends=BACKENDS)

    assert loaded.normalized.packets[0].size == 74  # max(64, 74 bytes of headers)
    assert loaded.packet_bytes[loaded.normalized.packets[0].name] == build("ipv6_tcp", 74)


# --- overrides (FR-CFG-009) --------------------------------------------------------------------


def test_overrides_are_applied_and_recorded() -> None:
    overrides = Overrides(samples=20, warmup_samples=0, repeat=500, cpu=1)
    loaded = load_scenario(FIXTURES / "valid/minimal.yaml", backends=BACKENDS, overrides=overrides)

    run = loaded.normalized.run
    assert (run.samples, run.warmup_samples, run.repeat, run.cpu) == (20, 0, 500, 1)
    assert loaded.overrides == overrides


# --- loads (ADR-0011) ---------------------------------------------------------------------------
# Covers: FR-RUN-003, FR-CFG-009


@pytest.mark.parametrize(
    ("run", "loads"),
    [
        ("", 5),  # the default
        ("run:\n  samples: 3\n", 3),  # a default never exceeds the samples
        ("run:\n  samples: 3\n  loads: 2\n", 2),
        ("run:\n  samples: 3\n  loads: 3\n", 3),
    ],
)
def test_loads_default_to_five_but_never_more_than_the_samples(
    tmp_path: Path, run: str, loads: int
) -> None:
    path = copy_fixtures(tmp_path) / "valid/minimal.yaml"
    path.write_text(path.read_text() + run)

    assert load_scenario(path, backends=BACKENDS).normalized.run.loads == loads


def test_loads_set_above_the_samples_is_an_error(tmp_path: Path) -> None:
    path = copy_fixtures(tmp_path) / "valid/minimal.yaml"
    path.write_text(path.read_text() + "run:\n  samples: 3\n  loads: 4\n")
    with pytest.raises(ScenarioError) as exc:
        load_scenario(path, backends=BACKENDS)
    assert [(issue.path, issue.problem) for issue in exc.value.issues] == [
        ("run.loads", "4 is more than run.samples (3)")
    ]

    with pytest.raises(ScenarioError) as exc:  # the default samples are 10
        load_scenario(
            FIXTURES / "valid/minimal.yaml", backends=BACKENDS, overrides=Overrides(loads=11)
        )
    assert [issue.path for issue in exc.value.issues] == ["run.loads"]


def test_loads_from_the_command_line_are_applied_and_recorded() -> None:
    overrides = Overrides(samples=4, loads=2)
    loaded = load_scenario(FIXTURES / "valid/minimal.yaml", backends=BACKENDS, overrides=overrides)
    assert (loaded.normalized.run.samples, loaded.normalized.run.loads) == (4, 2)
    assert loaded.overrides.loads == 2


def test_overrides_are_validated_like_the_file() -> None:
    with pytest.raises(ScenarioError) as exc:
        load_scenario(
            FIXTURES / "valid/minimal.yaml", backends=BACKENDS, overrides=Overrides(samples=0)
        )
    assert [issue.path for issue in exc.value.issues] == ["run.samples"]


# --- invalid scenarios (FR-CFG-002, FR-CFG-003, FR-CFG-004) -------------------------------------


@pytest.mark.parametrize("path", INVALID, ids=lambda p: p.stem)
def test_invalid_scenarios_report_every_error(path: Path, update_golden: bool) -> None:
    with pytest.raises(ScenarioError) as exc:
        load_scenario(path, backends=BACKENDS)

    assert isinstance(exc.value, InputError)
    assert exc.value.exit_code == 2
    rendered = exc.value.message.replace(str(FIXTURES), "<fixtures>")
    assert_golden(path.with_suffix(".errors.txt"), rendered + "\n", update=update_golden)


def test_all_errors_are_reported_at_once() -> None:
    with pytest.raises(ScenarioError) as exc:
        load_scenario(FIXTURES / "invalid/many-errors.yaml", backends=BACKENDS)

    assert [issue.path for issue in exc.value.issues] == [
        "colour",
        "packets[0].template",
        "run.repeats",
        "run.samples",
    ]


def test_unsafe_yaml_tags_are_refused_not_executed(tmp_path: Path) -> None:
    marker = tmp_path / "pwned"
    path = tmp_path / "evil.yaml"
    path.write_text(f'name: !!python/object/apply:os.system ["touch {marker}"]\n')

    with pytest.raises(ScenarioError, match="could not determine a constructor"):
        load_scenario(path, backends=BACKENDS)
    assert not marker.exists()


def test_files_over_1_mib_are_refused_before_parsing(tmp_path: Path) -> None:
    path = tmp_path / "big.yaml"
    path.write_text("# " + "x" * MAX_FILE_BYTES + "\n")

    with pytest.raises(ScenarioError, match="larger than the 1 MiB limit"):
        load_scenario(path, backends=BACKENDS)


def test_missing_scenario_file(tmp_path: Path) -> None:
    with pytest.raises(ScenarioError, match="cannot read"):
        load_scenario(tmp_path / "nope.yaml", backends=BACKENDS)


# --- hashes (FR-CFG-007, RESULT_SCHEMA § Hashes) ------------------------------------------------


def test_canonical_json_matches_the_schema_definition() -> None:
    obj = {"b": 1, "a": [1.5, "é"], "c": {"z": None, "y": True}}
    assert canonical_json(obj) == json.dumps(
        obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")


def rewrite(path: Path, old: str, new: str) -> None:
    text = path.read_text()
    assert old in text
    path.write_text(text.replace(old, new))


def hashes_of(path: Path) -> tuple[str, str]:
    loaded = load_scenario(path, backends=BACKENDS)
    return loaded.config_sha256, loaded.comparability_sha256


def test_hashes_ignore_key_order_comments_and_int_vs_float(tmp_path: Path) -> None:
    root = copy_fixtures(tmp_path)
    original = root / "valid/micro-parse-drop.yaml"
    reordered = root / "valid/reordered.yaml"
    lines = original.read_text().replace("regression_pct: 5.0", "regression_pct: 5")
    blocks = lines.split("\n\n")
    reordered.write_text("# a comment\n" + "\n\n".join([blocks[0], *reversed(blocks[1:])]))

    assert hashes_of(reordered) == hashes_of(original)


@pytest.mark.parametrize(
    ("old", "new"),
    [("dst_port: 53", "dst_port: 54"), ("repeat: 1000000", "repeat: 500000")],
)
def test_both_hashes_change_with_packets_or_repeat(tmp_path: Path, old: str, new: str) -> None:
    path = copy_fixtures(tmp_path) / "valid/micro-parse-drop.yaml"
    before = hashes_of(path)
    rewrite(path, old, new)
    after = hashes_of(path)

    assert after[0] != before[0]
    assert after[1] != before[1]


@pytest.mark.parametrize(
    "change", ["thresholds", "object_path", "object_content", "samples", "loads"]
)
def test_comparability_hash_ignores_thresholds_object_and_sample_counts(
    tmp_path: Path, change: str
) -> None:
    root = copy_fixtures(tmp_path)
    path = root / "valid/micro-parse-drop.yaml"
    before = hashes_of(path)
    if change == "thresholds":
        rewrite(path, "improvement_pct: 5.0", "improvement_pct: 2.0")
    elif change == "object_path":
        shutil.copy(root / "objects/xdp_dummy.bpf.o", root / "objects/other.bpf.o")
        rewrite(path, "xdp_dummy.bpf.o", "other.bpf.o")
    elif change == "object_content":
        (root / "objects/xdp_dummy.bpf.o").write_bytes(b"\x7fELF" + b"changed")
    elif change == "samples":
        rewrite(path, "samples: 10", "samples: 12")
    else:
        rewrite(path, "samples: 10", "samples: 10\n  loads: 2")  # ADR-0011: like samples
    after = hashes_of(path)

    assert after[0] != before[0]  # the exact configuration changed
    assert after[1] == before[1]  # still comparable


def test_description_is_excluded_from_both_hashes(tmp_path: Path) -> None:
    path = copy_fixtures(tmp_path) / "valid/micro-parse-drop.yaml"
    before = hashes_of(path)
    rewrite(path, "Parse Ethernet", "Parses Ethernet")
    assert hashes_of(path) == before


def test_a_template_packet_and_the_same_bytes_from_a_file_are_comparable(tmp_path: Path) -> None:
    root = copy_fixtures(tmp_path)
    (root / "packets/udp-other.bin").write_bytes(build("ipv4_udp", 64, {"dst_port": 53}))
    path = root / "valid/micro-parse-drop.yaml"
    before = hashes_of(path)
    rewrite(
        path,
        "    template: ipv4_udp\n    size: 64\n    fields:\n      dst_port: 53\n",
        "    file: ../packets/udp-other.bin\n",
    )
    assert hashes_of(path)[1] == before[1]


# --- smaller error paths ------------------------------------------------------------------------

BASE = """schema_version: 1
name: edge
backend: bpf_test_run
program:
  object: {object}
  name: xdp_pass
"""
ONE_PACKET = "packets:\n  - name: p\n    template: ipv4_udp\n"


@pytest.mark.parametrize(
    ("extra", "path", "problem"),
    [
        (ONE_PACKET + f"description: {'x' * 501}\n", "description", "longer than 500 characters"),
        ("packets: []\n", "packets", "needs at least 1 entry"),
        (
            "packets:\n" + "".join(f"  - {{name: p{i}, template: ipv4_udp}}\n" for i in range(17)),
            "packets",
            "has more than 16 entries",
        ),
        (ONE_PACKET + "metrics: []\n", "metrics", "needs at least 1 entry"),
        (
            ONE_PACKET + "thresholds:\n  default:\n    regression: 5\n",
            "thresholds.default.regression",
            "unknown key",
        ),
        (
            "packets:\n  - name: p\n    template: ipv4_udp\n    fields: [1]\n",
            "packets[0].fields",
            "is not a mapping",
        ),
        ("packets:\n  - name: p\n    file: short.bin\n", "packets[0].file", "has 10 bytes"),
        (ONE_PACKET + "run: 5\n", "run", "is not a mapping"),
    ],
)
def test_more_error_messages(tmp_path: Path, extra: str, path: str, problem: str) -> None:
    shutil.copy(FIXTURES / "objects/xdp_dummy.bpf.o", tmp_path / "x.bpf.o")
    (tmp_path / "short.bin").write_bytes(bytes(10))
    scenario = tmp_path / "s.yaml"
    scenario.write_text(BASE.format(object="x.bpf.o") + extra)

    with pytest.raises(ScenarioError) as exc:
        load_scenario(scenario, backends=BACKENDS)

    issues = {issue.path: issue for issue in exc.value.issues}
    assert problem in issues[path].problem
    if path == "thresholds.default.regression":
        assert issues[path].hint == (
            "allowed keys: regression_pct, regression_abs, improvement_pct"
        )


@pytest.mark.parametrize(
    ("content", "problem"),
    [(b"", "the file is empty"), (b"name: \xff\xfe\n", "not UTF-8 text")],
)
def test_empty_or_binary_files(tmp_path: Path, content: bytes, problem: str) -> None:
    path = tmp_path / "s.yaml"
    path.write_bytes(content)
    with pytest.raises(ScenarioError, match=problem):
        load_scenario(path, backends=BACKENDS)


# --- lab mode ---------------------------------------------------------------------------------


LAB = FIXTURES / "valid/lab-fixed-rate.yaml"


def lab_variant(tmp_path: Path, was: str, now: str) -> Path:
    path = copy_fixtures(tmp_path) / "valid/lab-fixed-rate.yaml"
    text = path.read_text(encoding="utf-8")
    assert was in text
    path.write_text(text.replace(was, now), encoding="utf-8")
    return path


def test_the_traffic_packet_is_the_one_case_of_a_lab_run() -> None:
    loaded = load_scenario(LAB, backends=BACKENDS)
    (packet,) = loaded.normalized.packets

    assert (packet.name, packet.size) == ("default", 128)
    assert packet.fields == {
        "src_ip": "198.18.0.1", "dst_ip": "198.18.0.2", "src_port": 12345, "dst_port": 53,
        "ttl": 32,
    }  # fmt: skip
    assert len(loaded.packet_bytes["default"]) == 128
    document = loaded.normalized.model_dump(mode="json")
    assert document["traffic"]["packet"]["fields"] == {"src_port": 12345, "dst_port": 53}
    assert "repeat" not in document["run"]


def test_a_micro_scenario_shows_no_lab_keys() -> None:
    # Its hashes are in baselines written by 0.2: a new key would make them incomparable.
    loaded = load_scenario(FIXTURES / "valid/minimal.yaml", backends=BACKENDS)
    assert not {"lab", "traffic"} & loaded.normalized.model_dump(mode="json").keys()


@pytest.mark.parametrize(
    ("was", "now", "same"),
    [
        ("rate_pps: 200000", "rate_pps: 300000", False),
        ("size: 128", "size: 256", False),
        ("dst_port: 53", "dst_port: 54", False),
        # BPF stats cost time on every packet, so turning them on changes the NAPI cost too.
        (", prog_run_ns_per_packet", "", False),
        ("dut_cpus: [2]", "dut_cpus: [3]", True),
        ("generator_cpus: [1]", "generator_cpus: [1]\n  duration_s: 5", True),
    ],
)
def test_what_makes_two_lab_results_comparable(
    tmp_path: Path, was: str, now: str, same: bool
) -> None:
    before = load_scenario(LAB, backends=BACKENDS)
    after = load_scenario(lab_variant(tmp_path, was, now), backends=BACKENDS)

    assert after.config_sha256 != before.config_sha256
    assert (after.comparability_sha256 == before.comparability_sha256) is same


def test_repeat_and_cpu_from_the_command_line_are_refused_in_lab_mode() -> None:
    with pytest.raises(ScenarioError) as caught:
        load_scenario(LAB, backends=BACKENDS, overrides=Overrides(repeat=10, cpu=1))
    assert [issue.path for issue in caught.value.issues] == ["run.cpu", "run.repeat"]
