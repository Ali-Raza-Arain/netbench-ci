# Risks and Mitigations

Status: Draft v1. Review at each milestone exit. Likelihood and Impact: L / M / H.

| ID | Risk | L | I | Mitigation | Owner/Trigger |
|---|---|---|---|---|---|
| R-01 | Benchmark noise makes verdicts flaky → users ignore NetBench | H | H | CV gating, CI-interval rule, `inconclusive`, interleaved A/B, host-prep guide, A/A validation before release | M3 exit |
| R-02 | bpftool output or behavior differs across versions (JSON keys, pin naming, auto-mount) | M | M | Spike T2.2 captures real output. Version-aware parsers. Fixtures per version. bpffs preflight | T2.2 |
| R-03 | Integer-ns test-run resolution hides small regressions in tiny programs | H | M | Documented. Absolute threshold. Recommend realistic packet cases. Lab mode for finer cost signal | METHODOLOGY § 9 |
| R-04 | Micro numbers are mistaken for throughput claims | M | M | Metric names and methods say "program cost". Reports carry a mode banner | Report design |
| R-05 | Scope creep (lab, hardware, TRex, dashboards) delays the MVP | H | H | MoSCoW in FEATURES. Roadmap scope rule: cut metrics or backends, never safety or tests | Each milestone |
| R-06 | Privileged code damages the dev host or leaves residue | L | H | VM-first guidance, plan/dry-run, owned resources, LIFO cleanup, stale cleanup, interruption tests | M2 |
| R-07 | Security incident from benchmarking untrusted pull requests on self-hosted runners | M | H | Trust table in CI guide. SECURITY.md. Example workflow excludes forks | M4 |
| R-08 | Public PyPI 0.1.0 is installed by people expecting features | M | L | README is honest about status. Next release only when real | Now |
| R-09 | GitHub-hosted runners cannot load BPF (kernel config or policy change) | L | M | Smoke job is optional. Fall back to a local VM or self-hosted runner. Unit tests unaffected | T4.4 |
| R-10 | Single maintainer bandwidth | H | M | Agent-ready backlog with acceptance criteria. Small tasks. Docs-first | Ongoing |
| R-11 | License ambiguity for BPF C sources (GPL-only helpers) | M | M | ADR-0008 accepted: `bpf/` sources are dual GPL-2.0-only/BSD-2-Clause with `"Dual BSD/GPL"`. `bpf/LICENSE` and a README line explain the split | T2.1 |
| R-12 | Pydantic major update breaks models | L | M | Upper bound `<3`. CI tests. Dependabot | Ongoing |
| R-13 | xdp-tools lacks machine-readable output → fragile lab parsing | M | M | Prefer kernel counters (`/sys`, `/proc`, bpf stats) over parsing tool text. Decide in M5 ADR | M5 |
| R-14 | Hybrid CPUs (P/E cores) give different numbers by core | M | M | Record `cpu.affinity`. Recommend pinning to the same core type. Warn on affinity mismatch | M2 |
