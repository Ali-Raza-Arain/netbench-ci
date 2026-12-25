# Feature List and Priorities

**Priority (MoSCoW)**
- **Must:** required for the 0.2.0 public beta. No release without it.
- **Should:** important. Planned right after the MVP, or in it if time allows.
- **Could:** valuable once the core is reliable.
- **Won't (now):** explicitly out of scope for 0.x.

**Status:** `Implemented` · `Partial` · `Planned` · `Won't`. Update this file in the same change
that lands the feature.

## 1. Must (MVP 0.2.0)

| ID | Feature | Milestone | Status | Requirements | Acceptance summary |
|---|---|---|---|---|---|
| F-01 | `netbench --version` | M0 | Implemented (version from package metadata since T0.3) | FR-CLI-001 | Prints version from package metadata, not a hardcoded string |
| F-02 | Structured `doctor` (statuses, remediation, `--json`, `--backend`) | M1 | Implemented (T1.1, T1.2) | FR-DIAG-* | Each check has id, status, detail, remediation. Read-only. Exit 0/3 |
| F-03 | Safe subprocess layer | M0 | Implemented (T0.6) | NFR-SEC-005 | Argument lists only, timeouts, captured output, no shell |
| F-04 | Exit-code module and error hierarchy | M0 | Implemented (T0.5) | FR-CI-001 | Every code in CLI_SPEC is reachable and tested |
| F-05 | Environment snapshot | M1 | Implemented (T1.3; recorded in results from M2) | FR-ENV-* | Kernel, CPU, governor, JIT, virtualization, tool versions. Unavailable fields have reasons |
| F-06 | Scenario YAML v1 + `validate` | M1 | Implemented (T1.5, T1.6) | FR-CFG-* | Unknown keys rejected. Field-path errors. Hashes computed |
| F-07 | Result models v1 + JSON Schema export | M1 | Implemented (T1.7) | FR-RES-* | `netbench schema result` outputs JSON Schema. Fixtures validate |
| F-08 | Sample XDP programs + build | M2 | Implemented (T2.1; verifier load proven in T2.2) | — | `make -C bpf` builds pass/drop/parse-drop/parse-drop-slow |
| F-09 | Packet templates (Ethernet/IPv4/IPv6/UDP/TCP) | M2 | Implemented (T2.3) | FR-RUN-012 | Correct headers and checksums. Size padding. Pure Python |
| F-10 | Resource tracker + signal-safe cleanup | M2 | Implemented (T2.4; `run` uses it from T2.8) | FR-SAFE-004..006 | LIFO, idempotent, runs on SIGINT/SIGTERM, reports failures |
| F-11 | Adapter interface + registry | M2 | Implemented (T1.4) | FR-EXT-* | Core never parses tool output |
| F-12 | `bpf_test_run` adapter | M2 | Implemented (T1.4, T2.6; run for real in a VM; `netbench run` uses it since T2.9) | FR-RUN-* | Loads the object into a run-owned bpffs dir, runs samples, parses JSON, cleans up |
| F-13 | `run` with dry-run, warm-up, samples, repeated loads, CPU pinning, timeouts | M2 | Implemented (T2.5, T2.8, T2.9; run with the real backend in a VM, T2.10, 2026-12-05; repeated loads, T3.9, run in a VM and on GitHub runners, 2026-12-06) | FR-RUN-*, FR-SAFE-001 | Dry-run lists every host-changing action. Warm-up excluded |
| F-14 | Functional expectations (expected XDP return code) | M2 | Implemented (T2.8, T2.9) | FR-RUN-009 | Mismatch → run `failed`, exit 4. Numbers are not compared |
| F-15 | Statistics (median, IQR, CV, MAD, seeded bootstrap CI) | M3 | Implemented (T2.7, T3.1; verdicts use it from T3.4; resampled by load since T3.9, ADR-0011) | FR-CMP-005, FR-CMP-010 | Deterministic. Stdlib only |
| F-16 | Baseline save/list/show | M3 | Implemented (T3.2) | FR-BASE-* | Baseline envelope JSON in `.netbench/baselines/` |
| F-17 | Compatibility evaluation + `--allow-mismatch` | M3 | Implemented (T3.3, T3.5) | FR-CMP-002..003 | Critical mismatch → inconclusive unless allowed. Always shown |
| F-18 | Regression evaluation (thresholds, noise gating, min samples) | M3 | Implemented (T3.4, T3.5; every verdict pinned in T3.6; clear despite noise, T6.6) | FR-CMP-004..009 | Fixtures produce every verdict deterministically |
| F-19 | `compare` command + comparison JSON | M3 | Implemented (T3.5) | FR-CMP-*, FR-CI-* | Exit 0/1/5 per policy |
| F-20 | `report` text + Markdown (GitHub step summary) | M4 | Implemented (T4.1) | FR-RPT-001..002 | Renders only from canonical JSON |
| F-21 | Project CI (lint, types, tests, build, BPF build, privileged smoke) | M0/M4 | Implemented (`ci.yml`, `bpf.yml`, `privileged-smoke.yml` green on GitHub, T0.4, T2.1, T4.4, 2026-12-05; A/A xfail dropped in T3.9, A/A passes on GitHub, 2026-12-06) | NFR-MNT-005 | Green on every push |
| F-22 | User CI guide + example workflows | M4 | Done (T4.5) | FR-CI-004 | Self-hosted runner example with trust guidance |
| F-23 | Built-in scenarios by name (`builtin:<name>`) | M2/M4 | Implemented (T2.10: scenarios and resolver, run on a real kernel 2026-12-05; T4.7: in the wheel, checked) | FR-CFG-010 | After `pip install`, `netbench validate builtin:micro-xdp-pass` passes without root |

