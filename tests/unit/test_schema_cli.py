# Covers: FR-RES-002, FR-CFG-001
"""``netbench schema``: JSON Schema of every document, checked by a real validator."""

import json
import subprocess
from pathlib import Path
from typing import Any

import jsonschema
import pytest
import yaml
from helpers.golden import assert_golden
from helpers.result_fixtures import RESULTS

from netbench_ci import cli

SCHEMAS = RESULTS / "schema"
SCENARIOS = Path(__file__).parents[1] / "fixtures" / "scenarios"
KINDS = [
    "result",
    "baseline",
    "comparison",
    "scenario",
    "doctor",
    "validation",
    "plan",
    "baseline_list",
]


def schema_of(kind: str, capsys: pytest.CaptureFixture[str]) -> dict[str, Any]:
    capsys.readouterr()
    assert cli.main(["schema", kind]) == 0
    schema: dict[str, Any] = json.loads(capsys.readouterr().out)
    return schema


def validator(kind: str, capsys: pytest.CaptureFixture[str]) -> jsonschema.Draft202012Validator:
    schema = schema_of(kind, capsys)
    jsonschema.Draft202012Validator.check_schema(schema)
    return jsonschema.Draft202012Validator(schema)


def test_the_cli_offers_every_kind() -> None:
    assert list(cli.SCHEMA_KINDS) == KINDS


@pytest.mark.parametrize("kind", KINDS)
def test_schema_output_is_pinned_by_a_golden_file(
    kind: str, capsys: pytest.CaptureFixture[str], update_golden: bool
) -> None:
    assert cli.main(["schema", kind]) == 0
    assert_golden(SCHEMAS / f"{kind}.json", capsys.readouterr().out, update=update_golden)


@pytest.mark.parametrize("kind", KINDS)
def test_schemas_are_valid_json_schema_with_a_dialect(
    kind: str, capsys: pytest.CaptureFixture[str]
) -> None:
    schema = schema_of(kind, capsys)
    assert schema["$schema"] == "https://json-schema.org/draft/2020-12/schema"
    jsonschema.Draft202012Validator.check_schema(schema)


def test_schema_has_no_side_effects(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def forbidden(*args: object, **kwargs: object) -> None:
        raise AssertionError("schema must not start a process")

    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.chdir(tmp_path)

    schema_of("result", capsys)

    assert list(tmp_path.iterdir()) == []


def test_unknown_kind_is_a_usage_error(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["schema", "nope"]) == 2
    assert "invalid choice" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("kind", "name"),
    [
        ("result", "result-v1-success.json"),
        ("result", "result-v1-failed.json"),
        ("result", "result-v1-interrupted.json"),
        ("baseline", "baseline-v1.json"),
        ("comparison", "comparison-v1.json"),
        ("doctor", "doctor-v1.json"),
        ("validation", "validation-v1.json"),
        ("plan", "plan-v1.json"),
        ("baseline_list", "baseline-list-v1.json"),
    ],
)
def test_fixtures_validate_against_the_exported_schema(
    kind: str, name: str, capsys: pytest.CaptureFixture[str]
) -> None:
    document = json.loads((RESULTS / name).read_text(encoding="utf-8"))
    validator(kind, capsys).validate(document)


def test_required_fields_are_required_by_the_schema(capsys: pytest.CaptureFixture[str]) -> None:
    document = json.loads((RESULTS / "result-v1-success.json").read_text(encoding="utf-8"))
    del document["kind"]
    assert not validator("result", capsys).is_valid(document)


@pytest.mark.parametrize("backend", [[], ["--backend", "bpf_test_run"]])
def test_doctor_json_validates_against_the_doctor_schema(
    backend: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    # T1.1 acceptance, added here because `netbench schema` exists now. Real host, read-only.
    check = validator("doctor", capsys)
    capsys.readouterr()

    cli.main(["doctor", "--json", *backend])

    check.validate(json.loads(capsys.readouterr().out))


@pytest.mark.parametrize("scenario", ["valid/micro-parse-drop.yaml", "invalid/many-errors.yaml"])
def test_validate_json_validates_against_the_validation_schema(
    scenario: str, capsys: pytest.CaptureFixture[str]
) -> None:
    check = validator("validation", capsys)
    capsys.readouterr()

    cli.main(["validate", str(SCENARIOS / scenario), "--json"])

    check.validate(json.loads(capsys.readouterr().out))


@pytest.mark.parametrize("path", sorted((SCENARIOS / "valid").glob("*.yaml")), ids=lambda p: p.stem)
def test_valid_scenarios_validate_against_the_scenario_schema(
    path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    validator("scenario", capsys).validate(yaml.safe_load(path.read_text(encoding="utf-8")))


def test_the_scenario_schema_rejects_unknown_keys_and_marks_only_the_required_fields(
    capsys: pytest.CaptureFixture[str],
) -> None:
    schema = schema_of("scenario", capsys)
    assert sorted(schema["required"]) == ["backend", "name", "schema_version"]
    document = yaml.safe_load((SCENARIOS / "invalid/many-errors.yaml").read_text(encoding="utf-8"))
    assert not validator("scenario", capsys).is_valid(document)
