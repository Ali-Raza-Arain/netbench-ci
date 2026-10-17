# Covers: FR-CMP-002, FR-CMP-003, NFR-REP-003
"""Whether two results can be compared at all (BENCHMARK_METHODOLOGY § 5)."""

import copy
import json
import re
from pathlib import Path
from typing import Any

import pytest
from helpers.result_fixtures import RESULTS

from netbench_ci.compare.compatibility import RULES, evaluate_compatibility
from netbench_ci.errors import InputError
from netbench_ci.exit_codes import ExitCode
from netbench_ci.results.models import Comparison, Mismatch, Result

METHODOLOGY = Path(__file__).parents[2] / "docs" / "engineering" / "BENCHMARK_METHODOLOGY.md"
SUCCESS = json.loads((RESULTS / "result-v1-success.json").read_text(encoding="utf-8"))


def result_from(document: dict[str, Any]) -> Result:
    return Result.model_validate(document)


BASELINE = result_from(SUCCESS)


def changed(path: str, value: Any) -> Result:
    """The success fixture with one value changed. A missing key is created."""
    document = copy.deepcopy(SUCCESS)
    *parents, last = path.split(".")
    node = document
    for key in parents:
        node = node[key]
    node[last] = value
    if value is None and parents[0] == "environment":
        document["environment"]["collection_errors"][path.removeprefix("environment.")] = "gone"
    return result_from(document)


def only_mismatch(current: Result, *allowed: str) -> Mismatch:
    mismatches = evaluate_compatibility(BASELINE, current, allowed).mismatches
    assert len(mismatches) == 1, mismatches
    return mismatches[0]


def test_two_identical_results_are_compatible() -> None:
    compatibility = evaluate_compatibility(BASELINE, BASELINE)

    assert compatibility.status == "compatible"
    assert compatibility.mismatches == []


# --- the table, field by field -----------------------------------------------------------------

TABLE = [
    ("scenario.comparability_sha256", "1" * 64, "scenario.comparability_sha256", "blocking"),
    ("environment.arch", "aarch64", "environment.arch", "blocking"),
    ("environment.kernel.release", "6.12.1", "environment.kernel.release", "strict"),
    ("environment.cpu.model", "Other CPU", "environment.cpu.model", "strict"),
    ("environment.bpf.jit_enable", 0, "environment.bpf.jit_enable", "strict"),
    ("environment.virtualization", "kvm", "environment.virtualization", "strict"),
    ("environment.cpu.affinity", [7], "environment.cpu.affinity", "warn"),
    ("environment.cpu.smt_active", False, "environment.cpu.smt_active", "warn"),
    ("environment.cpu.boost", "enabled", "environment.cpu.boost", "warn"),
    ("environment.cpu.governors", {"powersave": "0-3"}, "environment.cpu.governors", "warn"),
    ("environment.cpu.logical_count", 64, "environment.cpu.logical_count", "warn"),
    ("environment.security.mitigations", {"mds": "x"}, "environment.security.mitigations", "warn"),
    ("environment.kernel.cmdline", "isolcpus=2", "environment.kernel.cmdline", "warn"),
    ("environment.bpf.jit_harden", 2, "environment.bpf.jit_harden", "warn"),
    ("environment.bpf.stats_enabled", 1, "environment.bpf.stats_enabled", "warn"),
    ("environment.tools.bpftool", "9.9.9", "environment.tools.bpftool", "warn"),
    ("backend.adapter_version", "99", "backend.adapter_version", "warn"),
    ("environment.os.distro_version", "99.04", "environment.os.distro_version", "warn"),
    ("tool.version", "9.9.0", "tool.version", "warn"),
    ("environment.python.version", "3.99.0", "environment.python.version", "info"),
    ("environment.python.implementation", "PyPy", "environment.python.implementation", "info"),
    ("environment.memory.total_bytes", 1, "environment.memory.total_bytes", "info"),
    ("environment.load_avg", [9.0, 9.0, 9.0], "environment.load_avg", "info"),
    ("environment.hostname", "elsewhere", "environment.hostname", "info"),
    ("labels.git_sha", "other", "labels.git_sha", "info"),
]
STATUS_OF = {
    "blocking": "incompatible",
    "strict": "incompatible",
    "warn": "compatible_with_warnings",
    "info": "compatible",
}


@pytest.mark.parametrize(("path", "value", "field", "severity"), TABLE, ids=[t[0] for t in TABLE])
def test_every_field_has_its_severity_and_decides_the_status(
    path: str, value: Any, field: str, severity: str
) -> None:
    current = changed(path, value)

    compatibility = evaluate_compatibility(BASELINE, current)

    mismatch = compatibility.mismatches[0]
    assert len(compatibility.mismatches) == 1
    assert mismatch.field == field
    assert mismatch.severity == severity
    assert mismatch.allowed is False
    assert mismatch.current == ("9.9" if field == "tool.version" else value)
    assert compatibility.status == STATUS_OF[severity]


