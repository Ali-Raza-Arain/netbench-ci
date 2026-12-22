# Adapter Specification

Status: Draft v1. Code: `netbench_ci/adapters/base.py`, `registry.py`, `bpf_test_run.py`.
Implemented: the § 1 contract, the § 2 registry (T1.4), and the whole `bpf_test_run` adapter (T1.4, T2.6), run for
real through the run engine in a VM. In code, `Direction` is a `StrEnum` and the scenario parameter is
`LoadedScenario` (T1.5).

An adapter turns a validated scenario into measured values for one backend. It owns everything
backend-specific: commands, output parsing, resources. It does **not** compute statistics or
verdicts.

## 1. Contract

```python
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import ClassVar


class Direction(str, Enum):
    LOWER_IS_BETTER = "lower_is_better"
    HIGHER_IS_BETTER = "higher_is_better"
    INFORMATIONAL = "informational"


@dataclass(frozen=True)
class MetricSpec:
    name: str
    unit: str
    direction: Direction
    derived: bool
    method: str
    derive_from: str | None = None     # the metric a derived one is computed from
    derive: Callable[[float], float] | None = None   # computed by the runner, per sample
    resolution: float | None = None    # smallest step the source reports, in unit; recorded in the
                                       # result, used by compare's noise rule (METHODOLOGY § 4.2 rule 4)
    gates_at: str | None = None        # "fixed_rate" | "max_rate": informational at the other (§ 4)
    on_request: bool = False           # never a default of `metrics`: measuring it needs an opt-in


@dataclass(frozen=True)
class AdapterInfo:
    name: str                          # registry key, e.g. "bpf_test_run"
    adapter_version: str               # bump when parsing/semantics change
    metrics: tuple[MetricSpec, ...]
    required_tools: tuple[str, ...]    # e.g. ("bpftool",)
    required_capabilities: frozenset[str]   # e.g. {"CAP_BPF", "CAP_NET_ADMIN", "CAP_PERFMON"}
    min_kernel: str                    # e.g. "5.15"


@dataclass(frozen=True)
class PlannedAction:
    kind: str          # "create" | "exec" | "sysctl" | "attach" | "cleanup"
    description: str   # human-readable, shown in the plan
    argv: tuple[str, ...] | None = None
    changes_host: bool = False
    requires_opt_in: str | None = None   # "--allow-sysctl" or "--allow-live-interface"
    times: int = 1                       # how often it runs, e.g. (warmup + samples) × cases


@dataclass(frozen=True)
class RunPlan:
    actions: tuple[PlannedAction, ...]
    required_capabilities: frozenset[str]


@dataclass
class RunContext:
    run_id: str
    run_dir: Path                      # .netbench/runs/<run_id>/
    tracker: "ResourceTracker"
    procs: "ProcessRunner"
    fs_root: Path = Path("/")
    state: dict[str, object] = field(default_factory=dict)  # adapter-private


@dataclass(frozen=True)
class MeasuredValue:
    metric: str
    value: float | str | None          # None only with status != "available"
    status: str                        # available | unsupported | unavailable | invalid | error
    reason: str | None = None


@dataclass(frozen=True)
class SampleOutcome:
    case: str
    values: tuple[MeasuredValue, ...]
    stdout_path: Path
    stderr_path: Path
    elapsed_s: float
    ok: bool
    error: str | None = None


class Adapter(ABC):
    info: ClassVar[AdapterInfo]

    def metrics_for(self, scenario: "LoadedScenario") -> tuple[MetricSpec, ...]:
        """The metrics of a run of this scenario; info.metrics unless overridden."""

    @abstractmethod
    def probe(self, ctx_root: Path, procs: "ProcessRunner") -> list["CheckResult"]:
        """Read-only requirement checks (used by doctor --backend and run preflight)."""

    @abstractmethod
    def tool_versions(self, procs: "ProcessRunner") -> dict[str, str | None]:
        """Versions of tools this backend uses (recorded in result.backend.tools)."""

    @abstractmethod
    def plan(self, scenario: "Scenario", run_id: str) -> RunPlan:
        """Pure: describe every action. No side effects. Used by --dry-run."""

    @abstractmethod
    def setup(self, scenario: "Scenario", ctx: RunContext) -> None:
        """Create resources. Register each with ctx.tracker IMMEDIATELY after creation."""

    @abstractmethod
    def run_sample(self, scenario: "Scenario", ctx: RunContext,
                   index: int, phase: str, case: str) -> SampleOutcome:
        """Execute one sample for one case. Must respect run.sample_timeout_s."""

    def teardown(self, ctx: RunContext) -> None:
        """Optional extra teardown. The tracker's LIFO cleanup always runs afterwards."""
```

