# ADR-0007: Statistics: robust summaries, noise gating, seeded bootstrap

- **Status:** Accepted (owner, 2026-10-30); amended (owner, 2026-12-05)
- **Date:** 2026-10-30
- **Related:** BENCHMARK_METHODOLOGY § 4, FR-CMP-*

## Context
Performance samples are noisy, often non-normal, and sometimes bimodal (scheduler spikes). CI
needs deterministic verdicts. False alarms erode trust faster than missed small regressions do.

## Options considered
1. **Mean ± stdev with a t-test:** assumes normality, sensitive to outliers. Needs SciPy for
   p-values.
2. **Mann–Whitney U:** robust, but answers "are the distributions different", not "how much
   slower". Needs SciPy or a custom implementation.
3. **Median + IQR/MAD/CV + double threshold + seeded bootstrap CI of the relative median
   difference:** robust, gives an effect size with uncertainty, stdlib-only, deterministic.

## Decision
Option 3, exactly as specified in BENCHMARK_METHODOLOGY § 4: CV gating → `inconclusive`;
regression needs the relative **and** absolute threshold **and** a CI entirely on the worse side.
Fixed seed `20261030`, B = 2000.

## Consequences
- No SciPy or NumPy. Bootstrap cost is acceptable for ≤ 1,000 samples per side (NFR-PERF-002).
- `inconclusive` will be common on noisy hosts. This is intended and documented, with guidance
  (host prep, A/B interleaving).
- Revisit if A/A validation shows a false-positive rate above 5%, or sensitivity below 95% on
  the reference host.

## Amendment 2026-12-05 (owner): resolution floor for the CV gate
- **Found:** in a VM, `netbench ab` of a 5 ns program against a 60 ns build of it was `inconclusive`, not a
  regression (Δ +1100 %, CI [+1080 %, +1120 %]). The fast side's values were `[5,5,5,5,6,5,5,5,5,5]` ns: a CV of
  6.2 %, over the 5 % limit. The kernel reports `BPF_PROG_TEST_RUN` time in whole ns, so one tick is 20 % of a 5 ns
  program. The CV gate could never pass for programs of a few ns, however stable.
- **Decision:** a side is too noisy only when its CV is over `max_cv_pct` **and** its stdev is more than the
  metric's resolution. The adapter declares each metric's resolution (`MetricSpec.resolution`; 1 ns for
  `prog_ns_per_packet`), the result records it per metric (`metrics[].resolution`), and `compare` uses the larger of
  the two sides. Options not taken: a lower CV limit per scenario (pushes the problem to every user), a larger
  `repeat` (the kernel truncates the average, so the step stays 1 ns), MAD instead of stdev (0 for most such runs,
  so it would hide real noise too).
- **Consequence:** real noise is still caught: a spread larger than one step still trips the gate. A result
  without a resolution (an older file, or a metric with none) is judged by the CV alone, as before.

## Amended by ADR-0011 (owner, 2026-12-05): bootstrap by load
The bootstrap of § 4.3 resamples a side by load when its values come from more than one load of the program
(two stages: loads, then the samples inside each drawn load). A side with one load keeps the sample bootstrap
above, with the same draws. Details: [ADR-0011](0011-repeated-loads.md), BENCHMARK_METHODOLOGY § 4.3.
