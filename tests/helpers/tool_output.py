"""Canned tool output for version probes, read from ``tests/fixtures/tool-output/``."""

from collections.abc import Callable, Iterable
from pathlib import Path

from helpers.fake_runner import FakeRunner

TOOL_OUTPUT = Path(__file__).parents[1] / "fixtures" / "tool-output"
VERSION_PROBES = {
    ("bpftool", "-j", "version"): "bpftool/7.7.0/version.json.txt",
    ("clang", "--version"): "clang/18.1.3/version.synthetic.txt",
    ("ip", "-V"): "iproute2/6.1.0/ip-V.txt",
    ("xdp-loader", "--version"): "xdp-tools/1.4.2/xdp-loader-version.synthetic.txt",
}
"""Version command → fixture: captured output, or ``.synthetic`` when the tool was missing."""

XDP_TOOLS = ("xdp-loader", "xdp-bench", "xdp-trafficgen")
ALL_TOOLS = ("bpftool", "clang", "ip", "ethtool", *XDP_TOOLS)


def canned_runner(*, without: tuple[str, ...] = ()) -> FakeRunner:
    """A FakeRunner that answers every version probe, except for the tools in ``without``."""
    runner = FakeRunner()
    for argv, fixture in VERSION_PROBES.items():
        if argv[0] not in without:
            runner.add(argv, stdout=(TOOL_OUTPUT / fixture).read_text(encoding="utf-8"))
    return runner


def fake_which(tools: Iterable[str]) -> Callable[[str], str | None]:
    """A ``shutil.which`` stand-in that finds only ``tools``, under ``/usr/sbin``."""
    present = set(tools)
    return lambda name: f"/usr/sbin/{name}" if name in present else None
