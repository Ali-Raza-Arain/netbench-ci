# Scenario Specification (YAML, schema_version 1)

Status: Draft v1. Implemented (T1.5) with Pydantic v2 models in `netbench_ci/scenario.py` using
`model_config = ConfigDict(extra="forbid", frozen=True, strict=True)`: loading, validation,
normalization and hashes. The `netbench validate` command is T1.6. `builtin:<name>` (§ 6) is
implemented (T2.10); the wheel ships the built-in data from T4.7, so until then it exits 3.

Types are strict: `samples: "10"` and `ttl: true` are errors, not converted. An integer is fine
where a number is expected (`regression_pct: 5` is `5.0`).

A scenario fully describes **what** to measure and **how**. Together with the recorded
environment, it is what makes a result reproducible.

## 1. Complete example (micro mode)

```yaml
schema_version: 1
name: micro-xdp-parse-drop
description: Parse Ethernet/IPv4/UDP and drop UDP to port 9.
backend: bpf_test_run

program:
  object: ../bpf/build/xdp_parse_drop.bpf.o   # relative to THIS file
  name: xdp_parse_drop                        # BPF program (function) name inside the object
  type: xdp                                   # only "xdp" in v1

packets:
  - name: udp-64
    template: ipv4_udp
    size: 64
    fields:
      dst_port: 9
    expect_action: XDP_DROP
  - name: udp-1500
    template: ipv4_udp
    size: 1500
    fields:
      dst_port: 9
    expect_action: XDP_DROP
  - name: udp-other-port
    template: ipv4_udp
    size: 64
    fields:
      dst_port: 53
    expect_action: XDP_PASS

run:
  warmup_samples: 3
  samples: 10
  repeat: 1000000
  sample_timeout_s: 30
  cpu: 2
  order: round_robin

metrics:
  - prog_ns_per_packet

thresholds:
  default:
    regression_pct: 5.0
    regression_abs: 1.5          # above one step of a whole-ns metric
  prog_ns_per_packet:
    regression_pct: 5.0
    regression_abs: 1.5
    improvement_pct: 5.0

noise:
  max_cv_pct: 5.0
  min_samples: 5
```

## 2. Field reference

### Top level

| Field | Type | Req | Default | Rules |
|---|---|---|---|---|
| `schema_version` | int | yes | — | Must be `1` |
| `name` | str | yes | — | `^[a-z0-9][a-z0-9._-]{0,63}$` |
| `description` | str | no | `""` | ≤ 500 characters. Excluded from hashes |
| `backend` | str | yes | — | A registered adapter name (`bpf_test_run`, `lab_veth`) |
| `program` | object | backend-dependent | — | Required for `bpf_test_run` and `lab_veth` |
| `packets` | list | backend-dependent | — | 1–16 entries. Names unique. Required for `bpf_test_run`, refused for `lab_veth` |
| `run` | object | no | defaults below | |
| `metrics` | list[str] | no | all primary metrics of the backend (lab mode: § 5) | Each must be declared by the backend |
| `thresholds` | map | no | `default: {regression_pct: 5.0}` | Keys: `default` or a selected metric name |
| `noise` | object | no | defaults below | |
| `safety` | object | no | defaults below | |
| `lab`, `traffic` | object | lab only | — | Required for `lab_veth`, refused for `bpf_test_run`. See § 5 |

### `program`

| Field | Type | Req | Default | Rules |
|---|---|---|---|---|
| `object` | path | yes | — | Existing file. ELF magic checked (`\x7fELF`) |
| `name` | str | yes | — | C identifier, ≤ 64 characters. Must exist in the object (checked at setup, since listing needs a load) |
| `type` | str | no | `xdp` | `xdp` only in v1 |

### `packets[]`

Exactly one of `template` or `file`.

| Field | Type | Req | Default | Rules |
|---|---|---|---|---|
| `name` | str | yes | — | `^[a-z0-9][a-z0-9._-]{0,31}$`, unique |
| `template` | enum | one of | — | `ipv4_udp`, `ipv6_udp`, `ipv4_tcp`, `ipv6_tcp` |
| `size` | int | no | `64`, or the header length if larger | Frame size without FCS. Must be ≥ template header length (42 / 62 / 54 / 74) and ≤ 1514 in v1 |
| `fields` | map | no | see below | Only allowed keys |
| `file` | path | one of | — | Raw frame bytes, 14–1514 bytes |
| `expect_action` | enum | no | none | `XDP_ABORTED`, `XDP_DROP`, `XDP_PASS`, `XDP_TX`, `XDP_REDIRECT` |