The runner calls `teardown()` even when `setup()` failed halfway, so it must cope with a partial setup.
A metric with `derived=True` and a `derive` function is computed by the runner per sample
(`derive(value of derive_from)`); an arithmetic error gives status `invalid`, never a number.

### Rules

1. `plan()` is pure and must list **every** command that `setup`/`run_sample` will run, with
   placeholders such as `<pkt>` for generated paths. An `exec` action must give its `argv`. Set
   `changes_host` on anything that changes system state: a pin dir, a BPF load, a netns, a sysctl,
   an attach. Set `requires_opt_in` on anything that changes state the run does not own: every
   sysctl (`--allow-sysctl`, FR-SAFE-003) and a pre-existing interface (`--allow-live-interface`,
   FR-SAFE-002). `safety.py` refuses a plan that breaks these rules, as a bug in the adapter.
2. `setup()` registers each resource with the tracker **before** creating it. Ctrl-C can kill a
   command after it created the resource and before the adapter hears about it, for as long as the
   command runs. Its cleanup callable returns `removed`, `restored` or `already_gone` (it never
   appeared); raising means the resource may remain. The name carries the run's id, so cleanup of
   something that was never created cannot hit anything else.
3. `run_sample()` returns values. It never raises for an expected backend failure: it returns
   `ok=False` with `error`. It raises `BackendError` only for unrecoverable conditions. The runner stops
   at the first sample that has `ok=False`, or a value with status `invalid` or `error`. `unsupported`
   and `unavailable` do not stop the run: that metric simply has no numbers, though a case with no numbers
   in any selected metric fails. Only a metric of unit `action` may report text; numbers and text in the
   wrong kind of metric are `invalid`.
4. Parsing lives in **pure functions** (`parse_prog_run_json(text) -> ProgRunOutput`) tested
   against captured real output.
5. Adapters never import `stats`, `compare` or `report`.
6. Adapters use `ctx.procs` for every command. Never `subprocess` directly.

## 2. Registry

```python
# adapters/registry.py
_REGISTRY: dict[str, type[Adapter]] = {"bpf_test_run": BpfTestRunAdapter}

def get_adapter(name: str) -> Adapter: ...      # InputError listing known names if missing
def available() -> list[str]: ...
```
No plugin entry points in 0.x. Adapters are in-tree.

## 3. `bpf_test_run` adapter (M2)

### Purpose
Measure the per-packet execution cost of an XDP program with the kernel's `BPF_PROG_TEST_RUN`,
without attaching to any interface.

### Info
- `required_tools`: `bpftool`
- `required_capabilities`: `CAP_BPF` + `CAP_NET_ADMIN` + `CAP_PERFMON` (`CAP_SYS_ADMIN` alone also satisfies). In practice,
  root: see Verified behavior.
- `min_kernel`: `5.15` (claimed only when tested)
- metrics: `prog_ns_per_packet`, `prog_mpps_single_core` (derived), `xdp_action`

### Probe (read-only)
1. `bpftool` on PATH. `bpftool -j version` parses (record `version`, `libbpf_version`).
2. bpffs mounted at `/sys/fs/bpf`: a line in `/proc/mounts` with fstype `bpf` and that mount
   point. **Required**, because otherwise `bpftool` may try to mount bpffs itself, which changes
   the host.
