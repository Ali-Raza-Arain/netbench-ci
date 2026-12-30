# NetBench CI

[![CI](https://github.com/Ali-Raza-Arain/netbench-ci/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/Ali-Raza-Arain/netbench-ci/actions/workflows/ci.yml)
[![PyPI](https://img.shields.io/pypi/v/netbench-ci)](https://pypi.org/project/netbench-ci/)
[![Python](https://img.shields.io/pypi/pyversions/netbench-ci)](https://pypi.org/project/netbench-ci/)
[![License](https://img.shields.io/github/license/Ali-Raza-Arain/netbench-ci)](https://github.com/Ali-Raza-Arain/netbench-ci/blob/main/LICENSE)

**Reproducible XDP/eBPF performance regression testing for Linux.**

Find out in the pull request, not in production, that a change made your XDP program slower.

NetBench CI runs repeatable benchmarks of XDP programs, records how and where each run happened,
compares a result with a baseline using explicit thresholds and noise checks, and returns
CI-friendly output: canonical JSON and documented exit codes. It is an orchestrator: it measures
through the kernel's `BPF_PROG_TEST_RUN` (driven by `bpftool`) or, in lab mode, the kernel's pktgen, and has no packet
generator of its own.

![A scenario goes into netbench run, which writes a result; netbench compare checks it against a baseline saved from an earlier result and exits 0 for pass or improvement, 1 for a regression, 5 for inconclusive](https://raw.githubusercontent.com/Ali-Raza-Arain/netbench-ci/main/docs/architecture/readme-flow.png)

## What a verdict looks like

One packet type got 20 % slower. This is the table, the reasons and the verdict from `netbench report --format markdown`, for a
test case [in the repository](https://github.com/Ali-Raza-Arain/netbench-ci/tree/main/tests/fixtures/results/pairs/regression).
The `metric` column is left out here: it is `prog_ns_per_packet` in every row.

| case | baseline | current | Δ | Δ% | 95% CI | threshold | verdict |
| --- | --- | --- | --- | --- | --- | --- | --- |
| udp-64 | 100 ns | 120 ns | +20 ns | +20.0% | [+18.8%, +21.0%] | 5% & 1 ns | REGRESSION |
| udp-1500 | 100 ns | 100 ns | 0 ns | 0.0% | [-1.0%, +1.0%] | 5% & 1 ns | pass |
| udp-other-port | 100 ns | 100 ns | 0 ns | 0.0% | [-1.0%, +1.0%] | 5% & 1 ns | pass |

- udp-64 prog\_ns\_per\_packet\: worse by 20\% \(≥ 5\%\) and 20 ns \(≥ 1 ns\)\; CI excludes 0
- udp-1500 prog\_ns\_per\_packet\: no change
- udp-other-port prog\_ns\_per\_packet\: no change

**Overall REGRESSION → exit 1**

The [full report](https://github.com/Ali-Raza-Arain/netbench-ci/blob/main/tests/fixtures/results/pairs/regression/report.md) also has the noise limits, the samples and the
warnings (these small test files hold one program load each; a real run takes five). It is made to be posted as a pull-request
comment. `netbench compare` prints the same verdict as text, or as JSON with `--json` ([result format](https://github.com/Ali-Raza-Arain/netbench-ci/blob/main/docs/design/RESULT_SCHEMA.md)).

## Status

**0.3.1, public beta.** `run`, `baseline`, `compare`, `ab` and `report`, measured with the kernel's `BPF_PROG_TEST_RUN`
or, in [lab mode](https://github.com/Ali-Raza-Arain/netbench-ci#lab-mode-real-packet-flow), with real packet flow over a veth pair. Tested on Ubuntu 22.04 (kernel 5.15)
and 24.04 (kernels 6.8 and 7.0), in VMs, on GitHub-hosted runners and on one bare-metal laptop; lab mode in VMs only. The
method validation (A/A and sensitivity runs) passed on each ([compatibility](https://github.com/Ali-Raza-Arain/netbench-ci/blob/main/docs/engineering/COMPATIBILITY.md)). Other
setups are untested. Versions up to 0.2.1 do not work on Ubuntu 22.04.

## Requirements

- Linux on x86_64, Python 3.11 or newer. The sample programs in the package are little-endian BPF objects: on a
  big-endian host the built-in scenarios exit 3, so build your own objects there
- `bpftool`, and bpffs mounted at `/sys/fs/bpf` (the usual default). On Ubuntu:
  `sudo apt install linux-tools-common "linux-tools-$(uname -r)"`
- Root for `run` and `ab` (they load a BPF program) and for `cleanup --stale`. Everything else, `--dry-run` included, runs
  as a normal user
- To build your own programs: `clang` and the libbpf headers (`sudo apt install clang libbpf-dev`)

`netbench doctor --backend bpf_test_run` checks all of this and says how to fix what is missing.
It is read-only, never needs root, and exits 3 when a required check fails (without root, the
privileges check fails: that is expected).

## Install

```bash
python3 -m venv .venv
.venv/bin/python -m pip install netbench-ci
source .venv/bin/activate
```

The package includes the built-in scenarios and the compiled sample programs. `sudo` does not see the virtualenv's
`PATH`, so the commands below call `sudo .venv/bin/netbench`. Prefer a disposable VM for anything run with `sudo`.

## Quickstart

```bash
# 1. Check the scenario and see what a run would do. Read-only, no root.
netbench validate builtin:micro-xdp-parse-drop
netbench run builtin:micro-xdp-parse-drop --cpu 1 --dry-run

# 2. Measure, and keep the result as the baseline "main".
sudo .venv/bin/netbench run builtin:micro-xdp-parse-drop --cpu 1 --output base.json
netbench baseline save base.json --name main

# 3. Later (after a change): measure again and compare. The exit code is the verdict.
sudo .venv/bin/netbench run builtin:micro-xdp-parse-drop --cpu 1 --output current.json
netbench compare --baseline main --current current.json

# 4. Or compare two builds of a program in one session (A/B, interleaved A B B A).
#    The package's "slow" sample does extra work, so this should report a regression (exit 1).
#    On a noisy VM it can say inconclusive (exit 5): see "Reading the verdict" below.
B=$(python -c 'import netbench_ci as n; print(n.__path__[0])')/_builtin/bpf/build
sudo .venv/bin/netbench ab builtin:micro-xdp-parse-drop \
    --a "$B/xdp_parse_drop.bpf.o" --b "$B/xdp_parse_drop_slow.bpf.o" \
    --cpu 1 --pairs 10 --output cmp.json

# 5. Render any result, baseline or comparison: text, Markdown or CSV.
netbench report cmp.json --format markdown
```

What a run does to the host, and nothing else: for each of its loads (`--loads`, default 5) it creates
`/sys/fs/bpf/netbench-<id>` (mode 0700), loads the object there with `bpftool prog loadall`, runs each
packet with `bpftool prog run`, and removes the directory again, also on errors, Ctrl-C and SIGTERM. `--dry-run` prints exactly this plan.
`sudo .venv/bin/netbench cleanup --stale` lists what a crashed run left behind; with `--yes` it removes it. Without root it
cannot see everything and exits 3.

Under `sudo`, the files NetBench writes in your own directories are given back to you.
Results go to `.netbench/` unless `--output` says otherwise; `--workdir DIR` moves that directory.

Built-in scenarios: `micro-xdp-pass`, `micro-xdp-drop`, `micro-xdp-parse-drop`. They do not pin
a CPU, so pass `--cpu N` yourself. Lab mode has its own, below.

## Benchmark your own program

A scenario is a small YAML file ([format](https://github.com/Ali-Raza-Arain/netbench-ci/blob/main/docs/design/SCENARIO_SPEC.md)). Paths are relative to it.

```yaml
schema_version: 1
name: my-filter
backend: bpf_test_run
program:
  object: build/my_filter.bpf.o
  name: my_filter            # the XDP function (program) name in the object
packets:
  - name: udp-64
    template: ipv4_udp       # also ipv6_udp, ipv4_tcp, ipv6_tcp, or file: raw-frame.bin
    size: 64
    fields: { dst_port: 9 }
    expect_action: XDP_DROP  # optional: a different return code fails the run (exit 4)
```

```bash
netbench validate my-filter.yaml
sudo .venv/bin/netbench run my-filter.yaml --cpu 1
```

## Lab mode: real packet flow

`BPF_PROG_TEST_RUN` measures the program alone. Lab mode (backend `lab_veth`) runs it where packets arrive: the kernel's
pktgen sends from one network namespace over a veth pair to the program in another, each on its own CPU
([diagram](https://github.com/Ali-Raza-Arain/netbench-ci/blob/main/docs/architecture/lab-mode-topology.png)).

```bash
netbench doctor --backend lab_veth                       # read-only: is this host ready?
netbench run builtin:lab-xdp-drop --dry-run              # the plan: everything it would create
sudo .venv/bin/netbench run builtin:lab-xdp-drop
sudo .venv/bin/netbench run builtin:lab-xdp-parse-drop --allow-sysctl
```

| Built-in | Traffic | Judged on |
|---|---|---|
| `lab-xdp-drop` | 200,000 packets/s | CPU time of the whole receive path per packet (`dut_napi_ns_per_packet`) |
| `lab-xdp-parse-drop` | 200,000 packets/s | the same, and the program alone (`prog_run_ns_per_packet`) |
| `lab-xdp-parse-drop-max` | as fast as pktgen can send | packets received per second (`dut_rx_pps`) |

- **Use a disposable VM or a dedicated host.** A run loads the `pktgen` module and creates two namespaces and a veth pair;
  with `--allow-sysctl` it also turns `kernel.bpf_stats_enabled` on, and asks you to confirm first (without a terminal, as in
  CI, pass `--yes`). It undoes all of it after each load. It never
  touches your own interfaces.
- The built-ins send from CPU 1 and run the program on CPU 2, so they need at least 3 CPUs. For other CPUs, copy the file and change
  `lab.generator_cpus` and `lab.dut_cpus`; `--cpu` is not for lab mode.
- **The program is a small part of the receive path.** In our test VM the receive path took about 950 ns per packet and the
  sample program 23 ns of it, so a program twice as slow moves the first number by only a few percent. To judge a change in your program, use
  `prog_run_ns_per_packet`.
- `run`, `baseline`, `compare`, `ab` and `report` work as above. Your own lab scenario:
  [scenario format § 5](https://github.com/Ali-Raza-Arain/netbench-ci/blob/main/docs/design/SCENARIO_SPEC.md).

## Exit codes

| Code | Meaning |
|---:|---|
| 0 | Success. `compare`/`ab`: pass or improvement |
| 1 | Regression in at least one gating metric |
| 2 | Invalid input: arguments, scenario or result file |
| 3 | Environment: missing tool, privilege, opt-in, or a failed `doctor` check |
| 4 | Backend failure, or a functional check (`expect_action`) failed |
| 5 | Inconclusive: too noisy, too few samples, or an incompatible baseline |
| 6 | Cleanup failed: resources may remain (the hint says which) |
| 70 | Bug in NetBench: a crash log path is printed, please report it |
| 130 | Interrupted (Ctrl-C or SIGTERM); cleanup still ran |

`compare --allow-inconclusive` turns 5 into 0 with a warning. Full details: [CLI spec](https://github.com/Ali-Raza-Arain/netbench-ci/blob/main/docs/design/CLI_SPEC.md).

## Reading the verdict

Each metric is judged by its median and by the 95 % bootstrap confidence interval of the change. Each fresh load of a program
has its own steady speed, so the interval resamples the loads, not only the samples.

- **Regression:** the median got worse by at least the threshold (default 5 %), and the whole interval is on the worse side
  of zero.
- **Inconclusive:** the change is above the threshold, but the interval cannot separate it from noise. Also when a side is too
  noisy: CV above 5 %, unless its standard deviation is within the metric's resolution (1 ns for `prog_ns_per_packet`).
- **Clear despite noise:** a too-noisy side still gets `regression` or `improvement` when the whole interval lies past the
  threshold, since the interval already holds the noise.

Programs that take only a few nanoseconds per packet are hard to measure in a VM: values are whole
nanoseconds and the VM adds spikes, so two runs of the same program are often inconclusive. To get
firm verdicts: pin with `--cpu N`, prefer `ab` (both builds measured in one session), and use a
quiet, dedicated host. How verdicts are decided: [benchmark methodology](https://github.com/Ali-Raza-Arain/netbench-ci/blob/main/docs/engineering/BENCHMARK_METHODOLOGY.md),
or the same rules [as a flowchart](https://github.com/Ali-Raza-Arain/netbench-ci/blob/main/docs/architecture/compare-verdict-flow.png).

## Safety

- Read-only commands (`doctor`, `validate`, `run --dry-run`, `compare`, `report`, `schema`) never
  change the host. NetBench never calls `sudo` itself.
- Treat `sudo netbench` as root: it writes where its options point and loads the program it is given.
- Never benchmark BPF code from untrusted pull requests on a persistent self-hosted runner.
  See [SECURITY.md](https://github.com/Ali-Raza-Arain/netbench-ci/blob/main/SECURITY.md) and the [security model](https://github.com/Ali-Raza-Arain/netbench-ci/blob/main/docs/security/SECURITY_MODEL.md).
- What a run creates, and how it is removed after an error or Ctrl-C: [cleanup diagram](https://github.com/Ali-Raza-Arain/netbench-ci/blob/main/docs/architecture/safety-cleanup-lifecycle.png).

## Not yet, and known limits

- Lab mode measures a veth pair, not a network card: native XDP, one IPv4 UDP flow.
- Only the setups under [Status](https://github.com/Ali-Raza-Arain/netbench-ci#status) are tested; others may work, but nobody has checked ([compatibility](https://github.com/Ali-Raza-Arain/netbench-ci/blob/main/docs/engineering/COMPATIBILITY.md)).
- Small changes to very short programs are hard to see. In our VM, micro mode found +2 ns on a 5 ns program every time, and
  +1 ns never. Lab mode found +19 ns on a 23 ns program every time, and +2.6 ns in 3 of 6 comparisons
  ([smallest slowdown found](https://github.com/Ali-Raza-Arain/netbench-ci/blob/main/docs/engineering/COMPATIBILITY.md#smallest-slowdown-found)).
- The pull-request workflow in [CI integration](https://github.com/Ali-Raza-Arain/netbench-ci/blob/main/docs/engineering/CI_INTEGRATION.md)
  ([diagram](https://github.com/Ali-Raza-Arain/netbench-ci/blob/main/docs/architecture/ci-integration-flow.png)) has run once, on a VM-backed self-hosted runner.

## Documentation

- [How it works, in one diagram](https://github.com/Ali-Raza-Arain/netbench-ci/blob/main/docs/architecture/netbench-overview.png)
- [Project docs index](https://github.com/Ali-Raza-Arain/netbench-ci/blob/main/docs/README.md) · [Features and status](https://github.com/Ali-Raza-Arain/netbench-ci/blob/main/docs/FEATURES.md) · [Roadmap](https://github.com/Ali-Raza-Arain/netbench-ci/blob/main/docs/ROADMAP.md)
- [CLI](https://github.com/Ali-Raza-Arain/netbench-ci/blob/main/docs/design/CLI_SPEC.md) · [Scenario format](https://github.com/Ali-Raza-Arain/netbench-ci/blob/main/docs/design/SCENARIO_SPEC.md) · [Result format](https://github.com/Ali-Raza-Arain/netbench-ci/blob/main/docs/design/RESULT_SCHEMA.md)
- [Changelog](https://github.com/Ali-Raza-Arain/netbench-ci/blob/main/CHANGELOG.md)

## Community

- **Questions, ideas, results to share:** [Discussions](https://github.com/Ali-Raza-Arain/netbench-ci/discussions). Please ask there first.
- **Bugs and feature requests:** [Issues](https://github.com/Ali-Raza-Arain/netbench-ci/issues/new/choose), through the forms. For a bug, the output of
  `netbench doctor` helps the most.
- **Security problems:** report them privately ([how](https://github.com/Ali-Raza-Arain/netbench-ci/blob/main/SECURITY.md)), never in a public issue.
- **Contributing:** see [CONTRIBUTING.md](https://github.com/Ali-Raza-Arain/netbench-ci/blob/main/CONTRIBUTING.md). Everyone taking part follows the
  [code of conduct](https://github.com/Ali-Raza-Arain/netbench-ci/blob/main/CODE_OF_CONDUCT.md).

## Development

```bash
git clone https://github.com/Ali-Raza-Arain/netbench-ci && cd netbench-ci
python3 -m venv .venv && source .venv/bin/activate
python -m pip install -e '.[dev]'
make -C bpf                   # the sample programs, into bpf/build/ (clang, libbpf-dev)
make lint type test build     # what CI runs; tests need no root
```

## License

[Apache License 2.0](https://github.com/Ali-Raza-Arain/netbench-ci/blob/main/LICENSE), except the sample XDP programs in `bpf/`, which are dual-licensed
`GPL-2.0-only OR BSD-2-Clause` so they can use GPL-only kernel helpers (see
[bpf/LICENSE](https://github.com/Ali-Raza-Arain/netbench-ci/blob/main/bpf/LICENSE)). Your own programs under test keep their own licenses.
