# Changelog

All notable changes to this project are documented here.
Format: [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).
Versioning: [Semantic Versioning](https://semver.org/) (pre-1.0: minor versions may break things).

## [Unreleased]

### Added
- ADR-0014: what stays stable from 1.0. Commands, flags, exit codes, result and scenario schemas, hashes, warning codes and
  `doctor` check ids are; text output, logs and the Python modules are not. Verdict rules change only in a minor version.
- Python 3.14 and 3.15 in the CI matrix.

### Changed
- `doctor`: on Ubuntu 26.04 a missing `bpftool` is `sudo apt install bpftool`, its own package there.
- Help and usage errors have no colors on any Python. From Python 3.14 argparse colors them by itself, also with `--no-color`.

## [0.3.1] - 2026-12-30

Measurements, verdicts, file formats and exit codes are the same as in 0.3.0.

### Added
- `doctor`: the remediation of a missing tool or of the pktgen module is the install command of the host's distribution
  (Ubuntu and Debian `apt`, Fedora `dnf`; marked untested outside Ubuntu), and the text report ends with one command that
  installs everything a backend needs. It was always `apt` before. `doctor` still installs nothing.
- README: badges, a small flow diagram, a sample `compare` output and a Community section. Its links are absolute, so
  they also work on PyPI.

### Changed
- The overview diagram shows lab mode as built, and its regression rule, capabilities and tools match the code.
- The lab mode diagram describes lab mode as released; the cleanup diagram lists the pktgen module. Internal task numbers are
  gone from the diagrams.
- README: says that `run --allow-sysctl` asks to confirm (`--yes` without a terminal), and that `cleanup --stale` needs root to
  see everything.

## [0.3.0] - 2026-12-23

### Added
- Lab mode: backend `lab_veth` for `run`, `ab`, `validate` and `doctor` (ADR-0013). A scenario with `lab` and `traffic`
  sections measures a program under real packet flow: the kernel's pktgen sends from one network namespace over a veth
  pair to the program in another, each on its own CPUs, all made by the run and removed after it. At a fixed rate the
  CPU cost per packet gates (`dut_napi_ns_per_packet`, `prog_run_ns_per_packet`); at max rate, packets per second
  (`dut_rx_pps`). Needs root.
- `--allow-sysctl` is now used: naming `prog_run_ns_per_packet` in a lab scenario turns on `kernel.bpf_stats_enabled` for
  the run, and restores it.
- `doctor`: check `kernel.pktgen`, required for `lab_veth`.
- `scripts/perf_self.py`: prints what NetBench itself costs (start-up, memory, and the time a run adds per sample,
  NFR-PERF-001 to 006); `ci.yml` runs it with the built wheel. Gates nothing.
- `scripts/sensitivity_ladder.py` and `bpf/ladder/` (`make -C bpf ladder`): the smallest slowdown NetBench reports on a host
  (BENCHMARK_METHODOLOGY § 10, test 4). The slower builds are not in the wheel.
- Built-in lab scenarios `lab-xdp-drop`, `lab-xdp-parse-drop` (needs `--allow-sysctl`) and `lab-xdp-parse-drop-max`. They
  use CPUs 1 and 2.
- `cleanup --stale` finds `kernel.bpf_stats_enabled` left on by a killed run, through the marker file the run keeps in
  `/run/netbench`, and turns it off with `--yes`.

### Changed
- `doctor`: `tools.xdp_tools` is optional. Lab mode does not use xdp-tools.
- `netbench schema scenario` has the new optional sections. Hashes of existing scenarios, the result schema and results of
  `bpf_test_run` do not change.

### Fixed
- Ubuntu 22.04: every run failed with `no program … found: xdp`, because bpftool 5.15 pins a program under its section's name.
  Lab mode also attaches programs with iproute2 5.15 now.
- A tool that is on `PATH` but does not start (for example a `clang` built for another CPU) no longer stops a run that does
  not need it: the environment records why its version is missing. `doctor` warns instead of reporting a bug.
- `bpftool` or `ip` output with a number of thousands of digits or very deep nesting is a failed run (exit 4) or an unknown
  version, not a crash (exit 70).
- A pin directory that cannot be read after the program was loaded is exit 3, not a crash (exit 70).

## [0.2.1] - 2026-12-14

### Changed
- `compare` and `ab`: a gating metric that is too noisy (CV over the limit) still gets `regression` or `improvement`
  when its whole 95 % interval is past the threshold, not only past 0 (METHODOLOGY § 4.2 rule 4b, ADR-0012
  amendment). The reason says "clear despite noise". Before, such a run was always `inconclusive`, however large the
  change.

## [0.2.0] - 2026-12-13

### Added
- Repeated loads (ADR-0011): a run takes its measured samples from `run.loads` fresh loads of the program (default 5,
  never more than `run.samples` unless set), each warmed up again and cleaned up before the next. `--loads N` on `run`
  and `ab`; in `ab` each block loads both objects. Every sample records its `load`; the CSV report has a `load`
  column. The plan shows the load, pin directory and cleanup once per load. A failed cleanup between loads stops the
  run with exit 6. The comparison bootstrap resamples by load (two stages: loads, then the samples inside each), so
  the interval includes the variation between loads and an offset of one load is no longer a verdict. A side from a
  single load (an older result, or `--loads 1`) is judged as before, with a `one_load` comparison warning that says
  what to do (save the baseline again, or run again, with `--loads 2` or more). The text
  and Markdown result report show a `Loads` line. The noise gate (CV limit) judges the spread inside the loads (ADR-0012), so a quiet
  program whose loads differ is not called too noisy; reports say "CV within a load up to N%".
- CI_INTEGRATION § B.2: the example pull-request workflow was run on a VM-backed self-hosted runner and fixed
  (install step, `sudo` with the venv path, pinned actions, `persist-credentials: false`, base SHA through `env`,
  `git worktree` on a persistent runner, report only when the comparison exists, hidden `.netbench/` artifact).
- `scripts/perf_compare.py`: times `netbench compare` on the NFR-PERF-002 inputs (1,000 samples of one gating metric,
  and 16 cases of 100, both over 5 loads); `ci.yml` runs it with the built wheel and shows the table on the run page.
- `scripts/method_validation.py`: the BENCHMARK_METHODOLOGY § 10 validation (A/A and sensitivity, 20 each, with
  `netbench ab`) plus a two-run noise check. An A/A `improvement` fails it as a regression does (ADR-0011 § 7). First result in COMPATIBILITY.md: a Ubuntu 24.04 VM, 0 of 20 A/A false
  positives, 20 of 20 regressions found.
- README quickstart: install from a checkout, validate, dry-run, run, baseline, compare, `ab` and report; a scenario for
  your own program; exit codes; how to read a verdict and why few-ns programs in a VM are often inconclusive.
- Project documentation pack: PRD, architecture, requirements, specs, roadmap, task backlog,
  ADRs.
- v0.1.0 source restored to the repository to match the published sdist.
- Dev tooling: ruff, mypy (strict) and pytest configuration, `[dev]` extras and a `Makefile`
  (`install fmt lint type test cov build bpf clean`). Tests marked `privileged` or `lab` are
  deselected by default and skipped unless opted in and running as root.
- `python -m netbench_ci` behaves exactly like `netbench`.
- `netbench --help` and `netbench doctor --help` show usage examples.
- `netbench schema result|baseline|comparison|scenario|doctor|validation|plan|baseline_list`: prints the JSON Schema.
- `netbench baseline save|list|show`: store a successful result under a name, list what is stored, and show it.
  `show` also takes the path of a baseline or result file. `save` refuses a run that did not succeed, and will
  not overwrite without `--force`.
- `netbench compare --baseline NAME|PATH --current PATH`: compatibility first, then a verdict per metric, with the
  thresholds, noise limits, interval and reason shown; exit 0, 1, 2, 4 or 5. Options: `--threshold METRIC=PCT[:ABS]`,
  `--allow-mismatch FIELD`, `--allow-inconclusive`, `--output PATH`, `--json`. `--allow-inconclusive` tolerates noise,
  not a comparison where nothing was compared.
- `netbench report FILE [--format text|markdown|csv] [--github-summary] [--output PATH]`: renders a result, baseline or
  comparison, computing nothing again. Exit 0 whatever the verdict inside. `--github-summary` appends Markdown to
  `$GITHUB_STEP_SUMMARY`. Text from a file cannot inject an image, link or HTML into the summary.
- `report --format csv`: one row per sample per case per metric, with exact numbers. A metric with no samples has a
  row that says why. Text from a file cannot run as a formula in a spreadsheet.
- `netbench run SCENARIO`: validates the scenario, prints the plan, runs it, cleans up and saves the result, also when
  the run fails or is interrupted. `--dry-run` prints only the plan, changes nothing and needs no root; with `--json` it
  prints the `netbench.plan` document. With `--json`, a run prints the result on stdout and its text on stderr. Options:
  `--output`, `--samples`, `--warmup`, `--repeat`, `--cpu` (recorded in the result), `--label KEY=VALUE`,
  `--record-hostname`, `--allow-live-interface`, `--allow-sysctl`, `--yes`. Exit 0, 2, 3, 4, 6, 70 or 130. Under
  `sudo`, what the run wrote in that user's own directories goes back to them.
- The wheel ships the built-in scenarios and the sample BPF objects under `netbench_ci/_builtin/`, so after
  `pip install`, `netbench validate builtin:micro-xdp-pass` works. The build fails if an object is missing or older
  than its source; the sdist carries the objects, so installing from it needs no clang. In a source checkout,
  `builtin:` reads the checkout. License metadata is now `Apache-2.0 AND (GPL-2.0-only OR BSD-2-Clause)` with all
  three license files. `make wheel-check` checks an installed wheel. A release workflow publishes a pushed `v*` tag to
  PyPI with Trusted Publishing after approval (not used yet).
- Built-in scenarios in `scenarios/`: `micro-xdp-pass`, `micro-xdp-drop` and `micro-xdp-parse-drop`. In a source
  checkout, run them as files after `make -C bpf`. `validate` and `run` also take `builtin:<name>`, which checks the
  name before touching the filesystem and lists the available names when it is wrong (exit 2).
- `netbench ab SCENARIO --a OBJ_A --b OBJ_B`: runs one scenario with two program objects in one session, samples in
  ABBA order so drift affects both alike, saves both results and compares B with A. `--pairs N` sets the samples per
  object; `--warmup`, `--repeat`, `--cpu`, labels, grants, `--dry-run`, `--json` and the comparison options work as in
  `run` and `compare`. The comparison is written with `--output`. When one run fails, both stop, and the other says
  why. Not yet run on a real kernel.
- `netbench cleanup --stale [--yes]`: lists pin dirs, network namespaces and veths with the names a run gives them, and
  removes them only with `--yes`, as root, and never while a run is in progress.
- A scenario with several packets is compared per case, matched by name, and reports keep each case together. A case
  missing on one side is inconclusive, so dropping one cannot turn a build green.
- The `bpf_test_run` backend: loads an XDP object into a pin dir the run owns, runs each packet with
  `bpftool prog run`, and removes the pin dir afterwards, also on failure. A failed load reports the verifier's
  reason and keeps its whole log.
- `--workdir DIR`: the root for runtime data (default `./.netbench`), before or after the command.
- Sample XDP programs in `bpf/` (`xdp_pass`, `xdp_drop`, `xdp_parse_drop`, `xdp_parse_drop_slow`; the slow one's
  program is also named `xdp_parse_drop`, so `netbench ab` and `compare` treat it as a slower build of it),
  built with `make -C bpf`, dual-licensed `GPL-2.0-only OR BSD-2-Clause`.
- `netbench validate SCENARIO [--json]`: checks a scenario file without running anything,
  lists every error with its field path and a hint (exit 2), or prints a summary and both hashes.
  YAML aliases (`*name`) are refused. A hostile file gets exit 2, not a crash, a hang or a flood of output.
- Project CI workflow (`.github/workflows/ci.yml`): lint, types and tests on Python 3.11–3.13,
  plus build and `twine check`. `make lint` also fails on `shell=True` or `os.system(` in `src/`.
- Privileged smoke workflow (`.github/workflows/privileged-smoke.yml`): on a GitHub-hosted VM, every privileged test
  as root, a real `netbench run`, and a check that nothing is left in `/sys/fs/bpf`. Functional only, never a
  performance gate.
- Documented exit codes (`ExitCode`) and error types. Errors print `error:` and `hint:` lines to
  stderr; Ctrl-C returns 130; an unexpected error returns 70 and prints the path of a private
  crash log instead of a traceback.
- Internal: a single, safe way to run external tools (`netbench_ci.procs`): argument lists
  only, mandatory timeouts, minimal environment, and the whole process group killed on
  timeout or Ctrl-C.
- Global options `-v`/`-vv`, `--log-level`, `--log-file` and `--no-color` (also `NO_COLOR`),
  accepted before or after the command. Logs always go to stderr; `--log-file` appends a debug
  log whatever the console level.

### Changed
- `compare` no longer calls a side too noisy when its stdev is at most the metric's resolution: the kernel reports
  `prog_ns_per_packet` in whole ns, so a stable program of a few ns always had a CV over 5 %. Results record each
  metric's `resolution` (`1.0` for `prog_ns_per_packet`, `null` when the adapter declares none).
- A result holds at most 16 cases, as a scenario has at most 16 packets, and at most 32 metrics in a case: each
  gating metric costs a bootstrap, and a hostile file must not be able to ask for hours of work.
- `doctor --backend bpf_test_run` requires `CAP_PERFMON` too: on a real kernel the verifier refuses packet pointer arithmetic
  without it. It no longer calls it needed only for stats. A non-root user who cannot write to bpffs now fails `bpf.fs`.
- A comparison's `program_sha256` may be `null`, for a backend that ran no program.
- A comparison also records each side's IQR, warm-up count and outlier count, the method, and the repeat count, since a
  report may compute nothing. `compare -v` shows them.
- A document nested over 64 levels is refused with exit 2, on every command. `baseline show --json` crashed on one.
- An existing `--output` target must be a regular file or a link: the write is a rename, and as root it would have
  replaced a device such as `/dev/null`. This also protects `run`.
- What happens to stdout or stderr no longer changes an exit code: a closed pipe, a locale that cannot show a
  character, or a full disk. `--json` is always UTF-8.
- Under sudo, a new `--log-file`, the file of `compare --output`, `ab --output` and `report --output`, and the exit-70
  crash log go to the user who ran sudo, with the same rules as `run`'s files: only in that user's own tree (the crash
  log excepted), only what NetBench made, never through a link. A failure is a warning naming the `sudo chown`.
- Built-in scenarios use `regression_abs: 1.5` instead of 1.0, so a single 1 ns step is never a regression (their
  `config_sha256` changes; `comparability_sha256` does not).
- A template packet without `size` gets 64 bytes, or the template's header length when that is larger: an `ipv6_tcp`
  packet now gets 74 instead of failing validation. Other templates still get 64, so no existing hash changes.
- New requirement NFR-SEC-009: tests that touch the real kernel are opt-in and root-gated. The gate already existed;
  it now has an ID that its test cites.
- NFR-PERF-002 now states what was measured: `compare` takes under 2 s for one gating metric at 1,000 samples per
  side, or for 16 cases at 100.
- **Behavior change:** bare `netbench` (no command) prints help to stderr and exits 2. In
  v0.1.0 it ran `doctor`.
- `netbench --version` reads the version from the installed package metadata instead of a
  hardcoded string.
- `netbench doctor` reports each check with a status (`ok`, `warn`, `fail`, `skip`), a detail and
  a remediation, and gains `--json`, `--backend` and `--strict`. It exits 3 when a required check
  fails, including on non-Linux systems (v0.1.0 exited 1 there).
- `netbench doctor --backend` accepts only registered backends (`bpf_test_run` for now); an unknown
  name exits 2 and lists the available ones.
- `netbench doctor` now checks the kernel version, capabilities (from `CapEff`), bpffs, the BPF
  JIT, tool versions (bpftool, libbpf, clang, iproute2, xdp-tools, ethtool), CPU governor,
  turbo/boost, SMT, virtualization and BPF stats. Unreadable values are warnings with a reason.
- Internal: environment snapshot for results (kernel, CPU, governors, boost, frequency, NUMA,
  memory, virtualization, BPF sysctls, CPU mitigations, load, tool versions). Every missing value
  is `null` with a reason; environment variables are never recorded.
- Internal: adapter contract and backend registry; the `bpf_test_run` adapter reports its metrics,
  requirements and tool versions (measuring comes later).
- Internal: packet templates `ipv4_udp`, `ipv6_udp`, `ipv4_tcp`, `ipv6_tcp` with correct checksums,
  plus raw frame files (14-1514 bytes).
- Internal: scenario loader (YAML, `schema_version: 1`) that reports every error at once with its
  field path and a hint, rejects unknown and duplicate keys, applies CLI overrides, and computes
  `config_sha256` and `comparability_sha256`.
- Internal: versioned document models (result, baseline, comparison) that refuse inconsistent files,
  for example a failed metric that carries numbers; loading that refuses an unknown major version;
  atomic saving, so a crash never leaves a partial file.
- Internal: resource tracker and signal policy. Cleanup removes the last-created resource first,
  continues past failures, and can only touch what this run named. One SIGINT or SIGTERM stops the
  run, a second is ignored during cleanup, and a third aborts cleanup with exit 6 and lists what to
  remove by hand.
- Internal: plan checks and rendering. A run lists its privileges and every command as text or JSON
  (`netbench.plan`), and is refused with exit 3 when a privilege, an opt-in flag or a confirmation is
  missing. It asks only when it would change state it does not own, and never in CI or without a
  terminal.
- Internal: per-metric statistics summaries: median, mean, standard deviation, quartiles, IQR, MAD and
  CV, with outliers reported by index and never removed. Empty lists, NaN and infinity are refused.
- Internal: the regression verdict for each metric: thresholds, noise, sample count and the interval, in a fixed order,
  each with its reason. A failed run is never compared, and a metric cannot escape by changing a flag or leaving the
  scenario. Result files are also checked for what a comparison needs: unique names, every selected metric, usable
  thresholds, and at most 1,000 values. `netbench compare`, which will use this, does not exist yet.
- Internal: the compatibility check between two results, as one table: blocking and strict differences make them
  incompatible, a strict one can be allowed, and everything stays reported. `netbench compare`, which will use
  it, does not exist yet.
- Internal: the bootstrap interval of the relative median difference (2000 resamples, fixed seed). The same
  values give the same interval on any Python version.
- Internal: the run engine. It refuses a run before any side effect when something is missing, pins the
  CPU, runs warm-up and measured samples, checks functional expectations, cleans up on every path and
  always writes a result, also after a failure or a signal.
- Runtime dependencies `pydantic>=2.6,<3` and `PyYAML>=6.0,<7` are declared (used from M1).
- The sdist contains only `src/`, `tests/`, `bpf/`, `README.md`, `LICENSE` and `CHANGELOG.md`.

## [0.1.0] - 2026-10-29

### Added
- `netbench --version`.
- `netbench doctor`: prints platform and Python version, warns on non-Linux, and reports
  whether `clang`, `ip` and `bpftool` are on `PATH`.
- Package published to PyPI as `netbench-ci` to reserve the name. Foundation release only;
  no benchmarking yet.