3. `/proc/sys/net/core/bpf_jit_enable` = 1 (2 also counts as on), else `fail`: the numbers would
   measure the interpreter. (Changed from `warn` in T1.4 to match CLI_SPEC § 3.1.)

`probe()` evaluates exactly the doctor checks whose `required_for` names this backend, as
required (`doctor.checks_for` + `doctor.evaluate`), so `doctor --backend` and the run preflight
always agree.
4. Capabilities from `/proc/self/status` `CapEff`.

### Plan
As `run --dry-run` prints it, from a real run:
```
create      packet files in the run directory
create      bpffs dir /sys/fs/bpf/netbench-474f6594 (mode 0700)
exec        bpftool prog loadall /…/bpf/build/xdp_parse_drop.bpf.o /sys/fs/bpf/netbench-474f6594 type xdp
exec        bpftool -j prog run pinned /sys/fs/bpf/netbench-474f6594/xdp_parse_drop data_in <pkt> repeat 1000000  ×39
cleanup     remove /sys/fs/bpf/netbench-474f6594 and the pins in it
```
The pin dir, the load and the cleanup change the host. The packet files are NetBench's own output, and a test run
changes nothing. Nothing needs an opt-in: the run owns all of it (ADR-0010). `×39` is (warm-up + samples) × packets.

### Setup
1. Write each packet's bytes to `run_dir/packets/<case>.bin`.
2. Register a resource for `/sys/fs/bpf/netbench-<id8>` whose cleanup unlinks every entry inside and
   removes the dir, or returns `already_gone`. The manual hint is
   `sudo rm -rf /sys/fs/bpf/netbench-<id8>`. Then create it, mode 0700. Errors are exit 3, with a hint:
   - already there: this run did not make it, so its cleanup leaves it alone and reports `already_gone`. Hint: `netbench cleanup --stale`;
   - Permission denied: run as root (capabilities without uid 0 cannot write to a mode 700 bpffs);
   - no such directory: mount bpffs at `/sys/fs/bpf`.
3. Run `bpftool prog loadall <object> <pin_dir> type xdp` (timeout 60 s). Its stdout and stderr are saved to
   `run_dir/prog-loadall.{stdout,stderr}`, also on success. On failure or timeout, raise `BackendError` (exit 4) with a
   summary from `loader_error_summary`: the verifier's verdict, the most specific `libbpf` line and the `Error:` line.
   The hint names the saved stderr, since a verifier log runs to hundreds of lines.
4. List `pin_dir`. Find the program pin by `program.name`. If it is missing, raise `BackendError`
   listing the pins found. The pin has the function's name with libbpf 1.x, and its section's name (`/` as `_`) with
   the libbpf of bpftool 5.15, so `bpfobject.py` reads the section from the object. It helps only if the program is
   the only function in its section.

### Run one sample (one case)
1. CPU affinity is already applied: the runner pins itself to `run.cpu` for the whole run, children
   inherit it, and it restores the affinity afterwards. So every backend gets it, and the environment
   snapshot records the effective value (FR-RUN-008).
2. Run `bpftool -j prog run pinned <pin> data_in <pkt.bin> repeat <N>` with timeout
   `run.sample_timeout_s`.
3. Save stdout and stderr to `run_dir/samples/<idx:04d>-<phase>-<case>.{stdout,stderr}`.
4. Parse JSON with `parse_prog_run_json`. The shape is exactly `{"retval": int, "duration": int}`. On a non-zero
   exit it is `{"error": str}`. Keys a later version may add are ignored. Numbers printed with a non-zero exit are
   not taken.
5. Validate: `duration` is an int > 0, else `invalid`. `retval` is in 0..4 → action name, else
   `invalid`.
6. Return values: `prog_ns_per_packet = float(duration)`, `xdp_action = name`. The runner computes
   the derived `prog_mpps_single_core`.

### Verified behavior

