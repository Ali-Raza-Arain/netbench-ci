# Product Requirements Document — NetBench CI

| Field | Value |
|---|---|
| Product | NetBench CI |
| Package / CLI / import | `netbench-ci` / `netbench` / `netbench_ci` |
| Owner | Ali Raza Arain |
| Status | Draft v1 (2026-10-30) |
| Current release | 0.1.0 (foundation only) |
| Target release | 0.2.0 public beta = milestones M0–M4 |

## 1. Summary

NetBench CI is a command-line tool that turns XDP/eBPF performance measurement into a
**repeatable regression test**. It runs a defined scenario, records the environment and method
alongside the numbers, stores a versioned JSON result, compares it with a baseline using explicit
thresholds and noise checks, and returns a verdict that CI can act on.

NetBench CI does not compete with traffic generators or XDP tools. It **orchestrates** them and
adds what they lack: a reproducible workflow, machine-readable baselines, environment metadata
and CI-grade verdicts.

## 2. Problem

- A throughput or latency number without context (kernel, CPU, governor, NIC, driver, JIT,
  tool version, packet mix) cannot tell you whether a code change caused a regression.
- Performance checks in XDP projects are usually ad-hoc scripts run by hand on one person's
  machine. They are rarely repeated the same way, rarely stored, and almost never gate a merge.
- Benchmark noise is high. Teams either ignore regressions or chase false alarms because nothing
  quantifies the noise.
- Existing tools cover parts of the problem: generating traffic, running XDP programs, capturing
  packets. None of them provides "run → record → compare → verdict" as one workflow.

## 3. Target users

**Primary**
- XDP/eBPF developers who change datapath programs and want to know if they got slower.
- Linux networking and kernel engineers who check performance across kernel versions.
- Maintainers of open-source projects with XDP components (load balancers, firewalls, DDoS
  filters, CNI datapaths).

**Secondary**
- Performance engineers who run labs.
- Platform/CI engineers who own self-hosted Linux runners.

### Personas

- **Sara, XDP developer.** Changes a parser in an XDP firewall. Wants a one-command answer:
  "did ns/packet change beyond noise?" before opening a pull request.
- **Omar, maintainer.** Wants pull requests that touch `bpf/` to automatically get a benchmark
  comment, and merges blocked on real regressions only.
- **Lena, kernel engineer.** Upgrades the fleet kernel from 6.8 to 6.12 and wants to compare the
  same XDP program across both kernels with the differences called out.

## 4. User stories

| ID | As a… | I want… | So that… |
|---|---|---|---|
| US-01 | developer | to check my machine with `netbench doctor` | I know what is missing before running anything |
| US-02 | developer | to describe a benchmark in a YAML scenario | the same test can be repeated by anyone |
| US-03 | developer | to see exactly what a run will do (`--dry-run`) | nothing surprising happens to my host |
| US-04 | developer | to micro-benchmark my XDP program without a NIC | I get fast, low-noise feedback |
| US-05 | developer | warm-up and repeated samples with dispersion stats | I can judge noise |
| US-06 | maintainer | results saved as versioned JSON with environment metadata | results stay comparable and auditable |
| US-07 | maintainer | to save a result as a named baseline | future runs have a reference |
| US-08 | reviewer | a comparison with deltas, thresholds and a verdict | I can tell real regressions from noise |
| US-09 | CI owner | stable exit codes and a Markdown summary | the pipeline can fail on regressions and explain why |
| US-10 | kernel engineer | to compare across kernels with mismatches surfaced | I can do intentional cross-environment comparisons |
| US-11 | contributor | a documented adapter interface | I can add a backend without touching core logic |
| US-12 | operator | guaranteed cleanup on failure or Ctrl-C | no stray BPF pins, namespaces or veths are left behind |

## 5. Goals

1. Make XDP performance experiments **repeatable**: same scenario, same procedure, recorded context.
2. Make comparisons **trustworthy**: compatibility checks, noise gating, explicit thresholds.
3. Make results **portable**: versioned JSON with a published JSON Schema.
4. Make automation **predictable**: documented exit codes and CI summaries.
5. Be **safe by default**: read-only diagnostics, isolated labs, explicit opt-in for anything else.
6. Be **extensible**: backends are adapters, so the core never parses tool output.

