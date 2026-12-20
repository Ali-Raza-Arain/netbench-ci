"""Tool version probes and parsers, shared by ``doctor`` and the environment snapshot.

Probes run read-only version commands through ``procs`` with a 5 s timeout. Parsers are pure and
return ``None`` when the output has no recognizable version; they never guess.
"""

import json
import logging
import re

from netbench_ci.errors import HostEnvironmentError
from netbench_ci.procs import ProcessRunner

logger = logging.getLogger(__name__)

VERSION_TIMEOUT_S = 5


def probe(procs: ProcessRunner, argv: list[str]) -> str | None:
    """Run a version command; return its stdout, or None if it failed, timed out or cannot start.

    A tool can be on ``PATH`` and still not start, for example one built for another CPU. That must
    not stop a run that does not need it.
    """
    try:
        result = procs.run(argv, timeout=VERSION_TIMEOUT_S)
    except HostEnvironmentError as err:
        logger.debug("version probe %s failed: %s", argv, err.message)
        return None
    if result.timed_out or result.returncode != 0:
        logger.debug("version probe %s failed: rc=%s", argv, result.returncode)
        return None
    return result.stdout


def parse_bpftool_version(output: str) -> tuple[str, str | None] | None:
    """``(version, libbpf_version)`` from ``bpftool -j version`` (JSON or the text form)."""
    try:
        data = json.loads(output)
    except (ValueError, RecursionError):
        data = None
    if isinstance(data, dict) and isinstance(data.get("version"), str):
        libbpf = data.get("libbpf_version")
        return data["version"], libbpf if isinstance(libbpf, str) else None
    match = re.search(r"bpftool v?(\d+(?:\.\d+)+)", output)
    if not match:
        return None
    libbpf_match = re.search(r"libbpf v?(\d+(?:\.\d+)+)", output)
    return match.group(1), libbpf_match.group(1) if libbpf_match else None


def parse_clang_version(output: str) -> str | None:
    """Version from ``clang --version``."""
    match = re.search(r"clang version (\d+(?:\.\d+)+)", output)
    return match.group(1) if match else None


def parse_iproute2_version(output: str) -> tuple[str, str | None] | None:
    """``(version, libbpf_version)`` from ``ip -V``, e.g. ``iproute2-6.1.0, libbpf 1.3.0``."""
    match = re.search(r"iproute2-([^\s,]+)", output)
    if not match:
        return None
    libbpf = re.search(r"libbpf (\d+(?:\.\d+)+)", output)
    return match.group(1), libbpf.group(1) if libbpf else None


def parse_xdp_tools_version(output: str) -> str | None:
    """Version from ``xdp-loader --version``. The format is not verified yet (T5.0)."""
    match = re.search(r"version v?(\d+(?:\.\d+)+)", output)
    return match.group(1) if match else None