Captured in a VM on 2026-11-03: bpftool 7.4.0, libbpf 1.4, kernel 6.8.0-147, Ubuntu 24.04. Files:
`tests/fixtures/tool-output/bpftool/7.4.0/`. Other versions are unverified. `tests/unit/test_tool_output_fixtures.py` pins all of it.

| Question | What happens |
|---|---|
| Do the sample programs load? | All four pass the verifier, and return the expected action for IPv4 and IPv6, UDP and TCP, ports 9 and 53 |
| `prog loadall` into a pre-created dir | Works. A dir that does not exist is created too. The plan pre-creates it, to register it first |
| Pin name | The whole function name, also over 15 characters. bpftool 5.15 (Ubuntu 22.04): the section name, `xdp`, whatever the function is called. `prog show` also gives the whole name |
| Which capabilities? | `CAP_BPF` + `CAP_NET_ADMIN`: `xdp_pass` and `xdp_drop` load, but the parse programs are refused: `pointer arithmetic with it prohibited for !root`. Adding `CAP_PERFMON`: all load and run. `CAP_SYS_ADMIN` alone: all load and run. `CAP_BPF` alone: none load |
| Capabilities without uid 0 | Not enough: bpffs is mounted mode 700 for root, so `mkdir` and pinning get `Permission denied`. `doctor` reports it in `bpf.fs`. Tested with uid 0 and a bounding set, not with an unprivileged user on a bpffs opened to it |
| `prog run -j`, success | `{"retval":2,"duration":35}`, and nothing else. `duration` is an integer, in ns |
| `prog run -j`, failure | `{"error":"..."}` on **stdout**, empty stderr, exit 255, or a wrapped errno: 234 for EINVAL, 228 for ENOSPC |
| `prog loadall`, failure | Text on **stderr**, nothing on stdout, exit 255. It takes `-j` only for what `-j` commands print, so read stderr. A refused program prints the whole verifier log |
| Frame size | 14 to 9000 bytes run. 10 bytes: EINVAL. 65536 bytes: ENOSPC. `packets.MAX_FRAME` is 1514, but a `file` packet can be under 14 |
| Small `repeat` | Setup dominates: 836 ns at `repeat 1` against about 30 ns at `repeat 1000000`, for the same program |
| A pin path outside bpffs | **Exit 0: bpftool mounts bpffs on that directory**, a silent host change (T11). So the pin dir is always under `/sys/fs/bpf`, and the preflight requires bpffs there |
| bpffs not mounted | With a path under `/sys/fs/bpf`: exit 255, `failed to create dir`. Nothing gets mounted, since sysfs refuses the `mkdir` |
| Not root | `prog run`: `bpf obj get (...): directory not in bpf file system (bpffs)`, which misleads: the real cause is that the mode 700 dir cannot be read. `prog loadall`: `Operation not permitted`, then a hint about `RLIMIT_MEMLOCK`, also misleading |

### Failure mapping
| Condition | Outcome |
|---|---|
| Non-zero exit from `prog run` | sample `ok=False`, both metrics `error` with the `error` text from stdout, else the last stderr line, else the exit code; run `failed` (exit 4) |
| Timeout | process group killed, both metrics `error`, run `failed` |
| Unparsable output | `ok=True` (the command worked), metrics `invalid` with reason, run `failed` |
| `duration` not a whole number > 0 | `prog_ns_per_packet` `invalid`. `retval` not 0 to 4: `xdp_action` `invalid`. Run `failed` |
| `retval` ≠ `expect_action` | check `fail`, run `failed` (exit 4), numbers kept but not comparable |
| A file of the run or the pin dir cannot be written or read | run `failed` (exit 3) |

## 4. `lab_veth` adapter

Implemented in T5.1–T5.3 (`adapters/lab_veth.py` with the parts in `lab/`), per
[ADR-0013](../adr/0013-lab-mode-pktgen-threaded-napi.md). Once per load:
1. Create namespaces `nb<id6>g` and `nb<id6>d`, and a veth pair `nb<id6>a` ↔ `nb<id6>b` (names
   ≤ 15 characters), each registered first.
