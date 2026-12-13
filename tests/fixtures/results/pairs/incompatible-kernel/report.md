## NetBench comparison: inconclusive

- **Baseline:** baseline\.json (run 1a2b3c4d)
- **Current:** current\.json (run 2b3c4d5e)
- **Compatibility:** INCOMPATIBLE
  - strict: environment\.kernel\.release 6\.8\.0-45-generic → 6\.12\.1; accept it with --allow-mismatch environment\.kernel\.release
- **Noise limits:** CV within a load up to 5%, at least 5 samples
- **Repeat:** 1000000 per sample

| case | metric | baseline | current | Δ | Δ% | 95% CI | threshold | verdict |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| udp-64 | prog\_ns\_per\_packet | 100 ns | 120 ns | +20 ns | +20.0% | [+18.8%, +21.0%] | 5% & 1 ns | inconclusive |
| udp-1500 | prog\_ns\_per\_packet | 100 ns | 120 ns | +20 ns | +20.0% | [+18.8%, +21.0%] | 5% & 1 ns | inconclusive |
| udp-other-port | prog\_ns\_per\_packet | 100 ns | 120 ns | +20 ns | +20.0% | [+18.8%, +21.0%] | 5% & 1 ns | inconclusive |

### Why

- udp-64 prog\_ns\_per\_packet\: the results are not comparable\: see the compatibility section
- udp-1500 prog\_ns\_per\_packet\: the results are not comparable\: see the compatibility section
- udp-other-port prog\_ns\_per\_packet\: the results are not comparable\: see the compatibility section

### Samples

- udp-64 prog\_ns\_per\_packet: baseline n=5, warm-up 0, IQR 0 ns, CV 0.4%, outliers 1; current n=5, warm-up 0, IQR 0 ns, CV 0.4%, outliers 1
- udp-1500 prog\_ns\_per\_packet: baseline n=5, warm-up 0, IQR 0 ns, CV 0.4%, outliers 1; current n=5, warm-up 0, IQR 0 ns, CV 0.4%, outliers 1
- udp-other-port prog\_ns\_per\_packet: baseline n=5, warm-up 0, IQR 0 ns, CV 0.4%, outliers 1; current n=5, warm-up 0, IQR 0 ns, CV 0.4%, outliers 1
- An IQR of 0 makes any step an outlier: read the outlier count together with the CV.

### Method

- prog\_ns\_per\_packet\: bpf\_prog\_test\_run duration \(kernel average over repeat\)\, via bpftool prog run

### Warnings

- nothing was judged\: the results are not comparable\. That stays exit 5\, even with --allow-inconclusive

**Overall inconclusive → exit 5**
