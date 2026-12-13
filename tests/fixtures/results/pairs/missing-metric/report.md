## NetBench comparison: inconclusive

- **Baseline:** baseline\.json (run 1a2b3c4d)
- **Current:** current\.json (run 2b3c4d5e)
- **Compatibility:** OK
- **Noise limits:** CV within a load up to 5%, at least 5 samples
- **Repeat:** 1000000 per sample

| case | metric | baseline | current | Δ | Δ% | 95% CI | threshold | verdict |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| udp-64 | prog\_ns\_per\_packet | 100 ns | - | - | - | - | 5% & 1 ns | inconclusive |
| udp-1500 | prog\_ns\_per\_packet | 100 ns | - | - | - | - | 5% & 1 ns | inconclusive |
| udp-other-port | prog\_ns\_per\_packet | 100 ns | - | - | - | - | 5% & 1 ns | inconclusive |

### Why

- udp-64 prog\_ns\_per\_packet\: missing on current
- udp-1500 prog\_ns\_per\_packet\: missing on current
- udp-other-port prog\_ns\_per\_packet\: missing on current

### Samples

- udp-64 prog\_ns\_per\_packet: baseline n=5, warm-up 0, IQR 0 ns, CV 0.4%, outliers 1; current no numbers
- udp-1500 prog\_ns\_per\_packet: baseline n=5, warm-up 0, IQR 0 ns, CV 0.4%, outliers 1; current no numbers
- udp-other-port prog\_ns\_per\_packet: baseline n=5, warm-up 0, IQR 0 ns, CV 0.4%, outliers 1; current no numbers
- An IQR of 0 makes any step an outlier: read the outlier count together with the CV.

### Method

- prog\_ns\_per\_packet\: bpf\_prog\_test\_run duration \(kernel average over repeat\)\, via bpftool prog run

### Warnings

- nothing was judged\: no metric that gates has numbers on both sides\. That stays exit 5\, even with --allow-inconclusive

**Overall inconclusive → exit 5**
