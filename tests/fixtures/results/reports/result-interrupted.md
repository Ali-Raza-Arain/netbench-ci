## NetBench result: interrupted

- **Result:** micro-xdp-parse-drop (backend bpf\_test\_run), interrupted → exit 130
- **Run:** 1a2b3c4d-5e6f-4a7b-8c9d-0e1f2a3b4c5d, started 2026-11-15T10:15:00.123Z, finished 2026-11-15T10:15:42.456Z
- **Written by:** netbench-ci 0\.2\.0
- **Error:** Interrupted\: SIGINT received during warm-up
- **Program:** xdp\_parse\_drop (xdp), sha256 243d107b590f
- **Environment:** kernel 6\.8\.0-45-generic, x86\_64, CPU Intel\(R\) Xeon\(R\) Gold 6338 CPU \@ 2\.00GHz, JIT 1, virtualization none
- **Labels:** branch\=main\, git\_sha\=abc1234
- **Repeat:** 1000000 per sample
- **Loads:** 2, each a fresh load of the program
- **Checks:** 3 skip
  - udp-64 expect\_action\: skip\, expected XDP\_DROP\, observed nothing
  - udp-1500 expect\_action\: skip\, expected XDP\_DROP\, observed nothing
  - udp-other-port expect\_action\: skip\, expected XDP\_PASS\, observed nothing
- **Cleanup:** failed
  - bpffs\_pin\_dir \/sys\/fs\/bpf\/netbench-1a2b3c4d: failed: Device or resource busy; fix it with: sudo rm -r \/sys\/fs\/bpf\/netbench-1a2b3c4d

| case | metric | status | n | warm-up | median | IQR | CV | outliers |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| udp-64 | prog\_ns\_per\_packet | unavailable | - | - | - | - | - | - |
| udp-64 | prog\_mpps\_single\_core | unavailable | - | - | - | - | - | - |
| udp-64 | xdp\_action | unavailable | - | - | - | - | - | - |
| udp-1500 | prog\_ns\_per\_packet | unavailable | - | - | - | - | - | - |
| udp-1500 | prog\_mpps\_single\_core | unavailable | - | - | - | - | - | - |
| udp-1500 | xdp\_action | unavailable | - | - | - | - | - | - |
| udp-other-port | prog\_ns\_per\_packet | unavailable | - | - | - | - | - | - |
| udp-other-port | prog\_mpps\_single\_core | unavailable | - | - | - | - | - | - |
| udp-other-port | xdp\_action | unavailable | - | - | - | - | - | - |

### Why

- udp-64 prog\_ns\_per\_packet\: unavailable\: interrupted before any sample
- udp-64 prog\_mpps\_single\_core\: unavailable\: interrupted before any sample
- udp-64 xdp\_action\: unavailable\: interrupted before any sample
- udp-1500 prog\_ns\_per\_packet\: unavailable\: interrupted before any sample
- udp-1500 prog\_mpps\_single\_core\: unavailable\: interrupted before any sample
- udp-1500 xdp\_action\: unavailable\: interrupted before any sample
- udp-other-port prog\_ns\_per\_packet\: unavailable\: interrupted before any sample
- udp-other-port prog\_mpps\_single\_core\: unavailable\: interrupted before any sample
- udp-other-port xdp\_action\: unavailable\: interrupted before any sample

### Method

- prog\_ns\_per\_packet\: bpf\_prog\_test\_run duration \(kernel average over repeat\)\, via bpftool prog run
- prog\_mpps\_single\_core\: 1000 \/ prog\_ns\_per\_packet per sample
- xdp\_action\: retval mapped to the XDP action name
