# Covers: FR-CLI-002, FR-CLI-006, FR-CFG-009, FR-RUN-001, FR-RUN-010, FR-RUN-011, FR-SAFE-001
# Covers: FR-SAFE-003, FR-SAFE-006, F-32
"""``netbench run`` with a fake backend: every exit code, the plan, ``--json`` and the summary."""

import io
import json
import os
import subprocess
import sys
import tempfile
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from helpers.fake_adapter import FakeAdapter
from helpers.run_host import FS, RUN_ID, fake_host

from netbench_ci import __version__, cli, runner, scenario
from netbench_ci.adapters import registry
from netbench_ci.adapters.base import MeasuredValue, PlannedAction, RunPlan
from netbench_ci.errors import HostEnvironmentError
from netbench_ci.resources import Resource
from netbench_ci.results.io import load_document
from netbench_ci.results.models import CheckResult, PlanReport, Result
from netbench_ci.safety import PRIVILEGES_CHECK_ID

SCENARIO = """
schema_version: 1
name: fake-run
backend: fake
packets:
  - name: a
    template: ipv4_udp
    expect_action: XDP_PASS
  - name: bb
    template: ipv4_udp
    size: 128
run:
  warmup_samples: 2
  samples: 5
  loads: 1  # these tests pin one load; the repeated-loads tests set their own
metrics: [fake_ns]
"""
PIN = "/sys/fs/bpf/netbench-1a2b3c4d"


