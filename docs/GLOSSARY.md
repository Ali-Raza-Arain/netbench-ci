# Glossary

| Term | Meaning |
|---|---|
| **eBPF / BPF** | In-kernel virtual machine that runs verified programs attached to hooks (networking, tracing, …). |
| **XDP** (eXpress Data Path) | BPF hook at the earliest point of the receive path, in the driver before the kernel allocates an skb. Programs return a verdict: `XDP_ABORTED`(0), `XDP_DROP`(1), `XDP_PASS`(2), `XDP_TX`(3), `XDP_REDIRECT`(4). |
| **XDP modes** | *native/driver* (in the NIC driver, fast), *generic/skb* (after skb allocation, slow, works everywhere), *offload* (on the NIC). veth supports native mode. |
| **BPF object (`.o`)** | ELF file produced by `clang -target bpf` that contains BPF programs and maps. |
| **bpffs** | The BPF filesystem, usually mounted at `/sys/fs/bpf`. Pinning a program there keeps it alive after the loading process exits. |
| **Pin** | A file in bpffs that holds a reference to a BPF program or map. Removing the pin (`unlink`) drops that reference. |
| **`BPF_PROG_TEST_RUN`** | `bpf()` syscall command that runs a loaded program on caller-supplied input `repeat` times and returns the return value plus average duration in ns. Exposed as `bpftool prog run`. |
| **JIT** | The BPF just-in-time compiler (`/proc/sys/net/core/bpf_jit_enable`). Benchmarks without JIT are not meaningful. |
| **bpf stats** | `kernel.bpf_stats_enabled` sysctl (or `BPF_ENABLE_STATS`). Makes the kernel account `run_cnt` and `run_time_ns` per program. Adds a small overhead and is global state. |
| **CO-RE** | Compile Once, Run Everywhere: libbpf relocation using BTF. Mostly irrelevant for simple XDP packet programs. |
| **BTF** | BPF Type Format: type info used by CO-RE and tooling. |
| **libbpf** | Reference C library for loading BPF objects. bpftool links against it. |
| **bpftool** | Kernel-maintained CLI to inspect, load, pin and test-run BPF programs. |
| **xdp-tools** | Project with `xdp-loader`, `xdp-bench`, `xdp-trafficgen`, `xdpdump` and others. |
| **netns** | Network namespace: an isolated network stack. NetBench lab mode builds its topology inside namespaces it owns. |
| **veth** | Virtual Ethernet pair: two linked interfaces. A packet sent on one arrives on the other. |
| **pktgen** | In-kernel packet generator module. |
| **TRex** | Open-source traffic generator for hardware labs. |
| **NAPI** | Kernel polling mechanism for receive processing. XDP runs inside NAPI poll. |
| **softirq / NET_RX** | Deferred interrupt work. Receive processing shows up as `NET_RX` in `/proc/softirqs` and as `softirq` time in `/proc/stat`. |
| **IRQ affinity** | Which CPUs handle a device interrupt (`/proc/irq/*/smp_affinity`). |
| **RSS** | Receive Side Scaling: NIC spreads flows across RX queues and CPUs. |
| **pps / Mpps** | Packets per second / millions of packets per second. |
| **ns/packet** | Nanoseconds of processing per packet. For one CPU, Mpps = 1000 / (ns/packet). |
| **CPU governor** | cpufreq policy (`performance`, `powersave`, `schedutil`). Affects frequency and noise. |
| **SMT** | Simultaneous multithreading (Hyper-Threading). Sibling threads share core resources and add noise. |
| **isolcpus / nohz_full** | Kernel boot options that keep the scheduler and timer ticks off chosen CPUs. Used to reduce noise. |
| **Warm-up sample** | A sample run before measurement to reach steady state (caches, frequency, JIT). Never included in aggregates. |
| **Sample** | One measured invocation of the backend that yields one value per metric. |
| **Repeat** | In-kernel iterations within one test-run sample. The kernel reports their average. |
| **Median / IQR / MAD** | Robust centre and spread statistics: interquartile range, median absolute deviation. |
| **CV** | Coefficient of variation = stdev / abs(mean), in percent. NetBench's main noise indicator. |
| **Bootstrap CI** | Confidence interval estimated by resampling. NetBench uses a fixed seed so results are deterministic. |
| **Baseline** | A saved, validated result used as the reference for comparisons. |
| **Comparability key** | Hash of the scenario fields that must match for two results to be directly comparable. |
| **Interleaved A/B** | Alternating baseline (A) and candidate (B) samples in one session so slow drift affects both equally. |
| **DUT** | Device (or program) under test. |
