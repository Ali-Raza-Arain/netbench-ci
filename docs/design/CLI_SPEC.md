# CLI Specification

Status: Draft v1. Implemented: `--version` (from package metadata), `python -m netbench_ci`,
bare `netbench` → help and exit 2 (T0.3), the logging options (T0.7), `doctor` (T1.1, T1.2),
`validate` (T1.6), `schema` (T1.7), `run` (T2.9), `builtin:` scenarios (T2.10; in the wheel since T4.7), `baseline` (T3.2), `compare` (T3.5),
`report` (T4.1, T4.2), `cleanup --stale` (T4.6) and `ab` (T4.3). `run` and `ab` ran on a real kernel in a VM
(T2.10, T4.3, 2026-12-05). Every command and option here is implemented. `--allow-sysctl` is
used by lab mode (T5.3: `kernel.bpf_stats_enabled`). `--allow-live-interface` is accepted and checked, but no backend
plans such an action yet.

## 1. Conventions

- Program name: `netbench`. Same behavior via `python -m netbench_ci`.
- Subcommand style: `netbench <command> [options]`.
- **Behavior change from v0.1.0:** bare `netbench` (no command) prints help to stderr and
  exits 2. In v0.1.0 it ran `doctor`. stderr because this is a usage error and stdout carries
  only results. Recorded in CHANGELOG.
- stdout carries results. stderr carries logs, progress and warnings.
- With `--json`, stdout is exactly one JSON document in UTF-8, whatever the locale, with no colors and no progress.
  A command that fails before it has a document prints nothing there; the error is on stderr.
  `ab --dry-run --json` is still one JSON value: an array of its two `netbench.plan` documents, A then B (§ 3.8;
  owner, 2026-12-04).
- What happens to stdout or stderr does not change a verdict's exit code. A reader that went away (`| head`) is
  ignored, as is a stderr that cannot be written. Characters a text stream's encoding cannot show are escaped. Any
  other failure to write stdout is exit 3, or the verdict's code if that goes first (§ Exit codes).
- Colors only when the stream written to is a terminal (stdout for results, stderr for logs).
  `--no-color`, a non-empty `NO_COLOR` or `TERM=dumb` disables them. Help and usage errors never have colors.
