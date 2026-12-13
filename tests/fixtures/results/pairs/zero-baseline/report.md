## NetBench comparison: inconclusive

- **Baseline:** baseline\.json (run 1a2b3c4d)
- **Current:** current\.json (run 2b3c4d5e)
- **Compatibility:** OK
- **Noise limits:** CV within a load up to 5%, at least 5 samples
- **Repeat:** 1000000 per sample

| case | metric | baseline | current | Δ | Δ% | 95% CI | threshold | verdict |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| udp-64 | prog\_ns\_per\_packet | 0 ns | 100 ns | +100 ns | - | - | 5% & 1 ns | inconclusive |
| udp-1500 | prog\_ns\_per\_packet | 0 ns | 100 ns | +100 ns | - | - | 5% & 1 ns | inconclusive |
| udp-other-port | prog\_ns\_per\_packet | 0 ns | 100 ns | +100 ns | - | - | 5% & 1 ns | inconclusive |

### Why

- udp-64 prog\_ns\_per\_packet\: the baseline median is 0\, so the relative change is undefined
- udp-1500 prog\_ns\_per\_packet\: the baseline median is 0\, so the relative change is undefined
- udp-other-port prog\_ns\_per\_packet\: the baseline median is 0\, so the relative change is undefined

### Samples

- udp-64 prog\_ns\_per\_packet: baseline n=5, warm-up 0, IQR 0 ns, CV n/a, outliers 0; current n=5, warm-up 0, IQR 0 ns, CV 0.4%, outliers 1
- udp-1500 prog\_ns\_per\_packet: baseline n=5, warm-up 0, IQR 0 ns, CV n/a, outliers 0; current n=5, warm-up 0, IQR 0 ns, CV 0.4%, outliers 1
- udp-other-port prog\_ns\_per\_packet: baseline n=5, warm-up 0, IQR 0 ns, CV n/a, outliers 0; current n=5, warm-up 0, IQR 0 ns, CV 0.4%, outliers 1
- An IQR of 0 makes any step an outlier: read the outlier count together with the CV.

### Method

- prog\_ns\_per\_packet\: bpf\_prog\_test\_run duration \(kernel average over repeat\)\, via bpftool prog run

### Warnings

- baseline\: its values come from one load of the program\, or it does not say which\, so the interval leaves out how loads differ and can be too narrow\; save the baseline again from a run with --loads 2 or more \(the default is 5\)
- current\: its values come from one load of the program\, or it does not say which\, so the interval leaves out how loads differ and can be too narrow\; run again with --loads 2 or more \(the default is 5\)

**Overall inconclusive → exit 5**
