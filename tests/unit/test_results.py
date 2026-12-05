# Covers: FR-RES-001, FR-RES-003, FR-RES-004, FR-RES-005, FR-RES-006, FR-RUN-006, NFR-REL-005
"""Result documents: models, cross-field rules, version policy, hostile files, atomic writes."""

import copy
import json
import logging
import os
import stat
import subprocess
import sys
import textwrap
from collections.abc import Callable
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
from helpers.result_fixtures import RESULTS, build_fixtures

from netbench_ci.errors import HostEnvironmentError
from netbench_ci.issues import DocumentError
from netbench_ci.results import io
from netbench_ci.results.models import (
    SCHEMA_VERSION,
    BaselineEnvelope,
    Comparison,
    DoctorReport,
    Result,
    ValidationReport,
    format_timestamp,
)

ROUND_TRIP = {
    "result-v1-success.json": Result,
    "result-v1-failed.json": Result,
    "result-v1-interrupted.json": Result,
    "baseline-v1.json": BaselineEnvelope,
    "comparison-v1.json": Comparison,
    "doctor-v1.json": DoctorReport,
    "validation-v1.json": ValidationReport,
}
Doc = dict[str, Any]


def fixture(name: str) -> Doc:
    return json.loads((RESULTS / name).read_text(encoding="utf-8"))


def parse(doc: Doc, **kwargs: Any) -> Any:
    return io.parse_document(json.dumps(doc).encode(), source="doc.json", **kwargs)


def issues_of(doc: Doc, **kwargs: Any) -> dict[str, str]:
    with pytest.raises(DocumentError) as exc:
        parse(doc, **kwargs)
    assert exc.value.exit_code == 2
    return {issue.path: issue.problem for issue in exc.value.issues}


# --- round trip (acceptance) -------------------------------------------------------------------


@pytest.mark.parametrize(("name", "model"), ROUND_TRIP.items())
def test_fixtures_round_trip_byte_for_byte(name: str, model: type) -> None:
    raw = (RESULTS / name).read_bytes()

    document = io.parse_document(raw, source=name)

    assert isinstance(document, model)
    assert (document.to_json() + "\n").encode() == raw


def test_committed_fixtures_match_their_generator() -> None:
    for name, text in build_fixtures().items():
        assert (RESULTS / name).read_text(encoding="utf-8") == text, name


def test_documents_are_portable() -> None:
    # FR-RES-004: 2-space indentation, field order, raw UTF-8, UTC timestamps with Z.
    text = (RESULTS / "comparison-v1.json").read_text(encoding="utf-8")
    assert text.startswith('{\n  "kind": "netbench.comparison",\n  "schema_version": "1.0",\n')
    assert "≥" in text
    assert list(fixture("result-v1-success.json")) == [
        "kind",
        "schema_version",
        "tool",
        "run",
        "labels",
        "scenario",
        "program",
        "backend",
        "environment",
        "cases",
        "samples",
        "warnings",
        "cleanup",
    ]


# --- kind and version policy (FR-RES-001, FR-RES-005) ------------------------------------------


@pytest.mark.parametrize("field", ["kind", "schema_version"])
def test_kind_and_schema_version_are_required(field: str) -> None:
    doc = fixture("result-v1-success.json")
    del doc[field]
    assert issues_of(doc) == {field: "required field is missing"}


def test_unknown_kind_is_rejected() -> None:
    doc = {"kind": "netbench.other", "schema_version": "1.0"}
    assert "is not one of netbench.result" in issues_of(doc)["kind"]


def test_expected_kind_is_enforced() -> None:
    problem = issues_of(fixture("doctor-v1.json"), expect=("netbench.result",))["kind"]
    assert problem == "expected netbench.result, found netbench.doctor"
    assert isinstance(
        parse(fixture("result-v1-success.json"), expect=("netbench.baseline", "netbench.result")),
        Result,
    )


def test_unknown_major_exits_2_with_a_clear_message() -> None:
    assert issues_of(fixture("result-v2-unknown-major.json")) == {
        "schema_version": "major version 2 is not supported; this NetBench reads 1.x"
    }


