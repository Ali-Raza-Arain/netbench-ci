# Result, Baseline and Comparison Schema (v1)

Status: Draft v1, implemented (T1.7). Source of truth: the Pydantic models in
`netbench_ci/results/models.py`; `results/io.py` loads and saves them. `netbench schema …` exports
JSON Schema from them, and golden files pin that output. This document and the models must agree.
Fixtures for every document kind live in `tests/fixtures/results/`.

## 1. Design rules

- Every document has `kind` and `schema_version` (`"MAJOR.MINOR"`).
- Every number has a unit (metric level) and comes with its sample count.
- Missing data: `null` + reason (`collection_errors`, metric `reason`). Never a fake `0`.
- Timestamps: UTC, RFC 3339 with `Z`, millisecond precision.
- Paths: relative to the working directory. A file outside it is only its name: `../../home/you/x.o`
  would give away the home directory. Hashes identify what the name cannot.
- No environment variables, secrets or hostname (unless `--record-hostname`).
- Key order follows the model field order. Indentation is 2 spaces. UTF-8.

## 2. Result (`kind: netbench.result`)

```json
{
  "kind": "netbench.result",
  "schema_version": "1.0",
  "tool": { "name": "netbench-ci", "version": "0.2.0" },
  "run": {
    "id": "1a2b3c4d-5e6f-4a7b-8c9d-0e1f2a3b4c5d",
    "started_at": "2026-11-15T10:15:00.123Z",
    "finished_at": "2026-11-15T10:15:42.456Z",
    "status": "success",
    "exit_code": 0,
    "error": null,
    "overrides": { "samples": null, "warmup_samples": null, "repeat": null, "cpu": null, "loads": null },
    "argv_redacted": ["netbench", "run", "scenarios/micro-xdp-parse-drop.yaml"]
  },
  "labels": { "git_sha": "abc1234", "branch": "main" },
  "scenario": {
    "name": "micro-xdp-parse-drop",
    "file": "scenarios/micro-xdp-parse-drop.yaml",
    "config_sha256": "…64 hex…",
    "comparability_sha256": "…64 hex…",
    "normalized": { "...": "full normalized scenario, see SCENARIO_SPEC" }
  },
  "program": {
    "name": "xdp_parse_drop",
    "type": "xdp",
    "object_path": "bpf/build/xdp_parse_drop.bpf.o",
    "object_sha256": "…64 hex…"
  },
  "backend": {
    "name": "bpf_test_run",
    "adapter_version": "1",
    "tools": { "bpftool": "7.4.0", "libbpf": "1.4" }
  },
  "environment": { "...": "see § 2.1" },
  "cases": [
    {
      "name": "udp-64",
      "packet_sha256": "…",
      "packet_size": 64,
      "checks": [
        { "id": "expect_action", "expected": "XDP_DROP", "observed": ["XDP_DROP"], "status": "pass" }
      ],
      "metrics": [
        {
          "name": "prog_ns_per_packet",
          "unit": "ns",
          "direction": "lower_is_better",
          "derived": false,
          "method": "bpf_prog_test_run duration (kernel average over repeat), via bpftool prog run",
          "resolution": 1.0,
          "status": "available",
          "reason": null,
          "warmup_values": [19.0, 18.0, 18.0],
          "values": [18.0, 18.0, 19.0, 18.0, 18.0, 18.0, 17.0, 18.0, 18.0, 18.0],
          "summary": {
            "n": 10, "median": 18.0, "mean": 18.0, "stdev": 0.471, "min": 17.0, "max": 19.0,
            "q1": 18.0, "q3": 18.0, "iqr": 0.0, "mad": 0.0, "cv_pct": 2.62,
            "outliers": [2, 6]
          }
        },
        {
          "name": "prog_mpps_single_core",
          "unit": "Mpps",
          "direction": "higher_is_better",
          "derived": true,
          "method": "1000 / prog_ns_per_packet per sample",
          "resolution": null,
          "status": "available",
          "reason": null,
          "warmup_values": [52.63, 55.56, 55.56],
          "values": [55.56, 55.56, 52.63, 55.56, 55.56, 55.56, 58.82, 55.56, 55.56, 55.56],
          "summary": { "...": "same shape" }
        }
      ]
    }
  ],
  "samples": [
    {
      "index": 0, "phase": "warmup", "case": "udp-64", "load": 0,
      "started_at": "2026-11-15T10:15:01.000Z", "elapsed_s": 0.031,
      "status": "ok",
      "error": null,
      "raw": { "stdout": "runs/1a2b…/samples/0000-warmup-udp-64.stdout", "stderr": "runs/1a2b…/samples/0000-warmup-udp-64.stderr" }
    }
  ],
  "warnings": [
    { "code": "cpu_governor_changed", "message": "CPU governors changed during the run: performance: 0-3 → powersave: 0-3" }
  ],
  "cleanup": {
    "status": "ok",
    "resources": [
      { "kind": "bpffs_pin_dir", "id": "/sys/fs/bpf/netbench-1a2b3c4d", "status": "removed", "error": null, "manual_hint": null }
    ]
  }
}
```

