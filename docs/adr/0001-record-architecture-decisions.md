# ADR-0001: Record architecture decisions

- **Status:** Accepted
- **Date:** 2026-10-30
- **Deciders:** owner

## Context
The project will be built across many sessions. Without a written
record, decisions get re-litigated or silently reversed.

## Decision
Record significant decisions as ADRs in `docs/adr/`, using the template. "Significant" means:
new backend, schema or exit-code change, new runtime dependency, security or safety policy,
licensing, or anything that is hard to reverse.

## Consequences
Agents read the ADR index before structural changes. Changing a decision needs a new ADR, which
makes the history visible.