@pytest.mark.parametrize("version", ["1", "1.0.0", "v1.0", 1.0, None])
def test_malformed_schema_version(version: object) -> None:
    doc = fixture("result-v1-success.json")
    doc["schema_version"] = version
    assert "is not MAJOR.MINOR" in issues_of(doc)["schema_version"]


def test_newer_minor_loads_with_a_warning_and_ignores_unknown_fields(
    caplog: pytest.LogCaptureFixture,
) -> None:
    raw = (RESULTS / "result-v1-newer-minor.json").read_bytes()

    with caplog.at_level(logging.WARNING, logger="netbench_ci.results.io"):
        document = io.parse_document(raw, source="newer.json")

    assert isinstance(document, Result)
    assert document.schema_version == "1.9"
    assert "newer.json: schema_version 1.9 is newer than 1.0" in caplog.text
    assert "from_the_future" not in document.to_json()


def test_unknown_field_in_the_current_minor_is_an_error() -> None:
    doc = fixture("result-v1-success.json")
    doc["run"]["from_the_future"] = 1
    assert issues_of(doc) == {"run.from_the_future": "unknown key"}


def test_a_baseline_checks_the_version_of_its_nested_result() -> None:
    doc = fixture("baseline-v1.json")
    doc["result"]["schema_version"] = "2.0"
    assert "major version 2" in issues_of(doc)["result.schema_version"]


def test_a_baseline_with_a_newer_minor_result_loads_with_a_warning(
    caplog: pytest.LogCaptureFixture,
) -> None:
    doc = fixture("baseline-v1.json")
    doc["result"]["schema_version"] = "1.9"
    doc["result"]["run"]["from_the_future"] = 1

    with caplog.at_level(logging.WARNING, logger="netbench_ci.results.io"):
        document = parse(doc)

    assert isinstance(document, BaselineEnvelope)
    assert "schema_version 1.9 is newer" in caplog.text


def test_a_baseline_must_wrap_a_result() -> None:
    doc = fixture("baseline-v1.json")
    doc["result"]["kind"] = "netbench.comparison"
    assert "netbench.result" in issues_of(doc)["result.kind"]


# --- cross-field rules (acceptance: a non-available metric with numbers fails) ------------------


def metric(doc: Doc, index: int = 0) -> Doc:
    result: Doc = doc["cases"][0]["metrics"][index]
    return result


def error_status(m: Doc, **changes: Any) -> None:
    m.update(status="error", reason="tool failed", values=[], warmup_values=[], summary=None)
    m.update(changes)


