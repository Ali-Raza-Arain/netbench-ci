# Testing Strategy

Status: Draft v1.

## 1. Goals

- All core logic (scenario, packets, stats, compare, results, report, runner lifecycle, cleanup,
  exit codes) is tested **without root, without network and without real BPF**.
- Real tool behavior is pinned by **captured fixtures**, not assumptions.
- Privileged tests prove the integration works, but they are opt-in and never gate on performance
  numbers.

## 2. Test layers

| Layer | Location | Needs | Runs in | What |
|---|---|---|---|---|
| Unit | `tests/unit/` | nothing | every CI run | Pure functions, models, parsers, stats, compare, report rendering |
| Component | `tests/unit/` | fake runner/adapter/fs | every CI run | Runner lifecycle, cleanup, signals, CLI `main(argv)` exit codes |
| Golden | `tests/unit/golden/` | fixtures | every CI run | Byte-for-byte output of compare JSON and text/Markdown reports |
| Privileged | `tests/integration/` `@pytest.mark.privileged` | root, bpftool, bpffs, built `bpf/` | local VM, hosted-runner smoke job | Real load and test-run, cleanup on success/failure/SIGINT |
| Lab | `tests/integration/` `@pytest.mark.lab` | root, netns, xdp-tools | local VM, self-hosted | veth topology, traffic, counters (M5) |
| Method validation | `tests/integration/test_method.py` `privileged` | quiet host | manual before release | A/A and sensitivity tests (METHODOLOGY § 10) |

## 3. Test seams (design for testability)

| Seam | Production | Test double |
|---|---|---|
| `ProcessRunner` | `SubprocessRunner` | `FakeRunner` (`tests/helpers/fake_runner.py`, import as `helpers.fake_runner`): argv prefix → canned `ProcResult`, longest prefix wins, records `calls`, unknown command → `LookupError`, validates like the real runner. Loading canned output from `tests/fixtures/tool-output/` is added with the first captured fixtures (T2.2) |
| Filesystem root | `Path("/")` | `tests/fixtures/fs/<case>/` (fake `proc/`, `sys/`, `etc/os-release`) |
| Adapter | registry adapters | `FakeAdapter` with scripted values and injectable failures |
| A host with state | the machine | `SimulatedHost` (`tests/helpers/fault_hosts.py`): a `ProcessRunner` whose `ip`, `modprobe` and `bpftool` change a fake root, with `Fault` (any command) and `FileFaults` (any file change) |
| Clock / UUID / RNG | real | fixed callables |
| Signals | real handlers | test calls the tracker's handler directly, or `os.kill(os.getpid(), SIGINT)` in a subprocess test |

## 4. Fixtures

```
tests/fixtures/
├── fs/
│   ├── ubuntu2404-root/            # root user, bpffs mounted, JIT on, governor performance
│   ├── ubuntu2404-nonroot/         # CapEff without BPF caps
│   ├── vm-no-cpufreq/              # cpufreq missing → Unavailable
│   └── jit-off/
├── tool-output/
│   ├── bpftool/<version>/
│   │   ├── version.json.txt  + .meta.json
│   │   ├── prog-run.ok.txt   + .meta.json
│   │   ├── prog-run.error-*.txt
│   │   └── prog-loadall.verifier-error.txt
│   └── xdp-tools/<version>/...      (M5)
├── environment/                    # golden environment snapshots, one per fs/<case>
├── packets/vectors.json            # known-good frames generated with scapy (dev-time only, not a dependency)
├── bpf/harness.c                   # runs bpf/xdp_parse.h as host code, so parsing is tested without root
├── scenarios/
│   ├── valid/*.yaml
│   └── invalid/*.yaml  (+ expected error list *.errors.txt)
└── results/
    ├── result-v1-success.json        # these *-v1 files come from tests/helpers/result_fixtures.py
    ├── result-v1-failed.json
    ├── result-v1-interrupted.json
    ├── result-v1-newer-minor.json    # schema 1.9 with unknown fields: loads with a warning
    ├── baseline-v1.json
    ├── comparison-v1.json
    ├── doctor-v1.json
    ├── validation-v1.json
    ├── schema/<kind>.json            # golden `netbench schema <kind>` output
    ├── pairs/<verdict-case>/{baseline,current,expected-comparison}.json + expected.txt
    └── result-v2-unknown-major.json
```

