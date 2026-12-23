# Architecture

Status: Draft v1 (target design; v0.1.0 contains only `cli.py`).

## 1. Goals

- Keep the CLI thin. It parses arguments, calls services, renders output and maps exit codes.
- Keep everything backend-specific inside adapters. The core never parses tool output.
- Separate **measurement** (adapters) from **statistics** (stats), **verdicts** (compare) and
  **presentation** (report).
- Canonical data is versioned JSON validated by Pydantic models.
- Make all logic testable without root: inject filesystem roots and process runners.
- Make privileged actions explicit (plan), owned (tracker) and reversible (cleanup).

## 2. Context

```
                ┌──────────────────────────── Linux host / VM ───────────────────────────┐
 user / CI ───► │ netbench CLI ──► orchestrator ──► adapter ──► bpftool / xdp-tools / ip  │
                │      │                │                         │                       │
                │      │                │                         ▼                       │
                │      │                │                  kernel: bpf(), bpffs, netns     │
                │      │                ▼                                                 │
                │      │        /proc, /sys (read-only env + counters)                     │
                │      ▼                                                                  │
                │  .netbench/ (results, baselines, raw logs)                               │
                └─────────────────────────────────────────────────────────────────────────┘
```

No network services, no database, no daemon. Everything is a process run plus files.

## 3. Repository layout (target)

Create modules when their task starts. Do not add empty placeholder modules.

