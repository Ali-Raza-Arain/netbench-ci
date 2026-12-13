# ADR-0012: The noise gate judges the spread inside the loads

- **Status:** Accepted (owner, 2026-12-06: approach chosen in the prompt; accepted on the GitHub reference run)
- **Date:** 2026-12-06
- **Deciders:** owner
- **Related:** ADR-0011 (amends its § 4 on the CV gate), ADR-0007 and its resolution-floor amendment,
  BENCHMARK_METHODOLOGY § 4.2 rule 4 and § 10, T3.9

## Context
Since ADR-0011 a run takes its samples from several fresh loads, and the bootstrap resamples the loads, so the
interval includes how loads differ. The CV gate (rule 4) still used the CV over all values, so it counted the same
load-to-load spread a second time, as host noise.

VM `nb` (T3.9 step 5, second run, 2026-12-06, host prepared, `scripts/method_validation.py`, n 20): A/A 0
regression and 0 improvement, but sensitivity only **8 of 20**. 46 of the 60 sensitivity case rows were
`too noisy: current`: the slow sample's loads ran at medians from about 58 to 71 ns, a total CV median of 6.3 %,
while inside each load the CV median was 4.4 %. On 2026-12-05, with one load per side, the same test gave 20 of 20.
Replaying the stored results with the gate on the spread inside the loads gave sensitivity 18 of 20 and still
0 false verdicts in A/A (the replay reproduced the real verdicts exactly with today's gate).

## Options considered
1. **Keep the gate on all values:** honest about the spread, but a program whose loads differ by a few percent
   can then never give a verdict, however quiet the host. The interval already answers whether a change is more
   than the loads' spread.
2. **Raise `max_cv_pct` in the built-ins** (for example 10 %): loosens the gate for every kind of noise, not only
   the part the interval already covers.
3. **Judge the spread inside the loads:** the gate keeps doing its job (refusing verdicts on a noisy host, seen
   inside each load), and the spread between loads is left to the interval. Chosen.

## Decision
1. Rule 4 uses, for a side whose values come from more than one load (with one measured sample per value), the
   **pooled within-load** stdev `sqrt(Σ (v - mean of its load)² / (n - k))` and the CV that stdev gives over the
   mean of all values. The resolution floor compares that stdev with the resolution, as before.
2. A side from one load, or with one value per load (nothing to pool), keeps the plain stdev and CV, to the bit,
   so single-load verdicts do not change.
3. The reason names it: `too noisy: current CV within loads X% is over Y%`, and `its stdev within loads`. The
   reports' noise limit reads "CV within a load up to Y%". The CV shown per side stays the CV of all values, as
   measured (a report computes nothing).
4. "Values average to 0" (null CV although the values differ) is still judged on all values.
5. The validation script's two-run noise check uses the same rule.

## Consequences
- More verdicts on programs whose loads differ while each load is quiet. Whether a difference is more than the
  loads' spread is the interval's question, with as many clusters as loads (default 5): few clusters make the
  interval wide, which gives `inconclusive`, not a false verdict.
- A report can show a side CV over the limit beside a verdict; the noise-limit line and METHODOLOGY § 4.2 explain
  it.
- Confirmed on the reference host (GitHub runner, `method-validation` n 20, 2026-12-06): A/A 20 pass, no false
  verdict; sensitivity 20 of 20; noise check quiet. The laptop VM gave A/A 0 false verdicts and sensitivity 16 of
  20 (single spikes; COMPATIBILITY.md). Revisit if the A/A false-positive rate rises or sensitivity on the
  reference host drops under 19 of 20.
