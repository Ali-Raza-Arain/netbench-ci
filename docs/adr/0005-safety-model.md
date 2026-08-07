# ADR-0005: Safety model: plan, opt-in, owned resources

- **Status:** Accepted (owner, 2026-10-30)
- **Date:** 2026-10-30
- **Related:** FR-SAFE-*, SECURITY_MODEL

## Context
NetBench runs as root and changes kernel state (BPF pins, network namespaces, possibly sysctls).
A benchmarking tool that damages or pollutes the host will not be trusted, and users run it on
CI hosts they care about.

## Decision
1. **Plan before acting:** adapters declare every action. `--dry-run` shows the plan with zero
   side effects.
2. **Read-only by default:** `doctor`, `validate`, `compare`, `report` and `schema` never change
   anything and never need root.
3. **Owned resources only:** everything created gets a run-scoped prefix and is registered with
   the tracker right away. Cleanup is LIFO, idempotent and signal-safe, and it removes only
   registered resources.
4. **Explicit opt-in for risk:** live interfaces need a scenario flag **and** a CLI flag. Global
   sysctl changes need `--allow-sysctl` and are restored.
5. **No automatic host tuning,** ever. NetBench detects and reports instead.
6. **NetBench never calls sudo** and never mounts filesystems.
7. **Cleanup failures are loud:** exit 6, plus manual removal commands.

## Consequences
- Some convenience is lost (users tune hosts manually). This is accepted for trust and
  reproducibility.
- Every adapter carries extra work (plan accuracy, registration discipline), enforced by review
  checklist and tests.
