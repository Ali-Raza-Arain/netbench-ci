# Benchmark Methodology

Status: Draft v1. This document defines how NetBench measures, summarizes and judges. The code
in `stats.py` and `compare/` must implement exactly this. Change this document first, then the code.

## 1. Principles

1. A result is a **measurement plus its context**. Without context it is not a result.
2. Prefer **robust statistics** (median, IQR, MAD) over the mean.
3. Quantify noise and refuse to judge when noise is too high: `inconclusive` is a valid,
   honest answer.
4. Never remove outliers silently. Report them.
5. Same inputs give the same verdict (seeded resampling).
6. NetBench **detects and reports** host conditions. It never tunes the host automatically.

## 2. Sources of noise and how NetBench handles them

| Source | Effect | NetBench handling |
|---|---|---|
| CPU frequency scaling (governor, turbo/boost) | Large run-to-run variation | Recorded (`cpu.governors`, `cpu.boost`, `cpu.freq_mhz` start/end). Doctor warns. Compatibility `warn` |
| Scheduler migration and other tasks on the CPU | Spikes, bimodal samples | `run.cpu` affinity. Recommend `isolcpus`. `load_avg` recorded |
| SMT sibling activity | Shared core resources | `cpu.smt_active` recorded. Recommend an idle sibling or SMT off |
| Virtualization and noisy neighbors | High CV, steal time | `virtualization` recorded. Compatibility `strict`. Results labeled indicative |
| JIT disabled or hardened | Changes the numbers completely | `bpf.jit_enable` is `strict`. `bpf.jit_harden` is `warn` |
| Speculative-execution mitigations | Kernel-path overhead differs | `security.mitigations` recorded (`warn`) |
| Cold caches / first run | First samples slower | Warm-up samples, excluded from aggregates |
| Thermal throttling | Slow drift within a run | `cpu.freq_mhz` start/end. Interleaved A/B (§ 6) cancels drift |
| Measurement quantization (integer ns in test-run) | Coarse steps for fast programs | Set `regression_abs` above one step, such as 1.5 ns. See § 9 |
| Tool and kernel versions | Different code paths | Recorded. Kernel `strict`, tools `warn` |

## 3. Measurement procedure (per run)

1. Validate the scenario and build the plan (no side effects).
2. Snapshot the environment (start).
3. For each of `run.loads` loads ([ADR-0011](../adr/0011-repeated-loads.md)): set up the backend
   (load the program fresh, write packets), warm up, measure this load's share of the samples, tear
   down and clean up what the load created. The shares differ by at most one sample.
4. **Warm-up:** `run.warmup_samples` iterations of the full sample loop, in every load (a fresh load
   is cold again). Values are recorded separately and never aggregated.
5. **Measure:** the load's share of `run.samples`. With `order: round_robin`, every sample runs each
   case once (A B C, A B C, …) so slow drift spreads evenly across cases. Each sample records its
   load.
6. Functional checks (`expect_action`) on every sample, warm-up included.
7. Snapshot volatile environment fields (end). Warn on changes (for example, governor or frequency
   changed during the run; thresholds in RESULT_SCHEMA § 2.1).
8. Compute per-metric summaries (§ 4.1). Write the result.

Defaults: 3 warm-up per load, 10 samples over 5 loads, repeat 1,000,000 for micro mode. With fewer
than 5 samples, NetBench still produces a result, but `compare` returns `inconclusive`.

Why several loads: each loaded instance of a program has its own steady speed (seen as ±6 % on a
GitHub-hosted runner, with a CV of about 1 % inside one load). Samples from one load cannot show that
spread, so summaries (median, CV) run over the samples of all loads.

## 4. Statistics and the regression rule

### 4.1 Per-metric summary (`stats.summarize`)
For measured values `x` (n ≥ 1):

| Field | Definition |
|---|---|
| `n` | count |
| `median` | `statistics.median(x)` |
| `mean` | `statistics.fmean(x)` |
| `stdev` | sample stdev (n−1). `0.0` if n < 2 |
| `min`, `max` | |
| `q1`, `q3` | `statistics.quantiles(x, n=4, method="inclusive")`. If n < 2, both = median |
| `iqr` | `q3 − q1` |
| `mad` | `median(|xᵢ − median|)` |
| `cv_pct` | `stdev / abs(mean) × 100`, so it is never negative. `null` + warning `cv_undefined` if mean = 0 |
| `outliers` | indices with `xᵢ < q1 − 1.5·iqr` or `xᵢ > q3 + 1.5·iqr` (reported, not removed) |

