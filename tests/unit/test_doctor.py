# Covers: FR-DIAG-001, FR-DIAG-003, FR-DIAG-004, FR-DIAG-005, FR-CLI-002
"""Doctor framework: statuses, required vs informational checks, exit codes, JSON and text."""

import json
import re
from collections.abc import Iterable
from pathlib import Path

import pytest
from helpers.fake_runner import FakeRunner
from pydantic import ValidationError

from netbench_ci import __version__, cli, doctor
from netbench_ci.doctor import (
    CHECKS,
    KNOWN_BACKENDS,
    Check,
    CheckContext,
    CheckResult,
    Finding,
    render_text,
    run_checks,
)

CLI_SPEC = Path(__file__).parents[2] / "docs" / "design" / "CLI_SPEC.md"
ALL_TOOLS = ("bpftool", "clang", "ip")


def make_ctx(
    system: str = "Linux",
    python: tuple[int, int, int] = (3, 12, 3),
    tools: Iterable[str] = ALL_TOOLS,
) -> CheckContext:
    present = set(tools)
    return CheckContext(
        system=system,
        release="6.8.0-45-generic",
        machine="x86_64",
        python_version=python,
        which=lambda name: f"/usr/sbin/{name}" if name in present else None,
        root=Path("/nonexistent-fake-root"),
        procs=FakeRunner(),
    )


def by_id(report: doctor.DoctorReport) -> dict[str, CheckResult]:
    return {check.id: check for check in report.checks}


def test_healthy_linux_host_passes() -> None:
    report = run_checks(make_ctx())

    assert report.exit_code == 0
    assert {check.status for check in report.checks} == {"ok"}
    assert report.summary.ok == len(CHECKS)
    assert report.backend is None
    assert report.strict is False


def test_non_linux_fails_with_exit_3_and_skips_linux_only_checks() -> None:
    report = run_checks(make_ctx(system="Darwin"))

    checks = by_id(report)
    assert report.exit_code == 3
    assert checks["platform.linux"].status == "fail"
    assert checks["platform.linux"].remediation
    assert checks["tools.bpftool"].status == "skip"
    assert checks["tools.bpftool"].remediation


def test_old_python_fails() -> None:
    report = run_checks(make_ctx(python=(3, 10, 12)))

    assert by_id(report)["python.version"].status == "fail"
    assert report.exit_code == 3


def test_missing_backend_tool_is_only_a_warning_without_backend() -> None:
    report = run_checks(make_ctx(tools=("clang", "ip")))

    bpftool = by_id(report)["tools.bpftool"]
    assert bpftool.status == "warn"
    assert bpftool.required is False
    assert "needed for: bpf_test_run, lab_veth" in bpftool.detail
    assert report.exit_code == 0


def test_missing_backend_tool_fails_when_that_backend_is_chosen() -> None:
    report = run_checks(make_ctx(tools=("clang", "ip")), backend="bpf_test_run")

    bpftool = by_id(report)["tools.bpftool"]
    assert bpftool.status == "fail"
    assert bpftool.required is True
    assert report.exit_code == 3


@pytest.mark.parametrize(
    ("backend", "missing", "status", "exit_code"),
    [
        ("bpf_test_run", "clang", "warn", 0),
        ("bpf_test_run", "ip", "warn", 0),
        ("lab_veth", "ip", "fail", 3),
        ("lab_veth", "clang", "warn", 0),
    ],
)
def test_backend_decides_what_is_required(
    backend: str, missing: str, status: str, exit_code: int
) -> None:
    tools = [tool for tool in ALL_TOOLS if tool != missing]

    report = run_checks(make_ctx(tools=tools), backend=backend)

    assert by_id(report)[f"tools.{missing}"].status == status
    assert report.exit_code == exit_code


def test_optional_check_says_why_it_is_optional() -> None:
    clang = by_id(run_checks(make_ctx(tools=("bpftool", "ip"))))["tools.clang"]

    assert clang.status == "warn"
    assert clang.detail == "clang not found on PATH (needed only to build BPF programs)"


def test_strict_turns_warnings_into_exit_3_without_rewriting_statuses() -> None:
    report = run_checks(make_ctx(tools=("bpftool", "ip")), strict=True)

    assert by_id(report)["tools.clang"].status == "warn"
    assert report.summary.fail == 0
    assert report.strict is True
    assert report.exit_code == 3


def test_a_check_that_crashes_becomes_a_warning() -> None:
    def broken(ctx: CheckContext) -> Finding:
        raise RuntimeError("bug in check")

    checks = (Check("demo.broken", "Broken demo check", frozenset({"all"}), broken),)

    report = run_checks(make_ctx(), checks=checks)

    (result,) = report.checks
    assert result.status == "warn"
    assert "could not run" in result.detail
    assert "RuntimeError: bug in check" in result.detail
    assert report.exit_code == 0


def test_non_ok_check_result_needs_a_remediation() -> None:
    with pytest.raises(ValidationError, match="remediation"):
        CheckResult(id="x", title="X", status="warn", required=False, detail="d", remediation=None)
    CheckResult(id="x", title="X", status="ok", required=False, detail="d", remediation=None)


