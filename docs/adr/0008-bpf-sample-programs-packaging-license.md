# ADR-0008: BPF sample programs: packaging and license

- **Status:** Accepted (owner, 2026-10-30)
- **Date:** 2026-10-30
- **Related:** T2.1, RISKS R-11, RELEASE_CHECKLIST, ADR-0009

## Context
NetBench ships sample XDP programs for built-in scenarios, tests and the regression fixture
(`xdp_parse_drop_slow`). Two questions:

1. **Packaging:** should the wheel include prebuilt `.o` files, or should users build them (which
   needs clang and libbpf headers)?
2. **License:** the project is Apache-2.0. The kernel only lets programs that declare a
   GPL-compatible license (`"GPL"`, `"Dual BSD/GPL"`, `"Dual MIT/GPL"`, …) call GPL-only helpers.
   Apache-2.0 is not on that list. Simple XDP samples may not need GPL-only helpers today, but
   future samples might.

## Options considered
**Packaging**
- A. Ship prebuilt little-endian BPF objects (`bpfel`) as package data, built in CI from the
  sources in `bpf/`. Users can run built-in scenarios without clang. The objects are
  architecture-independent BPF bytecode for little-endian hosts (x86_64, aarch64).
- B. Ship only sources and build at runtime. Needs clang on every host and makes first runs slower.
- C. Keep samples in the repository only. Pip users get no built-in scenarios.

**License for `bpf/*.c`**
- L1. `SPDX-License-Identifier: (GPL-2.0-only OR BSD-2-Clause)` with
  `char LICENSE[] SEC("license") = "Dual BSD/GPL";`. Common practice in the XDP ecosystem; all
  helpers allowed.
- L2. Apache-2.0 like the rest, with `SEC("license") = "Apache-2.0"`. Consistent, but GPL-only
  helpers are blocked.

## Recommendation
Packaging **A** (with sources also in the sdist) and license **L1** for files under `bpf/` only.
The Python code stays Apache-2.0. Add a `bpf/LICENSE` note and a README line explaining the
split.

## Decision
Accepted by the owner on 2026-10-30:
- Packaging **A**: the wheel ships prebuilt little-endian (`bpfel`) objects built in CI from
  `bpf/`. The sdist also carries the sources.
- License **L1** for files under `bpf/` only:
  `SPDX-License-Identifier: (GPL-2.0-only OR BSD-2-Clause)` and
  `char LICENSE[] SEC("license") = "Dual BSD/GPL";`. The Python code stays Apache-2.0.

Accepted by the owner on 2026-11-02, for the package as a whole:
- **License expression:** `Apache-2.0 AND (GPL-2.0-only OR BSD-2-Clause)`, which says exactly what the files say. `AND`: different parts
  have different licenses. `OR`: the user picks one for the `bpf/` part, so nobody is forced to use
  GPL. Alternatives rejected: `Apache-2.0 AND BSD-2-Clause` (differs from the source files) and plain
  `Apache-2.0` (incomplete once the wheel carries objects).
- **Notices:** `bpf/LICENSE` ships with the objects (BSD clause 2). `bpf/GPL-2.0-only.txt` holds the
  full GPL text (GPLv2 section 1).
- **When:** the expression goes into `pyproject.toml` in T4.7, together with the first wheel that
  carries objects. Until then nothing with `bpf/` content is published.

## Consequences
- Option A: the wheel stays small (a few KB per object). CI must build objects before packaging.
  Big-endian hosts (s390x) need a source build.
- The word "GPL" appears in the package metadata, so some company license scanners may flag it even
  though BSD can be chosen. The README explains the split.
- Option L1: dual licensing must be explained to contributors. User programs under test are
  unaffected; they keep their own licenses.
- Follow-up: how pip users run built-in scenarios against the packaged objects is decided in
  [ADR-0009](0009-builtin-scenarios.md).
