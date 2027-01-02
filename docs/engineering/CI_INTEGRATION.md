# CI Integration

Status: Draft v1. Part A covers this project's own CI. Part B covers how users run NetBench in
their CI. The commands in Part B are implemented and ship in 0.2.0.

## Part A — NetBench CI's own pipelines

### A.1 `ci.yml` (every push and pull request; GitHub-hosted, unprivileged)

The file is [`.github/workflows/ci.yml`](../../.github/workflows/ci.yml) (T0.4). It must keep
these properties:

- Triggers on `push` and `pull_request`, except for commits that touch only `notes/` or docs no test reads
  (`paths-ignore`; `bpf.yml` and `privileged-smoke.yml` skip all of `docs/`, `notes/` and Markdown). This saves
  Actions minutes on the private repository. A tag push runs them all (GitHub ignores path filters there).
  `permissions: contents: read`. Checkout uses
  `persist-credentials: false`.
- `test` job on `ubuntu-24.04` for Python 3.11 to 3.15 (`fail-fast: false`):
  `make install`, `make lint`, `make type`, `make cov`. `make lint` runs `ruff format --check`,
  `ruff check` and a grep that fails on `shell=True` or `os.system(` in `src/` (NFR-SEC-005).
- `build` job on Python 3.12: `make wheel-check` (`make build`, that is `python -m build` and `twine check`, then
  the wheel alone in a fresh venv). Then `scripts/perf_compare.py` times `netbench compare` with that wheel on the
  NFR-PERF-002 inputs and writes a table to the run page.
  `scripts/perf_self.py` does the same for the other NFR-PERF budgets. Neither gates anything: runner speed varies.
- Steps call the Makefile, so CI and a local `make` run the same commands.
- Actions are pinned to a release commit hash, with the version in a comment, for example
  `actions/checkout@<sha> # v7.0.1`. A tag can be moved to other code; a hash cannot. Update the
  hash and the comment together. Dependabot for `github-actions` can do this once enabled
  (RELEASE_CHECKLIST § 5).
- Before changing a workflow, check it with `actionlint` and `zizmor`. Both must report no
  findings.

### A.2 `bpf.yml` (builds the sample programs)
The file is [`.github/workflows/bpf.yml`](../../.github/workflows/bpf.yml) (T2.1). It installs
`clang llvm libbpf-dev`, runs `make -C bpf`, runs `tests/unit/test_bpf_programs.py`, and uploads
`bpf/build/*.o` as an artifact for the smoke job. It only compiles; nothing is loaded into the kernel.
The rules of § A.1 apply: read-only token, no persisted credentials, pinned actions.

### A.3 `privileged-smoke.yml` (functional only, no performance gating)
The file is [`.github/workflows/privileged-smoke.yml`](../../.github/workflows/privileged-smoke.yml) (T4.4).
GitHub-hosted Ubuntu runners are VMs with passwordless sudo, so they can usually load BPF
programs. Use them to check that the pipeline works end to end. **Never** use them to judge
performance, because neighbors make them noisy. The job, on `ubuntu-24.04` and `ubuntu-26.04`:

1. Installs `clang llvm libbpf-dev` and `bpftool` (a package of its own from Ubuntu 26.04; before that, in the
   running kernel's `linux-tools-$(uname -r)`), builds `bpf/`, and installs NetBench in `.venv`.
2. Prints `sudo netbench doctor --backend bpf_test_run`, for the log.
3. Runs every privileged test as root: `sudo -E env NETBENCH_PRIVILEGED_TESTS=1 .venv/bin/pytest -m privileged tests/integration`.
4. CLI smoke: `sudo netbench run builtin:micro-xdp-pass --samples 3 --warmup 1 --cpu 0`, then `netbench report` on it
   as the normal user (the result was given back).
5. Always, even after a failed step: no `netbench-*` left in `/sys/fs/bpf`, and `sudo netbench cleanup --stale`
   reports `No stale resources found.`

Some privileged tests assert verdicts (`ab`: the slow sample is a regression, A/A is not). They compare a
program with a ~12× slower one, or with itself under the CI rule, so a noisy runner should not flip them; if one
ever does, that is a finding, not a reason to loosen the test. If GitHub-hosted runners stop loading BPF
(RISKS R-09), this job is optional: run the same steps in a local VM.

**Found (T4.4, 2026-12-05):** on GitHub-hosted runners the A/A `ab` test gave a regression (the same object,
B steadily 6.5 % slower, CV under 2 %): each load of a program has its own steady speed. Since T3.9
([ADR-0011](../adr/0011-repeated-loads.md)) a run measures several fresh loads and the interval resamples them,
so the A/A test asserts no regression and no improvement there too (no `xfail`; green on GitHub, 2026-12-06).

`method-validation.yml` runs `scripts/method_validation.py` (BENCHMARK_METHODOLOGY § 10) on a GitHub-hosted runner
and uploads its summary as an artifact. It gathers evidence and gates nothing. It starts by hand for one Ubuntu version
and mode (micro or lab), or on a push that changes the script or the workflow, for 24.04 and 26.04 in both modes.

### A.4 Release (`release.yml`, M4)
On a `v*` tag: lint, types and unit tests on Python 3.11–3.15 (as `ci.yml`'s test job: a tag does not wait for
`ci.yml`), build, `twine check`, then publish only if all of them passed, with PyPI **Trusted Publishing** (OIDC,
`pypa/gh-action-pypi-publish`, environment `pypi` with required reviewer). No API tokens are
stored in the repository. See [RELEASE_CHECKLIST.md](RELEASE_CHECKLIST.md).

## Part B — Using NetBench in your CI

### B.1 Trust model first

| Runner | Allowed to run | Never |
|---|---|---|
| GitHub-hosted (ephemeral VM) | Functional smoke of any pull request, including forks | Performance gating (too noisy) |
| Self-hosted, **ephemeral** (fresh VM per job) | Benchmarks of trusted branches. Pull requests from collaborators | — |
| Self-hosted, **persistent** bare metal | Benchmarks of code already reviewed and merged, or with maintainer approval | Fork pull requests. `pull_request_target` with checkout of PR code. Any untrusted BPF object |

A BPF object built from a pull request runs **in your kernel as root**. Treat it like running the
contributor's code as root, because that is what it is.

### B.2 Recommended pull-request gate: same-job A/B on a trusted runner

```yaml
name: xdp-perf
on:
  pull_request:
    paths: ["bpf/**", "scenarios/**"]
permissions:
  contents: read
defaults:
  run:
    shell: bash
jobs:
  perf:
    if: github.event.pull_request.head.repo.full_name == github.repository   # no forks
    runs-on: [self-hosted, linux, netbench]          # dedicated, quiet host
    timeout-minutes: 30
    steps:
      # Pin actions to a release commit hash (a tag can be moved), as in this project's own workflows.
      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1
        with:
          fetch-depth: 0
          persist-credentials: false
      - name: Build base and head
        env:
          BASE_SHA: ${{ github.event.pull_request.base.sha }}
        run: |
          git worktree prune    # a persistent runner keeps .git between jobs
          git worktree add --detach "$RUNNER_TEMP/base" "$BASE_SHA"
          make -C "$RUNNER_TEMP/base/bpf" && make -C bpf
      - name: Install NetBench
        run: |
          python3 -m venv .venv
          .venv/bin/python -m pip install 'netbench-ci>=0.2'
      - name: Benchmark (A/B)
        # sudo does not search the venv: give the full path. --cpu: a CPU the runner leaves idle.
        run: |
          sudo .venv/bin/netbench ab scenarios/micro-xdp-parse-drop.yaml \
               --a "$RUNNER_TEMP/base/bpf/build/xdp_parse_drop.bpf.o" \
               --b bpf/build/xdp_parse_drop.bpf.o \
               --cpu 1 \
               --output .netbench/comparison.json
      - name: Summary
        if: always()
        run: |
          if [ -f .netbench/comparison.json ]; then
            .venv/bin/netbench report .netbench/comparison.json --format markdown --github-summary
          fi
      - uses: actions/upload-artifact@cf430e030ddbb5b0abf93d22962f4752f3646cd9 # v7.0.2
        if: always()
        with:
          name: netbench
          path: .netbench/
          include-hidden-files: true   # .netbench/ is hidden: without this nothing is uploaded
```

The runner needs `clang`, `llvm`, `libbpf-dev`, `bpftool`, `make`, `git` and `python3-venv`, and its user needs
`sudo` without a password: only on a host given to this job alone (§ B.1). Files that `sudo netbench` writes are given
back to that user, so the next steps read them without root.

Programs of a few nanoseconds are hard to judge on a VM: their CV is often over 5 %, and the result is then
`inconclusive` (exit 5), unless the whole 95 % interval lies past the threshold ("clear despite noise", since 0.2.1). Pin the CPU with `--cpu`, keep the host quiet, and prefer `ab` to a stored baseline.

Without `netbench ab`, run the base scenario, then the head scenario, back to back in the same
job, and `netbench compare` them. `netbench ab` ran on a real kernel in a VM (T4.3). This workflow ran on a VM-backed self-hosted runner (Ubuntu 24.04, 2 CPUs, T4.5, 2026-12):
a comment-only change was `inconclusive` (exit 5, CV over 5 % on 5–6 ns programs), the ~10× slower build a
`regression` (exit 1), and the artifact held the comparison, both results and the raw logs.

#### Lab mode in the same job (backend `lab_veth`, since 0.3.0)

Lab mode measures under real packet flow. The workflow stays the same; only the benchmark step changes:

```yaml
      - name: Benchmark (A/B, lab mode)
        run: |
          sudo .venv/bin/netbench doctor --backend lab_veth
          sudo .venv/bin/netbench ab scenarios/lab-xdp-parse-drop.yaml \
               --a "$RUNNER_TEMP/base/bpf/build/xdp_parse_drop.bpf.o" \
               --b bpf/build/xdp_parse_drop.bpf.o \
               --allow-sysctl --yes \
               --output .netbench/comparison.json
```

- **Runner:** a fresh VM per job with at least 3 CPUs, `iproute2`, and a kernel that has the `pktgen` module (on Ubuntu cloud
  images: `linux-modules-extra-$(uname -r)` if `doctor` says it is missing). The run needs root, loads `pktgen` and creates
  network namespaces, so a container job does not work unless it is privileged.
- **One lab per host at a time.** Two jobs at once would share the CPUs, the `pktgen` module and the sysctl. Give the
  runner one job slot.
- **CPUs are in the scenario** (`lab.generator_cpus`, `lab.dut_cpus`), not in `--cpu`. Keep them off CPU 0.
- **Which metric gates:** `prog_run_ns_per_packet` for a change in the program. It needs `--allow-sysctl`. Without it, only the
  cost of the whole receive path gates, where a small change in the program does not show. Use fixed-rate
  scenarios for gating; max-rate throughput is noisier in a VM.
- **If a job is killed** (a runner timeout ends in SIGKILL), the next one on the same host should start with
  `sudo .venv/bin/netbench cleanup --stale --yes`.
- This step has not run in a CI job yet. The same commands ran in a VM (T5.4).

### B.3 Stored-baseline flow (main branch history)
- On every push to `main`: `netbench run …` → `netbench baseline save … --name main-<runner>` →
  upload as an artifact (`include-hidden-files: true`, as `.netbench/` is hidden), or commit to a `perf-baselines` branch.
- On a pull request: download the baseline **for the same runner**, run, then `netbench compare`.
- Expect more `inconclusive` and `warn` results than with A/B. Kernel updates on the runner will
  show up as `strict` mismatches. That is intended. `--allow-inconclusive` does not cover them, since nothing was
  compared: save a new baseline, or accept the difference with `--allow-mismatch kernel.release`.

### B.4 Exit-code handling

| Exit | Suggested CI behavior |
|---|---|
| 0 | pass |
| 1 | fail the job (regression) |
| 5 | fail, or pass with a warning (`--allow-inconclusive`, for noise only) per your policy |
| 2, 3, 4, 6, 70 | fail (setup or tooling problem). Investigate before merging |

### B.5 GitLab / others
NetBench is CI-agnostic: exit codes plus JSON and Markdown files. Only `--github-summary` is
GitHub-specific. For other systems, write Markdown to a file with `--output` and publish it as an
artifact.