Round only for display. Stored values keep full float precision.

`abs(mean)`: a negative CV would always pass the noise gate in § 4.2. Current metrics are not negative,
but a decreasing counter could produce negative deltas. Input must be finite: an unparsable or failed
value is a metric status (FR-RUN-006), never a number, so `summarize` refuses NaN, infinity and an empty
list as a bug in the caller.

### 4.2 Comparison of one metric for one case
Inputs: baseline values `b`, current values `c`, direction, threshold
(`regression_pct`, `regression_abs`, `improvement_pct`), noise (`max_cv_pct`, `min_samples`).

```
Δ      = median(c) − median(b)
Δ%     = Δ × 100 / |median(b)|        (undefined if median(b) = 0)
worse  = (direction == lower_is_better and Δ > 0) or (direction == higher_is_better and Δ < 0)
better = the opposite non-zero case
CI     = 95% bootstrap percentile interval of Δ% (§ 4.3)
```

Decision, in order. The first match wins:

0. Either run did not succeed (`run.status`) → `error` on every row, gating or not, with no deltas: its numbers
   must not be compared (FR-RUN-009), and a failed functional check leaves its metrics `available`.
1. Metric status not `available` on either side → `error` if current has status `error` or `invalid`, else
   `inconclusive` (reason: missing on baseline/current). A gating metric holding text, or numbers too extreme to
   summarize, counts as not available.
   1b. `unit`, `direction` or `derived` differs → `error`, with no deltas: the numbers now mean something else (§ 5).
2. Compatibility `incompatible` → `inconclusive`.
3. `n_b < min_samples` or `n_c < min_samples` → `inconclusive`.
4. `cv_b > max_cv_pct` or `cv_c > max_cv_pct`, or a side has a `null` CV although its values differ
   (they cancel out to mean 0) → `inconclusive` (too noisy, or noise cannot be judged). An all-zero
   side has no noise and goes on to the next rules: a throughput that collapsed to 0 must still be a
   `regression`, not hidden as `inconclusive`.
   **Resolution floor** (ADR-0007, amended 2026-12-05): a side over `max_cv_pct` is still not too noisy
   when its stdev is at most the metric's `resolution`, the larger of the two sides' (RESULT_SCHEMA). A
   spread of one step of the source is all the source can show, not noise: the kernel reports
   `prog_ns_per_packet` in whole ns, so on a 5 ns program a single 6 among nine 5s is a CV of 6.2 %. With
   no resolution on either side the CV alone decides. The reason then names the stdev and the resolution.
   **Within loads** (ADR-0012): for a side whose values come from more than one load (one measured sample per
   value), the CV and stdev of this rule are pooled within the loads: `sqrt(Σ (v - mean of its load)² / (n - k))`,
   and the CV of that stdev over the mean of all values. The spread between loads is left to the interval (§ 4.3).
   One load, or one value per load, uses the plain CV and stdev. The reason then says "CV within loads". The null-CV
   case above is still judged on all values.
   4b. **Clear despite noise** (ADR-0012 amendment, T6.6): a side too noisy for rule 4 still gets a verdict when
   the interval is wholly past the threshold, since the interval already holds the noise. `worse`,
   `|Δ%| ≥ regression_pct`, `|Δ| ≥ regression_abs` and the CI wholly on the worse side of `regression_pct` →
   **`regression`**; `better`, `improvement_pct` set, `|Δ%| ≥ improvement_pct` and the CI wholly on the better side
   of it → **`improvement`**. Past the threshold, not only past 0. The reason gives the change and the CI, then
   "clear despite noise (" and rule 4's reason. Otherwise rule 4 stands: `inconclusive`. Needs rule 5 to hold
   (`median(b) ≠ 0`, numbers that can be computed with); the null-CV case never gets here.
5. `median(b) = 0` → `inconclusive` (relative change undefined). Also numbers too extreme to compute with.
6. `worse` and `|Δ%| ≥ regression_pct` and `|Δ| ≥ regression_abs`:
   - CI lies entirely on the worse side of 0 → **`regression`**
   - otherwise → `inconclusive` ("exceeds threshold but not distinguishable from noise")
7. `better` and `improvement_pct` is set and `|Δ%| ≥ improvement_pct` and CI lies entirely on the
   better side of 0 → **`improvement`**
8. Otherwise → **`pass`**.

`Δ` and the CV come from `values`, recomputed: a summary stored in a file is not trusted.

