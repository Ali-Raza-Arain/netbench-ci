# ADR-0002: Python orchestrator with backend adapters

- **Status:** Accepted (owner, 2026-10-30)
- **Date:** 2026-10-30
- **Related:** FR-EXT-*, NFR-MNT-001, NFR-MNT-007

## Context
NetBench must drive several existing tools (bpftool now; xdp-tools, pktgen and TRex later),
whose output formats differ and change over time. The value of the product is the workflow
(scenario → result → baseline → verdict), not packet generation. The package is already
published as a Python project.

## Options considered
1. **Python orchestrator + adapters wrapping existing tools.** Fast to build, easy to test with
   fakes, and the CLI is already Python. Cost: process-spawn overhead, which is not measured,
   because values come from the backends.
2. **Native (C/Rust) tool using libbpf directly.** Finer control and no bpftool dependency. Much
   slower to build, harder for contributors, and duplicates bpftool.
3. **Shell scripts.** Quick start, but untestable, unsafe quoting and no schema.

## Decision
Option 1. Python orchestrates. Backend specifics live in adapters behind a fixed contract
(ADAPTER_SPEC). Native code is limited to BPF programs under test and the samples.

## Consequences
- The core never parses tool output, so new backends do not touch statistics or compare.
- Parsers must be version-aware and fixture-tested (RISKS R-02).
- If bpftool limits us (for example, missing per-run stats), we can add a libbpf-based helper
  later as another adapter without changing the core.
