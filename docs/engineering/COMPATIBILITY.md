# Compatibility Policy

Status: Draft v1.

## 1. Policy

- **Claimed support = tested support.** A combination is "supported" only after it appears in the
  tested matrix below with a passing A/A and sensitivity result
  ([BENCHMARK_METHODOLOGY § 10](BENCHMARK_METHODOLOGY.md#10-validating-the-method-required-before-020)).
- Untested combinations may work, but the docs must not say they do.
- When support for an environment is dropped, record it in CHANGELOG.

## 2. Targets

| Dimension | Target for 0.3.0 | Notes |
|---|---|---|
| OS | Linux only | Other OSes: `doctor` exits 3 with a clear message |
| Python | 3.11, 3.12, 3.13, 3.14, 3.15 | CI matrix. `requires-python = ">=3.11"` |
| Architecture | x86_64 | aarch64 best-effort until tested |
| Kernel | ≥ 5.15 target | CAP_BPF since 5.8. Older kernels need root/CAP_SYS_ADMIN and are untested |
| Distros | Ubuntu 22.04, Ubuntu 24.04 | Debian 12 and Fedora are candidates |
| bpftool | the version shipped with the tested distros | Parser fixtures per version |
| clang | ≥ 14 | Only to build the sample programs |
| pktgen (kernel module) | any target kernel | Lab mode only (ADR-0013). Tested on 5.15 and 6.8; xdp-tools are not needed |

On Ubuntu 22.04 a program must be the only function in its ELF section: bpftool 5.15 and iproute2 5.15 know programs by
section only. Versions up to 0.2.1 do not run there at all.

## 3. Result schema compatibility

See [RESULT_SCHEMA.md § 5](../design/RESULT_SCHEMA.md#5-versioning-policy). Summary: same major
loads (newer minor with a warning); unknown major is rejected.

## 4. CLI and exit-code compatibility

- Pre-1.0: breaking CLI changes are allowed in minor versions, with a CHANGELOG entry. Exit-code
  changes need an ADR.
- From 1.0 ([ADR-0014](../adr/0014-stability-from-1-0.md)), within a major version:
  - **Stable:** commands, flags, exit codes, result schema 1.x, scenario schema 1 with its defaults and hashes, warning
    codes, `doctor` check ids.
  - **Verdict rules** change only in a minor version, with an ADR and a CHANGELOG entry, never in a patch.
  - **Not stable:** text and Markdown output, logs, the layout of run directories, the Python modules. Scripts should use
    `--json` and the exit code.

## Tested matrix

Fill in only from real runs. Copy the row template.

| Date | Distro | Kernel | CPU | Host type | Python | bpftool / libbpf | A/A FP (n=20) | Sensitivity (n=20) | By |
|---|---|---|---|---|---|---|---|---|---|
| 2026-12-05 | Ubuntu 24.04 | 6.8.0-147-generic | Intel Core i7-12800H (2 vCPU) | KVM VM (Multipass), run pinned to CPU 1 | 3.12.3 | 7.4.0 / 1.4 | 0 of 20 | 20 of 20 | `scripts/method_validation.py` |
| 2026-12-06 | Ubuntu 24.04 | 7.0.0-1020-azure | AMD EPYC 7763 (2 logical) | GitHub-hosted runner `ubuntu-24.04` (Azure VM), **reference host**, run pinned to CPU 1 | 3.12.16 | 7.7.0 / 1.7 | 0 of 20 | 20 of 20 | `method-validation.yml` |
| 2026-12-06 | Ubuntu 24.04 | 6.8.0-147-generic | Intel Core i7-12800H (2 vCPU) | KVM VM (Multipass) on a laptop, run pinned to CPU 1, qemu on P-cores | 3.12.3 | 7.4.0 / 1.4 | 0 of 20 | 16 of 20 (**not met**) | `scripts/method_validation.py` |
| 2026-12-14 | Ubuntu 24.04 | 7.0.0-1018-aws | Intel Xeon 6975P-C (2 logical) | GitHub-hosted runner `ubuntu-24.04` (AWS VM), **reference host**, run pinned to CPU 1 | 3.12 | 7.7.0 / 1.7 | 0 of 20 | 20 of 20 | `method-validation.yml` |
| 2026-12-20 | Ubuntu 22.04 | 5.15.0-208-generic | Intel Core i7-12800H (4 vCPU) | KVM VM (Multipass) on a laptop, run pinned to CPU 1 | 3.12.16 | 5.15.225 / not reported | 0 of 20 | 20 of 20 | `scripts/method_validation.py` (after 0.2.1) |
| 2026-12-21 | Ubuntu 24.04 | 7.0.0-44-generic | Intel Core i7-12800H (20 logical) | **Bare metal** (laptop), run pinned to CPU 2 | 3.12.3 | 7.7.0 / 1.7 | 0 of 20 | 20 of 20 | `scripts/method_validation.py` (after 0.2.1) |

Lab mode (backend `lab_veth`, `method_validation.py --lab`, since 0.3.0):

| Date | Distro | Kernel | CPU | Host type | Python | bpftool / libbpf | A/A FP (n=20) | Sensitivity (n=20) | By |
|---|---|---|---|---|---|---|---|---|---|
| 2026-12-19 | Ubuntu 24.04 | 6.8.0-147-generic | Intel Core i7-12800H (4 vCPU) | KVM VM (Multipass) on a laptop in use, generator on CPU 1, DUT on CPU 2 | 3.12.3 | 7.4.0 / 1.4 | 0 of 20 | 20 of 20 | `scripts/method_validation.py --lab` |
| 2026-12-20 | Ubuntu 22.04 | 5.15.0-208-generic | Intel Core i7-12800H (4 vCPU) | KVM VM (Multipass) on a quiet laptop, generator on CPU 1, DUT on CPU 2 | 3.12.16 | 5.15.225 / not reported | 0 of 20 | 20 of 20 | `scripts/method_validation.py --lab` |

Notes on the 2026-12-21 bare-metal row:
- A/A 14 `pass`, 6 `inconclusive`; 19 of 20 A/A shifts are exactly 0. Both criteria of § 10 are met.
- **The two-run noise check was not met**: 5 of the 6 `micro-xdp-parse-drop` cases were noisy (CV 20–32 %), with slow stretches
  of 9 to 15 ns among 5 ns that hit every case at the same time. A laptop with a desktop session is bare metal, but not a quiet
  host. Micro mode only: lab mode has not run on bare metal.

Notes on the 2026-12-20 rows:
- They need the fix for bpftool 5.15 and iproute2 5.15 made after 0.2.1. 0.2.1 does not run on Ubuntu 22.04.
- Micro: A/A 16 `pass`, 4 `inconclusive`. The programs take 2 to 3 ns there and the kernel reports whole ns, so a CV over 5 %
  is common (74 % of the A/A sides) and mostly one step of the clock. All 14 cases of the two-run check are quiet.
- Lab: A/A 19 `pass`, 1 `inconclusive`; CV median 2.0 %, 2.5 % of the sides over 5 %. On its own, `dut_napi_ns_per_packet` found
  the slow program in 19 of 20, against 4 of 20 on the busy laptop the day before. A quiet host matters more than the kernel.

Notes on the 2026-12-19 lab row:
- Scenario `lab-xdp-parse-drop`. All four criteria met, but **A/A gave only 6 `pass` and 14 `inconclusive`**: the laptop was in
  use and 77.5 % of the A/A sides had a CV over 5 % (median 9.3 %). This shows that noise does not become a false
  regression (one A/A pair differed by 20 % and was `inconclusive`). It does not show that lab mode usually reaches a verdict.
- All 20 sensitivity verdicts come from `prog_run_ns_per_packet`. `dut_napi_ns_per_packet` alone was a regression in 4 of 20.
- Two-run noise check: all 8 rows quiet (CV ≤ 3.4 %), at about half the speed of the same scenarios an hour earlier
  (program 47 ns against 23 ns). The laptop was on battery when checked right after the run, the likely
  cause. Results of two sessions on such a host are not comparable: use `ab`.
- No run on the reference host: it has 2 CPUs, and the built-in lab scenarios need 3.

Notes on the 2026-12-06 GitHub row, the reference host (BENCHMARK_METHODOLOGY § 10):
- Run #5 of `method-validation` (commit `8d1bcff`), the method of 0.2.0 (ADR-0011, ADR-0012). A/A: 20 pass, no
  regression, no improvement; shift of B −2.1..+2.2 %, 16 of 20 exactly 0. CV median 1.3 % (A/A), 1.0 %
  (sensitivity). Two-run noise check: all 14 cases quiet (CV ≤ 2.8 %). Programs take 34–39 ns there.
- The run before (same day, an AMD EPYC 9V74 runner) also gave A/A 0 of 20 and sensitivity 20 of 20, but the
  script exited 1 on its two-run noise check; its table was not seen. Runners differ by CPU from run to run.
- Before ADR-0011 (T4.4, 2026-12-05) the A/A test on these runners gave false regressions: one load per side.

Notes on the 2026-12-06 laptop VM row:
- The method of 0.2.0: 5 loads per side, the bootstrap resamples the loads (ADR-0011), the noise gate judges the
  spread inside the loads (ADR-0012). A/A: 16 pass, 4 inconclusive, no improvement either.
- Sensitivity 16 of 20: the 4 others were `too noisy` from single spikes inside a load (for example one 79 among
  56–60 ns), with 2 measured samples per load. This laptop VM does not meet § 10; it is not the reference host
  (§ 10, owner 2026-12-06). Host prep that mattered: AC power, `performance` profile, no busy process; on battery
  with a busy host the VM ran ~2.4× slower and sensitivity was 12 of 20.

Notes on the 2026-12-05 row (one load per side, before ADR-0011 and ADR-0012; superseded by the method above):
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

Notes on the 2026-12-14 GitHub row (T6.6, rule 4b "clear despite noise", ADR-0012 amendment):
- Run 49340874234 (commit `4e80b6c`). A/A: 19 pass, 1 inconclusive (a noisy row stayed `inconclusive`), no
  regression, no improvement; every A/A shift exactly 0. Sensitivity 20 of 20; in 2 of its 60 case rows the
  baseline was too noisy (CV within loads 20–29 %) and rule 4b gave the regression (CI [+1100 %, +1217 %]). Two-run
  noise check: all quiet. A/A CV median 0 %, 10.8 % of sides over 5 %.
- The run before it on the same day (old method, commit `991648f`): A/A and sensitivity met, the two-run noise check
  not (runner noise, not a verdict rule).

## Smallest slowdown found

Test 4 of [BENCHMARK_METHODOLOGY § 10](BENCHMARK_METHODOLOGY.md#10-validating-the-method-required-before-020), with
`scripts/sensitivity_ladder.py`. Host: Ubuntu 24.04, kernel 6.8, Intel Core i7-12800H (4 vCPU), KVM VM (Multipass) on a quiet
laptop on AC power, profile `performance`. Medians over the comparisons; a slowdown is the measured one, not a target.

Micro mode, `builtin:micro-xdp-parse-drop`, `--cpu 1`, 20 comparisons per build, 2026-12-23. Base 5 ns.

| Measured slowdown | `regression` |
|---|---|
| +1 ns (+20 %) | 0 of 20 (two builds) |
| +2 ns (+40 %) | 20 of 20 |
| +4 ns (+80 %) | 20 of 20 |
| +5 ns (+100 %) | 20 of 20 |

- **Found from +2 ns on.** The kernel reports whole ns, and the built-in threshold is 1.5 ns (`regression_abs`), so +1 ns is
  never a regression there. On a 5 ns program a few percent cannot be seen in micro mode; use lab mode or a longer program.
- A first run (2026-12-21, laptop busy in 34 of 80 load records) gave 18 of 20 at +2 ns and 19 of 20 at +4 ns.

Lab mode, `builtin:lab-xdp-parse-drop`, 6 comparisons per build (5 for the first), 2026-12-21 and 2026-12-23. Base 23–24 ns
for the program, about 1,000 ns for NAPI.

| `prog_run_ns_per_packet` slowdown | `regression` | `dut_napi_ns_per_packet` slowdown | `regression` |
|---|---|---|---|
| +0.0 ns (+0.1 %) | 0 of 5 | −0.7 % | 0 of 5 |
| +0.4 ns (+1.6 %) | 0 of 6 | +0.5 % | 0 of 6 |
| +2.6 ns (+11 %) | 3 of 6 | −0.3 % | 0 of 6 |
| +7.6 ns (+30 %) | 3 of 6 | −0.1 % | 0 of 6 |
| +19 ns (+83 %) | 6 of 6 | +17 ns (+1.7 %) | 0 of 6 |
| +41 ns (+181 %) | 6 of 6 | +41 ns (+4.3 %) | 1 of 6 |
| +84 ns (+353 %) | 6 of 6 | +87 ns (+8.6 %) | 2 of 6 |
| +167 ns (+701 %) | 6 of 6 | +168 ns (+16.5 %) | 4 of 6 |

- **`prog_run_ns_per_packet` is found every time from +19 ns on**, and half the time from +2.6 ns (+11 %) on. Below that the
  verdict was `inconclusive`, never a wrong `pass`: in those comparisons the CV within loads was 12–24 %, over the 5 % limit.
- `dut_napi_ns_per_packet` adds the program's cost to about 1,000 ns of other work, so the same change is a few percent there,
  under or near the 5 % threshold. It is found in at most 4 of 6. The overall verdict follows the program metric.
- Few comparisons per build (6): the shares are rough.