A metric gates if it is primary (not derived, not informational) on **either** side and selected by **either**
scenario's `metrics`. So a later file or release cannot turn a regression into `info` by changing a flag or dropping
the metric: it becomes `error` or `inconclusive`. Other metrics get verdict `info` and never affect the overall
verdict. They report deltas, without a CI. Overall verdict precedence: `error` > `regression` > `inconclusive` >
`improvement` > `pass`. A comparison with no gating metric is `inconclusive`: `pass` would be a green check on nothing.
It stays exit 5 even with `--allow-inconclusive`, which tolerates noise, not having judged nothing. The same goes
for incompatible results, and for gating metrics none of which has numbers on both sides: nothing was compared.

### 4.3 Bootstrap
- Resamples: `B = 2000` (configurable later). RNG: `random.Random(20261030)`, a fixed, documented
  seed, so results are deterministic (FR-CMP-010).
- Sort `b` and `c` first, so only the values count, not their order.
- For each resample: draw `n_b` values from `b`, then `n_c` values from `c`, with replacement, each as
  `values[int(rng.random() * n)]`. Then compute `Δ%*` from their medians. Skip resamples where the
  baseline median is 0.
- **Loads** (ADR-0011, amends ADR-0007): a side whose values come from more than one load is resampled
  in two stages, so the variation between loads is in the interval. The load of each value comes from
  the result's measured `samples[]` of that case, in order (`samples[].load`); they are used only when
  there is exactly one sample per value, otherwise the side counts as one load (a result whose samples
  were left out, or an older one). The values are grouped by load, each group sorted, and the groups
  sorted by their values, so neither load numbers nor order count. For the side's resample: draw `k`
  loads (as many as it has) with replacement, each as `groups[int(rng.random() * k)]`; then, for each
  drawn load in turn, draw as many values as it holds from it, each as
  `group[int(rng.random() * n_load)]`. The side's resample median is the median of all drawn values.
  Baseline first, then current, as above. A side with one load draws no load at all, so it is exactly
  the sample bootstrap and single-load inputs keep their pinned intervals.
- A side with one load (or no `samples[]`) cannot show load offsets, so its interval may be too narrow.
  The comparison then carries a `one_load` warning for that side (RESULT_SCHEMA § 4), when both runs
  succeeded and something was compared. The verdict is not changed, so older baselines keep working. `random()` is the one method whose sequence Python guarantees across versions;
  `choices` and `randrange` have no such guarantee. The whole calculation is pinned by a test on Python
  3.11 to 3.13, so a change on a Python added to CI gets caught, not silently taken over.
- CI = 2.5th and 97.5th percentiles of `Δ%*`: `statistics.quantiles(deltas, n=40, method="exclusive")`,
  indices 0 and 38.
- The CI is `null`, so rule 6 cannot produce `regression` → `inconclusive`, when:
  - `median(b) = 0`: `Δ%` is undefined;
  - over 2.5 % of the resamples were skipped. That is more than the tail the interval leaves out, and all
    of them lie on one side, so what is left can look certain: `[0, 0, 10, 10, 10]` against `[5]*5` would
    give `(-50, -50)`. At a sensible `max_cv_pct` this never happens: a baseline with a CV of 5 % does not
    reach 0 in a resample in practice;
  - fewer than 39 resamples are left: below that the cuts fall outside the data;
  - the numbers are too extreme to compare (overflow).

### 4.4 Why these choices
- The **median** resists the occasional scheduler spike. The **CV gate** keeps verdicts from being
  issued on noisy hosts. The **double threshold** (relative and absolute) can keep 1 ns quantization steps on tiny
  programs from counting as 6% regressions: `[18]*10` to `[19]*10` is one step with a CI of no width, and the true
  change could be 18.99 to 19.00. That needs `regression_abs` above one step, such as 1.5 ns. The default of 0 knows no
  unit, so it catches them. A series of one-step changes then passes each time: that is the price, and a
  baseline kept from before them still sees the sum. The **CI** requirement makes a
  threshold-crossing that is within noise come out `inconclusive` instead of a false failure.
- Stdlib only (`statistics`, `random`): no SciPy dependency (ADR-0007).

## 5. Compatibility rules

Evaluated before any metric verdict (FR-CMP-002). Field names below are what
`--allow-mismatch` accepts. Environment fields are written without the `environment.` prefix.

