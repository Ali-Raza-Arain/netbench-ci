# Privileged integration tests

These tests load BPF programs and need root. They are skipped unless `NETBENCH_PRIVILEGED_TESTS=1` is set
**and** the process runs as root (`tests/conftest.py`). Run them in a disposable VM, never on a workstation you care
about:

```bash
make -C bpf
sudo -E env PYTHONDONTWRITEBYTECODE=1 NETBENCH_PRIVILEGED_TESTS=1 .venv/bin/pytest -m privileged tests/integration
```

`PYTHONDONTWRITEBYTECODE=1` keeps root from leaving `__pycache__` directories the normal user cannot remove.

Afterwards check that nothing is left: `sudo ls -A /sys/fs/bpf` shows no `netbench-*`, and
`sudo bpftool prog show` lists no XDP program from the run.

## Files and when they last passed

| File | What it proves | Last verified |
|---|---|---|
| `test_bpf_test_run_privileged.py` | The adapter measures every packet on a real kernel; a wrong action fails the run; a missing program name cleans up | 2026-12-05 |
| `test_builtin_scenarios_privileged.py` | Each shipped scenario gives a schema-valid result; a wrong `expect_action` is exit 4; SIGINT mid-run is exit 130 and leaves no pin | 2026-12-05 |
| `test_run_command_privileged.py` | Under `sudo`, `netbench run` gives the files it wrote back to the user and changes no other owner | 2026-12-05 |
| `test_stale_privileged.py` | `cleanup --stale` lists stale pins and removes them with `--yes` | 2026-12-05 |
| `test_lab_topology_privileged.py` | The lab topology: both veth ends only in their namespaces, native XDP on the DUT end, the NAPI kthread pinned and still there after traffic from another CPU; cleanup removes it all and can run twice; a wrong program name still cleans up | 2026-12-14 (VM `nblab`, 4 vCPU, 13 runs) |
| `test_lab_counters_privileged.py` | The lab counters: a window counts the pings on both veths and in the program, and the program costs less than its NAPI kthread; with BPF stats off only the program cost is missing, with a reason | 2026-12-19 (VM `nblab`, 11 runs) |
| `test_lab_veth_privileged.py` | Lab mode through the CLI: cost at a fixed rate, throughput at max rate, the sysctl only with its flag, `ab` finds the slow program, Ctrl-C during traffic is exit 130. No namespace, module or sysctl change is left | 2026-12-19 (VM `nblab`, 5 runs, about 50 s each) |
| `test_ab_privileged.py` | `netbench ab`: an A/A run is not a regression; the slow sample is a regression | 2026-12-05 |
| `test_sudo_outputs_privileged.py` | Under `sudo`, `--log-file`, `compare`/`report --output` and the crash log go to the user; outside the user's tree they stay root's | 2026-12-05 |

Host of the last run: a Multipass VM, Ubuntu 24.04, kernel 6.8.0, bpftool 7.4.0, 2 vCPU, 4 GB. All 13 tests passed,
5 runs in a row, 8–9 s each. Again 2026-12-05 with the 3 new give-back tests: 16 passed, 8.7 s. Nothing was left in `/sys/fs/bpf` afterwards.

2026-12-20 on Ubuntu 22.04 (VM `nb22`: kernel 5.15.0, bpftool 5.15.225, iproute2 5.15.0, 4 vCPU): all 29 passed, nothing left.

## Two-run noise check (T2.10)

Each built-in scenario run twice with `--cpu 1` in that VM. The acceptance is: in each case, CV ≤ 5 % or stdev ≤ the
metric's resolution (1 ns for `prog_ns_per_packet`). In this VM it was **not met** everywhere, and is recorded
rather than required (owner, 2026-12-05). The check on a quiet reference host is part of T3.7.

| Scenario | Run | CV % per case | Values (ns) |
|---|---|---|---|
| `micro-xdp-pass` | a | 11.2, 10.0 | 4–5 |
| `micro-xdp-pass` | b | 0.0, 0.0 | all 4 |
| `micro-xdp-drop` | a | 18.3, 15.7 | 4–6 |
| `micro-xdp-drop` | b | 28.7, 15.9 | 4–8 |
| `micro-xdp-parse-drop` | a | 12.2, 33.1, 12.7 | 5–11 |
| `micro-xdp-parse-drop` | b | 23.6, 20.8, 39.1 | 5–13 |

The medians were stable (4 and 4 ns, 5 and 5.5–6 ns). The CV is high for two reasons. The kernel reports whole
nanoseconds, so on a 4–6 ns program one step is 17–25 %. And the VM had single spikes of 7–13 ns: pinning inside the
guest does not pin the virtual CPU on the host. 9 of the 14 cases were within the 1 ns resolution.
