"""Generate ``tests/fixtures/results/``. Run this file to rewrite them, then review the diff.

The numbers are illustrative test data, not measurements. Hashes, environment and the normalized
scenario come from the real fixtures, so the documents are consistent with each other.
"""

import copy
import json
import statistics
from pathlib import Path
from typing import Any

from netbench_ci.adapters.bpf_test_run import BpfTestRunAdapter
from netbench_ci.results.models import DOCUMENT_MODELS
from netbench_ci.scenario import Overrides, load_scenario

FIXTURES = Path(__file__).parents[1] / "fixtures"
RESULTS = FIXTURES / "results"
RUN_ID = "1a2b3c4d-5e6f-4a7b-8c9d-0e1f2a3b4c5d"
CURRENT_RUN_ID = "2b3c4d5e-6f70-4b8c-9d0e-1f2a3b4c5d6e"
TOOL = {"name": "netbench-ci", "version": "0.2.0"}
Doc = dict[str, Any]


def summarize(values: list[float]) -> Doc:
    """BENCHMARK_METHODOLOGY § 4.1, written out here so fixtures do not depend on ``stats``."""
    q1, _, q3 = statistics.quantiles(values, n=4, method="inclusive")
    median = statistics.median(values)
    mean = statistics.fmean(values)
    stdev = statistics.stdev(values)
    iqr = q3 - q1
    return {
        "n": len(values),
        "median": median,
        "mean": mean,
        "stdev": stdev,
        "min": min(values),
        "max": max(values),
        "q1": q1,
        "q3": q3,
        "iqr": iqr,
        "mad": statistics.median(abs(x - median) for x in values),
        "cv_pct": None if mean == 0 else stdev / abs(mean) * 100,
        "outliers": [i for i, x in enumerate(values) if x < q1 - 1.5 * iqr or x > q3 + 1.5 * iqr],
    }


def available_metrics(ns: list[float], warmup_ns: list[float], action: str) -> list[Doc]:
    info = {m.name: m for m in BpfTestRunAdapter.info.metrics}

    def metric(name: str, values: list[Any], warmup: list[Any], summary: Doc | None) -> Doc:
        m = info[name]
        return {
            "name": m.name,
            "unit": m.unit,
            "direction": str(m.direction),
            "derived": m.derived,
            "method": m.method,
            "resolution": m.resolution,
            "status": "available",
            "reason": None,
            "warmup_values": warmup,
            "values": values,
            "summary": summary,
        }

    mpps = [1000 / x for x in ns]
    return [
        metric("prog_ns_per_packet", ns, warmup_ns, summarize(ns)),
        metric("prog_mpps_single_core", mpps, [1000 / x for x in warmup_ns], summarize(mpps)),
        metric("xdp_action", [action] * len(ns), [action] * len(warmup_ns), None),
    ]


def unavailable_metrics(status: str, reason: str) -> list[Doc]:
    return [
        {
            "name": m.name,
            "unit": m.unit,
            "direction": str(m.direction),
            "derived": m.derived,
            "method": m.method,
            "resolution": m.resolution,
            "status": status,
            "reason": reason,
            "warmup_values": [],
            "values": [],
            "summary": None,
        }
        for m in BpfTestRunAdapter.info.metrics
    ]


def sample(index: int, phase: str, case: str, load: int = 0, error: str | None = None) -> Doc:
    name = f"runs/{RUN_ID}/samples/{index:04d}-{phase}-{case}"
    return {
        "index": index,
        "phase": phase,
        "case": case,
        "load": load,
        "started_at": f"2026-11-15T10:15:{index + 1:02d}.000Z",
        "elapsed_s": 0.031,
        "status": "error" if error else "ok",
        "error": error,
        "raw": {"stdout": f"{name}.stdout", "stderr": f"{name}.stderr"},
    }