METRIC = "cases[0].metrics[0]"
BAD_RESULTS: list[tuple[str, Callable[[Doc], None], str, str]] = [
    (
        "error metric with values",
        lambda d: error_status(metric(d), values=[18.0]),
        METRIC,
        "must not carry numbers",
    ),
    (
        "error metric with warm-up values",
        lambda d: error_status(metric(d), warmup_values=[18.0]),
        METRIC,
        "must not carry numbers",
    ),
    (
        "error metric with a summary",
        lambda d: error_status(metric(d), summary=copy.deepcopy(metric(d)["summary"])),
        METRIC,
        "must not carry numbers",
    ),
    (
        "error metric without a reason",
        lambda d: error_status(metric(d), reason=None),
        METRIC,
        "needs a reason",
    ),
    ("available with a reason", lambda d: metric(d).update(reason="odd"), METRIC, "has no reason"),
    (
        "available without values",
        lambda d: metric(d).update(values=[], summary=None),
        METRIC,
        "needs values",
    ),
    (
        "numeric without a summary",
        lambda d: metric(d).update(summary=None),
        METRIC,
        "needs a summary",
    ),
    (
        "text metric with a summary",
        lambda d: metric(d, 2).update(summary=copy.deepcopy(metric(d)["summary"])),
        "cases[0].metrics[2]",
        "has no summary",
    ),
    (
        "mixed values",
        lambda d: metric(d)["values"].__setitem__(0, "XDP_DROP"),
        METRIC,
        "mixes numbers and text",
    ),
    (
        "bool as a value",
        lambda d: metric(d)["values"].__setitem__(0, True),
        f"{METRIC}.values[0]",
        "is not a number or a string",
    ),
    (
        "summary.n differs",
        lambda d: metric(d)["summary"].update(n=99),
        METRIC,
        "summary.n is 99 but there are",
    ),
    (
        "outlier out of range",
        lambda d: metric(d)["summary"].update(outliers=[99]),
        METRIC,
        "outlier index 99",
    ),
    (
        "success with an error",
        lambda d: d["run"].update(error={"type": "X", "message": "m", "hint": None}),
        "run",
        "a successful run has no error",
    ),
    (
        "success with exit 4",
        lambda d: d["run"].update(exit_code=4),
        "run",
        "exit code 4",
    ),
    (
        "failed without an error",
        lambda d: d["run"].update(status="failed", exit_code=4),
        "run",
        "needs an error",
    ),
    (
        "failed with exit 0",
        lambda d: d["run"].update(
            status="failed", error={"type": "X", "message": "m", "hint": None}
        ),
        "run",
        "non-zero exit code",
    ),
    (
        "success with a failed check",
        lambda d: d["cases"][0]["checks"][0].update(status="fail"),
        "",
        "failed check",
    ),
    ("success without cases", lambda d: d.update(cases=[]), "", "at least one case"),
    (
        "cleanup hides a failed resource",
        lambda d: d["cleanup"]["resources"][0].update(status="failed", error="busy"),
        "cleanup",
        "does not match its resources",
    ),
    (
        "cleanup failed without a failed resource",
        lambda d: d["cleanup"].update(status="failed"),
        "cleanup",
        "does not match its resources",
    ),
    (
        "not_needed with resources",
        lambda d: d["cleanup"].update(status="not_needed"),
        "cleanup",
        "not_needed",
    ),
    (
        "failed resource without an error",
        lambda d: (
            d["cleanup"].update(status="failed")
            or d["cleanup"]["resources"][0].update(status="failed")
        ),
        "cleanup.resources[0]",
        "needs an error",
    ),
    (
        "timestamp with an offset",
        lambda d: d["run"].update(started_at="2026-11-15T10:15:00.123+00:00"),
        "run.started_at",
        "does not match",
    ),
    (
        "timestamp without milliseconds",
        lambda d: d["run"].update(started_at="2026-11-15T10:15:00Z"),
        "run.started_at",
        "does not match",
    ),
    (
        "impossible date",
        lambda d: d["run"].update(started_at="2026-13-15T10:15:00.123Z"),
        "run.started_at",
        "not a real date",
    ),
    (
        "hash that is not sha256",
        lambda d: d["scenario"].update(config_sha256="abc"),
        "scenario.config_sha256",
        "does not match",
    ),
    (
        "run id that is not a UUIDv4",
        lambda d: d["run"].update(id="1234"),
        "run.id",
        "does not match",
    ),
    (
        "label value too long",
        lambda d: d["labels"].update(branch="x" * 257),
        "labels.branch",
        "longer than 256",
    ),
    (
        "exit code as text",
        lambda d: d["run"].update(exit_code="0"),
        "run.exit_code",
        "not an integer",
    ),
    (
        "exit code as bool",
        lambda d: d["run"].update(exit_code=True),
        "run.exit_code",
        "not an integer",
    ),
    (
        "null without a reason in the environment",
        lambda d: d["environment"]["memory"].update(total_bytes=None),
        "environment",
        "null without a collection_errors reason: memory.total_bytes",
    ),
    (
        "failed sample without a reason",
        lambda d: d["samples"][0].update(status="error"),
        "samples[0]",
        "needs an error",
    ),
    (
        "ok sample with an error",
        lambda d: d["samples"][0].update(error="odd"),
        "samples[0]",
        "has no error",
    ),
    (
        "zero resolution",
        lambda d: metric(d).update(resolution=0),
        f"{METRIC}.resolution",
        "greater than 0",
    ),
    (
        "negative resolution",
        lambda d: metric(d).update(resolution=-1.0),
        f"{METRIC}.resolution",
        "greater than 0",
    ),
    (
        "unknown sample phase",
        lambda d: d["samples"][0].update(phase="cooldown"),
        "samples[0].phase",
        "is not one of warmup, measure",
    ),
]