## 2. Should

| ID | Feature | Milestone | Status | Notes |
|---|---|---|---|---|
| F-30 | Interleaved A/B mode (`netbench ab`) | M4 | Implemented (T4.3: fake backend, and a real kernel 2026-12-05) | Alternates baseline and candidate programs in one session to cancel drift. Best noise control for pull-request gating |
| F-31 | CSV export | M4 | Implemented (T4.2) | Never replaces canonical JSON |
| F-32 | `chown` outputs to `SUDO_UID`/`SUDO_GID` under sudo | M2 | Implemented for `run` and `ab` (T2.9, verified in a VM 2026-12-05); for `--log-file`, `compare`/`ab`/`report --output` and the crash log (2026-12-05; privileged test passed in a VM) | Avoids root-owned files in the user's tree |
| F-33 | Lab mode: netns/veth topology manager | M5 | Implemented (T5.1; used by `lab_veth`, T5.3) | Owned, prefixed resources. Threaded NAPI on the DUT veth, kthread pinned to `dut_cpus` |
| F-34 | Counter collectors (namespaced interface stats, NAPI thread runtime, bpf stats) | M5 | Implemented (T5.2; used by `lab_veth`, T5.3) | Delta-based. Softirq counters see nothing under threaded NAPI (ADR-0013) |
| F-35 | Lab traffic adapter (pktgen; xdp-trafficgen deferred, ADR-0013) + per-program bpf stats | M5 | Implemented (T5.3, backend `lab_veth`; verified in a VM 2026-12-19). Built-in scenarios `lab-xdp-*` and an A/A and sensitivity check in a VM (T5.4) | Enabling bpf stats changes global state → opt-in + restore |
| F-36 | Multiple packets per scenario (packet mix) with per-packet metrics | M3 | Implemented (T1.5, T2.8, T3.4, T4.1; pinned in T3.8) | Avoids optimistic single-packet hot-cache numbers |
| F-37 | Compatibility matrix of tested environments | M6 | Done (T6.2, T6.5) | Only tested combinations |
| F-38 | Distro-aware install hints in `doctor` (Ubuntu, Debian, Fedora), and one install line | M7 | Implemented (T7.1; no flag: always on, owner 2026-12-23) | Text hints only. Never runs installers |

## 3. Could

| ID | Feature | Notes |
|---|---|---|
| F-50 | HTML report | Generated from canonical JSON |
| F-51 | Local history and trend view across many results | File-based, no database |
| F-52 | Hardware mode with `--allow-live-interface` | Dedicated lab only |
| F-53 | TRex adapter | External generator |
| F-54 | Latency percentiles where the method is defensible | For example timestamped lab traffic |
| F-55 | aarch64 support claims | After testing |
| F-56 | Pull-request comment bot (GitHub App or action) | Reuses Markdown report |
| F-57 | `perf stat` counters (cycles, instructions per packet) | Needs `CAP_PERFMON`. Optional |

## 4. Won't (in 0.x)

| Feature | Reason |
|---|---|
| Own packet generator | Existing tools do it better |
| Automatic host tuning | Hidden state changes break trust and reproducibility |
| Hosted dashboard / SaaS / telemetry | Not needed. Privacy and maintenance cost |
| Distributed multi-host controller | Reconsider after local workflow is stable |
| Running untrusted pull-request BPF on persistent hosts | Security (see SECURITY_MODEL) |

## 5. Improvements needed over v0.1.0

The published v0.1.0 `doctor` is a placeholder. Known gaps, all scheduled in TASKS.md:

| Gap in v0.1.0 | Fix | Task |
|---|---|---|
| Version string hardcoded in `cli.py` | Read `importlib.metadata.version("netbench-ci")` | T0.3 (done) |
| `main()` reads `sys.argv` directly and returns nothing | `main(argv=None) -> int`, `sys.exit(main())` | T0.3 (done) |
| `doctor` exits 0 even when tools are missing | Exit 3 when a required check fails | T1.1 (done) |
| Non-Linux exits 1 (1 is reserved for "regression") | Exit 3 (unsupported environment) | T1.1 (done) |
| Only checks `PATH` for tools | Versions, capabilities, bpffs, JIT, privileges | T1.2 (done) |
| No machine-readable output | `--json` | T1.1 (done) |
| `clang` reported as required | Only needed to build programs → optional check | T1.2 (done) |
| No tests, lint or CI | Add tooling and workflows | T0.2, T0.4 |
| No `python -m netbench_ci` | Add `__main__.py` | T0.3 (done) |