`fields` keys and defaults: `src_mac: 02:00:00:00:00:01`, `dst_mac: 02:00:00:00:00:02`,
`src_ip: 10.0.0.1` / `fd00::1`, `dst_ip: 10.0.0.2` / `fd00::2`, `src_port: 12345`, `dst_port: 9`,
`ttl: 64` (hop limit for IPv6), `tcp_flags: S` (TCP only), `payload_byte: 0x00`. IP version must
match the template. Checksums (IPv4 header, UDP, TCP) are always computed correctly.

Fixed header values, so the same scenario always gives the same bytes (`packets.py`, T2.3):
IPv4 TOS 0, ID 0, no flags (DF clear), fragment offset 0. IPv6 traffic class 0, flow label 0.
TCP seq 0, ack 0, no options, window 65535, urgent pointer 0; `tcp_flags` is a string of the
letters `F S R P A U E C` (for example `SA`). A UDP checksum that computes to 0 is sent as
`0xFFFF` (RFC 768). The payload is `size` minus the headers, filled with `payload_byte`.

The default `size` is 64 bytes, or the template's header length when that is larger: 64 for
`ipv4_udp`, `ipv6_udp` and `ipv4_tcp`, 74 for `ipv6_tcp` (owner, 2026-12-04). So every template works
without `size`; the normalized scenario records the size used. Quote MAC addresses in YAML: an unquoted value made only of
digits and colons (`10:20:30:40:50:59`) is read by YAML 1.1 as a number.

### `run`

| Field | Type | Default | Rules |
|---|---|---|---|
| `warmup_samples` | int | `3` | 0–100. Taken per case at the start of every load: a fresh load is cold again |
| `samples` | int | `10` | 1–1000. Warning if below `noise.min_samples` |
| `loads` | int | `5`, at most `samples` | 1–100. The measured samples come from this many fresh loads of the program, in shares that differ by at most one (earlier loads take the extra). Each load: setup, warm-up, its share, teardown and cleanup. A value that is set may not exceed `samples`; when unset, it is `min(5, samples)`. In `netbench ab` each block loads both objects. Why: each load has its own steady speed ([ADR-0011](../adr/0011-repeated-loads.md)) |
| `repeat` | int | `1000000` | 1–4294967295 (u32). `bpf_test_run` only |
| `sample_timeout_s` | float | `30` | 1–3600 |
| `cpu` | int \| null | `null` | Must be an online CPU at run time. Affinity is set for the measurement process |
| `order` | enum | `round_robin` | `round_robin`: each sample runs every packet once (A B C, A B C …). `sequential`: all samples of packet A, then B … |

### `thresholds`

Per metric (or `default`):

| Field | Type | Default | Meaning |
|---|---|---|---|
| `regression_pct` | float > 0 | `5.0` | Relative change in the worse direction that counts as regression |
| `regression_abs` | float ≥ 0 | `0` | Minimum absolute change (metric unit) that counts as regression. Above one step (1.5 for integer ns) to ignore a single step |
| `improvement_pct` | float > 0 \| null | `null` | If set, report `improvement` when better by at least this much |

A regression requires **both** `|Δ%| ≥ regression_pct` and `|Δ| ≥ regression_abs` in the worse
direction, plus the noise and CI conditions in BENCHMARK_METHODOLOGY § 4.

### `noise`

| Field | Type | Default | Meaning |
|---|---|---|---|
| `max_cv_pct` | float > 0 | `5.0` | If either side's CV exceeds this (or the values differ but average to 0), the metric is `inconclusive` |
| `min_samples` | int ≥ 2 | `5` | Fewer measured samples → `inconclusive` |

### `safety`

| Field | Type | Default | Meaning |
|---|---|---|---|
| `allow_live_interface` | bool | `false` | Must be true **and** `--allow-live-interface` passed to touch a pre-existing interface (lab/hardware only) |

## 3. Normalization

