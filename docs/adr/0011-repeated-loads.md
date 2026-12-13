# ADR-0011: Repeated loads: per-load variation in the run and in the confidence interval

- **Status:** Accepted (owner, 2026-12-05: approach, default 5 loads, warm-up per load, warning for one load,
  `ab` blocks loading both objects)
- **Date:** 2026-12-05
- **Deciders:** owner
- **Related:** ADR-0007 (amends its bootstrap), ADR-0003, BENCHMARK_METHODOLOGY § 3, § 4.3, § 10,
  SCENARIO_SPEC `run`, RESULT_SCHEMA `samples[]`, CLI_SPEC § 3.3 and § 3.8, T4.4, T3.7

## Context
A run loads the program once and takes every sample from that one loaded instance. Two findings show that a
loaded instance has its own steady speed:

- GitHub-hosted runner (AMD EPYC, Azure, kernel 7.0, 2026-12-05): `netbench ab` of `xdp_parse_drop` against
  itself, 10 times. The shift of B against A was −6.06 to +4.84 % (2 worse, 5 better, 3 equal), while the CV
  inside each run was about 1 %. Verdicts: 3 pass, 5 improvement, **2 regression**. One earlier run: every case of
  B 2 ns slower (31 vs 33 ns), CI [+4.8 %, +6.5 %].
- The sign is random, so this is not load order. Interleaving (ABBA) cancels drift in time but not an offset tied
  to the instance. The likely cause is where each load's JIT image lands (alignment, instruction cache, iTLB);
  that is a guess, and the decision does not depend on it.
- In the reference VM the effect was hidden: its programs take 4–5 ns, and 6 % is 0.3 ns, under the 1 ns
  resolution. Real programs are slower.

The bootstrap of ADR-0007 resamples samples as if each were independent. With one load per side, the
load-to-load variation is not in the data at all, so the CI is too narrow and an offset becomes a verdict. This
hits `ab` and also `run` + `compare`, where baseline and current are always different loads.

## Options considered
1. **Raise the default thresholds** (for example 10 %): hides the cause, loses sensitivity, and an offset over
   the threshold still becomes a verdict.
2. **Reload during the run, keep the sample bootstrap:** the offsets become spread, but with a few loads the
   samples are still treated as independent (pseudo-replication), so the CI stays too narrow.
3. **Reload during the run and resample by load (cluster bootstrap):** the CI includes the load-to-load
   variation. Chosen by the owner, 2026-12-05.

## Decision
1. **`run.loads`** (int, 1–100, default **5**): the measured samples of a run are taken from this many fresh
   loads of the program. Override: `--loads N` on `run` and `ab`. It is part of `config_sha256`, not of
   `comparability_sha256` (like `samples`). It may not exceed `run.samples`. When neither the scenario nor
   `--loads` sets it, it is `min(5, run.samples)`, and that number is recorded (owner, 2026-12-05, during T3.9:
   `--samples 3` must keep working).
2. **One load** = the adapter's `setup`, then `run.warmup_samples` warm-up samples per case (a fresh instance
   is cold again), then its share of the measured samples, round-robin over the cases as today, then the
   adapter's `teardown` and the cleanup of everything that load registered, before the next load starts. The
   shares differ by at most one sample, the earlier loads taking the extra ones. Cleanup at the end of the run,
   on errors and on signals is unchanged (it covers the load in progress).
3. **`ab`:** a block loads both objects fresh, takes its share of the pairs in ABBA order, and unloads both.
   There are `run.loads` blocks, so each object gets `run.loads` loads, and drift and load offsets both spread
   over the two sides.
4. **Results:** every measured and warm-up sample records `load` (0-based). `run.loads` is in the normalized
   scenario and in `run.overrides`. Summaries (median, CV and the rest) stay over all measured samples, so the CV
   gate now sees load-to-load spread too.
5. **Bootstrap (amends ADR-0007 § 4.3):** for each side, draw its loads with replacement (as many as it has),
   then, inside each drawn load, draw that load's samples with replacement; the median of all drawn values is the
   side's resample median. Same seed, same `random()` draws only, same B = 2000, same skip and null rules. A side
   with one load reduces to today's sample bootstrap, so the numbers pinned for single-load inputs do not change.
6. **One load on a side** (an older result, or `loads: 1`): the comparison carries a warning that load-to-load
   variation was not measured. It is not made `inconclusive`, so old baselines keep working.
7. **Validation** (BENCHMARK_METHODOLOGY § 10) is re-run in the reference VM and on a GitHub-hosted runner.
   Acceptance stays: A/A 0 regressions in 20, sensitivity ≥ 19 of 20. The GitHub A/A also must show no false
   improvement, since the built-ins set `improvement_pct`.

## Consequences
- A run takes longer: each load costs a `bpftool prog loadall` and a pin removal (tens of ms), plus warm-up per
  load. Default 5 loads with 3 warm-up samples per case: 15 warm-up samples per case instead of 3.
- The CI gets wider where loads differ. Some comparisons that were `regression` become `inconclusive`. That is the
  honest answer: the method could not tell a load offset from a change.
- Result schema `1.0` gains `samples[].load` and `run.loads` before 0.2.0 freezes it; fixtures and goldens are
  regenerated. Exit codes do not change.
- Adapters keep their contract (`setup`, `run_sample`, `teardown`); the run engine calls them once per load, so
  `setup` must work again after a cleanup (the bpffs pin directory is created again with the same name).
- Revisit if the validation still shows A/A false positives above 5 %, or if a cause is found that a single load
  can avoid (for example a way to fix the JIT image placement).

## Amended by ADR-0012 (proposed, 2026-12-06): the CV gate
§ 4 said the CV gate now sees the load-to-load spread too. In VM `nb` that made a slow program's quiet loads look
noisy (sensitivity 8 of 20). [ADR-0012](0012-noise-gate-within-loads.md): the gate judges the spread inside the
loads; the spread between them stays in the interval.

## Amendment 2026-12-06 (owner): the reference host of § 7
The laptop VM `nb` gave A/A 0 of 20 but sensitivity 16 of 20 with ADR-0012 (single spikes inside loads). The
reference host for the § 10 acceptance is a GitHub-hosted runner (`method-validation.yml`, n 20); VM runs are
recorded in COMPATIBILITY.md as they come out.
