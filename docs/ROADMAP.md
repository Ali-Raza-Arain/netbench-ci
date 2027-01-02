# Roadmap

Milestones are ordered by dependency, not by calendar. Each milestone has exit criteria. A
milestone is done only when its exit criteria are demonstrably met. Detailed tasks:
[planning/TASKS.md](planning/TASKS.md).

```
M0 Foundation ──► M1 Diagnostics & models ──► M2 Micro benchmark slice ──► M3 Baselines & compare ──► M4 CI & reports ══► 0.2.0 public beta
                                                                                                         │
                                                                                                         ▼
                                                                                         M5 Lab mode (veth/netns) ──► M6 Hardening & 0.3.0
```

## Release plan

| Version | Contents | Visibility |
|---|---|---|
| 0.1.0 | Name reservation, `--version`, basic `doctor` | Public on PyPI (done 2026-10-29) |
| 0.2.0 | M0–M4: micro benchmarks, baselines, compare, reports, CI docs | **Public beta** on PyPI (2026-12-13). The GitHub repo goes public later, when the owner decides |
| 0.2.1 | Fix: a clear regression or improvement is judged even when a side is noisy (T6.6, ADR-0012 amendment) | Public on PyPI (2026-12-14) |
| 0.3.0 | M5–M6: lab mode, system counters, compatibility matrix | Public on PyPI (2026-12-23) |
| 0.3.1 | `doctor` install hints for the host's distribution (T7.1); README and diagrams for the public repository | Public on PyPI (2026-12-30) |
| 0.4.0 | M8: stability policy, newer Python and Ubuntu versions tested, documents brought up to date | Planned |
| 1.0.0 | Stable result schema v1 and exit codes, tested matrix, ≥ 2 backends | Public |

No PyPI uploads between 0.1.0 and 0.2.0. Development happens in the private repository.

---

## M0 — Foundation
**Goal:** a clean, tested, automated base to build on.
- Restore v0.1.0 source in the repository (done).
- Dev tooling: ruff, mypy, pytest, `[dev]` extras, Makefile.
- Single-source version. `main(argv) -> int`. `python -m netbench_ci`.
- Exit-code enum and error hierarchy.
- Safe subprocess wrapper.
- GitHub Actions: lint, types, tests (Python 3.11–3.13), build, `twine check`.

**Exit criteria:** CI green. `pytest` runs. Package builds. Docs and metadata agree (license
Apache-2.0, Python ≥ 3.11).

## M1 — Diagnostics and models
**Goal:** understand the host and describe experiments, without root and without changing anything.
- Doctor check framework + checks (privileges via CapEff, bpffs, JIT, tools and versions,
  governor, virtualization, SMT).
- Environment snapshot collector with fake-filesystem tests.
- Scenario model v1 + YAML loader + `validate`.
- Result models v1 + JSON Schema export (`netbench schema`).

**Exit criteria:** `doctor --json` and `validate` work on a normal user account. All readers are
tested against fake `/proc` and `/sys` trees. Invalid scenarios give field-path errors.

## M2 — First vertical slice: micro benchmark
**Goal:** one real, safe, end-to-end benchmark.
- Sample XDP programs (pass, drop, parse-drop, parse-drop-slow) + Makefile + CI build job.
- Packet templates.
- Resource tracker with signal-safe LIFO cleanup.
- Adapter interface + `bpf_test_run` adapter, with parsers tested against captured real output.
- Runner: preflight → plan → (dry-run exit) → setup → warm-up → samples → result → teardown.
- `run` command. Results saved even when a run fails.
- Privileged smoke test (opt-in).

**Exit criteria:** on an Ubuntu 24.04 VM, `sudo netbench run scenarios/micro-xdp-pass.yaml`
produces a schema-valid result. Ctrl-C during any phase leaves no `/sys/fs/bpf/netbench-*`
entries. Repeat runs are within the documented noise band.

## M3 — Baselines and regression evaluation
**Goal:** trustworthy verdicts.
- Statistics module (stdlib, deterministic).
- Baseline envelope save/list/show.
- Compatibility evaluator with severities and `--allow-mismatch`.
- Regression evaluator: thresholds (relative + absolute), noise gating, minimum samples,
  bootstrap confidence interval.
- `compare` command + comparison JSON + exit codes.
- Packet mix support.

**Exit criteria:** fixture suite deterministically produces pass, regression, improvement,
inconclusive (noise), inconclusive (incompatible) and error. Privileged test: `parse-drop-slow`
vs `parse-drop` → regression. Identical programs → never regression.

## M4 — CI integration and reports → 0.2.0
**Goal:** usable in real pipelines. Public beta.
- `report` text/Markdown (+ CSV).
- Interleaved A/B mode `netbench ab` (Should. Move to post-beta if it threatens the date).
- Project CI: BPF build job, privileged functional smoke on a hosted runner via sudo.
- User CI guide with a self-hosted runner workflow and trust boundaries.
- Release hardening: README truthfulness review, trusted publishing, 0.2.0 tag.

**Exit criteria:** a fresh user follows the README on a VM and gets a verdict. Release checklist
complete. Repository made public.

## M5 — Lab mode (veth / network namespaces)
**Goal:** measure under real packet flow, still isolated from host networking.
- Topology manager (namespaces + veth, owned and prefixed).
- System counter collectors (per-CPU softirq, `/proc/stat`, interface stats, `/proc/interrupts`).
- Traffic adapter (xdp-trafficgen or pktgen). Per-program run time via bpf stats
  (opt-in, restored afterwards).
- ADR choosing the traffic source after a spike.

**Exit criteria:** lab scenario runs end to end in a VM. Generator and device-under-test are
pinned to separate CPUs. Cleanup is verified.

## M6 — Hardening → 0.3.0
- Compatibility matrix with tested combinations.
- Interruption, fault-injection and timeout tests for every phase.
- Performance of NetBench itself (NFR-PERF-001 to 006 verified).
- Docs pass, issue templates, code of conduct.

## M8 — Towards 1.0 → 0.4.0
**Goal:** nothing left that must change after 1.0 freezes it. 1.0.0 follows after feedback from users.
- What stays stable from 1.0 (ADR-0014).
- Python 3.14 and 3.15, Ubuntu 26.04.
- Every claim in the README matches the tested matrix. Specs and PRD describe the current release.

## Post-0.3 candidates
Hardware mode (`--allow-live-interface`), TRex adapter, HTML report, local history/trends,
`perf stat` counters, aarch64, pull-request comment action.

## Scope control rule
If a milestone slips, cut **metrics, backends or polish**. Never cut safety checks, metadata,
result validity or tests.
