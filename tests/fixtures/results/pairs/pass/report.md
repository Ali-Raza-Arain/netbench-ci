## NetBench comparison: pass

- **Baseline:** baseline\.json (run 1a2b3c4d)
- **Current:** current\.json (run 2b3c4d5e)
- **Compatibility:** OK
- **Noise limits:** CV within a load up to 5%, at least 5 samples
- **Repeat:** 1000000 per sample

| case | metric | baseline | current | Δ | Δ% | 95% CI | threshold | verdict |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| udp-64 | prog\_ns\_per\_packet | 100 ns | 100 ns | 0 ns | 0.0% | [-1.0%, +1.0%] | 5% & 1 ns | pass |
| udp-1500 | prog\_ns\_per\_packet | 100 ns | 102 ns | +2 ns | +2.0% | [+1.0%, +3.0%] | 5% & 1 ns | pass |
| udp-other-port | prog\_ns\_per\_packet | 100 ns | 99 ns | -1 ns | -1.0% | [-2.0%, 0.0%] | 5% & 1 ns | pass |

### Why

- udp-64 prog\_ns\_per\_packet\: no change
- udp-1500 prog\_ns\_per\_packet\: worse by 2\% and 2 ns\: under the thresholds \(at least 5\% and at least 1 ns\)
- udp-other-port prog\_ns\_per\_packet\: better by 1\% and 1 ns\: under the improvement threshold

### Samples

- udp-64 prog\_ns\_per\_packet: baseline n=5, warm-up 0, IQR 0 ns, CV 0.4%, outliers 1; current n=5, warm-up 0, IQR 0 ns, CV 0.4%, outliers 1
- udp-1500 prog\_ns\_per\_packet: baseline n=5, warm-up 0, IQR 0 ns, CV 0.4%, outliers 1; current n=5, warm-up 0, IQR 0 ns, CV 0.4%, outliers 1
- udp-other-port prog\_ns\_per\_packet: baseline n=5, warm-up 0, IQR 0 ns, CV 0.4%, outliers 1; current n=5, warm-up 0, IQR 0 ns, CV 0.5%, outliers 1
- An IQR of 0 makes any step an outlier: read the outlier count together with the CV.

### Method

- prog\_ns\_per\_packet\: bpf\_prog\_test\_run duration \(kernel average over repeat\)\, via bpftool prog run

### Warnings

- baseline\: its values come from one load of the program\, or it does not say which\, so the interval leaves out how loads differ and can be too narrow\; save the baseline again from a run with --loads 2 or more \(the default is 5\)
- current\: its values come from one load of the program\, or it does not say which\, so the interval leaves out how loads differ and can be too narrow\; run again with --loads 2 or more \(the default is 5\)

**Overall pass → exit 0**