def test_check_ids_are_unique_and_backends_are_known() -> None:
    ids = [check.id for check in CHECKS]
    assert len(ids) == len(set(ids))
    for check in CHECKS:
        assert check.required_for <= {"all", *KNOWN_BACKENDS}


@pytest.mark.skipif(not CLI_SPEC.exists(), reason="docs/ is not shipped in the sdist")
def test_check_ids_come_from_the_cli_spec_table() -> None:
    text = CLI_SPEC.read_text(encoding="utf-8")
    section = text[text.index("### 3.1") : text.index("### 3.2")]
    spec_ids = set(re.findall(r"^\| `([a-z_]+\.[a-z_]+)` \|", section, re.MULTILINE))
    assert {check.id for check in CHECKS} <= spec_ids


def test_json_report_follows_the_schema() -> None:
    report = run_checks(make_ctx(tools=("bpftool", "ip")), backend="bpf_test_run")

    document = json.loads(report.to_json())

    assert list(document) == [
        "kind",
        "schema_version",
        "tool",
        "backend",
        "strict",
        "checks",
        "summary",
        "exit_code",
    ]
    assert document["kind"] == "netbench.doctor"
    assert document["schema_version"] == "1.0"
    assert document["tool"] == {"name": "netbench-ci", "version": __version__}
    assert document["backend"] == "bpf_test_run"
    assert document["summary"] == {"ok": len(CHECKS) - 1, "warn": 1, "fail": 0, "skip": 0}
    assert list(document["checks"][0]) == [
        "id",
        "title",
        "status",
        "required",
        "detail",
        "remediation",
    ]
    assert report.to_json().startswith('{\n  "kind"')


def test_text_report() -> None:
    report = run_checks(make_ctx(tools=("bpftool", "ip")), backend="bpf_test_run")

    text = render_text(report, color=False)

    lines = text.splitlines()
    assert lines[0] == f"NetBench CI {__version__} — doctor (backend: bpf_test_run)"
    assert re.match(r"^  ok    platform\.linux +Linux 6\.8\.0-45-generic x86_64$", lines[1])
    clang = next(i for i, line in enumerate(lines) if "tools.clang" in line)
    assert lines[clang].startswith("  warn  tools.clang")
    assert lines[clang + 1].startswith("        → ")
    assert lines[-1] == f"Summary: {len(CHECKS) - 1} ok, 1 warn, 0 fail, 0 skip → exit 0"
    assert "\033[" not in text
    assert "\033[" in render_text(report, color=True)


def test_text_report_explains_strict() -> None:
    report = run_checks(make_ctx(tools=("bpftool", "ip")), strict=True)
    assert (
        render_text(report, color=False)
        .splitlines()[-1]
        .endswith("→ exit 3 (--strict: warnings count as failures)")
    )


@pytest.fixture
def fake_host(monkeypatch: pytest.MonkeyPatch) -> list[CheckContext]:
    """Make ``netbench doctor`` see a fake host; tests can change it through the list."""
    hosts = [make_ctx()]
    monkeypatch.setattr(CheckContext, "from_host", classmethod(lambda cls: hosts[0]))
    return hosts


def test_cli_json_is_the_only_thing_on_stdout_even_at_debug(
    fake_host: list[CheckContext], capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["doctor", "--json", "-vv"]) == 0

    out, err = capsys.readouterr()
    assert json.loads(out)["kind"] == "netbench.doctor"
    assert "debug: check platform.linux: ok" in err


def test_cli_text_and_exit_code_on_non_linux(
    fake_host: list[CheckContext], capsys: pytest.CaptureFixture[str]
) -> None:
    fake_host[0] = make_ctx(system="Darwin")

    assert cli.main(["doctor"]) == 3
    assert "fail  platform.linux" in capsys.readouterr().out


def test_cli_backend_and_strict_options(
    fake_host: list[CheckContext], capsys: pytest.CaptureFixture[str]
) -> None:
    fake_host[0] = make_ctx(tools=("clang", "ip"))

    assert cli.main(["doctor"]) == 0
    assert cli.main(["doctor", "--strict"]) == 3
    assert cli.main(["doctor", "--backend", "bpf_test_run"]) == 3
    capsys.readouterr()
    cli.main(["doctor", "--json", "--backend", "bpf_test_run"])
    assert json.loads(capsys.readouterr().out)["backend"] == "bpf_test_run"


def test_cli_backend_choices_match_the_doctor() -> None:
    assert cli.BACKENDS == KNOWN_BACKENDS


def test_cli_unknown_backend_is_a_usage_error(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["doctor", "--backend", "nope"]) == 2
    assert "invalid choice" in capsys.readouterr().err


def test_doctor_is_read_only_and_needs_no_root(fake_host: list[CheckContext]) -> None:
    # The framework checks run no commands; T1.2 adds version probes through procs only.
    run_checks(fake_host[0])
    assert isinstance(fake_host[0].procs, FakeRunner)
    assert fake_host[0].procs.calls == []