## 6. Non-goals (for 0.x)

- Building a packet generator, or replacing TRex, xdp-tools, MoonGen or kernel selftests.
- Universal comparability across arbitrary hardware.
- Automatic host tuning (governors, IRQ affinity, isolcpus, offloads). NetBench **detects and
  reports** these but never changes them automatically.
- Running untrusted pull-request BPF code with privileges on shared hosts.
- Hosted dashboard, SaaS, telemetry or a database.
- Distributed multi-host benchmark scheduling.
- Latency percentiles from backends that cannot measure them correctly.

## 7. Product scope: three benchmark modes

| Mode | Backend | What it measures | Needs | Noise | Milestone |
|---|---|---|---|---|---|
| **Micro** | `bpf_test_run` (kernel `BPF_PROG_TEST_RUN` via `bpftool prog run`) | Per-packet execution cost of an XDP program on synthetic packets (ns/packet) | root/CAP_BPF, bpftool, bpffs. **No NIC, no interface attach.** | Low | M2 (MVP) |
| **Lab** | veth + network namespaces, traffic via pktgen ([ADR-0013](adr/0013-lab-mode-pktgen-threaded-napi.md)), counters from `ip -j -s link`, the NAPI thread and bpf stats | Packets/s, drops, DUT CPU per packet, per-program runtime under real packet flow | root, iproute2, pktgen module | Medium | M5 |
| **Hardware** | physical NIC, external generator (for example TRex) | Line-rate throughput, NIC drops, IRQ/queue behavior | dedicated lab, `--allow-live-interface` | Highest | post-beta |

The MVP ships **Micro** mode end to end. It is the fastest route to something useful and safe:
it does not touch any interface and can run on an ordinary VM.

## 8. Key user flows

### 8.1 Local development (Sara)
```bash
netbench doctor
netbench validate scenarios/micro-xdp-parse-drop.yaml
sudo netbench run scenarios/micro-xdp-parse-drop.yaml --dry-run
sudo netbench run scenarios/micro-xdp-parse-drop.yaml --label git_sha=$(git rev-parse --short HEAD)
netbench baseline save .netbench/results/<file>.json --name main
# ...edit the XDP program, rebuild...
sudo netbench run scenarios/micro-xdp-parse-drop.yaml --output .netbench/results/current.json
netbench compare --baseline main --current .netbench/results/current.json
```

### 8.2 CI pull request gate (Omar)
On a trusted, dedicated runner: build the program at the base commit and at the head commit, run
both (interleaved A/B when available, otherwise a stored baseline), run `netbench compare`, post
`netbench report --format markdown` to the job summary, and fail the job on exit code 1. See
[engineering/CI_INTEGRATION.md](engineering/CI_INTEGRATION.md).

### 8.3 Kernel comparison (Lena)
Run the same scenario on kernel A and kernel B, then:
```bash
netbench compare --baseline kernelA.json --current kernelB.json --allow-mismatch kernel.release
```
The kernel mismatch is still shown in the report, marked as allowed.

## 9. MVP definition (release 0.2.0)

Must ship:
- Structured `doctor` with per-backend requirement checks and JSON output.
- Scenario YAML v1 with strict validation and a `validate` command.
- `bpf_test_run` adapter, sample XDP programs and built-in packet templates.
- `run` with dry-run plan, warm-up, samples, CPU pinning, timeouts, LIFO cleanup and signal
  handling.
- Result JSON v1 with environment metadata and a JSON Schema export.
- Baseline save/list/show, `compare` with compatibility, thresholds and noise gating.
- `report` in text and Markdown. Stable exit codes.
- Unit tests without root. A privileged smoke test that is opt-in.
- Docs that match behavior.

Out of MVP: lab mode, hardware mode, HTML reports, history/trending, latency percentiles.

## 10. Success criteria

