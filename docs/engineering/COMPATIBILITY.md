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
| — | — | — | — | — | — | — | — | — | — |

### Known development host (not yet validated)

| Distro | Kernel | Python | Tools present | Missing |
|---|---|---|---|---|
| Ubuntu (owner's workstation) | 7.0.0-42-generic | 3.12.3 | bpftool, iproute2 | clang, xdp-tools |
