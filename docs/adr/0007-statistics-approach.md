# ADR-0007: Statistics: robust summaries, noise gating, seeded bootstrap

- **Status:** Accepted (owner, 2026-10-30)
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
