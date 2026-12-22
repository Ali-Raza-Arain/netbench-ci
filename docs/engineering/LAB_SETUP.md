# Lab and Toolchain Setup

Status: Draft v1. Commands are for Ubuntu 22.04/24.04. Adapt package names for other distros.

> Prefer a **disposable VM** for anything privileged. Loading BPF programs and creating network
> namespaces on your daily machine is usually harmless, but a VM makes mistakes free.

## 1. Python development (no root)

```bash
cd netbench-ci
python3 -m venv .venv && source .venv/bin/activate
python -m pip install -U pip
python -m pip install -e '.[dev]'
pytest
```

Ubuntu 22.04 has Python 3.10, and NetBench needs 3.11 or newer. One way, used for the tested matrix:

```bash
sudo apt install -y python3-pip && python3 -m pip install --user uv
~/.local/bin/uv venv --seed --python 3.12 .venv && source .venv/bin/activate
```

## 2. BPF toolchain

```bash
sudo apt update
sudo apt install -y clang llvm libbpf-dev libelf-dev zlib1g-dev pkg-config make \
                    iproute2 ethtool
# bpftool (Ubuntu ships it in linux-tools; some releases also have a standalone package)
sudo apt install -y linux-tools-common linux-tools-$(uname -r) || sudo apt install -y bpftool
# xdp-tools (optional: only for the manual walkthrough below)
sudo apt install -y xdp-tools
```

Verify:
```bash
bpftool version              # also prints the libbpf version
clang --version
grep ' /sys/fs/bpf ' /proc/mounts     # expect: bpf /sys/fs/bpf bpf ...
sysctl net.core.bpf_jit_enable        # expect 1
netbench doctor --backend bpf_test_run
```

Common problem: `fatal error: 'asm/types.h' file not found` when compiling BPF on x86_64 Ubuntu.
The `bpf/Makefile` must add `-I/usr/include/$(uname -m)-linux-gnu`. Installing `gcc-multilib`
also works around it.

If bpffs is not mounted (rare on systemd distros): `sudo mount -t bpf bpf /sys/fs/bpf`.
NetBench never mounts it for you.

## 3. Disposable VM options

| Option | Good for | Example |
|---|---|---|
| Multipass | Quick Ubuntu VM for privileged dev and tests | `multipass launch 24.04 --name nb --cpus 4 --memory 4G --disk 20G` then `multipass mount . nb:/work` |
| virtme-ng (`vng`) | Testing against many kernel versions quickly | `vng -r v6.12 -- pytest -m privileged` (see the virtme-ng docs) |
| libvirt / QEMU | Pinning vCPUs, closer-to-hardware lab | Pin vCPUs to host cores for lower noise |
| Dedicated bare metal | Merge-gating benchmarks | Self-hosted runner (see CI_INTEGRATION) |

VM results are indicative: they have more noise and `virtualization` is recorded as a `strict`
compatibility field.

## 4. Manual micro-benchmark walkthrough (what `bpf_test_run` automates)

Use it in spike T2.2 to capture real outputs. Run it inside the VM.

```bash
make -C bpf                                   # builds bpf/build/*.bpf.o (after T2.1)
WORK=$(mktemp -d)
python3 -c "import sys; sys.stdout.buffer.write(bytes(64))" > "$WORK/pkt.bin"

sudo mkdir /sys/fs/bpf/nbmanual
sudo bpftool prog loadall bpf/build/xdp_pass.bpf.o /sys/fs/bpf/nbmanual type xdp
sudo ls -l /sys/fs/bpf/nbmanual               # note the pin name
sudo bpftool -j version                        | tee "$WORK/version.json.txt"
sudo bpftool -j prog run pinned /sys/fs/bpf/nbmanual/xdp_pass \
     data_in "$WORK/pkt.bin" repeat 1000000    | tee "$WORK/prog-run.ok.txt"

# cleanup — always
sudo rm -rf /sys/fs/bpf/nbmanual
```

Save the captured files under `tests/fixtures/tool-output/bpftool/<version>/` with a `.meta.json`.

## 5. Manual veth lab walkthrough

The `lab_veth` backend does this for you, with the kernel's pktgen and the DUT on its own CPUs (SCENARIO_SPEC § 5). By
hand, with xdp-trafficgen:

```bash
P=nbman
sudo ip netns add ${P}g && sudo ip netns add ${P}d
sudo ip link add ${P}a type veth peer name ${P}b
sudo ip link set ${P}a netns ${P}g && sudo ip link set ${P}b netns ${P}d
sudo ip -n ${P}g addr add 10.99.0.1/24 dev ${P}a && sudo ip -n ${P}g link set ${P}a up
sudo ip -n ${P}d addr add 10.99.0.2/24 dev ${P}b && sudo ip -n ${P}d link set ${P}b up
sudo ip -n ${P}d link set dev ${P}b xdpdrv obj bpf/build/xdp_drop.bpf.o sec xdp

# generate traffic from the generator namespace (see: xdp-trafficgen udp --help)
DST_MAC=$(sudo ip -n ${P}d -j link show ${P}b | python3 -c 'import json,sys;print(json.load(sys.stdin)[0]["address"])')
sudo ip netns exec ${P}g taskset -c 4 xdp-trafficgen udp ${P}a --dst-mac "$DST_MAC" &
sleep 10; sudo kill %1
sudo ip -n ${P}d -s -j link show ${P}b       # rx counters

# cleanup — deleting the namespaces removes the veths and the XDP attachment
sudo ip netns del ${P}g; sudo ip netns del ${P}d
```

Check the generator options against your installed xdp-tools version before you rely on them.

## 6. Recording your lab

When you validate an environment, add a row to
[COMPATIBILITY.md § Tested matrix](COMPATIBILITY.md#tested-matrix): distro, kernel, CPU, VM or bare
metal, bpftool/libbpf versions, A/A false-positive result, sensitivity result.