def test_the_code_and_the_methodology_have_the_same_table() -> None:
    text = METHODOLOGY.read_text(encoding="utf-8")
    section = text[text.index("## 5. Compatibility rules") : text.index("## 6. Interleaved")]
    documented = {}
    for line in section.splitlines():
        cells = [cell.strip() for cell in line.split("|")]
        if len(cells) < 4 or cells[1] in ("Field", "---"):
            continue
        if "(major)" in cells[1] or "metric" in cells[1]:
            continue  # handled before and after the table: see their own tests
        for name in re.findall(r"`([^`]+)`", cells[1]):
            documented[name] = cells[2]

    assert {rule.name: rule.severity for rule in RULES} == documented


# These are in the snapshot, and the table does not name them. A new field must be decided on.
NOT_COMPARED: dict[str, Any] = {
    "os.name": "Other",
    "os.distro_id": "other",
    "os.pretty_name": "Other 1",
    "kernel.version": "#1",
    "cpu.online": "0",
    "cpu.freq_mhz": 1,
    "numa.nodes": "0-9",
    "bpf.unprivileged_disabled": 0,
}


def test_every_environment_field_is_either_compared_or_deliberately_not() -> None:
    def leaves(node: Any, prefix: str = "") -> set[str]:
        if not isinstance(node, dict) or prefix in ("cpu.governors.", "security.mitigations."):
            return {prefix[:-1]}
        return {path for key, value in node.items() for path in leaves(value, f"{prefix}{key}.")}

    environment = {
        key: value
        for key, value in SUCCESS["environment"].items()
        if key not in ("collection_errors", "end")
    }
    compared = {rule.name for rule in RULES}
    families = {name.removesuffix(".*") for name in compared if name.endswith(".*")}

    for field in leaves(environment):
        known = field in compared or field in NOT_COMPARED or field.split(".")[0] in families
        assert known, f"{field}: add it to the table in METHODOLOGY § 5, or to NOT_COMPARED"


@pytest.mark.parametrize("field", sorted(NOT_COMPARED))
def test_a_field_the_table_does_not_name_is_not_compared(field: str) -> None:
    current = changed(f"environment.{field}", NOT_COMPARED[field])

    assert current.model_dump() != BASELINE.model_dump()
    assert evaluate_compatibility(BASELINE, current).mismatches == []


def test_the_end_snapshot_is_not_compared() -> None:
    current = changed("environment.end", None)

    assert evaluate_compatibility(BASELINE, current).status == "compatible"


# --- the status --------------------------------------------------------------------------------


def test_an_allowed_strict_mismatch_is_reported_and_gives_warnings() -> None:
    compatibility = evaluate_compatibility(
        BASELINE, changed("environment.kernel.release", "6.12.1"), ["kernel.release"]
    )

    assert compatibility.status == "compatible_with_warnings"
    mismatch = compatibility.mismatches[0]
    assert mismatch.allowed is True
    assert mismatch.severity == "strict"
    assert mismatch.baseline == BASELINE.environment.kernel.release
    assert mismatch.current == "6.12.1"


def test_a_second_strict_mismatch_still_makes_it_incompatible() -> None:
    document = copy.deepcopy(SUCCESS)
    document["environment"]["kernel"]["release"] = "6.12.1"
    document["environment"]["cpu"]["model"] = "Other CPU"

    compatibility = evaluate_compatibility(BASELINE, result_from(document), ["kernel.release"])

    assert compatibility.status == "incompatible"
    assert [m.allowed for m in compatibility.mismatches] == [True, False]


def test_allowing_a_field_that_matches_nothing_changes_nothing() -> None:
    compatibility = evaluate_compatibility(BASELINE, BASELINE, ["kernel.release"])

    assert compatibility.status == "compatible"
    assert compatibility.mismatches == []


def test_info_alone_is_compatible_and_still_listed() -> None:
    compatibility = evaluate_compatibility(BASELINE, changed("labels.git_sha", "other"))

    assert compatibility.status == "compatible"
    assert compatibility.mismatches[0].severity == "info"


def test_allowing_a_warning_does_not_hide_it() -> None:
    mismatch = only_mismatch(changed("environment.cpu.boost", "enabled"), "cpu.boost")

    assert mismatch.allowed is True


# --- --allow-mismatch --------------------------------------------------------------------------