| Field | Severity | Effect of mismatch |
|---|---|---|
| `schema_version` (major) | blocking | Comparison refused (exit 2) |
| `scenario.comparability_sha256` | blocking | `incompatible`: gating metrics `inconclusive`, unless rule 0, 1 or 1b already said `error`. Cannot be allowed |
| metric `unit` / `direction` / `derived` | blocking if primary | That metric `error` |
| `arch` | blocking | `incompatible` |
| `kernel.release` | strict | `incompatible` unless allowed |
| `cpu.model` | strict | `incompatible` unless allowed |
| `bpf.jit_enable` | strict | `incompatible` unless allowed |
| `virtualization` | strict | `incompatible` unless allowed |
| `cpu.affinity`, `cpu.smt_active`, `cpu.boost`, `cpu.governors`, `cpu.logical_count` | warn | Shown |
| `security.mitigations`, `kernel.cmdline`, `bpf.jit_harden`, `bpf.stats_enabled` | warn | Shown |
| `tools.*`, `backend.adapter_version`, `os.distro_version`, `tool.version` (major.minor) | warn | Shown |
| `python.*`, `memory.total_bytes`, `load_avg`, `hostname`, `labels.*` | info | JSON only, or with `-v` |

Missing on one side (`null`): treated as a mismatch at the same severity, with the reason shown. Missing on
both sides: no mismatch.

`--allow-mismatch` takes these names, also with the `environment.` prefix that reports show. `tools.*` allows
the whole family, `tools.bpftool` one member. A blocking field or an unknown name is exit 2, so a typo cannot
leave someone believing a mismatch was allowed. A member of a family can only be checked for its form, since its
names come from the results. A typo there allows nothing, and is harmless: those fields never gate, and a report
marks as allowed only what matched. Other environment fields are not compared.

A metric whose `unit`, `direction` or `derived` flag changed is reported as `metrics.<case>.<metric>.unit`. If it is primary
on either side this is blocking, and that metric is `error` (§ 4.2 rule 1b), since the numbers now mean something else. If
not, it is a warning, so renaming a derived unit does not stop every comparison. A changed `method` is a warning:
METRICS says methods must not be mixed, yet a change of wording must not stop a comparison. Read it when it appears.

Status: any non-allowed `strict` or any `blocking` mismatch → `incompatible`. Otherwise
`compatible_with_warnings` if there is any `warn` or allowed mismatch, else `compatible`.

## 6. Interleaved A/B (recommended for pull-request gating)

Comparing against a stored baseline mixes the code change with everything else that drifted
(thermal state, background load, kernel updates). Interleaving removes most of that:

- Load both programs (A = base commit build, B = head commit build) in one session, freshly in each
  of `run.loads` blocks, so load offsets spread over both sides (ADR-0011).
- Run samples in ABBA blocks (A B B A, A B B A, …) so linear drift affects both equally. The
  blocks are per sample of each case; warm-up and measurement each start a new block, in every load
  block, so an even share of measured samples gives whole blocks.
- Compare with the same rule (§ 4.2). Compatibility is trivially satisfied (same session, one
  environment snapshot).

This is `netbench ab` (F-30, CLI_SPEC § 3.8). Without it, run baseline and current back to back
on the same runner in the same job, never days apart.

## 7. Host preparation (manual)

NetBench never does these. They are recommendations, all reversible, with root needed. Record
what you did in labels (for example `--label host_prep=isolated`).

```bash
# CPU governor → performance (restore later with the previous value)
sudo cpupower frequency-set -g performance
# Disable turbo/boost (Intel pstate)        | (acpi-cpufreq / AMD)
echo 1 | sudo tee /sys/devices/system/cpu/intel_pstate/no_turbo
echo 0 | sudo tee /sys/devices/system/cpu/cpufreq/boost
# Make sure the BPF JIT is on
sysctl net.core.bpf_jit_enable              # expect 1
# Isolate a CPU for measurement (kernel cmdline, needs reboot)
#   isolcpus=2 nohz_full=2 rcu_nocbs=2      then use run.cpu: 2
# Optional: SMT off (or keep the sibling of the measurement CPU idle)
echo off | sudo tee /sys/devices/system/cpu/smt/control
# Lab mode: stop irqbalance and steer IRQs away from measurement CPUs
sudo systemctl stop irqbalance
```

Also: plug laptops into AC power, close browsers and IDEs, avoid VMs for gating, and keep the
same host for baseline and current.

## 8. Reporting and disclosure

