# ADR-0013: Lab mode: pktgen, native XDP on veth, threaded NAPI for CPU separation

- **Status:** Accepted (owner, 2026-12-14: pktgen only, native only, NAPI thread runtime as the DUT CPU cost,
  chosen in the prompt; the whole ADR, the agent's additions included, accepted the same day)
- **Date:** 2026-12-14
- **Deciders:** owner
- **Related:** FR-LAB-001..003, METRICS § 4, ADAPTER_SPEC § 4, SCENARIO_SPEC § 5, ADR-0005, T5.0–T5.4

## Context
Lab mode measures an XDP program under real packet flow: a generator namespace sends to a DUT namespace over a
veth pair, and the program runs natively on the DUT veth. The drafts left open the traffic source, the metric
sources and how veth behaves. The T5.0 spike (Ubuntu 24.04, kernel 6.8.0-147-generic, 4 vCPUs in a VM,
2026-12-14) found:

- **xdp-trafficgen** (xdp-tools 1.4.2, the Ubuntu 24.04 package) has no rate option, and does not run on that
  release's own kernel: its live-frame probe calls `BPF_PROG_TEST_RUN` with 4 bytes of data and gets `EINVAL`.
- **pktgen** (kernel module, present in the base 24.04 modules) works on veth inside a namespace: 2.5–5.0 Mpps
  at 64 B, and `ratep` holds a fixed rate exactly (200 000 and 1 000 000 pps, no errors). It is driven by
  writes to `/proc/net/pktgen/*` (one tree per network namespace): no shell, no extra tool.
- **Without threaded NAPI the DUT's XDP runs on the generator's CPU.** veth schedules the receiving NAPI on the
  transmitting CPU: with pktgen pinned to CPU 1, all 5 000 000 NET_RX softirqs ran on CPU 1. FR-LAB-003 cannot
  hold.
- **Threaded NAPI separates them.** `threaded` = 1 on the DUT veth creates a kthread `napi/<if>-<id>`; pinned
  to CPU 2, the DUT's work moved there (NAPI thread 1.07 s on CPU 2, generator on CPU 1).
- Under threaded NAPI the softirq counters see nothing (`/proc/softirqs`, softirq time 0 %), and per-CPU busy
  time from `/proc/stat` was unreliable in the VM (1–37 % for the same 200 kpps load), while the NAPI thread's
  runtime (`/proc/<pid>/schedstat`, equal to utime + stime) was the same every run (0.75–0.78 s).
- The DUT's cost per packet depends on the offered rate (~970 ns at 200 kpps, ~470 ns at 1 Mpps, ~200 ns at
  max rate): cost metrics compare only at the same fixed rate.
- **Generic XDP** gives veth no NAPI (`threaded` fails with an I/O error), so no CPU separation; generic XDP with
  pktgen at max rate hung the VM (no kernel message; cause unknown).
- With `kernel.bpf_stats_enabled` = 1, `bpftool -j prog show` gives `run_cnt` = packets and a steady time per
  packet (19.0–20.2 ns for `xdp_drop` across 5 max-rate runs). XDP_DROP on veth counts in `rx_packets`, not in
  `rx_dropped`.

## Options considered
1. Traffic source: **xdp-trafficgen** (no rate control, broken on 24.04 as packaged; would need a source build)
   / **pktgen** (in every Ubuntu kernel, exact rate, proc interface) / both (more code and tests for a source
   that cannot do fixed rate).
2. XDP mode: native only / native and generic (generic has no CPU separation and hung the VM).
3. CPU separation: plain veth (fails FR-LAB-003) / RPS (adds a softirq hop the program does not see in real
   NICs; untested) / **threaded NAPI with the kthread pinned** (measured to work).
4. DUT CPU cost: softirq counters (blind under threaded NAPI) / `/proc/stat` busy (unreliable in the VM) /
   **NAPI thread runtime** (steady, exact per thread).

## Decision
- **Generator: kernel pktgen only** (`traffic.generator: pktgen`). It runs in the generator namespace on the
  `kpktgend_<cpu>` thread of `generator_cpus[0]`; a fixed `rate_pps` uses `ratep`, `null` means max rate.
  Every write is newline-terminated (`pgctrl` drops the last byte) and read back; `rem_device_all` is applied
  by the kthread later, so the adapter waits until the thread file lists no device before `add_device`.
  xdp-trafficgen is deferred: reconsider when a packaged version has a rate option and runs on the target kernels.