```
netbench-ci/
├── README.md  CONTRIBUTING.md  CODE_OF_CONDUCT.md  SECURITY.md  CHANGELOG.md  LICENSE
├── pyproject.toml
├── Makefile                      # dev shortcuts: lint, type, test, build, bpf
├── src/netbench_ci/
│   ├── __init__.py               # __version__ from importlib.metadata
│   ├── __main__.py               # python -m netbench_ci
│   ├── cli.py                    # argparse; main(argv) -> int; only place mapping errors→exit codes
│   ├── exit_codes.py             # ExitCode IntEnum
│   ├── errors.py                 # NetbenchError hierarchy (each carries an exit code + hint)
│   ├── issues.py                 # Issue, DocumentError: field-path errors for every file NetBench reads
│   ├── procs.py                  # ONLY subprocess entry point: run(args, timeout, ...) -> ProcResult
│   ├── toolversions.py           # version probes + parsers (bpftool, clang, iproute2, xdp-tools)
│   ├── logsetup.py               # console/file log handlers, colors, run_id in log lines
│   ├── bpfobject.py              # section of a program in an ELF object (older bpftool and ip)
│   ├── fsread.py                 # safe readers for /proc and /sys with injectable root
│   ├── doctor.py                 # Check model, check registry, run_checks()
│   ├── environment.py            # EnvironmentSnapshot collector
│   ├── scenario.py               # Pydantic scenario models v1, loader (paths + builtin:), normalization, hashes
│   ├── packets.py                # packet templates → bytes (Ethernet/IPv4/IPv6/UDP/TCP)
│   ├── safety.py                 # privilege/capability checks, opt-in policy, plan validation
│   ├── resources.py              # ResourceTracker (LIFO, idempotent), signal handling
│   ├── runner.py                 # orchestrator: lifecycle of a run
│   ├── baselines.py              # save, list, find baselines by name or path
│   ├── workspace.py              # default workdir, who may write there
│   ├── stats.py                  # median, quantiles, IQR, CV, MAD, seeded bootstrap
│   ├── adapters/
│   │   ├── __init__.py
│   │   ├── base.py               # Adapter ABC, AdapterInfo, MetricSpec, RunPlan, RawSample
│   │   ├── registry.py           # name -> adapter class
│   │   ├── bpf_test_run.py       # M2: bpftool prog loadall / prog run
│   │   └── lab_veth.py           # M5: joins the lab pieces into an adapter (T5.3)
│   ├── lab/                      # M5, ADR-0013
│   │   ├── topology.py           # netns + veth, native XDP on the DUT veth, threaded NAPI pinned (T5.1)
│   │   ├── nsfile.py             # writes one allowlisted file inside a netns (run via ip netns exec)
│   │   ├── counters.py           # T5.2: namespaced link stats, NAPI runtime, bpf stats (deltas)
│   │   ├── pktgen.py             # T5.3: pktgen driver
│   │   └── bpfstats.py           # T5.4: bpf stats on and off, with a marker for cleanup --stale
│   ├── results/
│   │   ├── models.py             # Result, BaselineEnvelope, Comparison, DoctorReport, ValidationReport, Environment
│   │   └── io.py                 # atomic save, load+validate, version handling, default result path
│   ├── compare/
│   │   ├── compatibility.py      # field severity table, allow-mismatch
│   │   ├── regression.py         # per-metric verdicts
│   │   └── comparison.py         # policy, --threshold, warnings, the Comparison document
│   └── report/
│       ├── content.py        # what a report says; everything from a document is cleaned here
│       ├── text.py
│       ├── markdown.py
│       └── csv_export.py
├── bpf/                          # build/ is packaged as netbench_ci/_builtin/bpf/build/ (ADR-0009)
│   ├── Makefile                  # clang -O2 -g -target bpf
│   ├── LICENSE                   # (GPL-2.0-only OR BSD-2-Clause) for this directory, ADR-0008
│   ├── GPL-2.0-only.txt          # full GPL text
│   ├── xdp_parse.h               # parsing shared by the parse programs, also tested as host code
│   ├── ladder/                   # slower builds of xdp_parse_drop, make -C bpf ladder → build-ladder/ (T6.5; not shipped)
│   ├── xdp_pass.bpf.c
│   ├── xdp_drop.bpf.c
│   ├── xdp_parse_drop.bpf.c      # parses eth/ip/udp, drops UDP to a port
│   └── xdp_parse_drop_slow.bpf.c # same name + deliberate extra work (regression fixture)
├── scenarios/                    # built-in scenarios, packaged as netbench_ci/_builtin/scenarios/
│   ├── micro-xdp-pass.yaml
│   ├── micro-xdp-drop.yaml
│   ├── micro-xdp-parse-drop.yaml
│   ├── lab-xdp-drop.yaml         # lab mode: cost per packet at a fixed rate
│   ├── lab-xdp-parse-drop.yaml   # … and of the program alone (--allow-sysctl)
│   └── lab-xdp-parse-drop-max.yaml  # lab mode: packets per second at max rate
├── tests/
│   ├── unit/
│   ├── integration/              # @pytest.mark.privileged / @pytest.mark.lab
│   └── fixtures/
│       ├── fs/<case>/proc/...    # fake procfs/sysfs trees
│       ├── tool-output/<tool>/<version>/...
│       ├── scenarios/{valid,invalid}/
│       └── results/              # result/baseline/comparison fixtures (incl. every verdict)
├── docs/
└── .github/workflows/
    ├── ci.yml                    # lint, types, tests matrix, build
    ├── bpf.yml                   # build sample BPF programs
    └── privileged-smoke.yml      # sudo functional smoke on hosted runner (no perf gating)
```

## 4. Components