Every report shows, per metric: n, warm-up count, repeat (micro), median, IQR, CV, unit, method,
outliers count. A result report also shows how many fresh loads took the samples (`run.loads`, ADR-0011; "N of M
measured" when a run stopped early; nothing for a result from before loads). A comparison names a side from one
load in its `one_load` warning (§ 4.3). Every comparison also shows thresholds, noise limits, the CI, every compatibility
mismatch with severity and allowed state, and the reason for each verdict.

## 9. Limitations by mode

**Micro (`bpf_test_run`)**
- Synthetic, repeated packet: warm caches and a trained branch predictor make numbers optimistic.
  Use several packet cases to exercise different code paths.
- Measures program execution only (plus a small per-iteration harness overhead). No driver, NIC,
  DMA, IRQ, NAPI or skb costs. Never present it as throughput.
- The kernel reports an **integer ns average**. Programs under ~20 ns are dominated by 1 ns steps.
  IQR is then often 0, and with an IQR of 0 any 1 ns step is reported as an outlier (§ 4.1). That
  says little about the host: read the outlier count together with the CV.
- Helpers or maps whose behavior depends on context (for example `bpf_redirect_map` targets,
  timestamps, per-CPU state) may behave differently than under real traffic.
- Programs that modify the packet may process their own modified output on later iterations.

**Lab (`lab_veth`, M5)**
- veth is not a NIC: no DMA, different NAPI behavior. It is good for relative comparisons of
  program cost, not absolute line-rate claims.
- Generator and DUT share the host. They must be pinned to disjoint CPUs, and memory bandwidth
  is still shared.

**General**
- Results from VMs are indicative. Gate merges on dedicated hardware where possible.
- NetBench promises a repeatable **procedure** and honest uncertainty, not identical numbers on
  every run.

## 10. Validating the method (required before 0.2.0)

**Reference host** (owner, 2026-12-06): a GitHub-hosted runner (`ubuntu-24.04`), through
`.github/workflows/method-validation.yml` with n = 20. Anyone can re-run it. Runs on other hosts (the project's
laptop VM, users' machines) are recorded in COMPATIBILITY.md too; a host with single spikes may fall short of
test 2 without the method being wrong (2026-12-06 VM row).

1. **A/A test (false positives):** compare `xdp_parse_drop` against itself 20 times on the
   reference host. Expect 0 `regression` and 0 `improvement` verdicts (the built-ins set `improvement_pct`, so a
   false improvement counts too; ADR-0011 § 7). Record the observed CV distribution.
2. **Sensitivity test:** compare `xdp_parse_drop` vs `xdp_parse_drop_slow` (known extra work).
   Expect `regression` in ≥ 19 of 20 comparisons.
3. Record both outcomes, plus kernel, CPU and VM type, in
   [COMPATIBILITY.md](COMPATIBILITY.md#tested-matrix). Re-run after any change to `stats` or `compare`.
4. **Smallest slowdown found** (T6.5): compare `xdp_parse_drop` with a series of builds that do a little more work each, and
   record the smallest measured slowdown found in ≥ 95 % of the comparisons, from which on every slower build is found too.
   Results: [COMPATIBILITY.md § Smallest slowdown found](COMPATIBILITY.md#smallest-slowdown-found). Not an acceptance
   criterion: it says how small a change a host can show, which depends on the host.

`scripts/method_validation.py` runs 1 and 2 with `netbench ab` (the two tests alternate in ABBA blocks), plus a
two-run noise check of each built-in scenario, and writes a summary with the COMPATIBILITY.md row. Run it as root
in a VM or on a dedicated host: `sudo .venv/bin/python scripts/method_validation.py --cpu N --out DIR`.
`--lab` instead of `--cpu N` does the same for lab mode, with the built-in lab scenarios (T5.4).
The slow sample of test 2 costs about ten times the fast one, so test 2 shows only that a large regression is found;
test 4 shows how small a change can be. `scripts/sensitivity_ladder.py` runs it (also with `--lab`), after
`make -C bpf all ladder`, which builds `bpf/ladder/` into `bpf/build-ladder/`, not shipped in the wheel. Each build multiplies a
value carried from packet to packet; a few such steps can cost nothing measurable, because the CPU runs them beside the rest
of the work, so a build is judged by its measured slowdown, not by its steps. The summary of tests 1 and 2 also gives each A/A comparison's shift (how much worse B is,
in %) and how often B came out worse: always worse points to load order, a random sign with a steady size to an
offset per loaded program (T4.4 finding).