@pytest.mark.parametrize("name", ["kernel.release", "environment.kernel.release"])
def test_both_spellings_of_an_environment_field_work(name: str) -> None:
    assert only_mismatch(changed("environment.kernel.release", "6.12.1"), name).allowed is True


@pytest.mark.parametrize(
    "name",
    [
        "scenario.comparability_sha256",
        "arch",
        "environment.arch",
        "metrics.a.b.unit",
        "schema_version",
    ],
)
def test_a_blocking_field_cannot_be_allowed(name: str) -> None:
    with pytest.raises(InputError, match="cannot be allowed") as caught:
        evaluate_compatibility(BASELINE, BASELINE, [name])

    assert caught.value.exit_code == ExitCode.INVALID_INPUT


@pytest.mark.parametrize("name", ["kernel.relase", "", "tools", "environment.", "*", "tool.*"])
def test_an_unknown_field_is_refused_and_lists_the_real_ones(name: str) -> None:
    with pytest.raises(InputError, match="unknown") as caught:
        evaluate_compatibility(BASELINE, BASELINE, [name])

    assert caught.value.exit_code == ExitCode.INVALID_INPUT
    assert "kernel.release" in str(caught.value.hint)


def test_a_hostile_field_name_is_shown_safely() -> None:
    with pytest.raises(InputError) as caught:
        evaluate_compatibility(BASELINE, BASELINE, ["\x1b[2Kevil"])

    assert "\x1b" not in str(caught.value)


def test_a_whole_family_or_one_member_can_be_allowed() -> None:
    current = changed("environment.tools.bpftool", "9.9.9")

    assert only_mismatch(current, "tools.*").allowed is True
    assert only_mismatch(current, "tools.bpftool").allowed is True
    assert only_mismatch(current, "tools.clang").allowed is False


# --- a value missing on one side ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("path", "field", "severity"),
    [
        ("environment.cpu.model", "environment.cpu.model", "strict"),
        ("environment.kernel.cmdline", "environment.kernel.cmdline", "warn"),
        ("environment.memory.total_bytes", "environment.memory.total_bytes", "info"),
    ],
)
def test_missing_on_the_current_side_is_a_mismatch_of_the_same_severity(
    path: str, field: str, severity: str
) -> None:
    mismatch = only_mismatch(changed(path, None))

    assert (mismatch.field, mismatch.severity, mismatch.current) == (field, severity, None)
    assert mismatch.reason == "current: gone"


def test_missing_on_the_baseline_side_says_so() -> None:
    compatibility = evaluate_compatibility(changed("environment.cpu.model", None), BASELINE)

    assert compatibility.status == "incompatible"
    assert compatibility.mismatches[0].baseline is None
    assert compatibility.mismatches[0].reason == "baseline: gone"


def test_missing_on_both_sides_is_no_mismatch() -> None:
    both = changed("environment.cpu.model", None)

    assert evaluate_compatibility(both, both).mismatches == []


def test_a_value_present_on_both_sides_has_no_reason() -> None:
    assert only_mismatch(changed("environment.cpu.boost", "enabled")).reason is None


def test_a_tool_known_on_one_side_only_is_a_warning() -> None:
    document = copy.deepcopy(SUCCESS)
    del document["environment"]["tools"]["clang"]

    mismatch = only_mismatch(result_from(document))

    assert mismatch.field == "environment.tools.clang"
    assert mismatch.severity == "warn"
    assert mismatch.current is None


def test_a_label_on_one_side_only_is_listed() -> None:
    document = copy.deepcopy(SUCCESS)
    document["labels"]["extra"] = "x"

    mismatch = only_mismatch(result_from(document))

    assert (mismatch.field, mismatch.baseline, mismatch.current) == ("labels.extra", None, "x")


# --- netbench major.minor ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("baseline", "current", "differs"),
    [
        ("0.2.0", "0.2.9", False),
        ("0.2.0", "0.3.0", True),
        ("0.2.0", "1.2.0", True),
        ("0.2.0rc1", "0.2.0", False),
        ("dev", "0.2.0", True),
        ("dev", "dev", False),
    ],
)
def test_only_the_major_and_minor_version_of_netbench_count(
    baseline: str, current: str, differs: bool
) -> None:
    mismatches = evaluate_compatibility(
        changed("tool.version", baseline), changed("tool.version", current)
    ).mismatches

    assert bool(mismatches) is differs


def test_the_version_mismatch_shows_what_was_compared() -> None:
    mismatch = only_mismatch(changed("tool.version", "9.8.7"))

    assert mismatch.current == "9.8"


# --- metrics and the schema --------------------------------------------------------------------


