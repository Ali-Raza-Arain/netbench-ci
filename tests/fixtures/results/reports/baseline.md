## NetBench baseline: main

- **Baseline:** main, saved 2026-11-15T10:20:00.000Z by 0\.2\.0, from \.netbench\/results\/micro-xdp-parse-drop-20261115T101500Z-1a2b3c4d\.json
- **Result:** micro-xdp-parse-drop (backend bpf\_test\_run), success → exit 0
- **Run:** 1a2b3c4d-5e6f-4a7b-8c9d-0e1f2a3b4c5d, started 2026-11-15T10:15:00.123Z, finished 2026-11-15T10:15:42.456Z
- **Written by:** netbench-ci 0\.2\.0
- **Program:** xdp\_parse\_drop (xdp), sha256 243d107b590f
- **Environment:** kernel 6\.8\.0-45-generic, x86\_64, CPU Intel\(R\) Xeon\(R\) Gold 6338 CPU \@ 2\.00GHz, JIT 1, virtualization none
- **Labels:** branch\=main\, git\_sha\=abc1234
- **Repeat:** 1000000 per sample
- **Loads:** 2, each a fresh load of the program
- **Checks:** all pass (3)
- **Cleanup:** ok

| case | metric | status | n | warm-up | median | IQR | CV | outliers |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| udp-64 | prog\_ns\_per\_packet | available | 5 | 2 | 18 ns | 0 ns | 2.5% | 1 |
| udp-64 | prog\_mpps\_single\_core | available | 5 | 2 | 55.5556 Mpps | 0 Mpps | 2.4% | 1 |
| udp-64 | xdp\_action | available | 5 | 2 | XDP\_DROP | - | - | - |
| udp-1500 | prog\_ns\_per\_packet | available | 5 | 2 | 18 ns | 1 ns | 3.0% | 0 |
| udp-1500 | prog\_mpps\_single\_core | available | 5 | 2 | 55.5556 Mpps | 2.92398 Mpps | 2.9% | 0 |
| udp-1500 | xdp\_action | available | 5 | 2 | XDP\_DROP | - | - | - |
| udp-other-port | prog\_ns\_per\_packet | available | 5 | 2 | 17 ns | 0 ns | 2.6% | 1 |
| udp-other-port | prog\_mpps\_single\_core | available | 5 | 2 | 58.8235 Mpps | 0 Mpps | 2.5% | 1 |
| udp-other-port | xdp\_action | available | 5 | 2 | XDP\_PASS | - | - | - |

### Method

- prog\_ns\_per\_packet\: bpf\_prog\_test\_run duration \(kernel average over repeat\)\, via bpftool prog run
- prog\_mpps\_single\_core\: 1000 \/ prog\_ns\_per\_packet per sample
- xdp\_action\: retval mapped to the XDP action name

### Note

- An IQR of 0 makes any step an outlier: read the outlier count together with the CV.

### Warnings

- 1-minute load average rose from 0\.12 to 1\.22 during the run \(other work on the host\?\)