Rules:
- **Captured, not invented.** Tool-output fixtures come from real runs. Each has a `.meta.json`
  with tool version, kernel, distro, date and argv. Hand-written error cases are allowed but
  named `*.synthetic.txt`.
- Comparison pair fixtures exist for: pass, regression, improvement, inconclusive-noise,
  inconclusive-few-samples, inconclusive-ci-spans-zero, incompatible-kernel,
  incompatible-allowed-kernel, zero-baseline, metric-error, missing-metric, derived-only.
- Regenerate golden files with `pytest --update-golden` (custom option). Review the diffs in the PR. A golden file
  only says nothing changed, so a pair's verdict, exit code and reason are also written out in its test.

## 5. Must-have test cases (by area)

| Area | Cases |
|---|---|
| `procs` | rejects str args. Timeout kills the process group. Captures output. Minimal env |
| `fsread`/`environment` | every field from each fake root. Unavailable reasons. No env vars leak (canary) |
| `doctor` | statuses per fake root. `--backend` required vs optional. Exit 0/3. `--strict` |
| `scenario` | all valid fixtures. Each invalid fixture reports all expected errors with paths. Unknown keys. Path resolution. Hashes stable across key order and whitespace |
| `packets` | header bytes vs known-good hex. IPv4/UDP/TCP checksums (cross-check against an RFC 1071 reference implementation). Size padding. Min sizes |
| `stats` | known datasets (n=1, n=2, all equal, outliers). Quantile method. CV with mean 0. Bootstrap determinism (same seed → same CI) |
| `compare` | every pair fixture. Precedence. Allow-mismatch. Blocking fields cannot be allowed. Direction handling |
| `results.io` | atomic write. Load with unknown minor (warn) and unknown major (reject). JSON Schema export matches models |
| `runner` | lifecycle order. Dry-run has no side effects (fake runner records zero exec calls). Failure in each phase → result written + cleanup ran + right exit code. SIGINT in each phase → 130 + cleanup |
| every adapter | `test_fault_injection.py`: each command of a run hangs, fails, is killed, is missing, prints nonsense, or gets a SIGINT; each file change fails; once and from then on. Always: a result, the right exit code, only true numbers, no unnamed leftover, nothing of others touched |
| `resources` | LIFO. Idempotent. Failure recorded and continues. Exit 6 |
| `bpf_test_run` | plan content. Parser on captured outputs. Error mapping table. Pin discovery |
| `cli` | every command's `--help`. `--json` purity (stdout parses as JSON). Each exit code reachable |
| privileged | loadall + prog run on all four sample programs. `expect_action` mismatch → exit 4. SIGINT mid-run leaves no `/sys/fs/bpf/netbench-*` |

## 6. Coverage

- `stats`, `compare`, `results`, `scenario`, `packets`: ≥ 90% line and branch coverage.
- Overall unprivileged: ≥ 80%.
- Privileged-only code paths are listed in `tests/integration/README.md` with how they were
  last verified (date, VM, kernel).

## 7. Running

```bash
pytest                                   # default: unit + component + golden
pytest --cov=netbench_ci --cov-report=term-missing
make -C bpf && sudo -E env NETBENCH_PRIVILEGED_TESTS=1 .venv/bin/pytest -m privileged
sudo -E env NETBENCH_LAB_TESTS=1 .venv/bin/pytest -m lab   # M5
```

`tests/conftest.py` skips privileged and lab tests anywhere in the tree unless the env var is
set to `1` **and** `os.geteuid() == 0` (NFR-SEC-009, tested in `tests/unit/test_test_gates.py`). Ask the
owner of the machine before running them.

## 8. Requirement traceability

Each test module starts with a comment listing covered IDs, for example
`# Covers: FR-CMP-004, FR-CMP-005, NFR-REL-004`. Before release, run
`grep -rho "FR-[A-Z]*-[0-9]*" tests | sort -u` to check that every MVP FR is covered.
