"""NetBench CI: reproducible XDP/eBPF performance regression testing for Linux."""

import importlib.metadata

try:
    __version__ = importlib.metadata.version("netbench-ci")
except importlib.metadata.PackageNotFoundError:  # source tree without installed metadata
    __version__ = "0+unknown"
