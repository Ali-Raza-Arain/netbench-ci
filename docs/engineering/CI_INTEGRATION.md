# CI Integration

Status: Draft v1. Part A covers this project's own CI. Part B covers how users run NetBench in
their CI. The commands in Part B are planned (0.2.0).

## Part A — NetBench CI's own pipelines

### A.1 `ci.yml` (every push and pull request; GitHub-hosted, unprivileged)

```yaml
name: ci
on: [push, pull_request]
permissions: { contents: read }
jobs:
  test:
    runs-on: ubuntu-24.04
    strategy:
      matrix: { python: ["3.11", "3.12", "3.13"] }
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with: { python-version: "${{ matrix.python }}" }
      - run: python -m pip install -U pip && python -m pip install -e '.[dev]'
      - run: ruff format --check . && ruff check .
      - run: mypy src
      - run: pytest --cov=netbench_ci --cov-report=term-missing
      - name: forbid shell=True
        run: "! grep -rnE 'shell\\s*=\\s*True|os\\.system\\(' src/"
  build:
    runs-on: ubuntu-24.04
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with: { python-version: "3.12" }
      - run: python -m pip install build twine && python -m build && python -m twine check dist/*
```

### A.2 `bpf.yml` (builds the sample programs)
Installs `clang llvm libbpf-dev` and runs `make -C bpf`. Uploads `bpf/build/*.o` as an artifact
for the smoke job.

### A.3 `privileged-smoke.yml` (functional only, no performance gating)
GitHub-hosted Ubuntu runners are VMs with passwordless sudo, so they can usually load BPF
programs. Use them to check that the pipeline works end to end. **Never** use them to judge
performance, because neighbors make them noisy. Confirm this in T4.4.

```yaml
      - run: sudo apt-get install -y linux-tools-common linux-tools-$(uname -r) || sudo apt-get install -y bpftool
      - run: sudo -E env NETBENCH_PRIVILEGED_TESTS=1 .venv/bin/pytest -m privileged
      - run: sudo .venv/bin/netbench run scenarios/micro-xdp-pass.yaml --samples 3 --warmup 1
```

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

Until `netbench ab` exists, run the base scenario, then the head scenario, back to back in the
same job, and `netbench compare` them.

### B.3 Stored-baseline flow (main branch history)
- On every push to `main`: `netbench run …` → `netbench baseline save … --name main-<runner>` →
  upload as an artifact (or commit to a `perf-baselines` branch).
- On a pull request: download the baseline **for the same runner**, run, then `netbench compare`.
- Expect more `inconclusive` and `warn` results than with A/B. Kernel updates on the runner will
  show up as `strict` mismatches. That is intended.

### B.4 Exit-code handling

| Exit | Suggested CI behavior |
|---|---|
| 0 | pass |
| 1 | fail the job (regression) |
| 5 | fail, or pass with a warning (`--allow-inconclusive`) per your policy |
| 2, 3, 4, 6, 70 | fail (setup or tooling problem). Investigate before merging |

### B.5 GitLab / others
NetBench is CI-agnostic: exit codes plus JSON and Markdown files. Only `--github-summary` is
GitHub-specific. For other systems, write Markdown to a file with `--output` and publish it as an
artifact.