| Component | Responsibility | Must not |
|---|---|---|
| `cli` | Parse args, call services, render via `report`, map `NetbenchError` → exit code | Contain benchmark logic or statistics |
| `procs` | Run external commands: argument list, timeout, own session, stdin `/dev/null`, minimal env, capture, kill the process group on timeout or interrupt. Return `ProcResult(args, returncode, stdout, stderr, elapsed_s, timed_out)`. Missing program → `HostEnvironmentError` | Accept strings. Use a shell. Inherit the environment. Log the environment |
| `fsread` | Read files under an injectable `root`. Return value or `Unavailable(reason)` | Raise on missing files (return `Unavailable`) |
| `doctor` | Registry of read-only checks. Aggregate into a report | Change anything. Need root |
| `environment` | Build `EnvironmentSnapshot` (fields in RESULT_SCHEMA) | Guess values |
| `scenario` | Load YAML safely, validate (Pydantic, `extra="forbid"`), resolve paths, normalize, hash | Touch the system |
| `packets` | Build packet bytes from templates with correct checksums | Use external libraries (no scapy) |
| `safety` | Check effective capabilities (`CapEff`), opt-in flags, plan sanity | Prompt for sudo |
| `resources` | Track created resources with cleanup callables. LIFO teardown. Signal handlers. Record outcomes | Remove anything it did not register |
| `runner` | Orchestrate a run (§ 5), or the two interleaved runs of `netbench ab`. Assemble the `Result` | Parse tool output (adapters do) |
| `adapters/*` | Backend specifics: plan, probe, setup, run one sample, parse, teardown | Compute aggregates or verdicts |
| `stats` | Pure functions over `list[float]` | Do I/O |
| `results` | Models, JSON Schema, atomic I/O, version policy | Contain business rules beyond validation |
| `compare` | Compatibility first, then per-metric verdicts and overall verdict | Re-run anything. Read files directly (receives models) |
| `report` | Render models to text, Markdown or CSV | Recompute numbers |

## 5. Run lifecycle

```mermaid
sequenceDiagram
    participant CLI
    participant Runner
    participant Safety
    participant Adapter
    participant Tracker as ResourceTracker
    participant FS as .netbench/

    CLI->>Runner: run(scenario_path, options)
    Runner->>Runner: load + validate scenario (no side effects)
    Runner->>Adapter: probe() (read-only)
    Runner->>Adapter: plan(scenario) -> RunPlan
    alt --dry-run
        Runner-->>CLI: plan (exit 0)
    end
    Runner->>Safety: check privileges, opt-ins, confirmation against plan
    Runner->>Runner: pin the CPU, environment snapshot (start)
    Runner->>Tracker: install signal handlers
    Runner->>Adapter: setup(ctx)  (registers resources)
    loop warmup + measured samples
        Runner->>Adapter: run_sample(ctx, index, phase)
        Adapter-->>Runner: SampleOutcome(values, raw refs)
    end
    Runner->>Adapter: teardown(ctx)
    Runner->>Tracker: cleanup_all() (LIFO, idempotent)
    Runner->>Runner: environment snapshot (end, volatile fields)
    Runner->>Runner: functional checks, stats summaries
    Runner->>FS: atomic write result JSON
    Runner->>Runner: restore the CPU affinity
    Runner-->>CLI: Result -> exit code
```

Rules:
1. Validation and planning happen **before** any side effect.
2. `setup`, the sample loop and `teardown` run inside `try/finally`. `Tracker.cleanup_all()`
   always runs.
3. If anything after setup fails, the result is still written with `status: failed` or
   `interrupted` (FR-RUN-010).
4. Exit code precedence, when several apply: 130 interrupted > 6 cleanup failed > 70 internal >
   4 backend > 3 environment > 2 input > (compare-only: 1 regression > 5 inconclusive) > 0.
   One exception: a cleanup aborted by a third signal is always 6 (FR-SAFE-005), because resources
   left behind are what the user must act on.
5. The first signal raises `KeyboardInterrupt` only inside an adapter call (`SignalState.stoppable`).
   Anywhere else it is only counted, and the run stops at its next check. So no signal can land between
   two statements of the runner and skip cleanup or the result. Python checks for signals at every
   function entry, so "the gap is too small" is not a safe argument.
6. A signal handler never skips its action because of logging: a handler can run in the middle of
   another log write, and the nested write raises. From the first signal on, a 100 ms timer
   (`ITIMER_REAL`) wakes blocking calls, because a signal landing just before a blocking call does
   not wake it. The timer stays off until then so it cannot disturb a measurement. So a first
   signal can still be seen late, when the blocking call ends or another signal arrives. Every
   blocking call in `procs` has a timeout.

## 6. Dependency rules (layering)