1. Apply CLI overrides (`--samples`, `--warmup`, `--repeat`, `--cpu`).
2. Fill defaults.
3. Resolve paths against the scenario file's directory. Check existence.
4. Build packet bytes. Compute `sha256` per packet.
5. Compute `program.object_sha256`.
6. Produce the normalized scenario (stored in the result) and the two hashes
   ([RESULT_SCHEMA.md § Hashes](RESULT_SCHEMA.md#hashes)).

Details of the normalized scenario:
- Paths (`program.object`, `packets[].file`) stay **as written** (relative to the scenario file),
  so `config_sha256` does not depend on where the files are checked out. `netbench ab --a/--b`
  replaces `program.object` with the path given, relative to the working directory (CLI_SPEC § 3.8). The resolved paths are
  used to run, never stored here.
- Template packets get their `size` and every `fields` default. File packets get `size` = the
  file's length and empty `fields`.
- `metrics` defaults to the backend's measured, non-derived, non-informational metrics
  (`bpf_test_run`: `prog_ns_per_packet`).
- `thresholds` always has a `default` entry; a missing one is filled with the defaults.
- If `run.samples` is below `noise.min_samples`, loading succeeds with a warning.
- `run.loads`, when not set by the scenario or `--loads`, becomes `min(5, run.samples)` (ADR-0011).

## 4. Validation errors

All errors are collected and printed with `<field.path>: <problem>` and an optional `hint:`
line, sorted by path, one per path. Exit code 2. Never execute anything when validation fails.

Two passes always both run, so one mistake never hides another: the models check structure,
types, ranges and unknown keys; then semantic checks look at the backend, metrics, threshold
keys, `template`/`file`, packet fields, referenced files (existence, ELF magic, frame length) and
duplicate packet names.

Before that, the file itself must be at most 1 MiB, UTF-8, valid YAML, a mapping, and free of
**duplicate keys** (plain YAML silently keeps the last one) and of **aliases** (`*name`): a few lines of
aliases can build a value of billions of entries, so write repeated values out. YAML tags that would
create Python objects (`!!python/...`) are refused by the safe loader. Problems with the file as a whole are
listed without a path, for example `YAML: line 5, column 18: mapping values are not allowed here`.

## 5. Lab mode (backend `lab_veth`, [ADR-0013](../adr/0013-lab-mode-pktgen-threaded-napi.md))

```yaml
schema_version: 1
name: lab-veth-xdp-drop
backend: lab_veth
program:
  object: ../bpf/build/xdp_drop.bpf.o
  name: xdp_drop
lab:
  topology: veth_pair          # NetBench creates ns "nb<id6>g" (generator) and "nb<id6>d" (DUT)
  xdp_mode: native             # native only (ADR-0013); generic is a validation error
  dut_cpus: [2]
  generator_cpus: [4]
  duration_s: 10               # traffic per sample
traffic:
  generator: pktgen            # pktgen only (ADR-0013)
  packet: { template: ipv4_udp, size: 64, fields: { dst_port: 9 } }
  rate_pps: 200000             # fixed offered load; null = as fast as the generator can
run:
  warmup_samples: 1
  samples: 10
metrics: [dut_napi_ns_per_packet, prog_run_ns_per_packet]   # prog_run_… needs --allow-sysctl
```

### `lab`

| Field | Type | Req | Default | Rules |
|---|---|---|---|---|
| `topology` | str | no | `veth_pair` | `veth_pair` only |
| `xdp_mode` | str | no | `native` | `native` only: veth has no NAPI in generic mode, so the DUT could not run on its own CPUs |
| `dut_cpus` | list[int] | yes | — | 1–64 CPUs, each once |
| `generator_cpus` | list[int] | yes | — | Exactly one CPU (pktgen sends from one), not in `dut_cpus` (FR-LAB-003) |
| `duration_s` | float | no | `10` | 1–600. `run.sample_timeout_s` must be at least 5 s longer |

### `traffic`

| Field | Type | Req | Default | Rules |
|---|---|---|---|---|
| `generator` | str | no | `pktgen` | `pktgen` only |
| `packet.template` | str | no | `ipv4_udp` | `ipv4_udp` only |
| `packet.size` | int | no | `64` | 60–1514, without FCS |
| `packet.fields` | map | no | `src_port: 12345`, `dst_port: 9` | These two only. The addresses are the lab's own veths |
| `rate_pps` | int or null | no | `null` | 1,000–10,000,000, or null for max rate. A run whose generator misses a fixed rate by more than 2 % fails |

- `run.repeat`, `run.cpu`, `--repeat` and `--cpu` are refused: `lab.duration_s` and the two CPU lists take their place.
- **What gates** depends on the rate: at a fixed rate the cost per packet, at max rate `dut_rx_pps`
  ([METRICS § 4](METRICS.md)). Default `metrics`: `dut_napi_ns_per_packet` or `dut_rx_pps`.
- `prog_run_ns_per_packet` is measured only when `metrics` names it. The run then turns on
  `kernel.bpf_stats_enabled`, which needs `--allow-sysctl`, and restores it (owner, 2026-12-19).
- The normalized scenario lists the traffic packet in `packets` as the one case, `default`. Its `sha256` is of a frame
  built from the template: pktgen's own frames differ from it in the MAC addresses and the payload (a sequence number
  and a time).

## 6. Built-in scenarios

NetBench ships a few scenarios together with the sample programs
([ADR-0009](../adr/0009-builtin-scenarios.md)). Wherever a command takes `SCENARIO`, it also
accepts `builtin:<name>`:

```
netbench validate builtin:micro-xdp-pass
netbench run builtin:micro-xdp-pass --dry-run
sudo netbench run builtin:micro-xdp-pass
```

1. **Source and layout.** Built-in scenarios are the files in `scenarios/`. The wheel mirrors the
   repository layout, so relative `program.object` paths resolve the same way (FR-CFG-005):

   | Repository | Wheel |
   |---|---|
   | `scenarios/<name>.yaml` | `netbench_ci/_builtin/scenarios/<name>.yaml` |
   | `bpf/build/<prog>.bpf.o` | `netbench_ci/_builtin/bpf/build/<prog>.bpf.o` |

   Built-in files are ordinary v1 scenarios. There is no special syntax inside them. The build
   adds them to every wheel and fails if an object is missing, not ELF, or older than its sources
   (`hatch_build.py`). The sdist carries the objects too, so a wheel built from it, or an install
   from it, needs no clang.
2. **Names.** The part after `builtin:` must match `^[a-z0-9][a-z0-9-]{0,63}$`. Check the pattern
   before building any path, so a name like `../x` never reaches the filesystem. A malformed or
   unknown name → exit 2, and the message lists the available names. It is an invalid scenario
   like any other, so `validate --json` reports it. The checks run in this order: the pattern,
   the data directory (item 3), the byte order (item 4), then whether the name exists. A
   malformed name is exit 2 even where built-ins cannot be used.
3. **Location.** Resolve the directory with `importlib.resources.files("netbench_ci") / "_builtin"`.
   A package that runs from a source checkout (`src/netbench_ci` next to `pyproject.toml` and
   `scenarios/`) has none: an editable install imports from `src/`, and the copy hatchling makes
   in `site-packages` is never used (T4.7). There the checkout's root is used instead, since it has
   the same layout; run `make -C bpf` first. If neither is a real directory on disk → exit 3 with
   the hint: in a source checkout, run `make -C bpf` and use `scenarios/<name>.yaml`. The resolver
   takes a `root` parameter so tests can point it at a fixture tree.
4. **Byte order.** The packaged objects are little-endian (`bpfel`, ADR-0008). On a big-endian host
   (`sys.byteorder == "big"`) → exit 3 with a hint to build the samples from source.
5. **Recording.** In the result, `scenario.file` is `builtin:<name>` and `program.object_path` is
   relative to the `_builtin/` directory (for example `bpf/build/xdp_pass.bpf.o`). The install
   path, which can contain a user name, never appears. `tool.version` and
   `program.object_sha256` identify exactly what ran.
6. **Everything else is unchanged.** Validation, normalization, hashes, CLI overrides and safety
   rules apply exactly as for a scenario file.
7. **CPUs.** The micro files do not set `run.cpu`: a CPU number may not exist on every
   host. Pass `--cpu N` for stable numbers ([METHODOLOGY § 2](../engineering/BENCHMARK_METHODOLOGY.md#2-sources-of-noise-and-how-netbench-handles-them)).

   Lab scenarios must name theirs: `generator_cpus: [1]`, `dut_cpus: [2]`, so they need CPUs 1 and 2, and
   CPU 0 is left to the system (owner, 2026-12-19). For other CPUs, copy the file and change the two lists.

The built-in scenarios are `micro-xdp-pass`, `micro-xdp-drop` and `micro-xdp-parse-drop` (the
§ 1 example without `run.cpu`), and for lab mode (§ 5):

| Name | Traffic | Gates on | Needs |
|---|---|---|---|
| `lab-xdp-drop` | 200 kpps | `dut_napi_ns_per_packet` | — |
| `lab-xdp-parse-drop` | 200 kpps | `dut_napi_ns_per_packet`, `prog_run_ns_per_packet` | `--allow-sysctl` |
| `lab-xdp-parse-drop-max` | max rate | `dut_rx_pps` | — |

In a source checkout, `builtin:<name>` works after `make -C bpf`,
as do the files themselves: `netbench validate scenarios/micro-xdp-pass.yaml`.
