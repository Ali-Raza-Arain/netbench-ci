# NetBench CI — Documentation Index

> **Implementation status:** the published v0.1.0 has `--version` and a basic `doctor` only. The
> repository implements the 0.2.0 workflow (`doctor`, `validate`, `run`, `baseline`, `compare`, `ab`,
> `report`, `schema`, `cleanup --stale`); see [FEATURES.md](FEATURES.md). Anything not marked
> *Implemented* is planned.

## Start here

| Document | Purpose |
|---|---|
| [PRD.md](PRD.md) | Product requirements: problem, users, scope, MVP, success criteria |
| [FEATURES.md](FEATURES.md) | Feature list with MoSCoW priority and status |
| [ROADMAP.md](ROADMAP.md) | Milestones M0–M6 and release plan |
| [planning/TASKS.md](planning/TASKS.md) | Ordered, agent-ready backlog with acceptance criteria |

## Requirements

| Document | Purpose |
|---|---|
| [requirements/FUNCTIONAL_REQUIREMENTS.md](requirements/FUNCTIONAL_REQUIREMENTS.md) | What the system must do (FR-* IDs) |
| [requirements/NON_FUNCTIONAL_REQUIREMENTS.md](requirements/NON_FUNCTIONAL_REQUIREMENTS.md) | Quality attributes with measurable targets (NFR-* IDs) |

## Architecture and design

| Document | Purpose |
|---|---|
| [architecture/ARCHITECTURE.md](architecture/ARCHITECTURE.md) | Components, layering, data flow, repository layout |
| [design/CLI_SPEC.md](design/CLI_SPEC.md) | Commands, options, output, **exit codes** |
| [design/SCENARIO_SPEC.md](design/SCENARIO_SPEC.md) | Scenario YAML format v1 |
| [design/RESULT_SCHEMA.md](design/RESULT_SCHEMA.md) | Result, baseline and comparison JSON v1 |
| [design/METRICS.md](design/METRICS.md) | Metric catalog: names, units, direction, method |
| [design/ADAPTER_SPEC.md](design/ADAPTER_SPEC.md) | Backend adapter contract and first adapters |

## Engineering

| Document | Purpose |
|---|---|
| [engineering/BENCHMARK_METHODOLOGY.md](engineering/BENCHMARK_METHODOLOGY.md) | Measurement method, statistics, regression rule, noise control |
| [engineering/CODING_STANDARDS.md](engineering/CODING_STANDARDS.md) | Code style, patterns, dependencies policy |
| [engineering/TESTING_STRATEGY.md](engineering/TESTING_STRATEGY.md) | Test layers, fixtures, markers, coverage |
| [engineering/LAB_SETUP.md](engineering/LAB_SETUP.md) | Toolchain install, VM options, manual veth lab |
| [engineering/CI_INTEGRATION.md](engineering/CI_INTEGRATION.md) | Project CI and how users wire NetBench into their CI |
| [engineering/COMPATIBILITY.md](engineering/COMPATIBILITY.md) | Supported Python/kernels/distros and tested matrix |
| [engineering/RELEASE_CHECKLIST.md](engineering/RELEASE_CHECKLIST.md) | Versioning and PyPI release steps |

## Security, risk, decisions

| Document | Purpose |
|---|---|
| [security/SECURITY_MODEL.md](security/SECURITY_MODEL.md) | Threat model, trust boundaries, controls |
| [planning/RISKS.md](planning/RISKS.md) | Project risks and mitigations |
| [adr/README.md](adr/README.md) | Architecture Decision Records |
| [GLOSSARY.md](GLOSSARY.md) | XDP/eBPF and benchmarking terms |

## Documentation rules

1. Specs describe the **target**. Each spec has a `Status` line.
2. When code changes behavior, update the spec in the same change.
3. Requirement IDs (`FR-*`, `NFR-*`) and task IDs (`T*.*`) are stable. Never reuse a retired ID.
4. Never present a planned feature as implemented in the README or on PyPI.