2. Bring links up. Assign addresses. Attach the program to the DUT veth in native mode
   (`ip -n nb<id6>d link set dev nb<id6>b xdpdrv object … section …`; `program <name>` if other
   functions share the section, which iproute2 5.15 does not know). The generator veth gets no program.
3. Set `threaded` = 1 on the DUT veth (inside its namespace), pin the `napi/nb<id6>b-*` kthread to
   `dut_cpus`, and read the affinity back. The program must be attached first: veth has no NAPI to make
   threaded until then, and detaching it removes the kthread (T5.1). Writes inside a namespace go through
   `ip netns exec <ns> <python> -I -B -m netbench_ci.lab.nsfile write <path> <value>`, which accepts only the
   lab's own files (`lab/topology.py`, done in T5.1).
4. Give `nb<id6>a` to the generator namespace's `kpktgend_<generator_cpus[0]>` thread and configure packet, addresses
   and `ratep` (`lab/pktgen.py`), then read all of it back. The namespace is new, so its pktgen has no device to clear.
5. Only when `metrics` names `prog_run_ns_per_packet`, with `--allow-sysctl`: set `kernel.bpf_stats_enabled` to 1 and
   register the restore. A marker file in `/run/netbench`, there as long as the stats are on, lets `cleanup --stale` undo
   it after a SIGKILL (`lab/bpfstats.py`). Left alone if it was on already.
6. Per sample: snapshot counters (`lab/counters.py`) → `nsfile traffic <duration_s>` in a child with a timeout: it
   starts pktgen, stops it after that time and waits for it → snapshot counters → read pktgen's result → check the NAPI
   kthread's affinity and last CPU → compute deltas. The program's ID comes from the DUT veth's own `ip` output. The
   sample fails if pktgen did not start, stopped early, or missed a fixed rate by more than 2 %.
7. Cleanup: restore the sysctl, delete the namespaces (which removes the veths, the XDP attachment and the pktgen
   device), then unload `pktgen` if this run loaded it.

Before step 1 the run loads `pktgen` if `/sys/module/pktgen` is missing, and registers the unload first. In `netbench ab`
both sides have a lab at once; the first side owns the module and the sysctl, and is cleaned up last.

Failures: a setup command that fails or times out is exit 3; a program that does not attach, or a lab that is not as
asked, is exit 4. In a sample, a counter command (`ip`, `bpftool`) that fails or times out gives its metrics `error`, and
output that cannot be read `invalid`, on the generator side as on the DUT side: the run is `failed` (exit 4). A raw output
file that cannot be written is exit 3.

`metrics_for(scenario)` gives each metric its direction for the scenario's rate: a metric whose
`MetricSpec.gates_at` is the other rate mode is `informational`. `MetricSpec.on_request` keeps a metric that needs an
opt-in out of the default `metrics`.

## 5. Fake adapter (tests)

`tests/helpers/fake_adapter.py` implements the contract with scripted values and injectable
failures (`fail_in="setup"|"sample:3"|"teardown"`) and a simulated Ctrl-C
(`interrupt_at="sample:2"` raises `KeyboardInterrupt`). It records every call. It is used for runner
lifecycle, cleanup and exit-code tests without root.

The real adapters run against `tests/helpers/fault_hosts.py`: simulated hosts that remember what commands did, so a test
can make any one command or file change fail and then ask what is left ([TESTING_STRATEGY § 5](../engineering/TESTING_STRATEGY.md)).
A new adapter gets a simulated host and an entry in `BACKENDS` of `tests/unit/test_fault_injection.py`.

## 6. Parser versioning

- Capture real output for each supported tool version under
  `tests/fixtures/tool-output/<tool>/<version>/<command>.<case>.txt`, with a sibling `.meta.json`
  holding `{tool_version, kernel, distro, captured_at, argv}`.
- If an output format differs by version, select the parser by detected version and test both.
- Unknown newer versions: try the latest parser. On failure, give a clear `invalid` status that
  names the tool version.