def success_result() -> Doc:
    # Two loads (ADR-0011): 3 + 2 measured samples, each load warmed up by one sample.
    overrides = Overrides(samples=5, loads=2, warmup_samples=1)
    loaded = load_scenario(
        FIXTURES / "scenarios/valid/micro-parse-drop.yaml",
        backends={"bpf_test_run": BpfTestRunAdapter.info},
        overrides=overrides,
        source="scenarios/micro-xdp-parse-drop.yaml",
    )
    normalized = loaded.normalized
    assert normalized.program is not None
    environment = json.loads((FIXTURES / "environment/ubuntu2404-root.json").read_text())
    environment["end"] = {
        "cpu.governors": {"performance": "0-3"},
        "cpu.freq_mhz": 2000,
        "load_avg": [1.22, 0.6, 0.3],
    }
    measured = {
        "udp-64": ([18.0, 18.0, 19.0, 18.0, 18.0], [19.0, 19.0]),
        "udp-1500": ([18.0, 19.0, 18.0, 18.0, 19.0], [20.0, 19.0]),
        "udp-other-port": ([17.0, 17.0, 18.0, 17.0, 17.0], [18.0, 18.0]),
    }
    cases = []
    samples = []
    for packet in normalized.packets:
        ns, warmup = measured[packet.name]
        action = str(packet.expect_action)
        cases.append(
            {
                "name": packet.name,
                "packet_sha256": packet.sha256,
                "packet_size": packet.size,
                "checks": [
                    {
                        "id": "expect_action",
                        "expected": action,
                        "observed": [action],
                        "status": "pass",
                    }
                ],
                "metrics": available_metrics(ns, warmup, action),
            }
        )
        for load, measured_indexes in enumerate((range(1, 4), range(5, 7))):
            samples.append(sample(measured_indexes[0] - 1, "warmup", packet.name, load))
            samples += [sample(i, "measure", packet.name, load) for i in measured_indexes]
    return {
        "kind": "netbench.result",
        "schema_version": "1.0",
        "tool": TOOL,
        "run": {
            "id": RUN_ID,
            "started_at": "2026-11-15T10:15:00.123Z",
            "finished_at": "2026-11-15T10:15:42.456Z",
            "status": "success",
            "exit_code": 0,
            "error": None,
            "overrides": {
                "samples": 5,
                "warmup_samples": 1,
                "repeat": None,
                "cpu": None,
                "loads": 2,
            },
            "argv_redacted": [
                "netbench",
                "run",
                "scenarios/micro-xdp-parse-drop.yaml",
                "--samples",
                "5",
                "--loads",
                "2",
                "--warmup",
                "1",
            ],
        },
        "labels": {"git_sha": "abc1234", "branch": "main"},
        "scenario": {
            "name": normalized.name,
            "file": loaded.source,
            "config_sha256": loaded.config_sha256,
            "comparability_sha256": loaded.comparability_sha256,
            "normalized": normalized.model_dump(mode="json"),
        },
        "program": {
            "name": normalized.program.name,
            "type": normalized.program.type,
            "object_path": "bpf/build/xdp_parse_drop.bpf.o",
            "object_sha256": normalized.program.object_sha256,
        },
        "backend": {
            "name": "bpf_test_run",
            "adapter_version": BpfTestRunAdapter.info.adapter_version,
            "tools": {"bpftool": "7.7.0", "libbpf": "1.7"},
        },
        "environment": environment,
        "cases": cases,
        "samples": samples,
        "warnings": [
            {
                "code": "load_avg_increased",
                "message": "1-minute load average rose from 0.12 to 1.22 during the run "
                "(other work on the host?)",
            }
        ],
        "cleanup": {
            "status": "ok",
            "resources": [  # the pin dir of each load (ADR-0011)
                {
                    "kind": "bpffs_pin_dir",
                    "id": "/sys/fs/bpf/netbench-1a2b3c4d",
                    "status": "removed",
                    "error": None,
                    "manual_hint": None,
                }
            ]
            * 2,
        },
    }


def failed_result(success: Doc) -> Doc:
    doc = copy.deepcopy(success)
    doc["run"].update(
        status="failed",
        exit_code=4,
        error={
            "type": "BackendError",
            "message": "functional check failed: udp-64 expected XDP_DROP, observed XDP_PASS",
            "hint": "the program's action changed; numbers from this run are not compared",
        },
    )
    first, second = doc["cases"][:2]
    first["checks"][0].update(observed=["XDP_PASS"], status="fail")
    action = first["metrics"][2]
    action["values"] = ["XDP_PASS"] * len(action["values"])
    action["warmup_values"] = ["XDP_PASS"] * len(action["warmup_values"])
    reason = "bpftool prog run exited 1: Error: failed to run program"
    second["checks"][0].update(observed=[], status="skip")
    second["metrics"] = unavailable_metrics("error", reason)
    for entry in doc["samples"]:
        if entry["case"] == "udp-1500":
            entry.update(status="error", error=reason)
    return doc


def interrupted_result(success: Doc) -> Doc:
    doc = copy.deepcopy(success)
    doc["run"].update(
        status="interrupted",
        exit_code=130,
        error={"type": "Interrupted", "message": "SIGINT received during warm-up", "hint": None},
    )
    doc["environment"]["end"] = None
    for case in doc["cases"]:
        case["checks"][0].update(observed=[], status="skip")
        case["metrics"] = unavailable_metrics("unavailable", "interrupted before any sample")
    doc["samples"] = []
    doc["warnings"] = []
    doc["cleanup"] = {
        "status": "failed",
        "resources": [
            {
                "kind": "bpffs_pin_dir",
                "id": "/sys/fs/bpf/netbench-1a2b3c4d",
                "status": "failed",
                "error": "Device or resource busy",
                "manual_hint": "sudo rm -r /sys/fs/bpf/netbench-1a2b3c4d",
            }
        ],
    }
    return doc


