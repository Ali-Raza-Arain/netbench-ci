## NetBench result: failed

- **Result:** micro-xdp-parse-drop (backend bpf\_test\_run), failed → exit 4
- **Run:** 1a2b3c4d-5e6f-4a7b-8c9d-0e1f2a3b4c5d, started 2026-11-15T10:15:00.123Z, finished 2026-11-15T10:15:42.456Z
- **Written by:** netbench-ci 0\.2\.0
- **Error:** BackendError\: functional check failed\: udp-64 expected XDP\_DROP\, observed XDP\_PASS
  - the program\'s action changed\; numbers from this run are not compared
- **Program:** xdp\_parse\_drop (xdp), sha256 243d107b590f
- **Environment:** kernel 6\.8\.0-45-generic, x86\_64, CPU Intel\(R\) Xeon\(R\) Gold 6338 CPU \@ 2\.00GHz, JIT 1, virtualization none
- **Labels:** branch\=main\, git\_sha\=abc1234
- **Repeat:** 1000000 per sample
- **Loads:** 2, each a fresh load of the program
- **Checks:** 1 fail, 1 skip, 1 pass
  - udp-64 expect\_action\: fail\, expected XDP\_DROP\, observed XDP\_PASS
  - udp-1500 expect\_action\: skip\, expected XDP\_DROP\, observed nothing
- **Cleanup:** ok

| case | metric | status | n | warm-up | median | IQR | CV | outliers |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| udp-64 | prog\_ns\_per\_packet | available | 5 | 2 | 18 ns | 0 ns | 2.5% | 1 |
| udp-64 | prog\_mpps\_single\_core | available | 5 | 2 | 55.5556 Mpps | 0 Mpps | 2.4% | 1 |
| udp-64 | xdp\_action | available | 5 | 2 | XDP\_PASS | - | - | - |
| udp-1500 | prog\_ns\_per\_packet | error | - | - | - | - | - | - |
| udp-1500 | prog\_mpps\_single\_core | error | - | - | - | - | - | - |
| udp-1500 | xdp\_action | error | - | - | - | - | - | - |
| udp-other-port | prog\_ns\_per\_packet | available | 5 | 2 | 17 ns | 0 ns | 2.6% | 1 |
| udp-other-port | prog\_mpps\_single\_core | available | 5 | 2 | 58.8235 Mpps | 0 Mpps | 2.5% | 1 |
| udp-other-port | xdp\_action | available | 5 | 2 | XDP\_PASS | - | - | - |

### Why

- udp-1500 prog\_ns\_per\_packet\: error\: bpftool prog run exited 1\: Error\: failed to run program
- udp-1500 prog\_mpps\_single\_core\: error\: bpftool prog run exited 1\: Error\: failed to run program
- udp-1500 xdp\_action\: error\: bpftool prog run exited 1\: Error\: failed to run program

### Method

- prog\_ns\_per\_packet\: bpf\_prog\_test\_run duration \(kernel average over repeat\)\, via bpftool prog run
- prog\_mpps\_single\_core\: 1000 \/ prog\_ns\_per\_packet per sample
- xdp\_action\: retval mapped to the XDP action name

### Note

- An IQR of 0 makes any step an outlier: read the outlier count together with the CV.

### Warnings

- 1-minute load average rose from 0\.12 to 1\.22 during the run \(other work on the host\?\)
