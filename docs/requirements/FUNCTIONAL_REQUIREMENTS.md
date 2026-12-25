# Functional Requirements

Status: Draft v1. Keywords **MUST / SHOULD / MAY** follow RFC 2119.
IDs are stable: reference them in tasks, tests (`# Covers: FR-…`) and pull requests.
Priority: unmarked = MVP (0.2.0). *(Should)* = after the MVP or if time allows.

## CLI — general

- **FR-CLI-001** `netbench --version` MUST print `netbench-ci <version>`, with the version read
  from installed package metadata.
- **FR-CLI-002** Commands that produce data (`doctor`, `validate`, `run`, `baseline list|show`,
  `compare`) MUST support `--json`. With `--json`, stdout MUST contain only one JSON document.
  Logs and progress go to stderr.
- **FR-CLI-003** Every command MUST have `--help` with at least one example.
- **FR-CLI-004** `python -m netbench_ci` MUST behave the same as `netbench`.
- **FR-CLI-005** Log verbosity MUST be controllable (`-v/--verbose`, `--log-level`). Logs go to stderr.
- **FR-CLI-006** When stdin is not a TTY, or `CI` is set in the environment, the CLI MUST NOT
  prompt. A missing confirmation is an error with a hint naming the flag to pass.

## Diagnostics (`doctor`)

- **FR-DIAG-001** Each check MUST report `id`, `title`, `status` (`ok` | `warn` | `fail` |
  `skip`), `detail` and, unless the status is `ok`, a `remediation`.
- **FR-DIAG-002** Diagnostics MUST distinguish a missing tool, insufficient privilege, an
  unsupported OS or kernel, and an unreadable value.
- **FR-DIAG-003** `doctor` MUST be read-only and MUST work without root.
- **FR-DIAG-004** `doctor --backend NAME` MUST treat that backend's requirements as required and
  everything else as informational.
- **FR-DIAG-005** Exit code 0 when no check has status `fail`, otherwise 3. `--strict` turns
  `warn` into `fail`.
- **FR-DIAG-006** Tool versions (bpftool, libbpf, clang, xdp-tools, iproute2) SHOULD be reported
  when detectable.
- **FR-DIAG-007** The remediation for a missing tool or kernel module SHOULD be the install command of
  the host's distribution (from os-release), marked "untested" where it was not run for real, and a
  general instruction where the distribution is unknown. The text report SHOULD end with one command
  that installs everything missing that a backend needs. `doctor` never runs an installer.

## Scenario configuration

- **FR-CFG-001** The system MUST load scenario files in YAML format with `schema_version: 1`
  ([SCENARIO_SPEC.md](../design/SCENARIO_SPEC.md)).
- **FR-CFG-002** The whole scenario MUST be validated before any side effect.
- **FR-CFG-003** Validation MUST report **all** errors at once, each with field path, offending
  value, expectation and a hint.
- **FR-CFG-004** Unknown keys MUST be rejected.
- **FR-CFG-005** Relative paths MUST be resolved against the scenario file's directory, and
  referenced files MUST exist.
- **FR-CFG-006** `netbench validate SCENARIO` MUST validate without side effects. Exit 0 when
  valid, 2 when not.
