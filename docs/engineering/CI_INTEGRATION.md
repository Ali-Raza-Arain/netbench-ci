# CI Integration

Status: Draft v1. Part A covers this project's own CI. Part B covers how users run NetBench in
their CI. The commands in Part B are planned (0.2.0).

## Part A — NetBench CI's own pipelines

### A.1 `ci.yml` (every push and pull request; GitHub-hosted, unprivileged)

The file is [`.github/workflows/ci.yml`](../../.github/workflows/ci.yml) (T0.4). It must keep
these properties:

- Triggers on `push` and `pull_request`. `permissions: contents: read`. Checkout uses
  `persist-credentials: false`.
- `test` job on `ubuntu-24.04` for Python 3.11, 3.12 and 3.13 (`fail-fast: false`):
  `make install`, `make lint`, `make type`, `make cov`. `make lint` runs `ruff format --check`,
  `ruff check` and a grep that fails on `shell=True` or `os.system(` in `src/` (NFR-SEC-005).
- `build` job on Python 3.12: `make build` (`python -m build`, then `twine check`).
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
performance, because neighbors make them noisy. The job, on `ubuntu-24.04`:

1. Installs `clang llvm libbpf-dev` and `linux-tools-$(uname -r)` (Ubuntu's `bpftool` comes from the
   running kernel's linux-tools package), builds `bpf/`, and installs NetBench in `.venv`.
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
so the A/A test asserts no regression and no improvement there too (no `xfail`; confirm on the next GitHub run).

`method-validation.yml` runs `scripts/method_validation.py` (BENCHMARK_METHODOLOGY § 10) on a GitHub-hosted runner
and uploads its summary as an artifact. It gathers evidence and gates nothing. It starts by hand, or on a push that
changes the script or the workflow.

### A.4 Release (`release.yml`, M4)
On a `v*` tag: build, `twine check`, then publish with PyPI **Trusted Publishing** (OIDC,
`pypa/gh-action-pypi-publish`, environment `pypi` with required reviewer). No API tokens are
stored in the repository. See [RELEASE_CHECKLIST.md](RELEASE_CHECKLIST.md).

## Part B — Using NetBench in your CI (planned)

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
permissions: { contents: read }
jobs:
  perf:
    if: github.event.pull_request.head.repo.full_name == github.repository   # no forks
    runs-on: [self-hosted, linux, netbench]          # dedicated, quiet host
    steps:
      - uses: actions/checkout@v4
        with: { fetch-depth: 0 }
      - name: Build base and head
        run: |
          git worktree add ../base ${{ github.event.pull_request.base.sha }}
          make -C ../base/bpf && make -C bpf
      - name: Benchmark (A/B)
        run: |
          sudo netbench ab scenarios/micro-xdp-parse-drop.yaml \
               --a ../base/bpf/build/xdp_parse_drop.bpf.o \
               --b bpf/build/xdp_parse_drop.bpf.o \
               --output .netbench/comparison.json
      - name: Summary
        if: always()
        run: netbench report .netbench/comparison.json --format markdown --github-summary
      - uses: actions/upload-artifact@v4
        if: always()
        with: { name: netbench, path: .netbench/ }
```

Without `netbench ab`, run the base scenario, then the head scenario, back to back in the same
job, and `netbench compare` them. `netbench ab` is implemented, but not yet run on a real kernel
(T4.3), and this workflow has not been run yet (T4.5).

### B.3 Stored-baseline flow (main branch history)
- On every push to `main`: `netbench run …` → `netbench baseline save … --name main-<runner>` →
  upload as an artifact (or commit to a `perf-baselines` branch).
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