- No interactive prompts when stdin is not a TTY or `CI` is set (FR-CLI-006).
- NetBench never calls `sudo`. Users run `sudo netbench run …` themselves.
- A `SCENARIO` argument is a path to a YAML file, or `builtin:<name>` for a scenario shipped in
  the package ([SCENARIO_SPEC § 6](SCENARIO_SPEC.md#6-built-in-scenarios)).

## 2. Global options

| Option | Meaning | Status |
|---|---|---|
| `--version` | Print `netbench-ci <version>` and exit 0 | Implemented (T0.3) |
| `-h, --help` | Help, with at least one example per command | Implemented (T0.3) |
| `--json` | Machine-readable output, given after the command: `doctor`, `validate`, `run`, `ab`, `baseline list`/`show`, `compare` | Implemented (T1.1 onwards) |
| `-v, --verbose` | More logging on stderr: `-v` = info, `-vv` = debug | Implemented (T0.7) |
| `--log-level LEVEL` | `error` · `warning` (default) · `info` · `debug`. With `-v` too, the more verbose wins | Implemented (T0.7) |
| `--log-file PATH` | Also append a debug log to PATH, whatever the console level (ISO UTC time and logger name per line). If PATH cannot be opened: exit 2 | Implemented (T0.7) |
| `--no-color` | Disable ANSI colors. A non-empty `NO_COLOR`, `TERM=dumb`, or output that is not a terminal also disables them | Implemented (T0.7) |
| `--workdir DIR` | Root for runtime data. Default `./.netbench` | Implemented (T3.2) |

`-v`, `--log-level`, `--log-file`, `--no-color` and `--workdir` work before or after the command
(`netbench -vv doctor` = `netbench doctor -vv`). Console log lines look like `warning: message`;
during a run the run id follows the level: `warning [1a2b3c4d]: message`.

## 3. Commands

### 3.1 `netbench doctor`
Read-only environment diagnostics. Never needs root (FR-DIAG-*).

```
netbench doctor [--backend NAME] [--strict] [--json]
```

Checks (ids are stable):

| id | Check | Required for |
|---|---|---|
| `platform.linux` | OS is Linux | all |
| `python.version` | Python ≥ 3.11 | all |
| `kernel.version` | Kernel release parsed. Warn below 5.15 | all |
| `privileges.capabilities` | `CapEff` from `/proc/self/status`: CAP_BPF(39) + CAP_NET_ADMIN(12) + CAP_PERFMON(38), or CAP_SYS_ADMIN(21) alone. Without CAP_PERFMON the verifier refuses packet pointer arithmetic | bpf_test_run, lab_veth |
| `bpf.fs` | bpffs mounted at `/sys/fs/bpf` (from `/proc/mounts`). A non-root user with the capabilities must also be able to write there, which a mode 700 bpffs does not allow | bpf_test_run |
| `bpf.jit` | `/proc/sys/net/core/bpf_jit_enable` = 1 (warn if unreadable) | bpf_test_run, lab_veth |
| `tools.bpftool` | present + version + libbpf version | bpf_test_run, lab_veth |
| `tools.clang` | present + version (only to build programs) | optional |
| `tools.ip` | iproute2 present + version | lab_veth |
| `tools.xdp_tools` | `xdp-loader`/`xdp-bench`/`xdp-trafficgen` present + version (lab mode sends with the kernel's pktgen, ADR-0013) | optional |
| `kernel.pktgen` | the pktgen module is loaded, or listed in `/lib/modules/<release>/modules.dep` (warn if that cannot be read) | lab_veth |
| `tools.ethtool` | present | optional |
| `cpu.governor` | warn if any online CPU is not `performance` | informational |
| `cpu.boost` | report turbo/boost state | informational |
| `cpu.smt` | report `/sys/devices/system/cpu/smt/active` | informational |
| `host.virtualization` | warn when running in a VM (more noise) | informational |
| `bpf.stats` | report `kernel.bpf_stats_enabled` | informational |

Text output:
```
NetBench CI 0.2.0 — doctor
  ok    platform.linux          Linux 6.8.0-45-generic x86_64
  ok    python.version          3.12.3
  fail  privileges.capabilities missing CAP_BPF, CAP_NET_ADMIN, CAP_PERFMON (not root)
        → run benchmarks with: sudo netbench run …   (doctor itself does not need root)
  ok    tools.bpftool           v7.4.0 (libbpf 1.4)
  warn  tools.clang             not found — needed only to build BPF programs
        → sudo apt install clang llvm libbpf-dev
  warn  cpu.governor            powersave on 8/8 CPUs — results will be noisier
        → see docs/engineering/BENCHMARK_METHODOLOGY.md#7-host-preparation-manual
Summary: 9 ok, 2 warn, 1 fail, 3 skip → exit 3
```

JSON: see [RESULT_SCHEMA.md § doctor report](RESULT_SCHEMA.md#doctor-report).
Exit: 0 when there are no `fail` checks; 3 otherwise. `--strict` treats `warn` as `fail` for the
exit code; the statuses stay as they are and the report says `"strict": true`.

How a status is decided (T1.1):
- A check is **required** when it is needed by every backend (`all`) or by the `--backend` given.
  A failing check that is not required is reported as `warn`, with "(needed for: …)" added when
  some backend needs it (FR-DIAG-004).
- Checks that only make sense on Linux are `skip` on other systems.
- A check that crashes is reported as `warn` ("check could not run …"), never as a doctor crash.
- `--backend` accepts the registered backends: `bpf_test_run` and `lab_veth`. An unknown
  name exits 2 with `error: unknown backend '…'` and the list of names (FR-EXT-003).

- Install hints (FR-DIAG-007, T7.1): a missing tool or pktgen module gets the install command of the host's
  distribution, read from `/etc/os-release` (else `/usr/lib/os-release`): `ID`, then `ID_LIKE`. Ubuntu and Debian
  get `sudo apt install …`, Fedora and its relatives `sudo dnf install …`. On Ubuntu, `bpftool` is its own package
  from `VERSION_ID` 26.04 and part of linux-tools before. Only Ubuntu's commands were run for real;
  any other `ID` gets "(untested on ID)" after the command. An unknown distribution gets "install … with your
  distribution's package manager". The text report then adds, before the summary, `Install what is missing: …`:
  one command for every missing package that a backend needs (with `--backend`, that backend), not the optional
  tools. The JSON report has no such line; each check's `remediation` holds its command. Nothing is installed.
- Values that cannot be read (missing permission, I/O error) give `warn` with the reason. A
  feature the host does not expose (no cpufreq, no boost or SMT file) gives `skip`.
- Tool versions come from `bpftool -j version`, `clang --version`, `ip -V` and
  `xdp-loader --version`, each with a 5 s timeout. A tool that is present but does not start, or whose version cannot
  be read gives `warn`.
- `cpu.boost`, `cpu.smt` and `bpf.stats` only report a state (`ok`); `cpu.governor` warns unless
  every online CPU uses `performance`.
- Remediations are Ubuntu commands; distro detection is F-38.

Status: implemented, every check in the table (T1.1 framework, T1.2 checks).

Note: running `doctor` as non-root reports `privileges.capabilities` as `fail` only when
`--backend` names a backend that needs privileges. Without `--backend` it is `warn`.

### 3.2 `netbench validate`
```
netbench validate SCENARIO [--json]
```
Loads, validates and normalizes a scenario with no side effects: it starts no process and
writes no file. Prints the normalized scenario summary and both hashes. Exit 0 when valid, 2 when
invalid, listing **all** errors on stderr, sorted by path:

```
error: scenarios/bad.yaml: 2 errors
  packets[0].template: 'ipv4-udp' is not one of ipv4_udp, ipv6_udp, ipv4_tcp, ipv6_tcp
  run.samples: 0 is less than the minimum of 1
      hint: use at least 5 samples if you want regression verdicts (noise.min_samples)
```

A valid scenario (stdout):

```
scenarios/micro-xdp-parse-drop.yaml: valid
  name:      micro-xdp-parse-drop
  backend:   bpf_test_run
  program:   xdp_parse_drop (xdp) in ../bpf/build/xdp_parse_drop.bpf.o
  packets:   udp-64 (64 B, XDP_DROP), udp-1500 (1500 B, XDP_DROP), udp-other-port (64 B, XDP_PASS)
  run:       3 warm-up + 10 samples, repeat 1000000, order round_robin, cpu 2
  metrics:   prog_ns_per_packet
  config_sha256:        …64 hex…
  comparability_sha256: …64 hex…
```

Warnings (for example `run.samples` below `noise.min_samples`) go to stderr as `warning: …`.
With `--json`, stdout holds one `netbench.validation` document
([RESULT_SCHEMA § Validation report](RESULT_SCHEMA.md#validation-report)) for a valid **and** an
invalid scenario; an invalid one carries the errors and still exits 2. A malformed or unknown
`builtin:<name>` is such an invalid scenario. Built-ins that cannot be used on this install or
host exit 3 ([SCENARIO_SPEC § 6](SCENARIO_SPEC.md#6-built-in-scenarios)).

A scenario or result file may be hostile. Each error text escapes non-printable characters and stops
at 500 characters. The text output lists the first 100 errors and how many more there are; `--json`
lists them all.

### 3.3 `netbench run`
```
netbench run SCENARIO
    [--dry-run] [--output PATH] [--json]
    [--samples N] [--loads N] [--warmup N] [--repeat N] [--cpu N]
    [--label KEY=VALUE]... [--record-hostname]
    [--allow-live-interface] [--allow-sysctl] [--yes]
```

1. Validate scenario (exit 2 on error).
2. Probe the backend (exit 3 on a missing requirement). Missing privileges wait for step 5, so
   `--dry-run` works without root.
3. Build and print the plan.
4. `--dry-run`: stop here, exit 0, even if the plan shows missing privileges. No side effects.
5. Check privileges and opt-ins. Everything missing is reported at once, with exit 3.
6. If an action needs an opt-in flag (it changes state the run does not own), confirm the plan:
   `--yes` confirms it. Otherwise ask on stderr, unless stdin is not a terminal or `CI` is set. No
   answer or any answer but `y`/`yes` is exit 3, and nothing was changed. A plan that only creates,
   uses and removes its own resources never asks ([ADR-0010](../adr/0010-when-a-run-asks-for-confirmation.md)).
7. Execute. Save the result (also on failure). Print the summary.

| Option | Meaning |
|---|---|
| `--dry-run` | Print plan only. No side effects. With `--json`, stdout holds one `netbench.plan` document ([RESULT_SCHEMA § Plan](RESULT_SCHEMA.md#plan)) |
| `--output PATH` | Result path (default: `<workdir>/results/<scenario>-<ts>-<id8>.json`). Exit 2 if it is the scenario, the object or a packet file |
| `--json` | Without `--dry-run`: stdout holds the `netbench.result`, the same document as the file, also for a run that failed or was interrupted. The plan and the summary go to stderr, so the plan is still shown before anything happens. A run refused before it has a result (exit 2 or 3) prints nothing on stdout |
| `--samples/--loads/--warmup/--repeat/--cpu` | Override scenario `run.*` (recorded in result). `--loads N`: the measured samples come from N fresh loads of the program, each warmed up again (SCENARIO_SPEC `run.loads`, [ADR-0011](../adr/0011-repeated-loads.md)); more loads than samples is exit 2 |
| `--label KEY=VALUE` | Attach metadata, e.g. `git_sha=abc123`, `branch=main`, `pr=42`. Split at the first `=`. No `=`, a key given twice, or a label that looks like a credential is exit 2, also with `--dry-run` |
| `--record-hostname` | Include hostname in environment |
| `--allow-live-interface` | Required (with the scenario flag) to attach to a pre-existing interface |
| `--allow-sysctl` | Permit planned sysctl changes (restored afterwards) |
| `--yes` | Skip interactive confirmation for planned actions. **Never** bypasses opt-in flags |

In the plan, an action shows its exact command when it has one, and `(needs --allow-sysctl)` when it
is behind a flag. Control characters from a scenario are escaped, so no value can forge or hide a line.

`run.argv_redacted` in the result is `["netbench", <arguments>]` however NetBench was started: never the
interpreter's or the virtualenv's path, which can name a home directory.

**Under sudo** (effective user root, `SUDO_UID` and `SUDO_GID` set to a user other than root), the run gives
back to that user what it wrote: the run directory and everything in it, the saved result file, and every
directory on the way to them that did not exist before the run. Children go before their parents.
- Only in the user's tree: the deepest directory that existed before the run (links and `..` resolved)
  must belong to that user. `--output /tmp/x.json` stays root's. A directory that was already there keeps
  its owner.
- Only what the run made: owned by root, a directory or a regular file with no other hard link. Never a
  link, and never followed.
- Through file descriptors, opened one level at a time without following links. A directory replaced
  during the run is left alone and reported.
- A failure is a warning that names the `sudo chown` command; the exit code stays (F-32, SECURITY_MODEL T9).
- The same rules give back what other commands write under sudo: a new `--log-file` (right after it is
  opened), `compare --output`, `ab --output` and `report --output`, with the directories made for them
  (owner, 2026-12-04). The exit-70 crash log is the one exception to "only in the user's tree" (§ Exit codes).

Text output (example; the object path is shown resolved):
```
NetBench CI 0.2.0 — run micro-xdp-parse-drop (backend bpf_test_run)
Plan
  privileges  CAP_BPF, CAP_NET_ADMIN, CAP_PERFMON (have: root)
  create      packet files in the run directory
  create      bpffs dir /sys/fs/bpf/netbench-1a2b3c4d (mode 0700)
  exec        bpftool prog loadall /work/repo/bpf/build/xdp_parse_drop.bpf.o /sys/fs/bpf/netbench-1a2b3c4d type xdp
  exec        bpftool -j prog run pinned /sys/fs/bpf/netbench-1a2b3c4d/xdp_parse_drop data_in <pkt> repeat 1000000  ×26
  cleanup     remove /sys/fs/bpf/netbench-1a2b3c4d and the pins in it
Warm-up 6/6 · Measure 20/20
  case udp-64    prog_ns_per_packet  median 18 ns  IQR 1 ns  CV 2.1%  n=10  action XDP_DROP ✓
  case udp-1500  prog_ns_per_packet  median 18 ns  IQR 0 ns  CV 1.4%  n=10  action XDP_DROP ✓
Cleanup ok (1 resource)
Result .netbench/results/micro-xdp-parse-drop-20261030T101500Z-1a2b3c4d.json
```

The `Warm-up · Measure` line counts the samples taken over all cases, after the run. Each case has one line
per metric the scenario selected; a metric without numbers shows its status and reason instead. After an
action: `✓` the expectation held, `✗ (expected …)` it did not, `not checked` the run stopped first, and the
bare action when the packet has no expectation. Errors and warnings follow on stderr.

Exit: 0 success · 2 invalid input · 3 environment/privilege · 4 backend failure or functional
check failure · 6 cleanup failure · 130 interrupted · 70 internal error.

### 3.4 `netbench baseline`
```
netbench baseline save RESULT --name NAME [--force]
netbench baseline list [--json]
netbench baseline show NAME|PATH [--json]
```
`NAME` matches `^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$`. Stored at `<workdir>/baselines/NAME.json`.

`save` exits 2 when the result did not succeed (`run.status` is not `success`), is broken or of another
kind, or is of a newer minor schema version: fields this NetBench does not know would be lost, and a
baseline holds the result unchanged. It also exits 2 when `NAME` exists and `--force` is not given. A
workdir owned by another non-root user or one that cannot be written is exit 3.

`list` and `show` write nothing. `list` shows one line per baseline; a broken file is listed as `invalid`
with the reason, hides nothing, and `list` still exits 0. With `--json`, stdout holds one
`netbench.baseline_list` document ([RESULT_SCHEMA § 3](RESULT_SCHEMA.md#3-baseline-envelope-kind-netbenchbaseline)).

Wherever a baseline is expected, including `show`, `NAME|PATH` works the same way (FR-BASE-003): a value
with a `/` is always a path, to an envelope or a plain result. Otherwise a stored baseline of that name wins
over a file of that name, with a warning; write `./NAME` for the file. A plain result must have succeeded.
A stored file holding a baseline of another name is refused. `show --json` prints the document as loaded.

### 3.5 `netbench compare`
```
netbench compare --baseline NAME|PATH --current PATH
    [--allow-mismatch FIELD]... [--threshold METRIC=PCT[:ABS]]...
    [--allow-inconclusive] [--output PATH] [--json]
```
Evaluates compatibility, then per-metric verdicts
([BENCHMARK_METHODOLOGY.md](../engineering/BENCHMARK_METHODOLOGY.md)). It starts no process, and writes a
file only with `--output`.

```
Baseline       main (run 1a2b3c4d)
Current        .netbench/results/current.json (run 9f8e7d6c)
Compatibility  OK with warnings
               strict, allowed: environment.kernel.release 6.8.0-45-generic → 6.12.1
               warn: environment.cpu.boost disabled → enabled
Noise limits   CV up to 5%, at least 5 samples
case      metric              baseline  current  Δ      Δ%      95% CI           threshold  verdict
udp-64    prog_ns_per_packet  18 ns     20 ns    +2 ns  +11.1%  [+5.3%, +16.7%]  5% & 1 ns  REGRESSION
udp-1500  prog_ns_per_packet  18 ns     18 ns    0 ns   0.0%    [-5.3%, +5.3%]   5% & 1 ns  pass
Why
  udp-64 prog_ns_per_packet: worse by 11.11% (≥ 5%) and 2 ns (≥ 1 ns); CI excludes 0
  udp-1500 prog_ns_per_packet: no change
Overall REGRESSION → exit 1
```
Exit: 0 pass/improvement · 1 regression · 2 invalid input · 5 inconclusive (unless
`--allow-inconclusive`) · 4 comparison error · 3 `--output` cannot be written. That is found before comparing
when possible, so no verdict is shown. If the write fails at the end, the verdict stays on stdout, and exit 4 still
goes before exit 3 (§ Exit codes).

- Each packet is a case, judged by itself and matched by name. Rows follow the current result's order and keep a case
  together; a case only the baseline has comes last. A case missing on one side is `inconclusive`, so dropping one
  cannot turn a build green.
- `--baseline`: as in `baseline show`. A saved baseline's name goes in the document; a file outside the working
  directory goes in by file name only. A result that did not succeed is refused: exit 2.
- `--current`: must be a `netbench.result`. A run that did not succeed is compared, and gives verdict `error`,
  exit 4: that is what happened, whereas a failed baseline is a wrong argument.
- `--threshold METRIC=PCT[:ABS]` replaces `regression_pct`, and `regression_abs` if given. Anything not given
  stays as the current result's scenario has it for that metric, or else for `default`, and
  `improvement_pct` is never changed. METRIC is a metric that gates this comparison, or `default` if a metric that
  gates has no threshold of its own. Anything else is exit 2: a typo, a derived metric that can never gate, or a
  `default` nothing uses would look like protection and be none.
  The last one given for a metric replaces earlier ones; `default` is applied first, in any order.
- Thresholds and noise limits come from the current result's scenario (FR-CMP-004). If they differ from the
  baseline's, a warning says so: a change can loosen its own gate.
- `--allow-mismatch FIELD`: `kernel.release` or `environment.kernel.release`. Blocking or unknown fields are
  exit 2. What is allowed stays reported, with its severity, as `strict, allowed:`.
- `--allow-inconclusive`: exit 5 becomes 0 and a warning is printed (FR-CI-003). It tolerates noise. If nothing was
  compared, it stays exit 5: the results are incompatible, no metric gates, or no metric that gates has numbers on
  both sides. After a kernel update, use `--allow-mismatch` or a new baseline.
- `--output PATH`: it may not be one of the input files (exit 2), and an existing target must be a regular file or
  a link (exit 3), since the write is a rename: as root, `--output /dev/null` would replace `/dev/null`.
- Warnings go to stderr, and into `warnings` in the document. `-v` adds to the text `info` mismatches, the metrics
  that never gate, and what `report` always shows (§ 3.6).

### 3.6 `netbench report`
```
netbench report FILE [--format text|markdown|csv] [--github-summary] [--output PATH]
```
FILE can be a result, baseline or comparison JSON. Rendering only: every number is the document's, nothing is
computed again, and no process starts.

Exit: 0 when rendered, **whatever the verdict inside**, since `compare` is the gate · 2 another kind of document,
or a broken one · 3 `$GITHUB_STEP_SUMMARY` not set, or a file that cannot be written.

A comparison's text is that of `compare`, plus what METHODOLOGY § 8 requires of every report:
```
Repeat         1000000 per sample
...
Samples
  udp-64 prog_ns_per_packet: baseline n=5, warm-up 1, IQR 0 ns, CV 0.4%, outliers 1; current n=5, warm-up 1, IQR 0 ns, CV 0.4%, outliers 1
  An IQR of 0 makes any step an outlier: read the outlier count together with the CV.
Method
  prog_ns_per_packet: bpf_prog_test_run duration (kernel average over repeat), via bpftool prog run
```
A result's text:
```
Result         micro-xdp-parse-drop (backend bpf_test_run), success → exit 0
Run            1a2b3c4d-…, started 2026-11-15T10:15:00.123Z, finished 2026-11-15T10:15:42.456Z
Written by     netbench-ci 0.2.0
Program        xdp_parse_drop (xdp), sha256 243d107b590f
Environment    kernel 6.8.0-45-generic, x86_64, CPU …, JIT 1, virtualization none
Repeat         1000000 per sample
Checks         all pass (3)
Cleanup        ok
case    metric              status     n  warm-up  median  IQR   CV    outliers
udp-64  prog_ns_per_packet  available  5  1        18 ns   0 ns  2.5%  1
udp-64  xdp_action          available  5  1        XDP_DROP  -   -     -
```
A failed run adds an `Error` line, what each check found, and why a metric has no numbers. A failed cleanup gives the
command to fix it. A baseline starts with where it came from. `-v` works as in `compare`.

- `--format markdown`: GitHub-flavored Markdown with the same content, and the warnings in a section, since a CI reader
  does not see stderr. A value from a file gets every ASCII punctuation mark except the hyphen backslash-escaped, so
  it renders as written: no image, link, autolink, mention, HTML, math or broken table.
- `--format csv`: one row per sample per case per metric, in UTF-8, for analysis. It never replaces the JSON.
  Header: `run_id,case,metric,unit,phase,index,load,value,status,reason`. `phase` is `warmup` or `measure`, and `index`
  counts within a phase, from 0, in stored order. `load` is the fresh load of the program the value came from
  (`samples[].load`, ADR-0011); it is empty when the result cannot tell, for example when its samples were left out.
  Numbers are exact. A metric with no samples has one row, with `phase`, `index`, `load` and `value` empty, and its
  `status` and `reason`. A comparison holds no samples: exit 2. A text cell starting with `=`, `+`,
  `-` or `@` gets a leading `'`, so it cannot run as a formula in a spreadsheet. Long text is cut at 300 characters.
- `--github-summary`: appends Markdown to the file named by `$GITHUB_STEP_SUMMARY`, whatever `--format` says, after a
  blank line. It is checked first: unset or empty is exit 3. stdout still follows `--format`.
- `--output PATH`: also writes the report, as `compare --output` does, with the same rules for the path. It may not be FILE.
- Warnings go to stderr in both formats (§ 1).

### 3.7 `netbench schema`
```
netbench schema result|baseline|comparison|scenario|doctor|validation|plan|baseline_list
```
Prints the JSON Schema (draft 2020-12) generated from the Pydantic models. It starts no process and
writes no file; an unknown kind exits 2. For a document NetBench writes, every field is required,
because every field is always written. For `scenario` (what you write), only `schema_version`, `name`
and `backend` are required. The schema describes the shape; rules that span fields are enforced when
NetBench loads a file (RESULT_SCHEMA § 6).

### 3.8 `netbench ab` *(Should, M4; implemented, T4.3)*
```
netbench ab SCENARIO --a OBJ_A --b OBJ_B [--pairs N] [--loads N] [--warmup N] [--repeat N] [--cpu N]
            [--dry-run] [--json] [--output PATH] [--label KEY=VALUE]... [--record-hostname]
            [--allow-live-interface] [--allow-sysctl] [--yes]
            [--allow-mismatch FIELD]... [--threshold METRIC=PCT[:ABS]]... [--allow-inconclusive]
```
Runs one scenario with two program objects in one session, samples in ABBA order, saves both results and compares B
(current) with A (baseline), as `compare` does (BENCHMARK_METHODOLOGY § 6).

- **Objects.** `--a` and `--b` replace the scenario's `program.object`, which is not read. They are relative to the
  working directory, and the result's `scenario.normalized.program.object` holds them as given. The scenario must have
  a `program` section. A missing file is exit 2, naming the flag. `--a` and `--b` may be the same file: an A/A run.
- **Order.** The session runs `run.loads` blocks (ADR-0011). A block sets up A, then B (both loaded fresh), takes its
  warm-up and its share of the pairs, then tears down and cleans up B, then A. Inside a block, for each sample of each
  case (in `run.order`), both objects: A B for the first, B A for the second, and so on, so each case gets A B B A
  blocks. Warm-up and measurement each start with A B, in every block.
- **`--pairs N`**: measured samples per case for each object. It is the `--samples` override, recorded as
  `run.overrides.samples` in both results. Default: `run.samples`. `--loads`, `--warmup`, `--repeat` and `--cpu` as
  in `run`.
- **One session.** One plan check and one confirmation for both plans, one CPU pin, one environment snapshot shared
  by both results.
- **Files.** Two ordinary results, A's and B's, at the default result paths (`--output` is not theirs). The
  comparison is written only with `--output`, like `compare`; its `baseline.ref` and `current.ref` are the result
  paths.
- **When a run fails.** The first failure stops both runs. The failing run keeps its error. The other is `failed` too,
  with the same exit code and error type `PartnerFailed` ("stopped because run a failed: …"), or `interrupted` if
  the cause was a signal. Both results are still written. There is no comparison unless both runs succeed.
- **Before anything runs**: labels, `--threshold` and `--allow-mismatch` are checked against the scenario (exit 2),
  so a typo does not cost a whole session.
- **Output.** Text: both plans, each under `Run a: OBJ_A` / `Run b: OBJ_B`, both run summaries, then the comparison as
  `compare` prints it. `--json`: stdout holds only the comparison document, or nothing when there is none; the rest
  goes to stderr. `--dry-run` prints both plans and changes nothing; with `--json` it prints one JSON array holding
  the two `netbench.plan` documents.

Exit: as `compare` (0, 1, 5) when both runs succeed. Otherwise the most severe run code (2, 3, 4, 6, 70, 130). The
precedence in § Exit codes decides between them; writing `--output` can add 3.

### 3.9 `netbench cleanup --stale` *(Should; implemented, T4.6)*
```
netbench cleanup --stale [--yes]
```
Lists what crashed runs left behind, and removes it only with `--yes`, which needs root. Without `--yes` it changes
nothing, so it is the plan of what `--yes` would do.

Only names exactly as a run creates them count, since a wider match could hit somebody's own `nb-lab` (clean up only what a run created):

| What | Where it looks | Name |
|---|---|---|
| Pin dir | `/sys/fs/bpf` (a real directory, not a link) | `netbench-` + 8 hex |
| Network namespace | `/run/netns` | `nb` + 6 hex + `g` or `d` |
| Veth | `/sys/class/net` | `nb` + 6 hex + `a` or `b` |
| BPF run-time stats (`sysctl`) | `/run/netbench` | a marker file, `bpf-stats-` + 8 hex |

```
Stale resources: 3
  bpffs_pin_dir /sys/fs/bpf/netbench-1a2b3c4d
  netns         nb1a2b3cg
  veth          nb1a2b3ca
Nothing was removed. To remove them: sudo netbench cleanup --stale --yes
```
With nothing found it prints `No stale resources found.` (or `… found in what could be read.` when a place was unreadable).
Exit: 0 nothing left, or all removed · 2 no `--stale` · 3 not root with `--yes`, a run in progress with `--yes`, or a place
that could not be read · 6 a removal failed, with the command to do it by hand; the others are still attempted.

- **BPF run-time stats have no name**, so the value 1 does not say who set it. A run that turns `kernel.bpf_stats_enabled`
  on first leaves a marker file in `/run/netbench`, and removes it when it restores the value. Only a run killed with
  SIGKILL leaves one. With a marker, `--yes` sets the sysctl back to 0 (a run marks only what it changed from 0) and removes
  the marker; without one the stats are somebody else's and are not listed. A reboot clears both (T5.4).
- **The `pktgen` module is not listed.** A killed lab run can leave it loaded. It does nothing by itself, and nothing says
  who loaded it: `sudo modprobe -r pktgen`.
- **Unreadable is not empty.** A normal user usually cannot read `/sys/fs/bpf`: that is exit 3, and it never says nothing was found.
- **A live run is not stale.** With a `netbench run` or `ab` in `/proc`, the list says so and `--yes` refuses. A PID namespace or
  `hidepid` can hide a run from this check.

## Exit codes

Unchanged since 0.2.0. Before 1.0 a change needs an ADR; from 1.0 they are frozen within a major version
([ADR-0014](../adr/0014-stability-from-1-0.md)).

| Code | Name | Meaning |
|---:|---|---|
| 0 | `OK` | Success. Compare: pass or improvement |
| 1 | `REGRESSION` | Compare/ab: at least one gating metric regressed |
| 2 | `INVALID_INPUT` | Bad arguments, invalid scenario, invalid/unsupported result schema |
| 3 | `ENVIRONMENT` | Unsupported OS/kernel, missing tool, missing privilege, missing opt-in or confirmation, doctor `fail` |
| 4 | `BACKEND_FAILURE` | Backend tool failed, output unparsable, timeout, functional expectation mismatch, comparison error |
| 5 | `INCONCLUSIVE` | Compare: too noisy, too few samples, or incompatible baseline |
| 6 | `CLEANUP_FAILED` | Resources may remain; manual cleanup hints printed |
| 70 | `INTERNAL_ERROR` | Bug: unexpected exception. The traceback goes to a crash log (below) and only its path is printed |
| 130 | `INTERRUPTED` | SIGINT/SIGTERM received |

Precedence when several apply: 130 > 6 > 70 > 4 > 3 > 2 > 1 > 5 > 0.

One exception: a cleanup aborted by a third signal always exits 6 (FR-SAFE-005), because resources
left behind are what the user must act on. An ordinary cleanup failure after an interrupt follows
the precedence and exits 130, and the leftovers are still reported.

Errors are printed to stderr as `error: <what failed>` and, when there is one,
`hint: <what to do>`. No traceback is printed at default verbosity. Implemented in
`exit_codes.py`, `errors.py` and `cli.main` (T0.5); a test checks this table against the code.

**Crash log** (exit 70; decision of the owner, 2026-12-04): a new private file made by `tempfile.mkstemp` in the
temp directory (`$TMPDIR`, else `/tmp`), named `netbench-crash-<random>.log`, mode 0600. It holds one line with
the NetBench and Python versions, then the traceback, and nothing more. stderr shows
`error: internal error (<type>: <message>)` and a hint with the log's path. If the log cannot be written, the hint
says so and the exit code is still 70. A bug inside a run is shown after the run's summary and result path.
**Under sudo** (as in § 3.3), the crash log is given to `SUDO_UID`/`SUDO_GID` with `fchown` on the descriptor
`mkstemp` returned, so the user can attach it to a bug report without root. This is the one file outside the
user's tree that is given back: NetBench has just made it, and no path is opened again (owner, 2026-12-05).

**Decision (owner, 2026-10-30):** `compare` returns 5 on inconclusive by default, because CI should not
silently pass when it cannot tell. `--allow-inconclusive` maps 5 → 0 with a warning.