def metric_changed(key: str, value: str) -> Result:
    document = copy.deepcopy(SUCCESS)
    document["cases"][0]["metrics"][0][key] = value
    return result_from(document)


def test_a_primary_metric_marked_derived_on_one_side_is_blocking() -> None:
    document = copy.deepcopy(SUCCESS)
    document["cases"][0]["metrics"][0]["derived"] = True

    mismatch = evaluate_compatibility(BASELINE, result_from(document)).mismatches[0]

    assert mismatch.field == "metrics.udp-64.prog_ns_per_packet.derived"
    assert mismatch.severity == "blocking"


def test_a_derived_metric_that_changed_its_unit_is_only_a_warning() -> None:
    # It gates nothing, and blocking could never be allowed: every comparison would stop.
    document = copy.deepcopy(SUCCESS)
    document["cases"][0]["metrics"][1]["unit"] = "kpps"

    compatibility = evaluate_compatibility(BASELINE, result_from(document))

    assert compatibility.status == "compatible_with_warnings"
    assert compatibility.mismatches[0].severity == "warn"


def test_a_changed_method_is_only_a_warning() -> None:
    document = copy.deepcopy(SUCCESS)
    document["cases"][0]["metrics"][0]["method"] = "reworded"

    compatibility = evaluate_compatibility(BASELINE, result_from(document))

    assert compatibility.status == "compatible_with_warnings"
    assert compatibility.mismatches[0].field == "metrics.udp-64.prog_ns_per_packet.method"


@pytest.mark.parametrize(
    ("key", "value"), [("unit", "ms"), ("direction", "higher_is_better")], ids=["unit", "direction"]
)
def test_a_metric_that_changed_its_meaning_is_blocking(key: str, value: str) -> None:
    current = metric_changed(key, value)

    compatibility = evaluate_compatibility(BASELINE, current)

    assert compatibility.status == "incompatible"
    mismatch = compatibility.mismatches[0]
    assert mismatch.field == f"metrics.udp-64.prog_ns_per_packet.{key}"
    assert mismatch.severity == "blocking"
    assert mismatch.allowed is False
    assert mismatch.current == value


def test_a_metric_on_one_side_only_is_left_to_the_verdict() -> None:
    # § 4.2 rule 1 handles it: this is about what a shared metric means.
    document = copy.deepcopy(SUCCESS)
    del document["cases"][0]["metrics"][1]
    fewer = result_from(document)

    assert evaluate_compatibility(BASELINE, fewer).mismatches == []
    assert evaluate_compatibility(fewer, BASELINE).mismatches == []


def test_another_major_schema_version_is_refused() -> None:
    other = BASELINE.model_copy(update={"schema_version": "2.0"})

    with pytest.raises(InputError, match="schema") as caught:
        evaluate_compatibility(BASELINE, other)

    assert caught.value.exit_code == ExitCode.INVALID_INPUT


def test_another_minor_schema_version_is_fine() -> None:
    other = BASELINE.model_copy(update={"schema_version": "1.9"})

    assert evaluate_compatibility(BASELINE, other).mismatches == []


# --- output ------------------------------------------------------------------------------------


def test_the_order_is_the_table_order_every_time() -> None:
    document = copy.deepcopy(SUCCESS)
    document["environment"]["cpu"]["boost"] = "enabled"
    document["environment"]["arch"] = "aarch64"
    document["labels"]["git_sha"] = "other"
    document["environment"]["kernel"]["release"] = "6.12.1"

    fields = [m.field for m in evaluate_compatibility(BASELINE, result_from(document)).mismatches]

    assert fields == [
        "environment.arch",
        "environment.kernel.release",
        "environment.cpu.boost",
        "labels.git_sha",
    ]


def test_the_members_of_a_family_come_in_name_order() -> None:
    document = copy.deepcopy(SUCCESS)
    document["environment"]["tools"]["libbpf"] = "9"
    document["environment"]["tools"]["bpftool"] = "9"
    document["environment"]["tools"]["clang"] = "9"

    fields = [m.field for m in evaluate_compatibility(BASELINE, result_from(document)).mismatches]

    assert fields == [
        "environment.tools.bpftool",
        "environment.tools.clang",
        "environment.tools.libbpf",
    ]


def test_it_fits_a_comparison_document_and_survives_a_round_trip() -> None:
    document = json.loads((RESULTS / "comparison-v1.json").read_text(encoding="utf-8"))
    current = changed("environment.cpu.model", None)
    compatibility = evaluate_compatibility(BASELINE, current)
    document["compatibility"] = json.loads(compatibility.to_json())

    Comparison.model_validate_json(json.dumps(document))