- **XDP mode: native only.** `xdp_mode: generic` is a validation error that names the reason.
- **CPU separation by threaded NAPI.** The adapter sets `threaded` on the DUT veth, pins the `napi/<if>-*`
  kthread to `dut_cpus`, and checks the affinity and the thread's last CPU after each sample; a mismatch is an
  error, never a silent value. `dut_cpus` and `generator_cpus` stay disjoint (FR-LAB-003). The program runs
  only on the DUT veth; the generator veth has none.
- **Metrics (METRICS § 4):** `dut_rx_pps` (Δ`rx_packets`), `dut_rx_dropped_pps`, `gen_tx_pps` (packets sent,
  not attempted), `gen_tx_errors_pps` (offered but not sent), `offered_vs_received_pct`,
  `prog_run_ns_per_packet` (bpf stats; needs `--allow-sysctl`, restored afterwards), and the new
  **`dut_napi_ns_per_packet`** (Δ NAPI thread runtime from `schedstat` ÷ Δ`rx_packets`). `dut_softirq_cpu_pct`
  and `dut_net_rx_softirq_per_s` are dropped. Per-CPU busy time from `/proc/stat` may be reported, never gated.
  Interface counters of a namespaced veth come from `ip -n <ns> -j -s link show`, since the host's
  `/sys/class/net` shows only the host namespace.
- **Rate modes:** fixed rate → `dut_napi_ns_per_packet` and `prog_run_ns_per_packet` gate, throughput is
  informational. Max rate → `dut_rx_pps` gates, cost metrics informational.
- **Window:** counters are read right before the pktgen `start` and right after it returns, so the window
  holds the traffic only. pktgen runs in a child with a timeout; a timeout stops it (`pgctrl stop`) and is an
  error.
- **Host changes, all in the plan with their opt-ins (ADR-0005):** load `pktgen` (and unload it at cleanup only
  if this run loaded it), namespaces and veth (owned names, as in ADAPTER_SPEC § 4), threaded NAPI (gone with the
  namespace), `kernel.bpf_stats_enabled` (only with `--allow-sysctl`, restored). Cleanup deletes the namespaces,
  which removes the veth, the XDP attachment and the namespace's pktgen devices.
- Lab mode needs at least 2 CPUs for disjoint sets; 3 or more (one left for the system) is recommended. The
  docs recommend a disposable VM or a dedicated host: a kernel-level hang was seen in the spike.

## Consequences
- SCENARIO_SPEC § 5, METRICS § 4 and ADAPTER_SPEC § 4 change in the same change as this ADR (drafts, nothing
  shipped). T5.1–T5.4 are refined from it.
- One traffic source keeps the adapter small; a user who wants xdp-trafficgen waits for a later ADR.
- `doctor` gains a check that the pktgen module is available (T5.3).
- Max-rate throughput on a laptop VM was noisy (one run 22 % low of five); expect `inconclusive` there, as with
  micro benchmarks. Fixed-rate cost metrics are the intended CI gate.
- Revisit if threaded NAPI behaves differently on other kernels (T6.2 matrix), or if a packaged xdp-trafficgen
  gains a rate option.

## Amendment (2026-12-19, T5.3)
Found while building the adapter (a VM, kernel 6.8). The first two were chosen
by the owner in the prompt:
- `dut_rx_dropped_pps` is informational. It is 0 in a healthy run, and a baseline of 0 gives `inconclusive`
  (METHODOLOGY § 4.2 rule 5), so as a gate it would leave every comparison open.
- BPF stats are turned on only when the scenario's `metrics` names `prog_run_ns_per_packet`; it is not a default metric.
- Rates divide by the time pktgen sent (its `started` and `stopped`), not by the window between the counter reads, which
  is 0.1–0.3 s longer.
- `offered_vs_received_pct` is received ÷ (sent + errors). veth refuses a packet its ring cannot take, so loss shows in
  pktgen's errors and sent always equals received.
- A sample ends by writing `stop` after `duration_s` (`count 0`), and fails if a fixed rate is missed by more than 2 %.
- The generator namespace is new, so there is no device to remove before `add_device`.