def baseline(success: Doc) -> Doc:
    return {
        "kind": "netbench.baseline",
        "schema_version": "1.0",
        "name": "main",
        "saved_at": "2026-11-15T10:20:00.000Z",
        "saved_by_tool_version": "0.2.0",
        "source_path": ".netbench/results/micro-xdp-parse-drop-20261115T101500Z-1a2b3c4d.json",
        "result": success,
    }


def comparison(success: Doc) -> Doc:
    threshold = {"regression_pct": 5.0, "regression_abs": 1.0, "improvement_pct": None}
    sha = success["program"]["object_sha256"]
    side = {"n": 5, "iqr": 0.0, "warmup_count": 2, "outlier_count": 0}
    return {
        "kind": "netbench.comparison",
        "schema_version": "1.0",
        "tool": TOOL,
        "created_at": "2026-11-15T10:30:00.000Z",
        "baseline": {
            "ref": "main",
            "run_id": RUN_ID,
            "labels": {"git_sha": "abc1234"},
            "program_sha256": sha,
            "repeat": 1000000,
        },
        "current": {
            "ref": ".netbench/results/current.json",
            "run_id": CURRENT_RUN_ID,
            "labels": {"git_sha": "def5678"},
            "program_sha256": "0" * 64,
            "repeat": 1000000,
        },
        "policy": {
            "thresholds": {"default": threshold},
            "noise": {"max_cv_pct": 5.0, "min_samples": 5},
            "allow_mismatch": ["kernel.release"],
            "allow_inconclusive": False,
            "bootstrap": {"resamples": 2000, "seed": 20261030, "confidence": 0.95},
        },
        "compatibility": {
            "status": "compatible_with_warnings",
            "mismatches": [
                {
                    "field": "environment.kernel.release",
                    "baseline": "6.8.0-45-generic",
                    "current": "6.12.1",
                    "severity": "strict",
                    "allowed": True,
                    "reason": None,
                },
                {
                    "field": "environment.cpu.governors",
                    "baseline": {"powersave": "0-15"},
                    "current": {"performance": "0-15"},
                    "severity": "warn",
                    "allowed": False,
                    "reason": None,
                },
            ],
        },
        "metrics": [
            {
                "case": "udp-64",
                "name": "prog_ns_per_packet",
                "unit": "ns",
                "method": "bpf_prog_test_run duration (kernel average over repeat), via bpftool",
                "direction": "lower_is_better",
                "gating": True,
                "baseline": {**side, "median": 18.0, "cv_pct": 2.45},
                "current": {**side, "median": 20.0, "cv_pct": 2.1},
                "abs_delta": 2.0,
                "rel_delta_pct": 11.11,
                "rel_delta_ci95_pct": [5.56, 16.67],
                "threshold": threshold,
                "verdict": "regression",
                "reasons": ["worse by 11.11% (≥ 5%) and 2 ns (≥ 1 ns); CI excludes 0"],
            },
            {
                "case": "udp-64",
                "name": "prog_mpps_single_core",
                "unit": "Mpps",
                "method": "1000 / prog_ns_per_packet per sample",
                "direction": "higher_is_better",
                "gating": False,
                "baseline": {**side, "median": 55.56, "cv_pct": 2.4},
                "current": {**side, "median": 50.0, "cv_pct": 2.1},
                "abs_delta": -5.56,
                "rel_delta_pct": -10.0,
                "rel_delta_ci95_pct": None,
                "threshold": None,
                "verdict": "info",
                "reasons": ["derived metric; never gates"],
            },
        ],
        "verdict": "regression",
        "exit_code": 1,
        "warnings": [],
    }


def doctor_report() -> Doc:
    return {
        "kind": "netbench.doctor",
        "schema_version": "1.0",
        "tool": TOOL,
        "backend": "bpf_test_run",
        "strict": False,
        "checks": [
            {
                "id": "bpf.jit",
                "title": "BPF JIT enabled",
                "status": "ok",
                "required": True,
                "detail": "bpf_jit_enable=1",
                "remediation": None,
            },
            {
                "id": "privileges.capabilities",
                "title": "Privileges to load BPF",
                "status": "fail",
                "required": True,
                "detail": "missing CAP_BPF, CAP_NET_ADMIN, CAP_PERFMON (not root)",
                "remediation": "run benchmarks with: sudo netbench run …",
            },
        ],
        "summary": {"ok": 1, "warn": 0, "fail": 1, "skip": 0},
        "exit_code": 3,
    }