```
cli ──► runner, compare, report, doctor, baselines, results.io, scenario, stale
stale ──► resources, procs, fsread, issues, errors
runner ──► adapters.base/registry, resources, safety, environment, stats, results.models, results.io,
           scenario, procs, fsread, logsetup, errors, exit_codes, workspace
baselines ──► results.io, results.models, issues, errors, workspace
workspace ──► errors
adapters/* ──► adapters.base, procs, fsread, toolversions, packets, resources, doctor (probe reuses its checks), scenario (types)
compare ──► stats, results.models, issues, errors, exit_codes
report ──► results.models, issues
stats, results.models ──► (stdlib, pydantic only)
results.io ──► results.models, issues, errors
doctor, environment ──► results.models (plus fsread, toolversions, procs)
safety ──► adapters.base, results.models, fsread, issues, errors
scenario ──► packets, issues, errors (+ stdlib, pydantic, yaml); backend metric lists are passed in
issues ──► errors
```

- Nothing imports `cli`. `doctor` never imports `adapters` (that would be a cycle).
- `compare`, `stats`, `report` never import `procs` or `adapters`.
- Only `procs` imports `subprocess`. Enforced by `tests/unit/test_subprocess_policy.py` and
  `tests/unit/test_layering.py`.

## 7. Key abstractions (sketch)

```python
# procs.py
@dataclass(frozen=True)
class ProcResult:
    args: tuple[str, ...]
    returncode: int | None          # None if killed on timeout
    stdout: str
    stderr: str
    elapsed_s: float
    timed_out: bool

class ProcessRunner(Protocol):
    def run(self, args: Sequence[str], *, timeout: float, cwd: Path | None = None) -> ProcResult: ...

# resources.py
@dataclass(frozen=True, slots=True)
class Resource:
    kind: ResourceKind   # "bpffs_pin_dir", "netns", "veth", "sysctl", "tempdir"
    ident: str           # path or name; must carry this run's prefix (sysctl is exempt)
    cleanup: Callable[[], CleanupStatus]  # "removed", "restored", "already_gone"; raising = failed
    manual_hint: str     # e.g. "sudo rm -r /sys/fs/bpf/netbench-1a2b3c4d"

class ResourceTracker:
    def __init__(self, run_id: str) -> None: ...
    def register(self, res: Resource) -> None: ...  # ValueError if the name lacks the run's prefix
    def cleanup_all(self) -> list[CleanupOutcome]: ...  # LIFO, idempotent, never raises
```

Testing seams: `ProcessRunner` (fake that replays fixture outputs), `root: Path` in `fsread`
and `environment`, a clock and UUID factory passed to `runner`, and a fake adapter for lifecycle
and fault-injection tests.

## 8. Error model

```
NetbenchError(message, hint, exit_code)
├── InputError            → 2   (CLI args, scenario, result schema)
├── HostEnvironmentError  → 3   (unsupported OS/kernel, missing tool, missing privilege)
├── BackendError          → 4   (tool failed, parse failed, timeout, functional check failed)
├── CleanupError          → 6
└── (unexpected Exception → 70, with a "please report" message and the path of a crash log)
```
`cli.main` is the only place that catches and maps errors. Library code raises. The crash log
is a new private temp file (`tempfile.mkstemp`, mode 0600, random name) holding the version and
the traceback; it is the only file a read-only command can create, and only when it crashes.

## 9. Data at rest

```
.netbench/
├── results/<scenario>-<ts>-<id8>.json      # canonical Result
├── baselines/<name>.json                   # BaselineEnvelope
└── runs/<run_id>/                          # raw artifacts per run
    ├── packets/<name>.bin
    └── samples/<idx>-<phase>-<case>.stdout|stderr
```

## 10. Architecture decisions

See [../adr/README.md](../adr/README.md). Key ones: Python orchestrator with adapters (ADR-0002),
first backend `bpf_test_run` (ADR-0003), canonical JSON with Pydantic (ADR-0004), safety model
(ADR-0005), argparse (ADR-0006), statistics approach (ADR-0007), BPF sample program packaging and
license (ADR-0008).