class Bench:
    """A working directory with ``scenario.yaml``, a fake backend and a fake host."""

    def __init__(self, path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.path = path
        self.monkeypatch = monkeypatch
        self.adapter: FakeAdapter = FakeAdapter()
        self.host = fake_host()
        monkeypatch.chdir(path)
        monkeypatch.setattr(tempfile, "tempdir", str(path / "tmp"))  # crash logs stay here
        (path / "tmp").mkdir()
        (path / "scenario.yaml").write_text(SCENARIO, encoding="utf-8")
        monkeypatch.setitem(registry._REGISTRY, "fake", lambda: self.adapter)  # type: ignore[arg-type]
        monkeypatch.setattr(runner.Host, "of_this_process", classmethod(lambda cls: self.host))

    def use(self, adapter: FakeAdapter, **host: Any) -> None:
        self.adapter = adapter
        if host:
            self.host = fake_host(**host)

    def scenario(self, text: str) -> None:
        (self.path / "scenario.yaml").write_text(text, encoding="utf-8")

    def results(self) -> list[Path]:
        return sorted((self.path / ".netbench" / "results").glob("*.json"))

    def result(self) -> Result:
        (path,) = self.results()
        document = load_document(path, expect=["netbench.result"], source=str(path))
        assert isinstance(document, Result)
        return document


@pytest.fixture
def bench(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Bench:
    return Bench(tmp_path, monkeypatch)


def run(*argv: str) -> int:
    return cli.main(["run", "scenario.yaml", *argv])


def check(id_: str, status: Any, detail: str = "detail") -> CheckResult:
    return CheckResult(
        id=id_,
        title=id_,
        status=status,
        required=True,
        detail=detail,
        remediation=None if status == "ok" else f"fix {id_}",
    )


class NeedsPrivileges(FakeAdapter):
    def plan(self, scenario: object, run_id: str) -> RunPlan:
        return RunPlan(
            actions=(PlannedAction("create", f"pin dir {PIN}", changes_host=True),),
            required_capabilities=frozenset({"CAP_BPF", "CAP_NET_ADMIN"}),
        )

    def probe(self, ctx_root: Path, procs: object) -> list[CheckResult]:
        return [check("bpf.fs", "ok"), check(PRIVILEGES_CHECK_ID, "fail", "not root")]


class ChangesSysctl(FakeAdapter):
    def plan(self, scenario: object, run_id: str) -> RunPlan:
        return RunPlan(
            actions=(
                PlannedAction(
                    "sysctl",
                    "set net.core.bpf_jit_harden to 0",
                    changes_host=True,
                    requires_opt_in="--allow-sysctl",
                ),
            ),
            required_capabilities=frozenset(),
        )


class CleanupFails(FakeAdapter):
    def setup(self, scenario: object, ctx: Any) -> None:
        def clean() -> Any:
            raise OSError("busy")

        ctx.tracker.register(Resource("bpffs_pin_dir", PIN, clean, f"sudo rm -rf {PIN}"))
        super().setup(scenario, ctx)


class Buggy(FakeAdapter):
    def run_sample(self, scenario: object, ctx: Any, index: int, phase: str, case: str) -> Any:
        if index == 3:
            raise RuntimeError("an adapter bug")
        return super().run_sample(scenario, ctx, index, phase, case)


def no_process(monkeypatch: pytest.MonkeyPatch) -> None:
    def forbidden(*args: object, **kwargs: object) -> None:
        raise AssertionError("this must not start a process")

    monkeypatch.setattr(subprocess, "Popen", forbidden)


# --- the dry run: the plan, nothing else ---------------------------------------------------------


def test_a_dry_run_prints_the_header_and_the_plan_and_changes_nothing(
    bench: Bench, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    no_process(monkeypatch)

    assert run("--dry-run") == 0

    out, err = capsys.readouterr()
    assert out.splitlines() == [
        f"NetBench CI {__version__} — run fake-run (backend fake)",
        "Plan",
        "  privileges  none",
        f"  create      create fake resource for {RUN_ID}",
        "  exec        fake run",
        "  cleanup     remove fake resource",
    ]
    assert err == ""
    assert bench.adapter.calls == []
    assert sorted(path.name for path in bench.path.iterdir()) == ["scenario.yaml", "tmp"]


def test_a_dry_run_without_privileges_shows_the_plan_and_exits_0(
    bench: Bench, capsys: pytest.CaptureFixture[str]
) -> None:
    # ADR-0010: the backend probe's privilege check does not stop a dry run.
    bench.use(NeedsPrivileges(), root=FS / "ubuntu2404-nonroot")

    assert run("--dry-run") == 0

    out = capsys.readouterr().out
    assert "  privileges  CAP_BPF, CAP_NET_ADMIN (missing: CAP_BPF, CAP_NET_ADMIN)\n" in out
    assert f"  create      pin dir {PIN}\n" in out


def test_a_dry_run_with_json_prints_one_plan_document_only(
    bench: Bench, capsys: pytest.CaptureFixture[str]
) -> None:
    bench.use(NeedsPrivileges(), root=FS / "ubuntu2404-nonroot")

    assert run("--dry-run", "--json") == 0

    out, err = capsys.readouterr()
    plan = PlanReport.model_validate_json(out)
    assert plan.kind == "netbench.plan"
    assert plan.run_id == RUN_ID
    assert plan.privileges.missing == ["CAP_BPF", "CAP_NET_ADMIN"]
    assert out.endswith("}\n")
    assert err == ""


def test_any_other_failed_probe_is_exit_3_before_the_plan(
    bench: Bench, capsys: pytest.CaptureFixture[str]
) -> None:
    class Broken(FakeAdapter):
        def probe(self, ctx_root: Path, procs: object) -> list[CheckResult]:
            return [check("bpf.fs", "fail", "bpffs is not mounted")]

    bench.use(Broken())

    assert run("--dry-run") == 3

    out, err = capsys.readouterr()
    assert out == ""
    assert "bpffs is not mounted" in err
    assert "hint: fix bpf.fs" in err


# --- a run that works -----------------------------------------------------------------------------


def test_a_run_prints_the_plan_the_samples_each_case_cleanup_and_the_result(
    bench: Bench, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run() == 0

    out, err = capsys.readouterr()
    (path,) = bench.results()
    lines = out.splitlines()
    assert lines[0] == f"NetBench CI {__version__} — run fake-run (backend fake)"
    assert lines[1] == "Plan"
    assert lines[6:] == [
        "Warm-up 4/4 · Measure 10/10",
        "  case a   fake_ns  median 10 ns  IQR 0 ns  CV 0.0%  n=5  action XDP_PASS ✓",
        "  case bb  fake_ns  median 10 ns  IQR 0 ns  CV 0.0%  n=5  action XDP_PASS",
        "Cleanup not needed",
        f"Result {Path('.netbench/results') / path.name}",
    ]
    assert err == ""
    result = bench.result()
    assert result.run.status == "success"
    assert result.run.exit_code == 0


def test_a_run_with_json_prints_only_the_result_and_the_text_goes_to_stderr(
    bench: Bench, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run("--json") == 0

    out, err = capsys.readouterr()
    (path,) = bench.results()
    assert json.loads(out) == json.loads(path.read_text(encoding="utf-8"))
    assert json.loads(out)["kind"] == "netbench.result"
    assert "Plan\n" in err
    assert "Warm-up 4/4 · Measure 10/10\n" in err
    assert f"Result {Path('.netbench/results') / path.name}\n" in err


def test_overrides_are_applied_before_validation_and_recorded(
    bench: Bench, capsys: pytest.CaptureFixture[str]
) -> None:
    pinned: list[set[int]] = []
    bench.use(FakeAdapter(), set_affinity=pinned.append)

    argv = ("--samples", "6", "--loads", "3", "--warmup", "1", "--repeat", "7", "--cpu", "2")
    assert run(*argv) == 0

    result = bench.result()
    assert result.run.overrides.model_dump() == {
        "samples": 6,
        "loads": 3,
        "warmup_samples": 1,
        "repeat": 7,
        "cpu": 2,
    }
    assert result.scenario.normalized["run"]["samples"] == 6
    assert result.scenario.normalized["run"]["loads"] == 3
    assert result.scenario.normalized["run"]["repeat"] == 7
    assert len(result.cases[0].metrics[0].values) == 6
    assert pinned[0] == {2}
    # One warm-up sample per case and load: 2 cases, 3 loads.
    assert "Warm-up 6/6 · Measure 12/12" in capsys.readouterr().out


@pytest.mark.parametrize(
    "argv",
    [
        ["--samples", "0"],
        ["--loads", "0"],
        ["--loads", "6"],  # more loads than samples
        ["--warmup", "-1"],
        ["--repeat", "0"],
        ["--cpu", "-1"],
    ],
)
def test_an_override_the_scenario_would_refuse_is_exit_2(
    bench: Bench, capsys: pytest.CaptureFixture[str], argv: list[str]
) -> None:
    assert run(*argv) == 2

    out, err = capsys.readouterr()
    assert out == ""
    assert "run." in err
    assert bench.adapter.calls == []


def test_labels_output_hostname_and_argv_reach_the_result(
    bench: Bench, capsys: pytest.CaptureFixture[str]
) -> None:
    argv = [
        "--label",
        "git_sha=abc1234",
        "--label",
        "note=a=b",
        "--output",
        "out/current.json",
        "--record-hostname",
    ]

    assert run(*argv) == 0

    document = load_document(Path("out/current.json"), expect=["netbench.result"], source="x")
    assert isinstance(document, Result)
    assert document.labels == {"git_sha": "abc1234", "note": "a=b"}
    assert document.environment.hostname == "bench-01"
    assert document.run.argv_redacted == ["netbench", "run", "scenario.yaml", *argv]
    assert capsys.readouterr().out.endswith("Result out/current.json\n")


def test_the_hostname_is_not_recorded_unless_asked(bench: Bench) -> None:
    assert run() == 0

    assert bench.result().environment.hostname is None


def test_warnings_are_shown_once_on_stderr(
    bench: Bench, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run("--samples", "3") == 0

    out, err = capsys.readouterr()
    assert err.count("below noise.min_samples") == 1
    assert "min_samples" not in out
    assert any("min_samples" in warning.message for warning in bench.result().warnings)


# --- exit 2: the input ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("argv", "message"),
    [
        (["--label", "git_sha"], "--label needs KEY=VALUE"),
        (["--label", "a=1", "--label", "a=2"], "--label a is given twice"),
        (["--label", "Bad=1"], "invalid --label"),
        (["--label", "api_token=1"], "looks like a credential"),
    ],
)
def test_a_bad_label_is_exit_2_even_in_a_dry_run(
    bench: Bench, capsys: pytest.CaptureFixture[str], argv: list[str], message: str
) -> None:
    for extra in ([], ["--dry-run"]):
        assert run(*argv, *extra) == 2

        out, err = capsys.readouterr()
        assert out == ""
        assert message in err
    assert bench.adapter.calls == []


def test_a_label_value_is_not_echoed_when_the_option_is_malformed(
    bench: Bench, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run("--label", "hunter2") == 2

    assert "hunter2" not in capsys.readouterr().err


def test_an_invalid_scenario_is_exit_2_with_nothing_on_stdout(
    bench: Bench, capsys: pytest.CaptureFixture[str]
) -> None:
    bench.scenario(SCENARIO.replace("samples: 5", "samples: zero"))

    assert run("--json") == 2

    out, err = capsys.readouterr()
    assert out == ""
    assert "run.samples" in err


def test_a_builtin_scenario_is_recorded_without_the_install_path(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Covers: FR-CFG-010 (SCENARIO_SPEC § 6 item 5)
    root = bench.path / "site-packages" / "netbench_ci" / "_builtin"
    (root / "scenarios").mkdir(parents=True)
    (root / "bpf/build").mkdir(parents=True)
    (root / "bpf/build/x.bpf.o").write_bytes(b"\x7fELF" + b"\0" * 16)
    program = "program:\n  object: ../bpf/build/x.bpf.o\n  name: p\n"
    (root / "scenarios/fake-run.yaml").write_text(SCENARIO + program, encoding="utf-8")
    monkeypatch.setattr(scenario, "packaged_builtin_root", lambda: root)

    assert cli.main(["run", "builtin:fake-run"]) == 0

    result = bench.result()
    assert result.scenario.file == "builtin:fake-run"
    assert result.program is not None
    assert result.program.object_path == "bpf/build/x.bpf.o"
    (path,) = bench.results()
    assert str(root.parent) not in path.read_text(encoding="utf-8")


def test_a_non_number_override_is_a_usage_error(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["run", "scenario.yaml", "--samples", "many"]) == 2

    assert "invalid int value" in capsys.readouterr().err


# --- exit 3: refused before anything happens ------------------------------------------------------


def test_without_privileges_the_plan_is_shown_then_exit_3_and_nothing_made(
    bench: Bench, capsys: pytest.CaptureFixture[str]
) -> None:
    bench.use(NeedsPrivileges(), root=FS / "ubuntu2404-nonroot")

    assert run() == 3

    out, err = capsys.readouterr()
    assert out.startswith(f"NetBench CI {__version__} — run fake-run")
    assert "missing privileges: CAP_BPF, CAP_NET_ADMIN" in err
    assert "hint: run it with: sudo netbench run …" in err
    assert bench.adapter.calls == []
    assert not (bench.path / ".netbench").exists()


def test_a_refused_run_with_json_prints_nothing_on_stdout(
    bench: Bench, capsys: pytest.CaptureFixture[str]
) -> None:
    bench.use(NeedsPrivileges(), root=FS / "ubuntu2404-nonroot")

    assert run("--json") == 3

    out, err = capsys.readouterr()
    assert out == ""
    assert "Plan\n" in err
    assert "missing privileges" in err


def test_an_opt_in_action_needs_its_flag_and_yes_does_not_replace_it(
    bench: Bench, capsys: pytest.CaptureFixture[str]
) -> None:
    bench.use(ChangesSysctl())

    assert run("--yes") == 3

    out, err = capsys.readouterr()
    assert "  sysctl      set net.core.bpf_jit_harden to 0  (needs --allow-sysctl)\n" in out
    assert "needs --allow-sysctl: set net.core.bpf_jit_harden to 0" in err
    assert bench.adapter.calls == []


def test_with_the_flag_and_no_terminal_a_confirmation_is_needed(
    bench: Bench, capsys: pytest.CaptureFixture[str]
) -> None:
    # FR-CLI-006: stdin is not a terminal under pytest, so the CLI must not ask.
    bench.use(ChangesSysctl())

    assert run("--allow-sysctl") == 3

    err = capsys.readouterr().err
    assert "cannot ask" in err
    assert "hint: pass --yes to confirm the plan" in err
    assert bench.adapter.calls == []


def test_with_the_flag_and_yes_the_run_goes_ahead(bench: Bench) -> None:
    bench.use(ChangesSysctl())

    assert run("--allow-sysctl", "--yes") == 0

    assert "setup" in bench.adapter.calls


class Terminal(io.StringIO):
    def isatty(self) -> bool:
        return True


@pytest.mark.parametrize(("answer", "code"), [("y\n", 0), ("yes\n", 0), ("n\n", 3), ("", 3)])
def test_on_a_terminal_the_run_asks_on_stderr(
    bench: Bench,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    answer: str,
    code: int,
) -> None:
    bench.use(ChangesSysctl())
    monkeypatch.setattr(sys, "stdin", Terminal(answer))
    monkeypatch.delenv("CI", raising=False)

    assert run("--allow-sysctl") == code

    out, err = capsys.readouterr()
    assert "This run changes state it does not own:" in err
    assert "Continue? [y/N] " in err
    assert "Continue?" not in out
    assert ("setup" in bench.adapter.calls) is (code == 0)


def test_with_ci_set_a_terminal_is_not_asked(
    bench: Bench, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    bench.use(ChangesSysctl())
    monkeypatch.setattr(sys, "stdin", Terminal("y\n"))
    monkeypatch.setenv("CI", "")

    assert run("--allow-sysctl") == 3

    assert "Continue?" not in capsys.readouterr().err


def test_a_plan_of_own_resources_never_asks(
    bench: Bench, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys, "stdin", Terminal(""))
    monkeypatch.delenv("CI", raising=False)

    assert run() == 0

    assert "Continue?" not in capsys.readouterr().err


def test_an_output_path_that_cannot_be_written_is_refused_before_the_run(
    bench: Bench, capsys: pytest.CaptureFixture[str]
) -> None:
    (bench.path / "taken").mkdir()

    assert run("--output", "taken") == 3

    assert "it is a directory" in capsys.readouterr().err
    assert bench.adapter.calls == []


# --- exit 4, 6, 130, 70: the run happened, the result tells how -----------------------------------


def test_a_wrong_action_is_exit_4_with_the_result_saved(
    bench: Bench, capsys: pytest.CaptureFixture[str]
) -> None:
    bench.use(FakeAdapter(actions=("XDP_DROP",)))

    assert run() == 4

    out, err = capsys.readouterr()
    assert "  case a   fake_ns  median 10 ns  IQR 0 ns  CV 0.0%  n=5  action XDP_DROP ✗ " in out
    assert "(expected XDP_PASS)" in out
    assert "error: functional check failed: a expected XDP_PASS, observed XDP_DROP" in err
    assert "hint: the program's action changed" in err
    result = bench.result()
    assert result.run.status == "failed"
    assert result.run.exit_code == 4


def test_a_failed_sample_is_exit_4_and_the_summary_says_why(
    bench: Bench, capsys: pytest.CaptureFixture[str]
) -> None:
    bench.use(FakeAdapter(fail_in="sample:1"))

    assert run() == 4

    out, err = capsys.readouterr()
    assert "Warm-up 3/4 · Measure 0/10\n" in out  # round robin: a0, bb0, then a1 failed
    assert "  case a   fake_ns  error: injected failure in sample 1" in out
    assert "action not checked (expected XDP_PASS)" in out
    assert "error: sample 1 of case a failed: injected failure in sample 1" in err
    assert bench.result().run.exit_code == 4


def test_a_failed_cleanup_is_exit_6_with_the_command_to_fix_it(
    bench: Bench, capsys: pytest.CaptureFixture[str]
) -> None:
    bench.use(CleanupFails())

    assert run() == 6

    out, err = capsys.readouterr()
    assert "Cleanup FAILED (1 of 1 resource)\n" in out
    assert "error: cleanup failed: 1 resource may remain" in err
    assert f"sudo rm -rf {PIN}" in err
    assert bench.result().run.exit_code == 6


def test_an_interrupted_run_is_exit_130_with_the_result_saved(
    bench: Bench, capsys: pytest.CaptureFixture[str]
) -> None:
    bench.use(FakeAdapter(interrupt_at="sample:3"))

    assert run("--json") == 130

    out, err = capsys.readouterr()
    assert json.loads(out)["run"]["status"] == "interrupted"
    assert "error: interrupted during measurement" in err
    assert bench.result().run.exit_code == 130
    assert "teardown" in bench.adapter.calls


def test_a_bug_in_the_run_is_exit_70_with_a_crash_log_and_the_result(
    bench: Bench, capsys: pytest.CaptureFixture[str]
) -> None:
    bench.use(Buggy())

    assert run() == 70

    out, err = capsys.readouterr()
    (log,) = (bench.path / "tmp").glob("netbench-crash-*.log")
    assert "RuntimeError: an adapter bug" in log.read_text(encoding="utf-8")
    assert "error: internal error (RuntimeError: an adapter bug)" in err
    assert err.rstrip("\n").endswith(f"with the crash log: {log}")
    assert "Result .netbench/results/" in out
    assert bench.result().run.exit_code == 70


def test_a_result_that_cannot_be_saved_is_shown_once_and_still_printed_as_json(
    bench: Bench, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(document: object, path: Path) -> None:
        raise HostEnvironmentError("cannot write it", hint="free some space")

    monkeypatch.setattr(runner, "save_document", refuse)

    assert run("--json") == 3

    out, err = capsys.readouterr()
    assert json.loads(out)["run"]["status"] == "success"
    assert "Result not saved\n" in err
    assert err.count("cannot write it") == 1
    assert "hint: free some space" in err


# --- under sudo -----------------------------------------------------------------------------------


@pytest.mark.skipif(os.geteuid() == 0, reason="the test user plays SUDO_UID")
def test_under_sudo_the_files_go_back_to_the_user(bench: Bench) -> None:
    changed: list[Path] = []

    def fchown(descriptor: int, uid: int, gid: int) -> None:
        changed.append(Path(f"/proc/self/fd/{descriptor}").readlink())

    sudo = {"SUDO_UID": str(os.geteuid()), "SUDO_GID": str(os.getegid())}
    bench.use(FakeAdapter(), euid=lambda: 0, environ=sudo, fchown=fchown)

    assert run() == 0

    assert bench.path / ".netbench" in changed
    assert bench.results()[0] in changed
    assert bench.path not in changed


# --- found by the independent review (T2.9) --------------------------------------


class BrokenTextError(Exception):
    def __str__(self) -> str:
        raise RuntimeError("no text")


@pytest.mark.parametrize("output", ["scenario.yaml", "./scenario.yaml", "frame.bin"])
def test_output_may_not_overwrite_a_file_the_scenario_reads(
    bench: Bench, capsys: pytest.CaptureFixture[str], output: str
) -> None:
    (bench.path / "frame.bin").write_bytes(bytes(64))
    bench.scenario(
        SCENARIO.replace("    size: 128\n", "    size: 128\n  - name: raw\n    file: frame.bin\n")
    )
    before = {name: (bench.path / name).read_bytes() for name in ("scenario.yaml", "frame.bin")}

    assert run("--output", output) == 2

    assert "is a file the scenario reads" in capsys.readouterr().err
    assert {name: (bench.path / name).read_bytes() for name in before} == before
    assert bench.adapter.calls == []


def test_a_bug_with_unprintable_text_still_shows_the_cleanup_failure_and_keeps_exit_6(
    bench: Bench, capsys: pytest.CaptureFixture[str]
) -> None:
    class Both(CleanupFails):
        def run_sample(self, scenario: object, ctx: Any, index: int, phase: str, case: str) -> Any:
            raise BrokenTextError

    bench.use(Both())

    assert run() == 6

    err = capsys.readouterr().err
    assert "internal error (BrokenTextError: its message cannot be shown)" in err
    assert "error: cleanup failed: 1 resource may remain" in err
    assert f"sudo rm -rf {PIN}" in err
    assert bench.result().run.exit_code == 6


def test_a_bug_after_a_backend_failure_shows_the_cause_too(
    bench: Bench, capsys: pytest.CaptureFixture[str]
) -> None:
    class Teardown(FakeAdapter):
        def teardown(self, ctx: Any) -> None:
            raise RuntimeError("teardown bug")

    bench.use(Teardown(fail_in="setup"))

    assert run() == 70

    err = capsys.readouterr().err
    assert "error: injected failure in setup" in err
    assert "error: internal error (RuntimeError: teardown bug)" in err


def test_the_text_of_a_bug_cannot_forge_a_line_or_send_escape_codes(
    bench: Bench, capsys: pytest.CaptureFixture[str]
) -> None:
    class Hostile(FakeAdapter):
        def run_sample(self, scenario: object, ctx: Any, index: int, phase: str, case: str) -> Any:
            raise RuntimeError("x\nCleanup ok (0 resources)\x1b[2J" + "y" * 5000)

    bench.use(Hostile())

    assert run() == 70

    err = capsys.readouterr().err
    assert "\x1b" not in err
    assert "\nCleanup ok (0 resources)" not in err
    assert "x\\nCleanup ok (0 resources)\\x1b[2J" in err
    assert len(max(err.splitlines(), key=len)) < 1100


# --- the summary ----------------------------------------------------------------------------------


def test_text_from_the_backend_cannot_forge_or_hide_a_summary_line(
    bench: Bench, capsys: pytest.CaptureFixture[str]
) -> None:
    class Hostile(FakeAdapter):
        def run_sample(self, scenario: object, ctx: Any, index: int, phase: str, case: str) -> Any:
            outcome = super().run_sample(scenario, ctx, index, phase, case)
            reason = "bad\x1b[2J\nCleanup ok (0 resources)‮"
            value = MeasuredValue("fake_ns", None, "error", reason)
            return replace(outcome, values=(value,), ok=False, error=reason)

    bench.use(Hostile())

    assert run() == 4

    out, err = capsys.readouterr()
    assert "\x1b" not in out + err
    assert "‮" not in out + err
    assert "\nCleanup ok (0 resources)" not in out + err
    assert "\\x1b[2J\\nCleanup ok (0 resources)\\u202e" in out


def test_the_cleanup_line_counts_the_resources(
    bench: Bench, capsys: pytest.CaptureFixture[str]
) -> None:
    class TwoResources(FakeAdapter):
        def setup(self, scenario: object, ctx: Any) -> None:
            for name in ("one", "two"):
                ctx.tracker.register(
                    Resource("bpffs_pin_dir", f"{PIN}-{name}", lambda: "removed", "x")
                )
            super().setup(scenario, ctx)

    bench.use(TwoResources())

    assert run() == 0

    assert "\nCleanup ok (2 resources)\n" in capsys.readouterr().out
