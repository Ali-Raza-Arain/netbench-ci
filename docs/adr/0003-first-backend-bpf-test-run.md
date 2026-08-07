# ADR-0003: First backend: BPF_PROG_TEST_RUN via bpftool

- **Status:** Accepted (owner, 2026-10-30)
- **Date:** 2026-10-30
- **Related:** PRD § 7, ADAPTER_SPEC § 3, T2.*

## Context
The MVP needs one real, safe, end-to-end benchmark that works on ordinary Linux machines and VMs,
without special hardware, and with low enough noise to make regression verdicts meaningful.

## Options considered
1. **`BPF_PROG_TEST_RUN` via `bpftool prog run`** (micro mode). No NIC and no interface attach.
   Kernel-measured duration. JSON output (`-j`). Runs anywhere bpftool and root are available,
   including CI VMs. Limits: synthetic input, program cost only, integer-ns resolution.
2. **veth + netns + xdp-trafficgen/pktgen** (lab mode). Real packet flow, but more moving parts,
   more noise, more privileges, and the generator shares the host.
3. **Physical NIC + TRex.** Most realistic, but needs dedicated hardware. Not feasible as a first step.
4. **Wrap `xdp-bench`.** Measures xdp-tools' own reference programs, not the user's program, and
   still needs traffic.

## Decision
Option 1 is the first backend (`bpf_test_run`). Option 2 follows in M5. Option 3 is post-beta.

## Consequences
- Fastest path to a trustworthy vertical slice. Safe by construction (no interface touched).
- We must communicate clearly that micro numbers are program cost, not throughput (METRICS,
  METHODOLOGY § 9).
- Integer-ns resolution requires absolute thresholds (RISKS R-03).
- Revisit if bpftool's `prog run` proves unusable on target distros (spike T2.2).
