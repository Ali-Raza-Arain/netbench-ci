# NetBench CI

**Reproducible XDP/eBPF performance regression testing for Linux.**

NetBench CI is an early-stage open-source project. It aims to make Linux networking benchmarks
repeatable and to catch performance regressions in XDP/eBPF code before they ship.

## Current status

Under active development. **v0.1.0** provides only:

- `netbench --version`
- `netbench doctor`, a basic environment check (platform, Python, `clang`, `ip`, `bpftool`)

Benchmark execution, baseline comparison and CI reporting are **planned and not implemented
yet**. See the [roadmap](docs/ROADMAP.md).

## Requirements

- Python 3.11 or newer
- Linux (XDP/eBPF is Linux-only)
- For the planned benchmark features: `bpftool`, `clang`/LLVM, `libbpf` headers, iproute2

## Installation

```bash
python -m pip install netbench-ci
```

## Usage

```bash
netbench --version
netbench doctor
```

## Planned features

- Micro-benchmarks of XDP programs via the kernel's `BPF_PROG_TEST_RUN` (no NIC required)
- Isolated veth/network-namespace lab benchmarks
- Repeatable runs with warm-up, repeated samples and environment metadata
- Versioned JSON results and baseline comparison with configurable thresholds
- Noise-aware verdicts: pass / regression / improvement / inconclusive
- CI exit codes and Markdown summaries for GitHub Actions

## Documentation

- [Project docs index](docs/README.md)
- [Product requirements](docs/PRD.md)
- [Architecture](docs/architecture/ARCHITECTURE.md)
- [Contributing](CONTRIBUTING.md)

## Development

```bash
git clone https://github.com/Ali-Raza-Arain/netbench-ci
cd netbench-ci
python3 -m venv .venv && source .venv/bin/activate
python -m pip install -e .
```

## License

[Apache License 2.0](LICENSE), except the sample XDP programs in `bpf/`, which are dual-licensed
`GPL-2.0-only OR BSD-2-Clause` so they can use GPL-only kernel helpers (see
[bpf/LICENSE](bpf/LICENSE)). Your own programs under test keep their own licenses.
