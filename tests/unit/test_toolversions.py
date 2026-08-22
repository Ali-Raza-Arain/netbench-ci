# Covers: FR-DIAG-006
"""Version parsers return the version or None, never a guess; probes never raise."""

import pytest
from helpers.fake_runner import FakeRunner
from helpers.tool_output import TOOL_OUTPUT

from netbench_ci import toolversions as tv


def fixture(name: str) -> str:
    return (TOOL_OUTPUT / name).read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("output", "expected"),
    [
        (fixture("bpftool/7.7.0/version.json.txt"), ("7.7.0", "1.7")),
        ("bpftool v7.4.0\nusing libbpf v1.4\nfeatures: llvm\n", ("7.4.0", "1.4")),
        ("bpftool v5.15.0\n", ("5.15.0", None)),
        ('{"other": 1}', None),
        ("garbage", None),
    ],
)
def test_parse_bpftool_version(output: str, expected: tuple[str, str | None] | None) -> None:
    assert tv.parse_bpftool_version(output) == expected


@pytest.mark.parametrize(
    ("output", "expected"),
    [
        (fixture("clang/18.1.3/version.synthetic.txt"), "18.1.3"),
        ("Debian clang version 14.0.6\n", "14.0.6"),
        ("no version here", None),
    ],
)
def test_parse_clang_version(output: str, expected: str | None) -> None:
    assert tv.parse_clang_version(output) == expected


@pytest.mark.parametrize(
    ("output", "expected"),
    [
        (fixture("iproute2/6.1.0/ip-V.txt"), ("6.1.0", "1.3.0")),
        ("ip utility, iproute2-ss200127\n", ("ss200127", None)),
        ("something else", None),
    ],
)
def test_parse_iproute2_version(output: str, expected: tuple[str, str | None] | None) -> None:
    assert tv.parse_iproute2_version(output) == expected


def test_parse_xdp_tools_version() -> None:
    assert (
        tv.parse_xdp_tools_version(fixture("xdp-tools/1.4.2/xdp-loader-version.synthetic.txt"))
        == "1.4.2"
    )
    assert tv.parse_xdp_tools_version("") is None


def test_probe_returns_stdout_or_none_and_uses_a_5_s_timeout() -> None:
    runner = FakeRunner()
    runner.add(["ok"], stdout="v1\n")
    runner.add(["bad"], returncode=1, stderr="error\n")
    runner.add_timeout(["slow"])

    assert tv.probe(runner, ["ok"]) == "v1\n"
    assert tv.probe(runner, ["bad"]) is None
    assert tv.probe(runner, ["slow"]) is None
    assert {call.timeout for call in runner.calls} == {tv.VERSION_TIMEOUT_S} == {5}