@pytest.mark.parametrize(
    ("change", "path", "problem"),
    [row[1:] for row in BAD_RESULTS],
    ids=[row[0] for row in BAD_RESULTS],
)
def test_inconsistent_results_are_rejected_with_a_path(
    change: Callable[[Doc], None], path: str, problem: str
) -> None:
    doc = fixture("result-v1-success.json")
    change(doc)
    assert problem in issues_of(doc)[path]


def test_a_bad_label_key_is_rejected() -> None:
    doc = fixture("result-v1-success.json")
    doc["labels"]["Bad Key"] = "x"
    assert "does not match" in issues_of(doc)["labels.Bad Key"]


def test_failed_run_keeps_its_numbers_but_says_why() -> None:
    document = io.parse_document(
        (RESULTS / "result-v1-failed.json").read_bytes(), source="failed.json"
    )
    assert isinstance(document, Result)
    assert document.run.status == "failed"
    assert document.run.error is not None
    assert document.cases[0].checks[0].status == "fail"
    assert document.cases[0].metrics[0].status == "available"
    assert document.cases[1].metrics[0].status == "error"
    assert document.cases[1].metrics[0].values == []


def test_a_baseline_only_wraps_a_successful_result() -> None:
    doc = fixture("baseline-v1.json")
    doc["result"] = fixture("result-v1-failed.json")
    assert "only a successful result" in issues_of(doc)[""]


def test_bad_baseline_name() -> None:
    doc = fixture("baseline-v1.json")
    doc["name"] = "../main"
    assert "does not match" in issues_of(doc)["name"]


@pytest.mark.parametrize(
    ("change", "path", "problem"),
    [
        (lambda d: d.update(verdict="fine"), "verdict", "is not one of error, regression"),
        (lambda d: d["metrics"][0].update(verdict="maybe"), "metrics[0].verdict", "is not one of"),
        (
            lambda d: d["metrics"][0].update(rel_delta_ci95_pct=[1.0]),
            "metrics[0].rel_delta_ci95_pct",
            "at least 2",
        ),
        (
            lambda d: d["compatibility"].update(status="unclear"),
            "compatibility.status",
            "is not one of",
        ),
    ],
)
def test_bad_comparisons_are_rejected(
    change: Callable[[Doc], None], path: str, problem: str
) -> None:
    doc = fixture("comparison-v1.json")
    change(doc)
    assert problem in issues_of(doc)[path]


# --- hostile files (SECURITY_MODEL T7) ---------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "problem"),
    [
        (b"not json", "JSON: line 1, column 1"),
        (b"[1, 2]", "must be a JSON object, not a list"),
        (b'{"kind": "netbench.result", "kind": "netbench.doctor"}', "duplicate key 'kind'"),
        (b'{"kind": NaN}', "NaN is not valid JSON"),
        (b'{"kind": -Infinity}', "-Infinity is not valid JSON"),
        (b'{"kind": "\xff"}', "not UTF-8 text"),
        (b"[" * 200_000, "nested too deeply"),
    ],
)
def test_hostile_or_broken_files_are_refused(raw: bytes, problem: str) -> None:
    with pytest.raises(DocumentError, match=problem):
        io.parse_document(raw, source="doc.json")


def test_files_over_the_size_limit_are_refused_before_parsing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert io.MAX_DOCUMENT_BYTES == 64 * 1024 * 1024
    monkeypatch.setattr(io, "MAX_DOCUMENT_BYTES", 10)
    path = tmp_path / "big.json"
    path.write_bytes(b"x" * 11)

    with pytest.raises(DocumentError, match="larger than the limit of 10 bytes"):
        io.load_document(path)


def test_missing_file_is_an_input_error(tmp_path: Path) -> None:
    with pytest.raises(DocumentError, match="cannot read") as exc:
        io.load_document(tmp_path / "nope.json")
    assert exc.value.exit_code == 2


