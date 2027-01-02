# Task Backlog (agent-ready)

Status: Draft v1. Work top to bottom inside a milestone. Respect `Depends`. One task per pull
request. Every task also has to meet the Definition of Done in the [pull request template](../../.github/pull_request_template.md).

Legend: 🔒 = needs root. An agent must ask the human before running it. 👤 = decision or action
for the owner.

---

## M0 — Foundation

### [x] T0.1 Restore v0.1.0 source into the repository
- Done 2026-10-30: `pyproject.toml`, `src/netbench_ci/{__init__,cli}.py` copied byte-for-byte
  from the published sdist.

### [x] T0.2 Dev tooling
- Done 2026-10-30: ruff, mypy, pytest config and `[dev]` extras in `pyproject.toml`, `Makefile`,
  root `tests/conftest.py` that skips `privileged`/`lab` tests unless opted in as root, smoke and
  marker-gate tests. Markdown is excluded from ruff and the sdist has an explicit include list
  (CODING_STANDARDS § 2).
- **Depends:** T0.1 · **Covers:** NFR-MNT-003, NFR-MNT-005
- **Files:** `pyproject.toml`, `Makefile`, `tests/unit/test_smoke.py`, `tests/conftest.py`
- **Do:** apply the config in [CODING_STANDARDS § 2](../engineering/CODING_STANDARDS.md#2-tooling-added-in-t02).
  Add Makefile targets `install fmt lint type test cov build bpf clean`. Fix whatever the linters
  flag in `cli.py`.
- **Acceptance:** `make lint type test build` passes on a clean clone. `pytest` collects ≥ 1 test.
  Privileged and lab markers are registered.

### [x] T0.3 Version, entry points, CLI skeleton
- Done 2026-10-30: `__version__` from metadata, `build_parser()` + `main(argv) -> int`,
  `__main__.py`, help examples, bare `netbench` → help on stderr + exit 2. `doctor` unchanged.
- **Depends:** T0.2 · **Covers:** FR-CLI-001, FR-CLI-003, FR-CLI-004
- **Files:** `__init__.py`, `__main__.py`, `cli.py`, tests
- **Do:** set `__version__` from `importlib.metadata.version("netbench-ci")` (fallback
  `"0+unknown"`). Add `main(argv: list[str] | None = None) -> int` and
  `if __name__ == "__main__": sys.exit(main())`. Use argparse subparsers with `doctor` (the
  existing behavior for now). Bare `netbench` prints help and returns 2 (add a CHANGELOG note).
- **Acceptance:** `netbench --version` prints the pyproject version. `python -m netbench_ci --version`
  matches. Tests call `main([...])` and assert return codes.

### [x] T0.4 Project CI workflow
- **Depends:** T0.2 · **Covers:** NFR-MNT-005, NFR-SEC-005
- **Files:** `.github/workflows/ci.yml`
- **Do:** follow [CI_INTEGRATION § A.1](../engineering/CI_INTEGRATION.md#a1-ciyml-every-push-and-pull-request-github-hosted-unprivileged).
- **Acceptance:** workflow green on push. It fails if `shell=True` is introduced (verify once
  with a throwaway commit).
- Progress 2026-10-30: workflow written and verified locally (actionlint, zizmor, matrix
  3.11–3.13, throwaway `shell=True` check). Green on GitHub, reported by the owner 2026-12-05
  (commit a3dcfef, including the `make wheel-check` build job).

### [x] T0.5 Exit codes and error hierarchy
- Done 2026-10-30: `ExitCode` + `most_severe()` (CLI_SPEC precedence), `NetbenchError` tree,
  `cli.main` mapping, crash log for exit 70 (CLI_SPEC and ARCHITECTURE § 8 updated).
- **Depends:** T0.3 · **Covers:** FR-CI-001
- **Files:** `exit_codes.py`, `errors.py`, `cli.py`, tests
- **Do:** add an `ExitCode` IntEnum per [CLI_SPEC § Exit codes](../design/CLI_SPEC.md#exit-codes)
  and `NetbenchError(message, hint)` with subclasses and exit codes per
  [ARCHITECTURE § 8](../architecture/ARCHITECTURE.md#8-error-model). `cli.main` catches
  `NetbenchError` → prints `error: …` + `hint: …` to stderr → returns its code. An unexpected
  exception → 70 with the log path. `KeyboardInterrupt` → 130.
- **Acceptance:** a test per code. A traceback is never printed at default verbosity.

### [x] T0.6 Safe subprocess layer
- Done 2026-10-30: `procs.py` (`check_command`, `SubprocessRunner`, group kill on timeout and
  on interrupt), `tests/helpers/fake_runner.py`, policy test for subprocess use.
- **Depends:** T0.5 · **Covers:** NFR-SEC-005, NFR-REL-006, NFR-OBS-002
- **Files:** `procs.py`, `tests/helpers/fake_runner.py`, tests
- **Do:** `ProcResult`, `ProcessRunner` Protocol, `SubprocessRunner` (list args only, required
  timeout, `start_new_session=True`, kill the process group on timeout, minimal env with
  `LC_ALL=C.UTF-8`, debug log of argv, rc and duration). Add a `FakeRunner` that matches argv
  prefixes to canned results.
- **Acceptance:** passing a `str` raises `TypeError`. A `sleep 5` with timeout 0.2 s returns
  `timed_out=True` within 1 s and leaves no child process. The environment is not inherited
  (canary var absent).

### [x] T0.7 Logging options
- Done 2026-10-30: `logsetup.py`, global options before or after the command. No command has
  `--json` yet, so stdout purity at `-vv` is tested with a stand-in command; the end-to-end
  check moved to T1.1.
- **Depends:** T0.3 · **Covers:** FR-CLI-005, NFR-OBS-001, NFR-OBS-003
- **Do:** add `-v/-vv`, `--log-level`, `--log-file`, `--no-color`/`NO_COLOR`. Logs go to stderr.
- **Acceptance:** with `--json`, stdout contains only JSON even at `-vv` (tested).

---

## M1 — Diagnostics and models (no root needed)

### [x] T1.1 Doctor framework
- Done 2026-10-30: `doctor.py` (context, checks, `run_checks`, Pydantic report, text renderer),
  `doctor --backend --strict --json`. The `netbench schema doctor` assertion waits for T1.7.
- **Depends:** T0.5, T0.7 · **Covers:** FR-DIAG-001, FR-DIAG-003, FR-DIAG-004, FR-DIAG-005, FR-CLI-002
- **Files:** `doctor.py`, `cli.py`, tests
- **Do:** add a `CheckResult` Pydantic model, a check registry (each check: id, title,
  `required_for: set[str]`, callable), an aggregator, a text renderer and the `--json` doctor
  report ([RESULT_SCHEMA § Doctor report](../design/RESULT_SCHEMA.md#doctor-report)). Add
  `--backend`, `--strict`. Non-Linux → `fail` → exit 3 (fixes the v0.1.0 exit 1).
- **Acceptance:** fixture-driven tests for exit 0/3. `doctor --json -vv` writes exactly one JSON
  document to stdout, with logs on stderr (moved from T0.7). `--json` output validates against
  `netbench schema doctor` (after T1.7, add the assertion then).

### [x] T1.2 Filesystem readers and doctor checks
- Done 2026-10-30: `fsread.py` (`Unavailable` kinds), all 16 CLI_SPEC checks, four fake roots,
  captured bpftool/iproute2 output and marked-synthetic clang/xdp-tools output.
- **Depends:** T1.1, T0.6 · **Covers:** FR-DIAG-002, FR-DIAG-006
- **Files:** `fsread.py`, `doctor.py`, `tests/fixtures/fs/*`
- **Do:** implement every check in [CLI_SPEC § 3.1](../design/CLI_SPEC.md#31-netbench-doctor).
  Parse capabilities from the `CapEff` hex in `/proc/self/status` (bits: NET_ADMIN 12,
  SYS_ADMIN 21, PERFMON 38, BPF 39). Get tool versions via `procs` with 5 s timeouts. Each
  non-ok check gets a remediation (Ubuntu commands; F-38 adds distro detection).
- **Acceptance:** fake roots `ubuntu2404-root`, `ubuntu2404-nonroot`, `vm-no-cpufreq`, `jit-off`
  each produce the expected statuses. Unreadable files → `warn` with a reason, never a crash.

### [x] T1.3 Environment snapshot
- Done 2026-10-30: `environment.py` (`collect`, `finish`, `volatile_changes`), `Environment` model
  in `results/models.py`, `toolversions.py`, golden snapshots per fake root, `--update-golden`.
- **Depends:** T1.2 · **Covers:** FR-ENV-001..004, NFR-SEC-004
- **Files:** `environment.py`, tests
- **Do:** collect every field in [RESULT_SCHEMA § 2.1](../design/RESULT_SCHEMA.md#21-environment),
  plus `collection_errors`, plus `snapshot_volatile()` for the end snapshot. Hostname only when asked.
- **Acceptance:** golden snapshot per fake root. A canary env var never appears in output.

### [x] T1.4 Adapter contract and registry (info + probe only)
- Done 2026-10-30: `adapters/{base,registry,bpf_test_run}.py`, `FakeAdapter`, `doctor --backend`
  validated by the registry, layering tests. ADAPTER_SPEC probe JIT rule aligned with CLI_SPEC.
- **Depends:** T0.6 · **Covers:** FR-EXT-001..003
- **Files:** `adapters/base.py`, `adapters/registry.py`, `adapters/bpf_test_run.py` (info + probe
  only), `tests/helpers/fake_adapter.py`
- **Do:** add the dataclasses and ABC from [ADAPTER_SPEC § 1](../design/ADAPTER_SPEC.md#1-contract).
  `BpfTestRunAdapter.info` and `probe()` reuse doctor checks. Wire `doctor --backend bpf_test_run`.
- **Acceptance:** unknown backend → `InputError` listing names. FakeAdapter is usable in tests.

### [x] T1.5 Scenario model, loader, normalization, hashes
- Done 2026-10-30: `scenario.py` (strict models, safe loader without duplicate keys, two
  validation passes, `ScenarioError`, normalization, `compute_hashes`), valid/invalid fixtures with
  golden errors and hashes. Uses `packets.py` (T2.3, done first).
- **Depends:** T1.4 · **Covers:** FR-CFG-001..005, FR-CFG-007..009
- **Files:** `scenario.py`, `tests/fixtures/scenarios/{valid,invalid}/`
- **Do:** implement [SCENARIO_SPEC](../design/SCENARIO_SPEC.md) v1 exactly: `extra="forbid"`,
  `yaml.safe_load`, 1 MiB limit, path resolution relative to the file, metric names validated
  against the adapter info, overrides, normalized output, `config_sha256` and
  `comparability_sha256` ([RESULT_SCHEMA § Hashes](../design/RESULT_SCHEMA.md#hashes)).
  Packet bytes are needed for the hash, so `packets.py` can come in early here or the hash can
  call into T2.3. Keep hashing in one function either way.
- **Acceptance:** every invalid fixture reports all of its expected errors with paths. Hashes are
  identical across key reordering and comments. They change when packets or `repeat` change. They
  do **not** change when thresholds or the object path change (comparability hash).

### [x] T1.6 `netbench validate`
- Done 2026-10-30: text summary + hashes, every error on stderr (exit 2), `--json`
  `netbench.validation` document (errors included when invalid), no process and no file (tested).
- **Depends:** T1.5 · **Covers:** FR-CFG-006, FR-CLI-002
- **Acceptance:** exit 0 or 2. `--json` prints the normalized scenario and hashes. No side effects
  (a FakeRunner records zero calls).

### [x] T1.7 Result models, I/O and `netbench schema`
- Done 2026-11-02: every document model with its cross-field rules, `results/io.py` (version policy,
  hostile-file checks, atomic save), `issues.py`, `netbench schema` with golden output. The T1.1
  assertion (`doctor --json` validates against `netbench schema doctor`) is in `test_schema_cli.py`.
- **Depends:** T1.3, T1.5 · **Covers:** FR-RES-001..006, NFR-REL-005
- **Files:** `results/models.py`, `results/io.py`, `tests/fixtures/results/`
- **Do:** add the models for result, baseline envelope, comparison and doctor report per
  [RESULT_SCHEMA](../design/RESULT_SCHEMA.md). Atomic save. Load with version policy.
  `netbench schema <kind>`.
- **Acceptance:** fixtures round-trip byte-for-byte. Unknown major → exit 2. Newer minor → warning.
  A non-`available` metric with numbers fails validation.

---

## M2 — First vertical slice: micro benchmark

### [x] T2.1 Sample XDP programs and build
- **Depends:** none (ADR-0008 accepted) · **Covers:** F-08
- **Files:** `bpf/Makefile`, `bpf/*.bpf.c`, `bpf/xdp_parse.h`, `bpf/LICENSE`, `README.md`,
  `.github/workflows/bpf.yml`
- **Do:** add `xdp_pass`, `xdp_drop`, `xdp_parse_drop` (Ethernet → IPv4/IPv6 → UDP; drop when
  dst port = 9, else pass; bounds-checked) and `xdp_parse_drop_slow` (same plus deliberate,
  bounded extra work, e.g. a 64-iteration header checksum loop; its function is also named
  `xdp_parse_drop`, owner 2026-12-04, so it compares as a slower build of that program). Use `SEC("xdp")`,
  `SEC("license") = "Dual BSD/GPL"`, SPDX `(GPL-2.0-only OR BSD-2-Clause)` headers (ADR-0008),
  a `bpf/LICENSE` note plus a README line explaining the license split, and
  `clang -O2 -g -target bpf -I/usr/include/$(uname -m)-linux-gnu`.
- **Parsing limits (decided in T2.1):** these return `XDP_PASS` even with UDP port 9: VLAN tags, IPv6
  extension headers, IPv4 fragments with a non-zero offset, and truncated frames. `tot_len` and
  `payload_len` are not consulted. These are benchmark samples, not firewalls.
- **Acceptance:** `make -C bpf` passes locally and in CI. Objects land in `bpf/build/`.
- Progress 2026-11-02: programs, Makefile, license note, `bpf.yml` and tests done; `make -C bpf` passes
  locally. Open until the owner pushes and `bpf.yml` runs green. The verifier is first exercised in T2.2.

### [x] T2.2 🔒 Spike: capture real bpftool behavior
- **Depends:** T2.1
- **Do (in a VM, with human approval):** follow [LAB_SETUP § 4](../engineering/LAB_SETUP.md#4-manual-micro-benchmark-walkthrough-what-bpf_test_run-automates).
  Capture: `bpftool -j version`; `prog loadall` into a **pre-created** dir (does it work? what are
  the pin names?); `-j prog run … repeat N` output for pass and drop; errors for a missing
  program, a bad object and an unmounted bpffs (document only, do not unmount on a real host).
  Also, because this is the first time the verifier sees them:
  - **Load all four** sample objects and run frames from `packets.py`: IPv4 and IPv6 UDP to ports 9
    and 53 on both parse programs must return `XDP_DROP` and `XDP_PASS`.
  - **Load with capabilities only** (`CAP_BPF` + `CAP_NET_ADMIN`, no `CAP_PERFMON`). Prediction: the
    two parse programs are refused, because adding a register to a packet pointer needs
    `CAP_PERFMON`. If so, correct the `privileges.capabilities` check and its message in `doctor`
    (it says `CAP_PERFMON` is only for stats), plus CLI_SPEC § 3.1 and ADAPTER_SPEC § 3.
  - **Program names over 15 characters:** compare the pin name of `xdp_parse_drop_slow` with
    `bpftool -j prog show`.
- **Output:** fixtures + `.meta.json` under `tests/fixtures/tool-output/bpftool/<ver>/`, plus a
  "Verified behavior" subsection in ADAPTER_SPEC § 3 that replaces every "confirm/verify" note.
- **Acceptance:** the adapter parsers in T2.6 are written against these files only.

### [x] T2.3 Packet templates
- Done 2026-10-30, pulled forward before T1.5 (its hashes need packet bytes): `packets.py`, byte-exact
  against scapy-generated vectors (`tests/fixtures/packets/vectors.json`), independent checksum check.
- **Depends:** T1.5 · **Covers:** FR-RUN-012
- **Files:** `packets.py`, tests
- **Do:** add pure-Python builders for `ipv4_udp`, `ipv6_udp`, `ipv4_tcp`, `ipv6_tcp` with field
  overrides, padding to size, and correct IPv4/UDP/TCP checksums (RFC 1071; IPv6 pseudo-header
  for L4). Support raw `file` input.
- **Acceptance:** byte-exact tests against known-good hex vectors. Checksums verified by an
  independent implementation in the test. Size and minimum-length validation.

### [x] T2.4 Resource tracker and signals
- **Depends:** T0.5 · **Covers:** FR-SAFE-004..006, NFR-REL-002, NFR-SEC-006
- **Files:** `resources.py`, tests
- **Do:** add `Resource`, `ResourceTracker` (LIFO, idempotent, never raises, returns outcomes)
  and a signal-handler context manager implementing the SIGINT/SIGTERM policy in FR-SAFE-005.
- **Acceptance:** tests for ordering, double cleanup, a failing cleanup that continues with the
  others, and a signal during the run, during cleanup, and a third signal → exit 6 with leftovers
  printed.

### [x] T2.5 Safety policy and plan rendering
- **Depends:** T1.2, T1.4 · **Covers:** FR-SAFE-001, FR-SAFE-002, FR-SAFE-003, FR-SAFE-007, FR-CLI-006
- **Files:** `safety.py`, tests
- **Do:** check privileges against `RunPlan.required_capabilities` (exit 3 + hint). Make sure
  every `PlannedAction.requires_opt_in` is satisfied by CLI flags. Render the plan as text and
  JSON. Never prompt when not a TTY or when `CI` is set.
- **Acceptance:** a matrix test over (caps × flags × TTY) gives the expected allow or deny and
  message.

### [x] T2.6 `bpf_test_run` adapter
- **Depends:** T2.2, T2.3, T2.4 · **Covers:** FR-EXT-001..004, FR-RUN-005..007, FR-RUN-009
- **Files:** `adapters/bpf_test_run.py`, tests
- **Do:** implement [ADAPTER_SPEC § 3](../design/ADAPTER_SPEC.md#3-bpf_test_run-adapter-m2):
  plan, setup (packets, pin dir, loadall, pin discovery), run_sample, pure parsers and the
  failure mapping table.
- **Acceptance:** with a FakeRunner replaying T2.2 fixtures: correct values, every error row of
  the failure table, and a plan listing every command. No `subprocess` import.

### [x] T2.7 Statistics summary
- **Depends:** T0.2 · **Covers:** NFR-REP-006
- **Files:** `stats.py`, tests
- **Do:** `summarize(values) -> Summary` per [METHODOLOGY § 4.1](../engineering/BENCHMARK_METHODOLOGY.md#41-per-metric-summary-statssummarize).
- **Acceptance:** known datasets (n=1, n=2, all equal, with outliers, mean 0) match expected
  values to 1e-9.

### [x] T2.8 Runner orchestrator
- **Depends:** T1.3, T1.7, T2.4, T2.5, T2.7 · **Covers:** FR-RUN-001..004, FR-RUN-008, FR-RUN-010,
  FR-RUN-011, FR-RUN-013, FR-SAFE-005
- **Files:** `runner.py`, tests
- **Do:** implement the lifecycle in [ARCHITECTURE § 5](../architecture/ARCHITECTURE.md#5-run-lifecycle):
  warm-up, `round_robin`/`sequential` ordering, CPU affinity set and restore, derived metrics,
  functional checks, summaries, result assembly, raw artifact layout, result written on failure.
  Inject clock, UUID and RNG.
- **Acceptance:** FakeAdapter tests for the happy path, failure in each phase, SIGINT in each phase
  (result status, cleanup ran, exit code), and dry-run with zero side effects.

### [x] T2.9 `netbench run` command
- **Depends:** T2.6, T2.8 · **Covers:** FR-CLI-002, FR-CLI-006, FR-CFG-009, F-32
- **Do:** wire the options in [CLI_SPEC § 3.3](../design/CLI_SPEC.md#33-netbench-run). Add the
  text summary. Under sudo, chown outputs to `SUDO_UID`/`SUDO_GID`.
- **Acceptance:** CLI tests with FakeAdapter for each exit code. `--json` purity. `--dry-run` as
  non-root prints the plan and exits 0, without stopping at the backend probe (ADR-0010).

### [x] T2.10 🔒 Built-in scenarios and privileged integration tests
- **Depends:** T2.9 · **Covers:** FR-CFG-010
- **Files:** `scenarios/micro-xdp-{pass,drop,parse-drop}.yaml`, `src/netbench_ci/scenario.py`,
  `tests/unit/test_builtin_scenarios.py`, `tests/integration/test_builtin_scenarios_privileged.py`
- **Do:** add the scenarios and the `builtin:<name>` resolver from
  [SCENARIO_SPEC § 6](../design/SCENARIO_SPEC.md#6-built-in-scenarios). Unit-test the resolver
  against a fixture root: valid, malformed (`../x`), unknown, missing data directory, big-endian.
- **Acceptance (M2 exit):** in an Ubuntu 24.04 VM, the scenarios produce schema-valid results. A
  wrong `expect_action` → exit 4. SIGINT mid-run → exit 130 and no `/sys/fs/bpf/netbench-*` left.
  Two consecutive runs: in each case CV ≤ 5% or stdev ≤ the metric's resolution (METHODOLOGY § 4.2 rule 4).
  Record the outcome in `tests/integration/README.md` (TESTING_STRATEGY § 6).
- **Owner 2026-12-05:** the two-run check was first "CV ≤ 5%". In the VM, 4–6 ns programs gave CV 0–39 % with stable
  medians (whole-ns values, VM spikes), so it now matches the compare noise rule. In a VM on a busy host the numbers
  are recorded, not required; T3.7 checks it on the reference host.
- **Done 2026-12-05** in VM `nb` (kernel 6.8): every privileged test passes, 5 runs in a row; numbers in
  `tests/integration/README.md`.

### [x] T2.11 Docs for the slice
- **Depends:** T2.10
- **Do:** add a README quickstart (only what works). Update FEATURES statuses and CHANGELOG.
  Mark CLI_SPEC sections as Implemented.
- Done 2026-12-05: README quickstart from a checkout (0.2.0 not released; owner chose this), CLI_SPEC status line,
  FEATURES F-13/F-21, docs index. The `sudo` lines are re-run on a fresh VM before release (release list E).

---

## M3 — Baselines and regression evaluation

### [x] T3.1 Bootstrap confidence interval
- **Depends:** T2.7 · **Covers:** FR-CMP-010
- **Do:** implement [METHODOLOGY § 4.3](../engineering/BENCHMARK_METHODOLOGY.md#43-bootstrap):
  B=2000, seed 20261030, local RNG, skip zero-median resamples.
- **Acceptance:** same input gives an identical CI across runs and Python versions 3.11–3.13
  (pin the expected numbers in a test). Performance within NFR-PERF-002.

### [x] T3.2 Baseline save/list/show
- **Depends:** T1.7 · **Covers:** FR-BASE-001..003
- **Acceptance:** refuses failed results and overwrite without `--force`. Name validation.
  Resolves a name or path.

### [x] T3.3 Compatibility evaluator
- **Depends:** T1.7 · **Covers:** FR-CMP-002, FR-CMP-003, NFR-REP-003
- **Do:** apply the table in [METHODOLOGY § 5](../engineering/BENCHMARK_METHODOLOGY.md#5-compatibility-rules)
  as data (one table in code, not scattered `if`s).
- **Acceptance:** blocking fields cannot be allowed. Strict fields can. Missing-on-one-side
  handling. Status calculation.

### [x] T3.4 Regression evaluator
- **Depends:** T3.1, T3.3 · **Covers:** FR-CMP-004..009
- **Do:** implement the decision list in [METHODOLOGY § 4.2](../engineering/BENCHMARK_METHODOLOGY.md#42-comparison-of-one-metric-for-one-case)
  exactly, in order, and attach a reason string for every verdict.
- **Acceptance:** each rule has a dedicated test. Direction handling for both directions.
  Precedence of the overall verdict.

### [x] T3.5 `netbench compare`
- **Depends:** T3.2, T3.4 · **Covers:** FR-CMP-001, FR-CMP-011, FR-CI-002, FR-CI-003
- **Acceptance:** exit 0/1/2/4/5 reachable. `--allow-inconclusive`. `--threshold` override parsing.
  Comparison JSON validates.

### [x] T3.6 Verdict fixture suite and golden outputs
- **Depends:** T3.5 · **Covers:** NFR-REL-004, NFR-REP-005
- **Do:** add every pair fixture listed in [TESTING_STRATEGY § 4](../engineering/TESTING_STRATEGY.md#4-fixtures),
  with golden comparison JSON and text.
- **Acceptance:** byte-identical outputs. `--update-golden` option works.

### [x] T3.7 🔒 Method validation (A/A + sensitivity)
- **Depends:** T3.5, T2.10
- **Do:** add a script or test running METHODOLOGY § 10 on the reference VM.
- **Acceptance (M3 exit):** A/A gives 0 regressions in 20. Sensitivity detects ≥ 19 in 20.
  Results recorded in COMPATIBILITY.md. Also the two-run noise check from T2.10 (CV ≤ 5% or stdev ≤ resolution),
  on the reference host (owner, 2026-12-05).
- Done 2026-12-05 in VM `nb` with `scripts/method_validation.py`: A/A 0 of 20, sensitivity 20 of 20, noise check all
  quiet. The VM is the reference host for 0.2.0 (owner); a quiet bare-metal run is optional (T6.2). Built-in
  `regression_abs` raised to 1.5 after the run (a single 1 ns step crossed 1.0).

### [x] T3.9 Repeated loads and a load-level CI (ADR-0011)
- **Depends:** T3.7, T4.4 (finding) · **Covers:** FR-CMP-010, FR-RUN-*
- **Do:** in reviewable steps: (1) `run.loads` and `--loads` (scenario, overrides, hashes), `samples[].load` in the
  result; (2) the run engine loads, measures and cleans up once per load, `ab` per block; (3) the two-stage
  bootstrap and the one-load warning; (4) specs, schema goldens, fixtures; (5) re-run § 10 in the VM and on GitHub.
- **Acceptance:** single-load inputs give the same pinned CI as before; a fake adapter with a per-load offset gives
  a CI that covers it (A/A not a regression); privileged tests pass in the VM; GitHub A/A: no regression and no
  false improvement in 20; sensitivity ≥ 19 of 20.
- **Done 2026-12-06:** steps 1–5. ADR-0012 (noise gate within loads) came out of step 5. VM `nb`: privileged tests
  16 of 16, A/A 0 false verdicts, sensitivity 16 of 20 (laptop VM spikes, recorded). Reference host (owner): GitHub
  runner, `method-validation` n 20: A/A 20 pass, sensitivity 20 of 20, noise check quiet; A/A xfail dropped.

### [x] T3.8 Packet mix polish (F-36)
- **Depends:** T3.5
- **Acceptance:** multi-case scenarios compare per case. The report groups by case.

---

## M4 — CI integration and reports → 0.2.0

### [x] T4.1 Text and Markdown reports
- **Depends:** T3.5 · **Covers:** FR-RPT-001, FR-RPT-002, FR-RPT-004, NFR-UX-003, NFR-UX-004
- **Acceptance:** golden tests for result and comparison in both formats. `--github-summary`
  appends to the file named by the env var. No recomputation (the report module never imports
  `stats`).

### [x] T4.2 CSV export (Should)
- **Covers:** FR-RPT-003 · **Acceptance:** one row per sample per case per metric. Header documented.

### [x] T4.3 Interleaved A/B `netbench ab` (Should)
- **Depends:** T2.8, T3.4 · **Covers:** FR-AB-001
- **Acceptance:** ABBA ordering verified with FakeAdapter. 🔒 Privileged: `parse_drop` vs
  `parse_drop_slow` gives regression.
- **Done 2026-12-05:** FakeAdapter part (`tests/unit/test_ab.py`); 🔒 part in VM `nb`
  (`tests/integration/test_ab_privileged.py`, pinned, 10 pairs), after the resolution floor (ADR-0007 amendment).

### [x] T4.4 Project CI: BPF build and privileged smoke
- **Depends:** T2.10 · **Files:** `.github/workflows/{bpf,privileged-smoke}.yml`
- **Acceptance:** green on GitHub-hosted runners, or a documented fallback if they cannot load
  BPF (RISKS R-09).
- Done 2026-12-05: all six checks green on GitHub, `privileged-smoke` included (BPF loads there, R-09 not needed).
  The A/A verdict was an expected failure on GitHub runners until T3.9 (ADR-0011) landed; the xfail is gone.

### [x] T4.5 User CI guide validated
- **Depends:** T4.1 (T4.3 optional) · **Covers:** FR-CI-004
- **Acceptance:** the example workflow in CI_INTEGRATION has been run once on a VM-backed
  self-hosted runner and corrected where needed.

### [x] T4.6 `netbench cleanup --stale` (Should)
- **Covers:** FR-SAFE-008 · **Acceptance:** lists only prefixed resources. Removes them only with `--yes`.

### [x] T4.7 👤 Release 0.2.0 preparation
- **Depends:** all Must tasks in M0–M4
- **Do:** package built-in scenarios and objects per [ADR-0009](../adr/0009-builtin-scenarios.md):
  run `make -C bpf` before `python -m build` in both `ci.yml` and `release.yml`, mirror
  `scenarios/` and `bpf/build/` under `netbench_ci/_builtin/`, and make the build fail if an
  object is missing. License (ADR-0008, decided): set `license = "Apache-2.0 AND (GPL-2.0-only OR BSD-2-Clause)"` and
  `license-files = ["LICENSE", "bpf/LICENSE", "bpf/GPL-2.0-only.txt"]`.
  Check whether editable installs include `_builtin/` and note the answer in
  SCENARIO_SPEC § 6. Add trusted publishing to `release.yml`. Work through
  [RELEASE_CHECKLIST](../engineering/RELEASE_CHECKLIST.md) up to the publish step. The owner
  publishes and makes the repo public.
- **Acceptance:** in a clean venv with only the built wheel installed,
  `netbench validate builtin:micro-xdp-pass` exits 0 without root. The wheel's `METADATA` shows the
  ADR-0008 license expression and all three license files are in it.
- **State (2026-12-04):** packaging part done and the acceptance met locally (`make wheel-check`); `release.yml`
  written (tag `v*`, Trusted Publishing, `pypi` environment). Open: CI green on GitHub, the rest of
  RELEASE_CHECKLIST (milestones, version bump, secret scan), and the owner's publish.

---

## M5 — Lab mode (outline; refine after T5.0)

- [x] **T5.0** 🔒 Spike + ADR: traffic source (xdp-trafficgen vs pktgen), metric sources (sysfs,
  procfs, bpf stats), veth native XDP behavior on target kernels. Done 2026-12-14 in VM `nblab` (kernel 6.8):
  [ADR-0013](../adr/0013-lab-mode-pktgen-threaded-napi.md) (Accepted): pktgen only, native XDP only, threaded NAPI
  pinned to `dut_cpus`, new `dut_napi_ns_per_packet`; softirq metrics dropped.
- [x] **T5.1** Topology manager: netns + veth, owned names ≤ 15 characters, threaded NAPI on the DUT veth with its
  kthread pinned and checked, cleanup (FR-LAB-001, FR-LAB-003).
- [x] **T5.2** Collectors (`lab/counters.py`): namespaced interface stats (`ip -n <ns> -j -s link show`), NAPI
  kthread runtime (`/proc/<pid>/schedstat`), bpf stats; deltas per window (FR-LAB-002). The optional `/proc/stat`
  busy time was left out: unreliable in the VM (ADR-0013) and not in METRICS.
- [x] **T5.3** `lab_veth` adapter: scenario sections `lab` and `traffic`, pktgen driver (`lab/pktgen.py`: proc writes in
  the generator netns, read back; module load/unload owned), CPU separation validation (FR-LAB-003), bpf stats under
  `--allow-sysctl` with restore, `doctor` check `kernel.pktgen`. Done 2026-12-19, `run` and `ab` verified in `nblab`.
- [x] **T5.4** Built-in lab scenarios, user docs (README, CI_INTEGRATION), an A/A and sensitivity check of lab mode,
  and `cleanup --stale` for a `kernel.bpf_stats_enabled` left on by a killed run (SECURITY_MODEL T10).
  Done 2026-12-19 in `nblab`: A/A 0 of 20, sensitivity 20 of 20, on a busy laptop (14 of 20 A/A `inconclusive`).

## M6 — Hardening → 0.3.0 (outline)

- [x] **T6.1** Fault injection and timeout tests for every phase and adapter. Done 2026-12-20:
  `tests/unit/test_fault_injection.py` breaks every command and every file change of both adapters, one at a time, through
  the real engine (1,584 runs for the commands), and the version probes of `doctor` and the environment. Found and fixed
  six bugs.
- [x] **T6.2** Tested matrix: Ubuntu 22.04 and 24.04, at least two kernels, bare metal plus VM. Done 2026-12-21: kernels 5.15,
  6.8 and 7.0; A/A and sensitivity met on each, lab mode in VMs only ([COMPATIBILITY](../engineering/COMPATIBILITY.md#tested-matrix)).
  Ubuntu 22.04 did not work before (pins and programs are known by section there); fixed.
- [x] **T6.3** Verify NetBench overhead and performance NFRs. All met (2026-12-21); NFR-PERF-006 is new, a budget for
  what a run costs around its commands.
- [x] **T6.4** Community files: issue templates, CODE_OF_CONDUCT, discussion guidelines. Done 2026-12-21; Discussions and
  private reporting are turned on when the repository goes public (RELEASE_CHECKLIST § 5).
- [x] **T6.6** "Clear regression" in a noisy run: on a noisy VM, `ab` of `xdp_parse_drop` against the ~10× slower
  sample was `inconclusive` (CV within loads 20–45 %) although the CI's lower bound was +594 % (release check,
  2026-12-13). Decide by ADR whether a CI far past the threshold should outweigh the noise gate (ADR-0012), then
  re-run METHODOLOGY § 10 (owner, 2026-12-13).
- [x] **T6.5** Finer sensitivity check: a sample a few percent slower than `xdp_parse_drop`, added to
  METHODOLOGY § 10, to show the smallest change found (T3.7's slow sample is ~12× slower; owner, 2026-12-05).
  Done 2026-12-23 as a series of slower builds (owner, 2026-12-21: a few percent of a 5 ns program is under the clock's 1 ns
  step): micro mode finds +2 ns every time, lab mode +19 ns; [COMPATIBILITY](../engineering/COMPATIBILITY.md#smallest-slowdown-found).

## M7 — After 0.3.0

- [x] **T7.1** `doctor` install hints for the host's distribution (F-38, FR-DIAG-007): Ubuntu and Debian `apt`, Fedora
  `dnf`, "untested" where not run for real, a general hint otherwise; one install line in the text report. Never
  installs anything. Done 2026-12-23 (owner: always on, no `--fix-hints` flag; Ubuntu, Debian and Fedora).

## M8 — Towards 1.0 → 0.4.0

- [x] **T8.1** Stability policy: what 1.0 freezes, new values in closed lists, when verdict rules may change. Done 2027-01-02:
  [ADR-0014](../adr/0014-stability-from-1-0.md), COMPATIBILITY § 4, RESULT_SCHEMA § 5.
- [x] **T8.2** Python 3.14 and 3.15: in the `ci.yml` matrix, the classifiers and COMPATIBILITY § 2. Done 2027-01-02:
  lint, types and tests green on 3.11–3.15 on GitHub.
- [ ] **T8.3** 🔒 Ubuntu 26.04: captured `bpftool` output, `run`, `ab` and lab mode in a VM or on a GitHub runner, A/A and
  sensitivity (METHODOLOGY § 10). **Acceptance:** a row in the tested matrix, or the reason it is not supported.
- [ ] **T8.4** 🔒 The README says the method validation passed on every setup; the row of 2026-12-06 (Ubuntu 24.04, kernel 6.8,
  laptop VM) did not meet sensitivity. Repeat it with the current rules. **Acceptance:** README and matrix agree.
- [ ] **T8.5** Bring stale documents up to date: PRD release fields, `docs/README.md` status, the status lines of ARCHITECTURE,
  CLI_SPEC and SCENARIO_SPEC, "Draft v1" on implemented specs, FEATURES § 5.
  **Acceptance:** no document names 0.1.0 or 0.2.0 as the current or target release.
