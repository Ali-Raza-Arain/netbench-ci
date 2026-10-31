"""Generate the inputs of ``tests/fixtures/results/pairs/``: two results per verdict case.

Run this file to rewrite them, then ``pytest --update-golden`` for the expected outputs, and review
the diff. The numbers are illustrative test data, not measurements.
"""

import copy
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from helpers.result_fixtures import (
    CURRENT_RUN_ID,
    RESULTS,
    RUN_ID,
    Doc,
    as_written,
    available_metrics,
    success_result,
    summarize,
    unavailable_metrics,
)

PAIRS = RESULTS / "pairs"
NS = "prog_ns_per_packet"
MPPS = "prog_mpps_single_core"
_STEADY = [100.0, 100.0, 101.0, 100.0, 100.0]
_SLOWER = [120.0, 120.0, 121.0, 120.0, 120.0]
_FASTER = [80.0, 80.0, 81.0, 80.0, 80.0]
_NOISY = [80.0, 120.0, 100.0, 90.0, 110.0]
_FEW = [100.0, 100.0, 101.0]
_ZERO = [0.0, 0.0, 0.0, 0.0, 0.0]
_TOOLS = {
    "bpftool": "7.6.0",
    "clang": "18.1.3",
    "iproute2": "6.1.0",
    "libbpf": "1.6",
    "xdp_tools": "1.4.2",
}
_NEWER_TOOLS = {
    "bpftool": "7.7.0",
    "clang": "19.1.0",
    "iproute2": "6.8.0",
    "libbpf": "1.7",
    "xdp_tools": "1.5.0",
}
_FIRST_CASE = "udp-64"
_ALL_CASES = ("udp-64", "udp-1500", "udp-other-port")


@dataclass(frozen=True, slots=True)
class Pair:
    """One verdict case: the two results, and what ``compare`` is given besides them."""

    baseline: Doc
    current: Doc
    args: tuple[str, ...] = ()


def _result(
    success: Doc, run_id: str, git_sha: str, measured: Mapping[str, Sequence[float]]
) -> Doc:
    """``success`` with other numbers. A case not in ``measured`` is steady."""
    doc = copy.deepcopy(success)
    doc["run"]["id"] = run_id
    doc["labels"]["git_sha"] = git_sha
    doc["samples"] = []  # compare does not read them, and 24 files should stay readable
    for case in doc["cases"]:
        action = case["metrics"][2]["values"][0]
        ns = list(measured.get(case["name"], _STEADY))
        case["metrics"] = available_metrics(ns, [], action)
    return doc


def _everywhere(values: Sequence[float]) -> dict[str, Sequence[float]]:
    return dict.fromkeys(_ALL_CASES, values)


def _other_kernel(doc: Doc) -> Doc:
    doc["environment"]["kernel"]["release"] = "6.12.1"
    return doc


def _with_tools(doc: Doc, versions: Mapping[str, str]) -> Doc:
    doc["environment"]["tools"] = dict(versions)
    return doc


def _with_zero_ns(doc: Doc) -> Doc:
    """A median of 0. There is no rate to derive from it, so that metric is not there."""
    for case in doc["cases"]:
        ns, _, action = case["metrics"]
        ns.update(values=_ZERO, summary=summarize(_ZERO))
        case["metrics"] = [ns, action]
    return doc


def _with_failed_metric(doc: Doc, case_name: str) -> Doc:
    reason = "bpftool prog run exited 1: Error: failed to run program"
    for case in doc["cases"]:
        if case["name"] == case_name:
            case["metrics"][0] = unavailable_metrics("error", reason)[0]
    return doc


def _without_ns(doc: Doc) -> Doc:
    """The scenario selects only the derived metric, which is not part of the comparability hash."""
    doc["scenario"]["normalized"]["metrics"] = [MPPS]
    for case in doc["cases"]:
        case["metrics"] = [metric for metric in case["metrics"] if metric["name"] != NS]
    return doc


def build_pairs() -> dict[str, Pair]:
    """Every case of TESTING_STRATEGY § 4."""
    success = success_result()

    def baseline(measured: Mapping[str, Sequence[float]] | None = None) -> Doc:
        return _result(success, RUN_ID, "abc1234", measured or {})

    def current(measured: Mapping[str, Sequence[float]] | None = None) -> Doc:
        return _result(success, CURRENT_RUN_ID, "def5678", measured or {})

    return {
        "pass": Pair(
            baseline(),
            current(
                {
                    "udp-1500": [102.0, 102.0, 103.0, 102.0, 102.0],  # worse, under the threshold
                    "udp-other-port": [99.0, 99.0, 100.0, 99.0, 99.0],  # better, under it too
                }
            ),
        ),
        "regression": Pair(baseline(), current({_FIRST_CASE: _SLOWER})),
        "improvement": Pair(baseline(), current({_FIRST_CASE: _FASTER})),
        "inconclusive-noise": Pair(baseline(), current({_FIRST_CASE: _NOISY})),
        "inconclusive-few-samples": Pair(baseline(), current(_everywhere(_FEW))),
        "inconclusive-ci-spans-zero": Pair(
            baseline({_FIRST_CASE: [95.0, 98.0, 100.0, 102.0, 105.0]}),
            current({_FIRST_CASE: [97.0, 103.0, 106.0, 108.0, 110.0]}),
        ),
        "incompatible-kernel": Pair(baseline(), _other_kernel(current(_everywhere(_SLOWER)))),
        "incompatible-allowed-kernel": Pair(
            _with_tools(baseline(), _TOOLS),
            _with_tools(_other_kernel(current(_everywhere(_SLOWER))), _NEWER_TOOLS),
            ("--allow-mismatch", "kernel.release"),
        ),
        "zero-baseline": Pair(_with_zero_ns(baseline()), current()),
        "metric-error": Pair(baseline(), _with_failed_metric(current(), _FIRST_CASE)),
        "missing-metric": Pair(baseline(), _without_ns(current())),
        "derived-only": Pair(_without_ns(baseline()), _without_ns(current())),
    }


def build_inputs() -> dict[str, str]:
    """Every generated input: path under ``pairs/`` → exact text."""
    files: dict[str, str] = {}
    for name, pair in build_pairs().items():
        documents: dict[str, Any] = {"baseline": pair.baseline, "current": pair.current}
        for side, document in documents.items():
            files[f"{name}/{side}.json"] = as_written(document)
    return files


if __name__ == "__main__":
    for relative, text in build_inputs().items():
        target = PAIRS / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