- **FR-CFG-007** The system MUST produce a normalized scenario plus `config_sha256` and
  `comparability_sha256` (defined in [RESULT_SCHEMA.md](../design/RESULT_SCHEMA.md#hashes)).
- **FR-CFG-008** YAML MUST be loaded with a safe loader and a file size limit of 1 MiB, and aliases
  (`*name`) MUST be refused. A hostile file MUST give exit 2: no crash, no unbounded wait, no flood of
  output.
- **FR-CFG-009** CLI overrides (`--samples`, `--warmup`, `--cpu`, `--repeat`) MUST be applied
  before validation and recorded in the result.
- **FR-CFG-010** The `SCENARIO` argument MUST also accept `builtin:<name>`, which selects a
  scenario shipped in the package ([SCENARIO_SPEC § 6](../design/SCENARIO_SPEC.md#6-built-in-scenarios)).
  A malformed or unknown name MUST give exit 2 and list the available names.

## Safety

- **FR-SAFE-001** Before any host-changing action, the runner MUST build a plan listing
  privileges required, resources to create, and every command to run. `run --dry-run` MUST print
  the plan and exit 0 without side effects.
- **FR-SAFE-002** Attaching to a pre-existing (live) interface MUST require both
  `allow_live_interface: true` in the scenario and `--allow-live-interface` on the command line.
- **FR-SAFE-003** Global state changes (for example `kernel.bpf_stats_enabled`) MUST require
  `--allow-sysctl`. The original value MUST be recorded and restored during cleanup.
- **FR-SAFE-004** Every created resource MUST use the prefix `netbench-<run_id8>` (or `nb<id6>`
  where names are length-limited, such as 15-character interface names) and MUST be registered
  with the resource tracker before it is created, because a signal can stop a command after it
  created the resource and before anyone hears about it. Its cleanup MUST report `already_gone` if
  the resource never appeared.
- **FR-SAFE-005** Cleanup MUST run in LIFO order, MUST be idempotent, and MUST run on success,
  exception, SIGINT and SIGTERM. The first SIGINT stops the run and starts cleanup. A second
  SIGINT during cleanup is logged and ignored. A third aborts cleanup with exit 6 and prints the
  leftover resources. SIGTERM counts the same as SIGINT, and the two count together.
- **FR-SAFE-006** Cleanup failures MUST be recorded in `result.cleanup`, MUST produce exit code 6,
  and MUST print the manual removal command for each leftover resource.
- **FR-SAFE-007** Missing privileges MUST be detected before setup and reported with exit 3 and
  a hint. NetBench MUST NOT invoke `sudo` itself.
- **FR-SAFE-008** *(Should)* `netbench cleanup --stale` MUST list resources with the names a run gives them, left by
  crashed runs, and remove them only with `--yes`, never while a run is in progress.

## Running benchmarks

- **FR-RUN-001** Each run MUST record `run_id` (UUIDv4), UTC start and end timestamps, tool
  version, scenario identity, and backend name and version.
- **FR-RUN-002** Warm-up and measured sample counts MUST be configurable.
- **FR-RUN-003** Warm-up samples MUST be excluded from aggregates. Their values are kept
  separately in the result.
- **FR-RUN-004** Raw stdout and stderr of every sample MUST be preserved under
  `.netbench/runs/<run_id>/` and referenced from the result.
- **FR-RUN-005** Every metric MUST carry `unit`, `direction` (`lower_is_better` |
  `higher_is_better` | `informational`), `method` and `derived` flag.
- **FR-RUN-006** Metric status MUST be one of `available`, `unsupported`, `unavailable`,
  `invalid`, `error`. Anything other than `available` MUST include a reason and no numeric
  summary. A finished run in which a case has no selected metric with numbers MUST be `failed`: it
  measured nothing.
- **FR-RUN-007** Each sample MUST have a timeout. On timeout the child process group is killed,
  the sample is `error`, and the run is `failed`. A run stops at its first failed sample.
- **FR-RUN-008** The scenario MAY pin measurement to a CPU. The effective affinity MUST be
  recorded.
- **FR-RUN-009** Scenarios MAY declare functional expectations (for example, expected XDP return
  code per packet). A mismatch MUST mark the run `failed` with exit 4. Numbers from a run that
  failed its functional checks MUST NOT be compared.
- **FR-RUN-010** A result file MUST be written even when the run fails after setup began, with
  `run.status` set to `failed` or `interrupted` and an `error` object.
- **FR-RUN-011** Users MUST be able to attach labels (`--label key=value`, key matching
  `^[a-z][a-z0-9_.-]{0,63}$`, value ≤ 256 characters). A label that looks like a credential MUST be
  refused before the run (exit 2), since a result is meant to be shared.
- **FR-RUN-012** The system MUST provide built-in packet templates (Ethernet + IPv4/IPv6 + UDP/TCP,
  configurable size) and accept raw packet files.
- **FR-RUN-013** Each sample MUST record its index, phase (`warmup` | `measure`), start timestamp
  and elapsed wall time.

## Environment metadata

- **FR-ENV-001** The result MUST capture the environment fields listed in
  [RESULT_SCHEMA.md § environment](../design/RESULT_SCHEMA.md#21-environment).
- **FR-ENV-002** A field that cannot be collected MUST be `null` with an entry in
  `environment.collection_errors` giving the reason.
- **FR-ENV-003** The system MUST NOT record environment variables, credentials, or the full
  process list. Hostname MUST be recorded only with `--record-hostname`.
- **FR-ENV-004** Volatile fields (CPU governor, load average, CPU frequency) MUST be captured at
  run start and end. Changes MUST produce a warning. Frequency and load average change a little
  on every run, so they warn only above the thresholds in RESULT_SCHEMA § 2.1.

## Results

- **FR-RES-001** Every result MUST include `kind` and `schema_version`.
- **FR-RES-002** `netbench schema result|baseline|comparison|scenario|doctor|validation|plan|baseline_list` MUST print
  the JSON Schema.
- **FR-RES-003** Loading a result MUST validate it. Errors are reported with field paths (exit 2).
- **FR-RES-004** Results MUST be portable: UTC RFC 3339 timestamps, UTF-8, paths relative to the
  working directory, or only the file name for a file outside it, stable key order, 2-space indentation.
- **FR-RES-005** An unknown **major** schema version MUST be rejected. A newer minor version of
  the same major MUST load with a warning, and unknown fields are ignored.
- **FR-RES-006** The default result path is
  `.netbench/results/<scenario>-<UTC yyyymmddThhmmssZ>-<run_id8>.json`. `--output` overrides it.
  Writes MUST be atomic (temporary file + rename).

## Baselines

- **FR-BASE-001** `baseline save RESULT --name NAME` MUST wrap a validated, successful result in a
  baseline envelope at `.netbench/baselines/<NAME>.json`. It MUST refuse failed results and
  refuse to overwrite without `--force`.
- **FR-BASE-002** `baseline list` and `baseline show NAME` MUST be provided.
- **FR-BASE-003** Wherever a baseline is expected, the user MAY pass a name or a path to either a
  baseline envelope or a plain result.

## Comparison and verdicts

- **FR-CMP-001** Both inputs MUST be schema-validated before comparison.
- **FR-CMP-002** Compatibility MUST be evaluated first, using the severity table in
  [BENCHMARK_METHODOLOGY.md § Compatibility](../engineering/BENCHMARK_METHODOLOGY.md#5-compatibility-rules).
- **FR-CMP-003** `--allow-mismatch FIELD` (repeatable) MUST downgrade the listed mismatches to
  allowed. Allowed mismatches are still reported.
- **FR-CMP-004** Thresholds come from the current result's scenario and MAY be overridden with
  `--threshold METRIC=PCT[:ABS]`. A regression requires reaching both the relative and the
  absolute threshold in the worse direction.
- **FR-CMP-005** If the CV of either side exceeds `noise.max_cv_pct`, or cannot be computed although
  the values differ, that metric's verdict MUST be `inconclusive`.
- **FR-CMP-006** If either side has fewer than `noise.min_samples` (default 5) measured samples,
  the verdict MUST be `inconclusive`.
- **FR-CMP-007** Each metric comparison MUST report baseline and current median, absolute delta,
  relative delta % (`null` plus reason when the baseline median is 0), 95% bootstrap CI of the
  relative delta, threshold, verdict and reasons.
- **FR-CMP-008** Overall verdict precedence: `error` > `regression` > `inconclusive` >
  `improvement` > `pass`.
- **FR-CMP-009** Only metrics that are primary (`derived: false`, direction not `informational`) on either
  side and selected by either scenario produce gating verdicts. Others are reported as `info`. With no gating
  metric the overall verdict is `inconclusive`, and exit 5 even with `--allow-inconclusive`.
- **FR-CMP-010** Comparisons MUST be deterministic: same inputs give the same output. The
  bootstrap uses a fixed, documented seed.
- **FR-CMP-011** `compare --output PATH` MUST write the comparison JSON.

## Reports

- **FR-RPT-001** `report FILE` MUST render a human-readable text summary of a result or comparison.
- **FR-RPT-002** `report --format markdown` MUST render GitHub-flavored Markdown.
  `--github-summary` appends it to `$GITHUB_STEP_SUMMARY`.
- **FR-RPT-003** *(Should)* `report --format csv` exports per-sample rows.
- **FR-RPT-004** Reports MUST render canonical JSON only and MUST NOT recompute statistics or verdicts.

## CI behavior

- **FR-CI-001** Exit codes MUST match [CLI_SPEC.md § Exit codes](../design/CLI_SPEC.md#exit-codes).
  Before 1.0, changes need an ADR and a CHANGELOG entry. After 1.0 they are frozen within a major
  version.
- **FR-CI-002** A regression verdict MUST produce exit 1.
- **FR-CI-003** `--allow-inconclusive` MUST map exit 5 to 0 and print a warning, unless nothing was compared
  (incompatible results, no gating metric, or no gating metric with numbers on both sides): that stays exit 5.
- **FR-CI-004** Documentation MUST explain runner requirements, privileges and trust boundaries.

## Extensibility

- **FR-EXT-001** Backends MUST implement the adapter interface in
  [ADAPTER_SPEC.md](../design/ADAPTER_SPEC.md).
- **FR-EXT-002** Adapters MUST declare metrics (name, unit, direction), required capabilities
  and required tools.
- **FR-EXT-003** Adapters MUST be registered by name. An unknown backend name is a validation
  error that lists the available names.
- **FR-EXT-004** A backend failure MUST surface as `error` status, never as a value.

## Lab mode *(Should, M5)*

- **FR-LAB-001** The topology manager MUST create network namespaces and veth pairs with owned,
  prefixed names and register them for cleanup.
- **FR-LAB-002** System counters MUST be collected as deltas over the measurement window, per CPU
  where applicable.
- **FR-LAB-003** The traffic generator and the device under test MUST be pinned to disjoint CPU
  sets. Overlap is a validation error.

## Interleaved A/B *(Should, M4)*

- **FR-AB-001** `netbench ab SCENARIO --a OBJ_A --b OBJ_B` MUST alternate A and B samples in
  ABBA order within one session and produce a comparison directly.
