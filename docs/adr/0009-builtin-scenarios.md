# ADR-0009: Built-in scenarios: `builtin:` names and wheel layout

- **Status:** Accepted (owner, 2026-10-30)
- **Date:** 2026-10-30
- **Deciders:** owner
- **Related:** ADR-0008, SCENARIO_SPEC § 6, FR-CFG-010, F-23, T2.10, T4.7

## Context
ADR-0008 ships prebuilt sample BPF objects in the wheel. Built-in scenario files point to their
object with a path relative to the scenario file (`object: ../bpf/build/xdp_pass.bpf.o`). That
works in a source checkout after `make -C bpf`. A user who ran `pip install netbench-ci` has
neither the scenario files nor the `bpf/build/` directory, and has no way to name them on the
command line.

## Options considered
1. **`builtin:<name>` on the command line.** `netbench run builtin:micro-xdp-pass`. The wheel
   mirrors the repository layout, so relative object paths resolve the same way in both places.
   The scenario format does not change.
2. **Copy command.** `netbench examples DIR` copies scenarios and objects into a directory. Users
   can read and edit the files, but it adds a step and a command.
3. **New scenario syntax.** `object: builtin:xdp_pass` inside the YAML. Flexible, but it changes
   the public scenario format and adds edge cases.

## Decision
Option 1, as specified in [SCENARIO_SPEC § 6](../design/SCENARIO_SPEC.md#6-built-in-scenarios):
- Every `SCENARIO` argument accepts a file path or `builtin:<name>`.
- The wheel contains `scenarios/` as `netbench_ci/_builtin/scenarios/` and `bpf/build/` as
  `netbench_ci/_builtin/bpf/build/`. The repository files are the single source.
- Names are checked against a strict pattern before any path is built. A malformed or unknown
  name gives exit 2 and lists the available names.
- Big-endian hosts and installs without the packaged data get exit 3 with a hint.
- Building a wheel without the objects fails. A wheel never ships without them.

Option 2 may be added later as a Could feature if users ask for editable copies.

## Consequences
- The scenario format stays unchanged. Built-in scenarios are ordinary v1 files.
- `builtin:` becomes part of the CLI contract and is frozen when 0.2.0 ships.
- CI must run `make -C bpf` before `python -m build`, in both the CI build job and the release
  workflow.
- An editable install may not contain `_builtin/`. In a source checkout, users run
  `scenarios/<name>.yaml` directly. T4.7 confirms how the build backend handles this.
  *Outcome (T4.7, owner 2026-12-04):* an editable install has no usable `_builtin/`, so a package
  running from a source checkout uses the checkout's root, which has the same layout
  (SCENARIO_SPEC § 6). The wheel build hook (`hatch_build.py`) enforces the objects; the sdist
  carries them.