def test_a_non_finite_number_cannot_be_written() -> None:
    doc = fixture("result-v1-success.json")
    metric(doc)["values"][0] = float("nan")
    with pytest.raises(ValueError, match="not a number or a string"):
        Result.model_validate(doc)


# --- atomic writes (NFR-REL-005, FR-RES-006) ----------------------------------------------------


def result() -> Result:
    document = io.parse_document(
        (RESULTS / "result-v1-success.json").read_bytes(), source="result.json"
    )
    assert isinstance(document, Result)
    return document


def test_save_then_load_gives_the_same_bytes(tmp_path: Path) -> None:
    target = tmp_path / "a" / "b" / "result.json"

    io.save_document(result(), target)

    assert target.read_bytes() == (RESULTS / "result-v1-success.json").read_bytes()
    assert io.load_document(target) == result()
    assert [p.name for p in target.parent.iterdir()] == ["result.json"]


def test_written_files_follow_the_umask(tmp_path: Path) -> None:
    old = os.umask(0o027)
    try:
        io.save_document(result(), tmp_path / "result.json")
    finally:
        os.umask(old)
    assert stat.S_IMODE((tmp_path / "result.json").stat().st_mode) == 0o640


@pytest.mark.parametrize("failing", ["fsync", "replace"])
def test_a_failed_write_keeps_the_old_file_and_leaves_no_temp_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failing: str
) -> None:
    target = tmp_path / "result.json"
    target.write_text("old\n")

    def broken(*args: object) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(os, failing, broken)

    with pytest.raises(HostEnvironmentError, match="No space left on device") as exc:
        io.save_document(result(), target)

    assert exc.value.exit_code == 3
    assert target.read_text() == "old\n"
    assert [p.name for p in tmp_path.iterdir()] == ["result.json"]


def test_an_interrupted_write_leaves_no_temp_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def interrupted(*args: object) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(os, "fsync", interrupted)

    with pytest.raises(KeyboardInterrupt):
        io.save_document(result(), tmp_path / "result.json")

    assert list(tmp_path.iterdir()) == []


def test_a_process_crash_before_the_rename_leaves_the_old_file_intact(tmp_path: Path) -> None:
    target = tmp_path / "result.json"
    target.write_text("old\n")
    script = textwrap.dedent(
        f"""
        import os
        from pathlib import Path
        from netbench_ci.results import io
        os.replace = lambda *args: os._exit(9)
        io.write_atomic(Path({str(target)!r}), b"new content")
        """
    )

    # Fixed argv with our own interpreter; no shell.
    crashed = subprocess.run(  # noqa: S603
        [sys.executable, "-c", script], check=False, capture_output=True, timeout=30
    )

    assert crashed.returncode == 9
    assert target.read_text() == "old\n"


def test_unwritable_directory_is_an_environment_error(tmp_path: Path) -> None:
    blocker = tmp_path / "file"
    blocker.write_text("")
    with pytest.raises(HostEnvironmentError, match="cannot write"):
        io.save_document(result(), blocker / "result.json")


def test_default_result_path() -> None:
    path = io.default_result_path(
        Path(".netbench"),
        "micro-xdp-pass",
        "2026-11-15T10:15:00.123Z",
        "1a2b3c4d-5e6f-4a7b-8c9d-0e1f2a3b4c5d",
    )
    assert path == Path(".netbench/results/micro-xdp-pass-20261115T101500Z-1a2b3c4d.json")


def test_format_timestamp() -> None:
    moment = datetime(2026, 11, 15, 10, 15, 0, 123456, tzinfo=UTC)
    assert format_timestamp(moment) == "2026-11-15T10:15:00.123Z"
    karachi = timezone(timedelta(hours=5))
    assert format_timestamp(moment.astimezone(karachi)) == "2026-11-15T10:15:00.123Z"
    with pytest.raises(ValueError, match="timezone"):
        format_timestamp(datetime(2026, 11, 15))


def test_schema_version_constant() -> None:
    assert SCHEMA_VERSION == "1.0"
