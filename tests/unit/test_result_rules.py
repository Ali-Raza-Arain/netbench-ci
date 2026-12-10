# Covers: FR-RES-003, FR-CMP-001, FR-RUN-006
"""What a result must hold before anything is compared with it. A bad file gets exit 2, not 70."""

import copy
import json
from pathlib import Path
from typing import Any

import pytest
from helpers.result_fixtures import RESULTS

from netbench_ci.issues import DocumentError
from netbench_ci.results.io import parse_document
from netbench_ci.results.models import Result
from netbench_ci.scenario import Run

SUCCESS = json.loads((RESULTS / "result-v1-success.json").read_text(encoding="utf-8"))
FAILED = json.loads((RESULTS / "result-v1-failed.json").read_text(encoding="utf-8"))


def refused(document: dict[str, Any], fragment: str) -> None:
    with pytest.raises(DocumentError, match=fragment) as caught:
        parse_document(json.dumps(document).encode("utf-8"), source="result.json")

    assert caught.value.exit_code == 2


def normalized(document: dict[str, Any]) -> dict[str, Any]:
    return document["scenario"]["normalized"]


@pytest.mark.parametrize("value", [None, 5, "prog_ns_per_packet", [1], {"a": 1}])
def test_selected_metrics_must_be_a_list_of_names(value: Any) -> None:
    document = copy.deepcopy(SUCCESS)
    normalized(document)["metrics"] = value

    refused(document, "metrics")


@pytest.mark.parametrize("key", ["metrics", "thresholds", "noise"])
def test_what_compare_needs_cannot_be_missing(key: str) -> None:
    document = copy.deepcopy(SUCCESS)
    del normalized(document)[key]

    refused(document, key)


def test_thresholds_need_a_default() -> None:
    document = copy.deepcopy(SUCCESS)
    del normalized(document)["thresholds"]["default"]

    refused(document, "default")


@pytest.mark.parametrize(
    "value", [None, 5, {"regression_pct": "x"}, {"regression_pct": -1.0}], ids=str
)
def test_a_threshold_must_be_usable(value: Any) -> None:
    document = copy.deepcopy(SUCCESS)
    normalized(document)["thresholds"]["default"] = value

    refused(document, "thresholds")


@pytest.mark.parametrize("value", [None, 5, {"max_cv_pct": -1.0, "min_samples": 5}], ids=str)
def test_noise_settings_must_be_usable(value: Any) -> None:
    document = copy.deepcopy(SUCCESS)
    normalized(document)["noise"] = value

    refused(document, "noise")


def test_a_metric_name_appears_once_in_a_case() -> None:
    document = copy.deepcopy(SUCCESS)
    metrics = document["cases"][0]["metrics"]
    metrics.append(copy.deepcopy(metrics[0]))

    refused(document, "more than once")


def test_a_case_name_appears_once() -> None:
    document = copy.deepcopy(SUCCESS)
    document["cases"].append(copy.deepcopy(document["cases"][0]))

    refused(document, "more than once")


def test_a_successful_case_holds_every_metric_its_scenario_selects() -> None:
    document = copy.deepcopy(SUCCESS)
    del document["cases"][0]["metrics"][0]

    refused(document, "prog_ns_per_packet")


def test_a_failed_case_may_lack_a_selected_metric() -> None:
    document = copy.deepcopy(FAILED)
    del document["cases"][0]["metrics"][0]

    assert isinstance(parse_document(json.dumps(document).encode(), source="r"), Result)


def limit_of(field: str) -> int:
    for item in Run.model_fields[field].metadata:
        if hasattr(item, "le"):
            return int(item.le)
    raise AssertionError(field)


def limit(field: str) -> int:
    """The most values a scenario can ask for: warm-up runs once per load (ADR-0011)."""
    return limit_of(field) * (limit_of("loads") if field == "warmup_samples" else 1)


@pytest.mark.parametrize(
    ("key", "field"), [("values", "samples"), ("warmup_values", "warmup_samples")]
)
def test_no_more_values_than_a_scenario_can_ask_for(key: str, field: str) -> None:
    # A 64 MiB file could otherwise hold millions, each resampled 2000 times.
    document = copy.deepcopy(SUCCESS)
    metric = document["cases"][0]["metrics"][0]
    metric[key] = [18.0] * (limit(field) + 1)
    if key == "values":
        metric["summary"]["n"] = len(metric[key])  # so that only the limit can refuse it

    refused(document, f"more than {limit(field)} entries")


def test_the_limits_allow_the_most_a_scenario_can_ask_for() -> None:
    document = copy.deepcopy(SUCCESS)
    document["cases"][0]["metrics"][0]["warmup_values"] = [18.0] * limit("warmup_samples")

    assert isinstance(parse_document(json.dumps(document).encode(), source="r"), Result)


def test_the_committed_fixtures_still_load() -> None:
    for name in sorted(path.name for path in Path(RESULTS).glob("result-v1-*.json")):
        parse_document((RESULTS / name).read_bytes(), source=name)