All values above are illustrative, not benchmark claims.

Field notes:
- `run.status`: `success` | `failed` | `interrupted`. `failed`/`interrupted` carry
  `error: {type, message, hint}` and a non-zero `exit_code`. `success` has no `error` and exit code 0,
  or 6 when it measured fine but cleanup failed. A `success` has at least one case and no failed check.
  `error.type` `PartnerFailed`: a run of `netbench ab` that was stopped because the other run failed.
- `run.argv_redacted`: anything that looks like a credential (matches
  `(?i)(token|secret|passw(or)?d|pass|pwd|key|auth|credential)=`) is replaced with `***`. A label that
  matches is refused before the run, so `labels` never holds one (FR-RUN-011).
- `run.error.message` and sample errors repeat what the backend or the system said, which can name a path.
- `run.exit_code` is the exit code of the run as far as it could be known when the file was written. The
  process can only differ if the file itself could not be written.
- `scenario.file`: the scenario path as given on the command line, or `builtin:<name>`. For a
  built-in scenario, `program.object_path` is relative to the packaged `_builtin/` directory
  ([SCENARIO_SPEC § 6](SCENARIO_SPEC.md#6-built-in-scenarios)).
- `cases[]`: one per packet. Metrics are per case. Micro mode always has ≥ 1 case. Lab mode has
  one case named `default`.
- `metrics[].status`: `available` | `unsupported` | `unavailable` | `invalid` | `error`. If not
  `available`: `values: []`, `warmup_values: []`, `summary: null`, and `reason` is required. If
  `available`: `reason` is `null`, `values` is not empty, and `summary.n` equals its length.
- `metrics[].resolution`: the smallest step the source reports, in `unit`, or `null` when the adapter declares none
  (always `null` for a derived metric). Greater than 0. From the adapter (ADAPTER_SPEC `MetricSpec.resolution`).
  `compare` does not call a side too noisy when its stdev is at most this (BENCHMARK_METHODOLOGY § 4.2 rule 4).
- `metrics[].values`: numbers, or text for a metric of unit `action` (`xdp_action`, values like
  `XDP_DROP`), never a mix. A text metric has `summary: null`. NaN and infinity are never valid. A finished
  run in which a case has no selected metric with numbers is `failed` (FR-RUN-006). At most 1,000 values and
  100 warm-up values, the limits of `run.samples` and `run.warmup_samples`.
- `cases[]`: at most 16, as a scenario's packets, and at most 32 metrics in a case. Each gating metric costs a
  bootstrap in `compare`, so a hostile file must not be able to ask for hours of work.
- `cases[]`: names are unique, and so are metric names within a case. A `success` holds every metric its scenario
  selects. `scenario.normalized` must have `metrics`, `thresholds` with `default`, and `noise`: `compare` uses them.
- `summary.outliers`: indices into `values` beyond Tukey fences (1.5×IQR). Reported only, never removed.
- `summary.cv_pct`: never negative. `null` when the mean is 0, with a `cv_undefined` entry in `warnings`
  naming the case and metric (BENCHMARK_METHODOLOGY § 4.1).
- `checks[].status`: `pass` | `fail` | `skip`. Any `fail` → `run.status = failed`, exit 4. `observed` covers
  warm-up and measured samples. `skip` means no expectation, or a run that stopped before one could be checked.
  On a run that finished, an expectation that could not be checked in every sample is a `fail`.
- `metrics[]` after a failed sample: the status and reason of the first bad sample and no numbers, since a
  summary of the rest would hide it (NFR-REL-003). A run that was interrupted keeps what it measured until then.
- `samples[].status`: `ok` | `error`. An `error` sample has the reason in `error`; an `ok` one has `null`.
- `samples[].index` counts warm-up and measured samples together, per case, across all loads. A run stops at its
  first failed sample (FR-RUN-007), so a failed result can hold fewer samples than the scenario asked for.
- `samples[].load`: which fresh load of the program took the sample, from 0 (ADR-0011). Every load has its own
  warm-up samples. The samples of one case and phase are stored in running order, the same order as the metric's
  `values` (or `warmup_values`), so the n-th measured sample of a case gave the n-th value. A result written before
  ADR-0011 has no `load`: it reads as 0, one load. `run.overrides.loads` is likewise optional.
- `warnings[].code`: from the environment (`cpu_governor_changed`, `cpu_freq_changed`, `load_avg_increased`),
  from statistics (`cv_undefined`), `scenario` for a scenario warning, or the id of a backend check that warned.
- `cleanup.status`: `ok` | `failed` | `not_needed`. `resources[].status`: `removed` | `restored` |
  `failed` | `already_gone`. `cleanup.status` is `failed` exactly when a resource failed, so it can
  never hide one, and a failed resource has an `error`. `not_needed` has no resources.
- Formats: `run.id` is a UUIDv4, hashes are 64 lowercase hex digits, label keys match
  `^[a-z][a-z0-9_.-]{0,63}$` and label values are at most 256 characters (FR-RUN-011).

### 2.1 environment

Collected at run start. Fields marked *(v)* are volatile and also collected at the end
(`environment.end`). The compatibility severity is defined in
[BENCHMARK_METHODOLOGY § 5](../engineering/BENCHMARK_METHODOLOGY.md#5-compatibility-rules).

| Path | Source | Example |
|---|---|---|
| `os.name` | `platform.system()` | `Linux` |
| `os.distro_id`, `os.distro_version`, `os.pretty_name` | `/etc/os-release` | `ubuntu`, `24.04` |
| `kernel.release` | `uname -r` (`os.uname()`) | `6.8.0-45-generic` |
| `kernel.version` | `os.uname().version` | `#45-Ubuntu SMP …` |
| `kernel.cmdline` | `/proc/cmdline` | `… isolcpus=2-3 mitigations=auto` |
| `arch` | `os.uname().machine` | `x86_64` |
| `cpu.model` | `/proc/cpuinfo` `model name` (or `CPU part` on arm64) | `AMD Ryzen 7 5800X` |
| `cpu.logical_count`, `cpu.online` | `os.cpu_count()`, `/sys/devices/system/cpu/online` | `16`, `0-15` |
| `cpu.smt_active` | `/sys/devices/system/cpu/smt/active` | `true` |
| `cpu.governors` *(v)* | `/sys/devices/system/cpu/cpu*/cpufreq/scaling_governor` (summarized: `{governor: [cpus]}`) | `{"performance": "0-15"}` |
| `cpu.boost` | `/sys/devices/system/cpu/cpufreq/boost` or `intel_pstate/no_turbo` | `enabled` \| `disabled` |
| `cpu.freq_mhz` *(v)* | `scaling_cur_freq` of the pinned CPU | `4650` |
| `cpu.affinity` | effective affinity of the measurement | `[2]` |
| `numa.nodes` | `/sys/devices/system/node/online` | `0` |
| `memory.total_bytes` | `/proc/meminfo` | `33554432000` |
| `virtualization` | `/proc/cpuinfo` `hypervisor` flag, `/sys/hypervisor/type`, clocksource `kvm-clock`, `/sys/class/dmi/id/sys_vendor` | `none` \| `kvm` \| `qemu` \| `vmware` \| `oracle` \| `microsoft` \| `xen` \| `amazon` \| `google` \| `unknown` |
| `bpf.jit_enable` | `/proc/sys/net/core/bpf_jit_enable` | `1` |
| `bpf.jit_harden` | `/proc/sys/net/core/bpf_jit_harden` | `0` |
| `bpf.stats_enabled` | `/proc/sys/kernel/bpf_stats_enabled` | `0` |
| `bpf.unprivileged_disabled` | `/proc/sys/kernel/unprivileged_bpf_disabled` | `2` |
| `security.mitigations` | `/sys/devices/system/cpu/vulnerabilities/*` (map name → text before the first `:`) | `{"spectre_v2": "Mitigation", "meltdown": "Not affected"}` |
| `load_avg` *(v)* | `os.getloadavg()` | `[0.12, 0.30, 0.25]` |
| `tools` | version probes (5 s timeout each) | `{"bpftool": "7.4.0", "libbpf": "1.4", "clang": "18.1.3", "iproute2": "6.1.0", "xdp_tools": "1.4.2"}` |
| `python.version`, `python.implementation` | `platform` | `3.12.3`, `CPython` |
| `hostname` | only with `--record-hostname` | `null` |
| `collection_errors` | map path → reason. End-snapshot errors use the prefix `end.` | `{"cpu.freq_mhz": "cpufreq not present (VM)"}` |
| `end` | volatile fields at run end (`null` until the run ends) | `{ "cpu.governors": …, "cpu.freq_mhz": …, "load_avg": … }` |

Every `null` field has a `collection_errors` entry, except `hostname` (recorded only with
`--record-hostname`) and `end` before the run ends. The model rejects a `null` without a reason.
Unexpected values in `virtualization`: `unknown` means a hypervisor was detected but not
identified.

**Volatile changes (FR-ENV-004).** After the end snapshot, these produce `warnings` entries:

| Code | When |
|---|---|
| `cpu_governor_changed` | the governor map differs at all |
| `cpu_freq_changed` | `cpu.freq_mhz` changed by more than 10 % (thermal throttling) |
| `load_avg_increased` | the 1-minute load average rose by 1.0 or more |

Smaller frequency and load movements happen on every run and are not reported. A field that could not be read
at the start or the end gives no warning, since there is nothing to compare: its `collection_errors` entry
(`end.` prefix for the end) says why. Thresholds approved by the owner, 2026-12-04.

## Hashes

Canonical JSON = `json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)`
encoded as UTF-8, then SHA-256 in hex.

- **`config_sha256`**: canonical JSON of the full normalized scenario **minus** `description`.
  Identifies the exact configuration, including thresholds.
- **`comparability_sha256`**: canonical JSON of only the fields that must match for two results
  to be directly comparable:
  ```json
  {
    "backend": "...",
    "program": {"name": "...", "type": "..."},
    "packets": [{"name": "...", "sha256": "...", "expect_action": "..."}],
    "run": {"repeat": 1000000, "order": "round_robin"},
    "lab": {"topology": "...", "xdp_mode": "...", "traffic": {"generator": "...", "rate_pps": 200000}, "bpf_stats": true}
  }
  ```
  `lab` is there only for `lab_veth`, and `run` then has no `repeat`. `bpf_stats` says whether the run turns on
  `kernel.bpf_stats_enabled`, which adds time to every packet. CPU lists and `duration_s` are left out.
  It deliberately **excludes** the program object content and path (that is what changes between
  baseline and candidate), thresholds, noise settings, sample counts and labels. `program` is
  omitted when a scenario has none. A template packet and a file with the same bytes and name are
  comparable.
- Both hashes are pinned by golden files (`tests/fixtures/scenarios/valid/*.hashes.json`) and are
  identical on Python 3.11–3.13.

## 3. Baseline envelope (`kind: netbench.baseline`)

```json
{
  "kind": "netbench.baseline",
  "schema_version": "1.0",
  "name": "main",
  "saved_at": "2026-11-15T10:20:00.000Z",
  "saved_by_tool_version": "0.2.0",
  "source_path": ".netbench/results/micro-xdp-parse-drop-20261115T101500Z-1a2b3c4d.json",
  "result": { "kind": "netbench.result", "...": "full result, unchanged" }
}
```

`name` matches `^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$`. A baseline holds only a `success` result. `source_path`
follows the path rule in § 1.

`netbench baseline list --json`:

```json
{
  "kind": "netbench.baseline_list",
  "schema_version": "1.0",
  "baselines": [
    { "name": "broken", "status": "invalid", "reason": "JSON: line 1, column 3: Expecting property name",
      "saved_at": null, "scenario": null, "backend": null },
    { "name": "main", "status": "ok", "reason": null, "saved_at": "2026-11-15T10:20:00.000Z",
      "scenario": "micro-xdp-parse-drop", "backend": "bpf_test_run" }
  ]
}
```

Sorted by name. `status: invalid` has a `reason` and no details; `ok` has its details and no reason.

## 4. Comparison (`kind: netbench.comparison`)

```json
{
  "kind": "netbench.comparison",
  "schema_version": "1.0",
  "tool": { "name": "netbench-ci", "version": "0.2.0" },
  "created_at": "2026-11-15T10:30:00.000Z",
  "baseline": { "ref": "main", "run_id": "…", "labels": {"git_sha": "abc1234"}, "program_sha256": "…", "repeat": 1000000 },
  "current":  { "ref": ".netbench/results/current.json", "run_id": "…", "labels": {"git_sha": "def5678"}, "program_sha256": "…", "repeat": 1000000 },
  "policy": {
    "thresholds": { "default": {"regression_pct": 5.0, "regression_abs": 1.0, "improvement_pct": null} },
    "noise": { "max_cv_pct": 5.0, "min_samples": 5 },
    "allow_mismatch": ["kernel.release"],
    "allow_inconclusive": false,
    "bootstrap": { "resamples": 2000, "seed": 20261030, "confidence": 0.95 }
  },
  "compatibility": {
    "status": "compatible_with_warnings",
    "mismatches": [
      { "field": "environment.kernel.release", "baseline": "6.8.0-45-generic", "current": "6.12.1", "severity": "strict", "allowed": true, "reason": null },
      { "field": "environment.cpu.governors", "baseline": {"powersave": "0-15"}, "current": {"performance": "0-15"}, "severity": "warn", "allowed": false, "reason": null }
    ]
  },
  "metrics": [
    {
      "case": "udp-64",
      "name": "prog_ns_per_packet",
      "unit": "ns",
      "method": "bpf_prog_test_run duration (kernel average over repeat), via bpftool prog run",
      "direction": "lower_is_better",
      "gating": true,
      "baseline": { "n": 10, "median": 18.0, "cv_pct": 2.6, "iqr": 0.0, "warmup_count": 3, "outlier_count": 1 },
      "current":  { "n": 10, "median": 20.0, "cv_pct": 2.1, "iqr": 1.0, "warmup_count": 3, "outlier_count": 0 },
      "abs_delta": 2.0,
      "rel_delta_pct": 11.11,
      "rel_delta_ci95_pct": [5.56, 16.67],
      "threshold": { "regression_pct": 5.0, "regression_abs": 1.0, "improvement_pct": null },
      "verdict": "regression",
      "reasons": ["worse by 11.11% (≥ 5%) and 2 ns (≥ 1 ns); CI excludes 0"]
    }
  ],
  "verdict": "regression",
  "exit_code": 1,
  "warnings": []
}
```

- `baseline.ref`, `current.ref`: a saved baseline's name, or a path relative to the working directory. A file
  outside it is named by file name only, since comparisons get shared.
- `baseline.program_sha256`, `current.program_sha256`: `null` when the backend ran no program. `repeat`: `null` when
  the backend has none.
- `metrics[].baseline`, `metrics[].current`, `metrics[].method`: what METHODOLOGY § 8 requires a report to show, since a report
  computes nothing. Everything in a side comes from that metric's `values`, not from a stored summary.
- `policy.thresholds`: as used, after any `--threshold`. `policy.allow_mismatch`: names without the `environment.`
  prefix, sorted, each once.
- `policy.thresholds`, `policy.noise` come from the current result's scenario.
- `warnings[].code`: `same_run` (both sides are the same run), `policy_differs` (the current scenario's thresholds or
  noise limits differ from the baseline's), `summary_differs` (a stored summary does not match its values; verdicts
  use the values), `nothing_judged` (inconclusive, and nothing was compared, so exit 5 stays even with
  `--allow-inconclusive`), `inconclusive_allowed` (exit 5 became 0 through `--allow-inconclusive`), `one_load`
  (that side's measured values come from a single load, or its `samples[]` were left out, so the interval cannot
  include the variation between loads; METHODOLOGY § 4.3, ADR-0011. Only when both runs succeeded and something was
  compared; the message starts with `baseline:` or `current:` and says what to do: save the baseline again, or run
  again, with `--loads 2` or more).
- `compatibility.status`: `compatible` | `compatible_with_warnings` | `incompatible`.
  `incompatible` → gating metrics are `inconclusive`, unless rule 0, 1 or 1b of METHODOLOGY § 4.2 said `error`.
  `mismatches[].reason` says why a value is missing on
  one side, from that side's `collection_errors`, for example `current: cpufreq not available`.
- `metrics[].verdict`: `pass` | `regression` | `improvement` | `inconclusive` | `error` | `info`
  (`info` for non-gating metrics; `error` is possible on any row if a run failed).
- `verdict` (overall): precedence `error` > `regression` > `inconclusive` > `improvement` > `pass`. An `error` counts
  on any row; the others exist only on gating metrics. With none of them, `inconclusive`. A document whose verdict does
  not follow its metrics, or whose `exit_code` does not follow its verdict, is refused.
- `metrics[]`: `baseline` or `current` is `null` when the metric is missing on that side.
  `rel_delta_pct` is `null` when the baseline median is 0. `rel_delta_ci95_pct` is `null` when no
  interval exists. `threshold` is `null` for a non-gating metric.

## Doctor report

```json
{
  "kind": "netbench.doctor",
  "schema_version": "1.0",
  "tool": { "name": "netbench-ci", "version": "0.2.0" },
  "backend": "bpf_test_run",
  "strict": false,
  "checks": [
    { "id": "bpf.jit", "title": "BPF JIT enabled", "status": "ok", "required": true,
      "detail": "bpf_jit_enable=1", "remediation": null }
  ],
  "summary": { "ok": 9, "warn": 2, "fail": 1, "skip": 3 },
  "exit_code": 3
}
```

`backend` is `null` without `--backend`. `strict` is `true` with `--strict`; then `exit_code` can
be 3 while `summary.fail` is 0 (warnings counted as failures). A check with any status other than
`ok` always has a `remediation`.

## Validation report

`netbench validate --json` (CLI_SPEC § 3.2):

```json
{
  "kind": "netbench.validation",
  "schema_version": "1.0",
  "file": "scenarios/bad.yaml",
  "valid": false,
  "config_sha256": null,
  "comparability_sha256": null,
  "normalized": null,
  "warnings": [],
  "errors": [
    { "path": "run.samples", "problem": "0 is less than the minimum of 1",
      "hint": "use at least 5 samples if you want regression verdicts (noise.min_samples)" }
  ]
}
```

When `valid` is `true`, `errors` is empty and `normalized` holds the full normalized scenario
(SCENARIO_SPEC § 3) with both hashes set. `file` is the scenario as named on the command line.

## Plan

`netbench run --dry-run --json` (CLI_SPEC § 3.3):

```json
{
  "kind": "netbench.plan",
  "schema_version": "1.0",
  "tool": { "name": "netbench-ci", "version": "0.2.0" },
  "scenario": "micro-xdp-parse-drop",
  "backend": "bpf_test_run",
  "run_id": "1a2b3c4d-5e6f-4a7b-8c9d-0e1f2a3b4c5d",
  "privileges": {
    "required": ["CAP_BPF", "CAP_NET_ADMIN", "CAP_PERFMON"],
    "status": "missing",
    "running_as_root": false,
    "have": [],
    "missing": ["CAP_BPF", "CAP_NET_ADMIN", "CAP_PERFMON"],
    "reason": null
  },
  "actions": [
    { "kind": "exec", "description": "run one sample",
      "argv": ["bpftool", "-j", "prog", "run", "pinned", "/sys/fs/bpf/netbench-1a2b3c4d/xdp_pass",
               "data_in", "<pkt>", "repeat", "1000000"],
      "times": 26, "changes_host": false, "requires_opt_in": null }
  ]
}
```

- `privileges.status`: `ok`, `missing` (`missing` names them) or `unknown` (`reason` says why, and a
  real run refuses to start). `have` lists what the process holds of CAP_BPF, CAP_NET_ADMIN,
  CAP_PERFMON and CAP_SYS_ADMIN. `running_as_root` is `null` when it cannot be read.
- `argv` is `null` for an action NetBench does itself, and can hold placeholders such as `<pkt>` for
  values generated during the run. Unlike the text form, values here are not escaped.
- `changes_host` marks a change to system state. `requires_opt_in` names the flag an action needs.
- `run_id` of a dry run is not reused by a later real run.

## 5. Versioning policy

- `schema_version` = `MAJOR.MINOR`. All document kinds share the version line.
- **Minor** bump: new optional fields only. Readers of the same major ignore unknown fields from
  a newer minor and log a warning (models use `extra="ignore"` on load and `extra="forbid"` for
  documents this version writes).
- **Major** bump: removed or renamed fields, changed meaning or units, new required fields, and a new value in a closed
  list (an `enum` in `netbench schema`, such as `run.status`): an older reader refuses a value it does not know, also in a
  newer minor ([ADR-0014](../adr/0014-stability-from-1-0.md)). `warnings[].code` is not a closed list.
  Readers reject unknown majors with exit 2 and a clear message.
- Keep at least one fixture per supported version. When v2 arrives, add an explicit `migrate_v1`
  path; never guess.
- The schema is frozen at `1.0` when 0.2.0 ships.

## 6. Loading and saving

Loading (`results/io.py`) validates the whole document and lists every problem with its field path
(exit 2, same layout as CLI_SPEC § 3.2). Besides the models, it refuses:

- files over 64 MiB, before parsing (SECURITY_MODEL T7),
- anything that is not UTF-8 JSON, a JSON value that is not an object, duplicate keys, `NaN` and
  `Infinity`, JSON nested too deeply, numbers too long or too large for a float, and strings with a
  lone surrogate (`\ud800`), which could never be written back,
- a `kind` that is missing, unknown or not the one the command expects, and a `schema_version` that
  is missing, not `MAJOR.MINOR`, or of another major. A baseline's nested `result` is checked too.

Types are strict: `"exit_code": "0"` is an error, not converted. An unknown field is an error, except
in a newer minor version, where it is dropped with a warning.

Saving is atomic (NFR-REL-005): a temporary file in the same directory (created exclusively, mode from
the umask), fsync, rename over the target, fsync of the directory. A crash leaves the old file or the
new one, never a partial one; at worst a hidden `.<name>.<random>.tmp` file remains. A write that fails
exits 3. The default path is `<workdir>/results/<scenario>-<yyyymmddThhmmssZ>-<run_id8>.json`.

`netbench schema` describes the shape. Rules that span fields (above) are enforced only on load.
