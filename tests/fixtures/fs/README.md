# Fake filesystem roots

Hand-built `/proc` and `/sys` trees, with a `/lib/modules/<release>/modules.dep`, for doctor and environment tests. File formats match a real
Ubuntu 24.04 host (checked 2026-10-30); values are generic and contain nothing from a real
machine. Pass a case directory as `root=` to any reader.

| Case | What is special |
|---|---|
| `ubuntu2404-root` | root, full capabilities, bpffs mounted, JIT on, `performance` governor, turbo off, bare metal |
| `ubuntu2404-nonroot` | uid 1000, no capabilities, `powersave` governor, turbo on, no `bpf_jit_harden` (on a real host that file is permission-denied for non-root) |
| `vm-no-cpufreq` | KVM guest (`hypervisor` flag, `kvm-clock`, QEMU DMI), no cpufreq and no boost files, SMT inactive |
| `jit-off` | like `ubuntu2404-root` but `bpf_jit_enable=0` |
