# Metric Catalog

Status: Draft v1. Adapters may only emit metrics listed here. Adding a metric means adding a row
here and a parser test.

## 1. Rules

- Names: `snake_case`, unit-free but unambiguous (`prog_ns_per_packet`, not `latency`).
- Every metric declares: `unit`, `direction`, `derived`, `method`, backends.
- **Primary** metric: `derived: false` and direction not `informational`. Only primary metrics
  gate CI (FR-CMP-009).
- **Derived** metrics are computed per sample from primary metrics and shown for convenience.
  They never gate, to avoid double counting.
- Never combine values with different units or methods.

## 2. Unit vocabulary

| Unit | Meaning |
|---|---|
| `ns`, `us`, `ms`, `s` | time |
| `pps`, `Mpps` | packets per second |
| `bps`, `Gbps` | bits per second |
| `percent` | 0–100 (CPU share; 100 = one full CPU unless stated per-core) |
| `count` | dimensionless count over the window |
| `per_s` | events per second |
| `bytes` | size |
| `action` | XDP action name (functional, informational) |

## 3. Micro mode — backend `bpf_test_run`

| Metric | Unit | Direction | Derived | Method |
|---|---|---|---|---|
| `prog_ns_per_packet` | ns | lower_is_better | no | `duration` from `BPF_PROG_TEST_RUN` via `bpftool -j prog run … repeat N`: kernel-measured time over N iterations divided by N, **truncated to an integer ns** by the kernel. Resolution 1 ns: recorded as `resolution: 1.0` and used by `compare`'s noise rule |
| `prog_mpps_single_core` | Mpps | higher_is_better | yes | `1000 / prog_ns_per_packet` per sample |
| `xdp_action` | action | informational | no | `retval` mapped to the XDP action name. Used for `expect_action` checks |

Caveats (also in BENCHMARK_METHODOLOGY):
- Synthetic input: the same packet repeated, so caches and branch predictors are warm. Numbers
  are optimistic compared with real traffic.
- Excludes the driver, DMA, NIC, IRQ and NAPI costs. This is **program cost**, not throughput.
- Integer-ns resolution. For programs under ~20 ns, quantization is 5% or more. Use
  `regression_abs` above 1 ns, such as 1.5, if one step should not count, and do not over-interpret sub-ns differences.
- Programs that rewrite packets may see their own output on later iterations. Verify behavior
  for such programs and document it in the scenario description.

## 4. Lab mode — backend `lab_veth` (M5, draft per [ADR-0013](../adr/0013-lab-mode-pktgen-threaded-napi.md))

Measured per sample as deltas over the window: counters are read right before pktgen starts and right after it
returns. Interface counters of the namespaced veths come from `ip -n <ns> -j -s link show` (the host's
`/sys/class/net` shows only the host namespace). The DUT veth runs with threaded NAPI, its kthread pinned to
`dut_cpus` (ADR-0013). The window is the time from the end of the first read to the start of the second, so reading
the counters is not in it (`lab/counters.py`, T5.2).

| Metric | Unit | Direction | Derived | Method |
|---|---|---|---|---|
| `dut_rx_pps` | pps | higher_is_better (max rate) / informational (fixed rate) | no | Δ`rx_packets` of the DUT veth ÷ window. XDP_DROP still counts here, not in `rx_dropped` |
| `dut_napi_ns_per_packet` | ns | lower_is_better (fixed rate) / informational (max rate) | no | Δ runtime of the DUT veth's NAPI kthread (`/proc/<pid>/schedstat`, first field) ÷ Δ`rx_packets` |
| `prog_run_ns_per_packet` | ns | lower_is_better (fixed rate) / informational (max rate) | no | Δ`run_time_ns` ÷ Δ`run_cnt` from bpf stats (`bpftool -j prog show`). Needs bpf stats enabled (`--allow-sysctl`). Otherwise `unavailable`: bpftool keeps printing old totals with stats off, so the sysctl is checked on every read. `invalid` if the attached program's ID changed |
| `dut_xdp_action_pps` | pps | informational | no | Per-action counters, if the program exposes them via a map. Otherwise `unsupported` |
| `dut_rx_dropped_pps` | pps | lower_is_better | no | Δ`rx_dropped` ÷ window |
| `gen_tx_pps` | pps | informational | no | Packets pktgen sent (its result), cross-checked with Δ`tx_packets` of the generator veth |
| `gen_tx_errors_pps` | pps | informational | no | Packets pktgen offered but could not send (its `errors`) ÷ window |
| `offered_vs_received_pct` | percent | informational | yes | `dut_rx_pps / gen_tx_pps × 100` |

Fixed rate vs max rate (ADR-0013): at a fixed offered load the cost metrics gate; at max rate throughput gates.
The DUT's cost per packet depends on the rate (fewer packets per NAPI poll at a low rate), so cost metrics are
compared only at the same `traffic.rate_pps`. Softirq counters (`/proc/softirqs`, softirq time in `/proc/stat`)
see nothing under threaded NAPI, and per-CPU busy time from `/proc/stat` was unreliable in a VM; neither is a
gating metric.

## 5. Planned / candidate

| Metric | Notes |
|---|---|
| `cycles_per_packet`, `instructions_per_packet` | `perf stat` around test-run (needs CAP_PERFMON). Could |
| `latency_p50_us`, `latency_p99_us` | Only with a defensible method (timestamped lab traffic). Could |
| `nic_rx_missed_pps`, per-queue stats | Hardware mode (`ethtool -S`). Post-beta |
