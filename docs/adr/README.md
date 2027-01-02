# Architecture Decision Records

An ADR records one significant decision: context, decision, consequences. ADRs are immutable once
**Accepted**. To change one, write a new ADR that supersedes it.

Statuses: **Proposed** (recommended, waiting for the owner) · **Accepted** · **Superseded by NNNN** · **Rejected**.

Agents may build against a Proposed ADR but must not change its decision without the owner.

| ADR | Title | Status |
|---|---|---|
| [0001](0001-record-architecture-decisions.md) | Record architecture decisions | Accepted |
| [0002](0002-python-orchestrator-with-adapters.md) | Python orchestrator with backend adapters | Accepted |
| [0003](0003-first-backend-bpf-test-run.md) | First backend: BPF_PROG_TEST_RUN via bpftool | Accepted |
| [0004](0004-canonical-json-pydantic.md) | Canonical versioned JSON with Pydantic models | Accepted |
| [0005](0005-safety-model.md) | Safety model: plan, opt-in, owned resources | Accepted |
| [0006](0006-cli-framework-argparse.md) | CLI framework: argparse | Accepted |
| [0007](0007-statistics-approach.md) | Statistics: robust summaries, noise gating, seeded bootstrap | Accepted |
| [0008](0008-bpf-sample-programs-packaging-license.md) | BPF sample programs: packaging and license | Accepted |
| [0009](0009-builtin-scenarios.md) | Built-in scenarios: `builtin:` names and wheel layout | Accepted |
| [0010](0010-when-a-run-asks-for-confirmation.md) | When a run asks for confirmation, and how a plan is written | Accepted |
| [0011](0011-repeated-loads.md) | Repeated loads: per-load variation in the run and in the confidence interval | Accepted |
| [0012](0012-noise-gate-within-loads.md) | The noise gate judges the spread inside the loads | Accepted |
| [0013](0013-lab-mode-pktgen-threaded-napi.md) | Lab mode: pktgen, native XDP on veth, threaded NAPI for CPU separation | Accepted |
| [0014](0014-stability-from-1-0.md) | What stays stable from 1.0 | Accepted |

New ADR: copy [0000-template.md](0000-template.md) to `NNNN-short-title.md` and add a row here.
