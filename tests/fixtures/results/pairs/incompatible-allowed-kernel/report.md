## NetBench comparison: REGRESSION

- **Baseline:** baseline\.json (run 1a2b3c4d)
- **Current:** current\.json (run 2b3c4d5e)
- **Compatibility:** OK with warnings
  - strict, allowed: environment\.kernel\.release 6\.8\.0-45-generic → 6\.12\.1
  - warn: environment\.tools\.bpftool 7\.6\.0 → 7\.7\.0
  - warn: environment\.tools\.clang 18\.1\.3 → 19\.1\.0
  - warn: environment\.tools\.iproute2 6\.1\.0 → 6\.8\.0
  - warn: environment\.tools\.libbpf 1\.6 → 1\.7
  - warn: environment\.tools\.xdp\_tools 1\.4\.2 → 1\.5\.0
- **Noise limits:** CV within a load up to 5%, at least 5 samples
- **Repeat:** 1000000 per sample

| case | metric | baseline | current | Δ | Δ% | 95% CI | threshold | verdict |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| udp-64 | prog\_ns\_per\_packet | 100 ns | 120 ns | +20 ns | +20.0% | [+18.8%, +21.0%] | 5% & 1 ns | REGRESSION |
| udp-1500 | prog\_ns\_per\_packet | 100 ns | 120 ns | +20 ns | +20.0% | [+18.8%, +21.0%] | 5% & 1 ns | REGRESSION |
| udp-other-port | prog\_ns\_per\_packet | 100 ns | 120 ns | +20 ns | +20.0% | [+18.8%, +21.0%] | 5% & 1 ns | REGRESSION |

### Why

- udp-64 prog\_ns\_per\_packet\: worse by 20\% \(≥ 5\%\) and 20 ns \(≥ 1 ns\)\; CI excludes 0
- udp-1500 prog\_ns\_per\_packet\: worse by 20\% \(≥ 5\%\) and 20 ns \(≥ 1 ns\)\; CI excludes 0
- udp-other-port prog\_ns\_per\_packet\: worse by 20\% \(≥ 5\%\) and 20 ns \(≥ 1 ns\)\; CI excludes 0

### Samples

- udp-64 prog\_ns\_per\_packet: baseline n=5, warm-up 0, IQR 0 ns, CV 0.4%, outliers 1; current n=5, warm-up 0, IQR 0 ns, CV 0.4%, outliers 1
- udp-1500 prog\_ns\_per\_packet: baseline n=5, warm-up 0, IQR 0 ns, CV 0.4%, outliers 1; current n=5, warm-up 0, IQR 0 ns, CV 0.4%, outliers 1
- udp-other-port prog\_ns\_per\_packet: baseline n=5, warm-up 0, IQR 0 ns, CV 0.4%, outliers 1; current n=5, warm-up 0, IQR 0 ns, CV 0.4%, outliers 1
- An IQR of 0 makes any step an outlier: read the outlier count together with the CV.

### Method

- prog\_ns\_per\_packet\: bpf\_prog\_test\_run duration \(kernel average over repeat\)\, via bpftool prog run

### Warnings

- baseline\: its values come from one load of the program\, or it does not say which\, so the interval leaves out how loads differ and can be too narrow\; save the baseline again from a run with --loads 2 or more \(the default is 5\)
- current\: its values come from one load of the program\, or it does not say which\, so the interval leaves out how loads differ and can be too narrow\; run again with --loads 2 or more \(the default is 5\)

**Overall REGRESSION → exit 1**
