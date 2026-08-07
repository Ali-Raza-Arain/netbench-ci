# ADR-0004: Canonical versioned JSON with Pydantic models

- **Status:** Accepted (owner, 2026-10-30)
- **Date:** 2026-10-30
- **Related:** FR-RES-*, RESULT_SCHEMA, NFR-MNT-004

## Context
Results and baselines are long-lived artifacts that CI systems and other tools consume. They must
be validated strictly, versioned, and documented with a machine-readable schema.

## Options considered
1. **JSON + Pydantic v2 models** (validation, aggregated errors, JSON Schema export). One
   runtime dependency with compiled wheels.
2. **JSON + dataclasses + hand-written validation + hand-written JSON Schema.** Zero
   dependencies, but a lot of error-prone code and the schema drifts from the code.
3. **SQLite or another database.** Not portable as a CI artifact, and overkill.

## Decision
Option 1. JSON is the canonical format. Every other output (text, Markdown, CSV, HTML) is
rendered from it. Pydantic models are the single source of truth. `netbench schema` exports
JSON Schema. Scenario YAML uses the same approach.

## Consequences
- Runtime dependencies: `pydantic>=2,<3` and `PyYAML`.
- Version policy in RESULT_SCHEMA § 5. Fixtures per version.
- Reports never recompute numbers (FR-RPT-004).