| ID | Criterion | How it is verified |
|---|---|---|
| SC-1 | A new user installs and runs `netbench doctor` without root in under 2 minutes | Fresh-VM walkthrough |
| SC-2 | The built-in micro scenario runs end to end on Ubuntu 24.04 (VM) | Privileged smoke test |
| SC-3 | On a quiet host, the same scenario run twice gives median `prog_ns_per_packet` within the documented noise band (target CV ≤ 3%) | Repeatability test in [BENCHMARK_METHODOLOGY.md](engineering/BENCHMARK_METHODOLOGY.md) |
| SC-4 | An injected slowdown (sample program with extra work) is detected as `regression`. Identical programs are `pass` or `inconclusive`, never `regression` | Fixture and privileged tests |
| SC-5 | Fixture suite covers every verdict and every exit code deterministically | Unit tests |
| SC-6 | Ctrl-C at any phase leaves no NetBench-owned pins, namespaces or veths | Privileged interruption test |
| SC-7 | Unit test suite runs on GitHub-hosted runners without privileges | Project CI |

## 11. Constraints and assumptions

- Linux only. Python ≥ 3.11. x86_64 first; aarch64 is best-effort until tested.
- Minimum kernel target: 5.15 LTS (CAP_BPF exists since 5.8). Only tested kernels are claimed.
- Privileged operations need root. The capabilities are `CAP_BPF` + `CAP_NET_ADMIN` + `CAP_PERFMON`, but a non-root user also
  needs write access to bpffs, which is mode 700 by default.
- XDP programs under test are user-provided BPF ELF objects (`.o`). NetBench builds only its own
  sample programs.
- Tool output formats (bpftool, xdp-tools) can change between versions. Parsers must be
  version-aware and tested against captured real output.

## 12. UX principles

1. Show the plan before acting. Never surprise the user.
2. Every error says what failed, why, and what to do next.
3. Distinguish `pass`, `regression`, `improvement`, `inconclusive`, `unsupported`, `error`.
4. Every number has a unit, a method and a sample count.
5. Machine output (`--json`) is never mixed with human text on stdout.
6. Defaults are safe. Riskier behavior is opt-in, with a flag name that makes the risk obvious.

## 13. Competitive landscape

| Tool | What it does well | Gap NetBench fills |
|---|---|---|
| xdp-tools (`xdp-bench`, `xdp-trafficgen`, `xdp-loader`) | Run reference XDP programs, generate traffic, load programs | No baselines, no environment capture, no regression verdict |
| TRex | High-rate, realistic traffic generation | Heavy lab setup. Not a regression workflow |
| xdpcap | Capturing packets at XDP hook points | Observability, not performance regression |
| kernel `selftests/bpf` and its `bench` tool | Kernel-developer micro-benchmarks | Tied to the kernel tree. Not a user CI workflow |
| pktgen, MoonGen | Packet generation | Generation only |

Differentiation: one reproducible workflow (scenario → run → result → baseline → verdict),
machine-readable baselines with environment metadata, noise-aware statistics, and CI-native
output.

## 14. Release criteria (any release claiming benchmark support)

- A supported environment is documented **and tested**.
- A complete end-to-end example with a sample result.
- Result schema published, with fixtures.
- Methodology and known limitations documented.
- Tests for parsing, aggregation, comparison and exit codes.
- Cleanup verified on success, failure and interruption.
- README and PyPI description match behavior. No secrets or private lab details in the repo.

## 15. Open questions

Resolved by the owner on 2026-10-30:
1. First backend: `bpf_test_run` ([ADR-0003](adr/0003-first-backend-bpf-test-run.md)).
2. `compare` exits 5 on inconclusive by default; `--allow-inconclusive` maps it to 0
   ([CLI_SPEC § Exit codes](design/CLI_SPEC.md#exit-codes)).
3. Prebuilt sample BPF objects ship in the wheel ([ADR-0008](adr/0008-bpf-sample-programs-packaging-license.md)).
4. BPF C sources under `bpf/` are dual-licensed `GPL-2.0-only OR BSD-2-Clause` (ADR-0008).

Still open:
5. When to add interleaved A/B mode (`netbench ab`): M4 or post-beta?
