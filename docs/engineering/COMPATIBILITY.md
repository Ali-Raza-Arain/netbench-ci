# Compatibility Policy

Status: Draft v1.

## 1. Policy

- **Claimed support = tested support.** A combination is "supported" only after it appears in the
  tested matrix below with a passing A/A and sensitivity result
  ([BENCHMARK_METHODOLOGY § 10](BENCHMARK_METHODOLOGY.md#10-validating-the-method-required-before-020)).
- Untested combinations may work, but the docs must not say they do.
- When support for an environment is dropped, record it in CHANGELOG.

## 2. Targets

| Dimension | Target for 0.2.0 | Notes |
|---|---|---|
| OS | Linux only | Other OSes: `doctor` exits 3 with a clear message |
| Python | 3.11, 3.12, 3.13 | CI matrix. `requires-python = ">=3.11"` |
| Architecture | x86_64 | aarch64 best-effort until tested |
| Kernel | ≥ 5.15 target | CAP_BPF since 5.8. Older kernels need root/CAP_SYS_ADMIN and are untested |
| Distros | Ubuntu 22.04, Ubuntu 24.04 | Debian 12 and Fedora are candidates |
| bpftool | the version shipped with the tested distros | Parser fixtures per version |
| clang | ≥ 14 | Only to build the sample programs |
| xdp-tools | ≥ 1.4 (M5) | Lab mode only. Confirm in the M5 ADR |

## 3. Result schema compatibility

See [RESULT_SCHEMA.md § 5](../design/RESULT_SCHEMA.md#5-versioning-policy). Summary: same major
loads (newer minor with a warning); unknown major is rejected.

## 4. CLI and exit-code compatibility

- Pre-1.0: breaking CLI changes are allowed in minor versions, with a CHANGELOG entry. Exit-code
  changes need an ADR.
- From 1.0: commands, flags, exit codes and schema 1.x are stable within the major version.

## Tested matrix

Fill in only from real runs. Copy the row template.

| Date | Distro | Kernel | CPU | Host type | Python | bpftool / libbpf | A/A FP (n=20) | Sensitivity (n=20) | By |
|---|---|---|---|---|---|---|---|---|---|
| 2026-12-05 | Ubuntu 24.04 | 6.8.0-147-generic | Intel Core i7-12800H (2 vCPU) | KVM VM (Multipass), run pinned to CPU 1 | 3.12.3 | 7.4.0 / 1.4 | 0 of 20 | 20 of 20 | `scripts/method_validation.py` |

Notes on the 2026-12-05 row:
- A/A: 13 pass, 7 inconclusive (too noisy, or a 1 ns step not separable from noise). CV over 5 % in 47.5 % of the
  A/A sides; median CV 0 %: values are whole ns on a 4–5 ns program, and the VM adds single spikes.
- Sensitivity: the slow sample costs about 50 ns more per packet (5 → 56–60 ns), so this shows the method finds a
  large regression; it does not show how small a change it can find.
- Two-run noise check (each built-in twice): every case quiet, several only through the resolution floor
  (CV 7.7–9.1 % with stdev ≤ 0.5 ns).
- A VM, not a quiet dedicated host: no claim of support beyond this row.
- Run with the built-ins' `regression_abs: 1.0`, raised to 1.5 right after (two A/A comparisons had a single 1 ns
  step over 1.0, stopped only by the CI rule). With 1.5 those two cannot be regressions; sensitivity deltas are
  ≥ 50 ns, so its outcome does not depend on it.

### Known development host (not yet validated)

| Distro | Kernel | Python | Tools present | Missing |
|---|---|---|---|---|
| Ubuntu (owner's workstation) | 7.0.0-42-generic | 3.12.3 | bpftool, iproute2 | clang, xdp-tools |