def validation_report(success: Doc) -> Doc:
    return {
        "kind": "netbench.validation",
        "schema_version": "1.0",
        "file": "scenarios/micro-xdp-parse-drop.yaml",
        "valid": True,
        "config_sha256": success["scenario"]["config_sha256"],
        "comparability_sha256": success["scenario"]["comparability_sha256"],
        "normalized": success["scenario"]["normalized"],
        "warnings": [],
        "errors": [],
    }


def plan_document() -> Doc:
    pin_dir = "/sys/fs/bpf/netbench-1a2b3c4d"
    return {
        "kind": "netbench.plan",
        "schema_version": "1.0",
        "tool": TOOL,
        "scenario": "micro-xdp-parse-drop",
        "backend": "bpf_test_run",
        "run_id": RUN_ID,
        "privileges": {
            "required": ["CAP_BPF", "CAP_NET_ADMIN", "CAP_PERFMON"],
            "status": "ok",
            "running_as_root": True,
            "have": ["CAP_BPF", "CAP_NET_ADMIN", "CAP_PERFMON", "CAP_SYS_ADMIN"],
            "missing": [],
            "reason": None,
        },
        "actions": [
            {
                "kind": "create",
                "description": f"bpffs dir {pin_dir}",
                "argv": None,
                "times": 1,
                "changes_host": True,
                "requires_opt_in": None,
            },
            {
                "kind": "exec",
                "description": "load the programs",
                "argv": [
                    "bpftool", "prog", "loadall", "bpf/build/xdp_parse_drop.bpf.o", pin_dir,
                    "type", "xdp",
                ],
                "times": 1,
                "changes_host": True,
                "requires_opt_in": None,
            },
            {
                "kind": "sysctl",
                "description": "enable kernel.bpf_stats_enabled (restored afterwards)",
                "argv": None,
                "times": 1,
                "changes_host": True,
                "requires_opt_in": "--allow-sysctl",
            },
            {
                "kind": "exec",
                "description": "run one sample",
                "argv": [
                    "bpftool", "-j", "prog", "run", "pinned", f"{pin_dir}/xdp_parse_drop",
                    "data_in", "<pkt>", "repeat", "1000000",
                ],
                "times": 26,
                "changes_host": False,
                "requires_opt_in": None,
            },
            {
                "kind": "cleanup",
                "description": f"remove {pin_dir} (and pins inside)",
                "argv": None,
                "times": 1,
                "changes_host": True,
                "requires_opt_in": None,
            },
        ],
    }  # fmt: skip


def baseline_list() -> Doc:
    return {
        "kind": "netbench.baseline_list",
        "schema_version": "1.0",
        "baselines": [
            {
                "name": "broken",
                "status": "invalid",
                "reason": "JSON: line 1, column 3: Expecting property name",
                "saved_at": None,
                "scenario": None,
                "backend": None,
            },
            {
                "name": "main",
                "status": "ok",
                "reason": None,
                "saved_at": "2026-11-15T10:20:00.000Z",
                "scenario": "micro-xdp-parse-drop",
                "backend": "bpf_test_run",
            },
        ],
    }


def newer_minor(success: Doc) -> Doc:
    doc = copy.deepcopy(success)
    doc["schema_version"] = "1.9"
    doc["from_the_future"] = {"a": 1}
    doc["run"]["from_the_future"] = True
    doc["cases"][0]["metrics"][0]["from_the_future"] = [1, 2]
    doc["environment"]["cpu"]["from_the_future"] = "x"
    return doc


def as_written(doc: Doc) -> str:
    return DOCUMENT_MODELS[doc["kind"]].model_validate(doc).to_json() + "\n"


def _raw(doc: Doc) -> str:
    return json.dumps(doc, indent=2, ensure_ascii=False) + "\n"


def build_fixtures() -> dict[str, str]:
    """Every generated fixture: file name → exact text."""
    success = success_result()
    return {
        "result-v1-success.json": as_written(success),
        "result-v1-failed.json": as_written(failed_result(success)),
        "result-v1-interrupted.json": as_written(interrupted_result(success)),
        "baseline-v1.json": as_written(baseline(success)),
        "comparison-v1.json": as_written(comparison(success)),
        "doctor-v1.json": as_written(doctor_report()),
        "validation-v1.json": as_written(validation_report(success)),
        "plan-v1.json": as_written(plan_document()),
        "baseline-list-v1.json": as_written(baseline_list()),
        "result-v1-newer-minor.json": _raw(newer_minor(success)),
        "result-v2-unknown-major.json": _raw(
            {
                "kind": "netbench.result",
                "schema_version": "2.0",
                "tool": TOOL,
                "renamed_in_v2": True,
            }
        ),
    }


if __name__ == "__main__":
    RESULTS.mkdir(parents=True, exist_ok=True)
    for name, text in build_fixtures().items():
        (RESULTS / name).write_text(text, encoding="utf-8")
