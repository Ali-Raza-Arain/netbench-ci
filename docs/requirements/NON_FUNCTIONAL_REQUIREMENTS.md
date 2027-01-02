# Non-Functional Requirements

Status: Draft v1. Each requirement has a verification method. "Typical host" means a 4+ core
x86_64 machine or VM with an SSD.

## Reliability (REL)

| ID | Requirement | Verification |
|---|---|---|
| NFR-REL-001 | Malformed scenario or result input fails before any side effect | Unit tests: invalid fixtures never reach the adapter |
| NFR-REL-002 | Cleanup is attempted on normal exit, exception, SIGINT and SIGTERM, in every phase | Fault-injection tests per phase (fake adapter) + privileged interruption test |
| NFR-REL-003 | Backend errors are never converted into numeric values | Parser tests with error outputs |
| NFR-REL-004 | Fixed inputs give identical comparison output, byte for byte | Golden-file tests |
| NFR-REL-005 | Result and baseline writes are atomic | Unit test: crash simulation leaves no partial file |
| NFR-REL-006 | Every external call has a timeout | Code review + `procs` API requires `timeout` |

## Security and safety (SEC)

| ID | Requirement | Verification |
|---|---|---|
| NFR-SEC-001 | Read-only commands never change system state | Tests run them against a fake root. Code review |
| NFR-SEC-002 | Privileged actions are explicit, planned and narrowly scoped | Dry-run plan tests |
| NFR-SEC-003 | Documentation forbids running untrusted pull-request BPF code with privileges on persistent runners | Docs review |
| NFR-SEC-004 | Results never contain environment variables, tokens or credentials | Test scans fixture output for an injected canary env var |
| NFR-SEC-005 | No `shell=True` and no `os.system`. Subprocess arguments are lists | Ruff rule `S602`/`S605` + grep check in CI |
| NFR-SEC-006 | Cleanup touches only resources registered by the current run | Unit tests on the tracker. Stale cleanup requires `--yes` |
| NFR-SEC-007 | Temporary directories are created with `tempfile.mkdtemp` (mode 0700). No predictable `/tmp` paths | Code review + test |
| NFR-SEC-008 | No network calls or telemetry | Code review. No HTTP client dependency |
| NFR-SEC-009 | Tests that touch the real kernel (markers `privileged` and `lab`) are opt-in and root-gated: deselected by default, and skipped unless their opt-in variable is `1` and the process runs as root. A plain `pytest` never changes the host | `tests/unit/test_test_gates.py` |

## Performance of NetBench itself (PERF)

| ID | Requirement | Verification |
|---|---|---|
| NFR-PERF-001 | `netbench doctor` completes in < 2 s on a typical host | Measured in T6.3, timed on every push (`scripts/perf_self.py` in `ci.yml`) |
| NFR-PERF-002 | `compare` completes in < 2 s with ≤ 1,000 samples per side for one gating metric, and with ≤ 100 samples per side for the largest result (16 cases). Each further gating metric at 1,000 samples adds about 1 s. `report` completes in < 1 s for results with ≤ 1,000 samples per metric per side | Measured in T3.5, soft guard in tests, timed on every push (`scripts/perf_compare.py` in `ci.yml`) |
| NFR-PERF-003 | Measured values come from the backend's own timing or counters, never from wall-clock time around a subprocess | Adapter spec review (T6.3) |
| NFR-PERF-004 | `netbench --version` starts in < 300 ms (heavy imports are lazy) | `tests/unit/test_perf_self.py` checks the imports; timed on every push (`scripts/perf_self.py`) |
| NFR-PERF-005 | Peak memory < 200 MB for normal runs | Measured on every push (`scripts/perf_self.py`) |
| NFR-PERF-006 | `run` with `bpf_test_run` adds < 5 ms of its own time per sample: the time of the whole run minus the time its commands took. It makes a run longer; it is not part of a measured value (NFR-PERF-003) | Measured in T6.3, timed on every push (`scripts/perf_self.py`, with a `bpftool` that answers at once) |

## Portability and compatibility (COMP)

| ID | Requirement | Verification |
|---|---|---|
| NFR-COMP-001 | Linux; Python 3.11, 3.12, 3.13, 3.14, 3.15 | CI matrix |
| NFR-COMP-002 | Kernel target ≥ 5.15. Only tested kernels are claimed | [COMPATIBILITY.md](../engineering/COMPATIBILITY.md) matrix |
| NFR-COMP-003 | An unsupported OS, kernel or tool gives a clear error with exit 3 | Unit tests |
| NFR-COMP-004 | Result schema follows the versioning policy in RESULT_SCHEMA | Fixture per schema version |
| NFR-COMP-005 | Parsers for external tools are tested against captured real output, per tool version | Fixtures under `tests/fixtures/tool-output/` |

## Usability (UX)

| ID | Requirement | Verification |
|---|---|---|
| NFR-UX-001 | Error messages state what, why and next step without needing the source code | Review of error catalog |
| NFR-UX-002 | Default diagnostics do not require root | Test as non-root |
| NFR-UX-003 | Every displayed number shows its unit. Summaries show sample count | Report golden tests |
| NFR-UX-004 | Terminal output distinguishes pass, regression, improvement, inconclusive, unsupported, error, also without color (`--no-color`, `NO_COLOR`) | Report tests |
| NFR-UX-005 | A first-time user goes from install to first micro result in ≤ 15 minutes by following the docs | Fresh-VM walkthrough before release |

## Maintainability (MNT)

| ID | Requirement | Verification |
|---|---|---|
| NFR-MNT-001 | Layering per ARCHITECTURE § 6. The domain does not import CLI or report code | `import-linter` contract (or a test) |
| NFR-MNT-002 | Coverage ≥ 90% for `stats`, `compare`, `results`, `scenario`. ≥ 80% overall for unprivileged code | pytest-cov in CI |
| NFR-MNT-003 | `mypy --strict` passes for `src/` | CI |
| NFR-MNT-004 | MVP runtime dependencies are limited to `pydantic>=2` and `PyYAML`. Each addition needs justification | Review. CODING_STANDARDS § Dependencies |
| NFR-MNT-005 | CI runs format, lint, types, tests, build and `twine check` on every push | Workflow |
| NFR-MNT-006 | Public functions and classes have docstrings | Ruff `D` rules on `src/` |
| NFR-MNT-007 | New backends need no changes to statistics, comparison or reports | Adapter contract tests |

## Reproducibility and scientific integrity (REP)

| ID | Requirement | Verification |
|---|---|---|
| NFR-REP-001 | Results capture the scenario, environment and tool versions needed to reproduce the procedure | Schema review |
| NFR-REP-002 | Reports disclose sample count, warm-up count, repeat, aggregation method, dispersion and units | Report tests |
| NFR-REP-003 | Environment mismatches are shown before any verdict | Compare tests |
| NFR-REP-004 | NetBench promises a repeatable **procedure** and transparent uncertainty, not identical numbers | Docs |
| NFR-REP-005 | Thresholds and noise limits are visible in every comparison output | Compare tests |
| NFR-REP-006 | Outliers are reported, never silently removed | Stats tests |

## Observability (OBS)

| ID | Requirement | Verification |
|---|---|---|
| NFR-OBS-001 | Log lines include the `run_id` during a run | Log tests |
| NFR-OBS-002 | `--verbose` logs every external command (argument list, exit code, duration), never environment variables | Log tests |
| NFR-OBS-003 | `--log-file PATH` writes a debug log regardless of console level | Test |
