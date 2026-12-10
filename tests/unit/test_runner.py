# Covers: FR-RUN-001, FR-RUN-002, FR-RUN-003, FR-RUN-004, FR-RUN-008, FR-RUN-009, FR-RUN-010
# Covers: FR-RUN-011, FR-RUN-013, FR-SAFE-001, FR-SAFE-005, FR-SAFE-006, NFR-REL-002, NFR-SEC-004
"""The run lifecycle with a fake adapter: every phase, every way it can end."""

import logging
import math
import os
import signal
import subprocess
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime
from io import StringIO
from pathlib import Path
from typing import Any

import pytest
from helpers.fake_adapter import FakeAdapter
from helpers.run_host import FS, RUN_ID, clock, fake_host

from netbench_ci import doctor, runner
from netbench_ci.adapters.base import MeasuredValue, PlannedAction, RunPlan, SampleOutcome
from netbench_ci.environment import Uname
from netbench_ci.errors import BackendError, CleanupError, HostEnvironmentError, InputError
from netbench_ci.exit_codes import ExitCode
from netbench_ci.logsetup import configure_logging
from netbench_ci.resources import Resource, SignalState
from netbench_ci.results import io
from netbench_ci.results.models import CheckResult, Result
from netbench_ci.runner import Host, RunOptions, execute, prepare, redact_argv
from netbench_ci.safety import PRIVILEGES_CHECK_ID, Grants
from netbench_ci.scenario import LoadedScenario, Overrides, load_scenario
from netbench_ci.workspace import foreign_owner

PIN = "/sys/fs/bpf/netbench-1a2b3c4d"
SCENARIO = """
schema_version: 1
name: fake-run
backend: fake
packets:
  - name: a
    template: ipv4_udp
    expect_action: XDP_PASS
  - name: b
    template: ipv4_udp
    size: 128
run:
  warmup_samples: 2
  samples: 5
  loads: 1  # these tests pin one load; the repeated-loads tests set their own
"""


@pytest.fixture
def scenario(tmp_path: Path) -> LoadedScenario:
    return scenario_from(tmp_path, SCENARIO)


def scenario_from(tmp_path: Path, text: str, overrides: Overrides | None = None) -> LoadedScenario:
    path = tmp_path / "scenario.yaml"
    path.write_text(text, encoding="utf-8")
    return load_scenario(
        path, backends={"fake": FakeAdapter.info}, overrides=overrides, source="scenario.yaml"
    )


def run(
    scenario: LoadedScenario,
    tmp_path: Path,
    adapter: Any = None,
    host: Host | None = None,
    **options: Any,
) -> runner.RunOutcome:
    host = fake_host() if host is None else host
    prepared = prepare(scenario, FakeAdapter() if adapter is None else adapter, host)
    return execute(prepared, RunOptions(workdir=tmp_path / "work", **options), host)


# --- the plan: read-only, and what a dry run is --------------------------------------------------


def test_prepare_has_no_side_effects(
    scenario: LoadedScenario, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def forbidden(*args: object, **kwargs: object) -> None:
        raise AssertionError("a dry run must not start a process")

    monkeypatch.setattr(subprocess, "Popen", forbidden)
    work = tmp_path / "empty"
    work.mkdir()
    monkeypatch.chdir(work)
    adapter = FakeAdapter()

    prepared = prepare(scenario, adapter, fake_host())

    assert prepared.report.kind == "netbench.plan"
    assert prepared.report.scenario == "fake-run"
    assert prepared.report.backend == "fake"
    assert prepared.run_id == RUN_ID
    assert [action.kind for action in prepared.report.actions] == ["create", "exec", "cleanup"]
    assert adapter.calls == []
    assert list(work.iterdir()) == []


class NeedsPrivileges(FakeAdapter):
    def plan(self, scenario: object, run_id: str) -> RunPlan:
        return RunPlan(
            actions=(PlannedAction("create", f"pin dir {PIN}", changes_host=True),),
            required_capabilities=frozenset({"CAP_BPF", "CAP_NET_ADMIN"}),
        )

    def probe(self, ctx_root: Path, procs: object) -> list[CheckResult]:
        return [check("bpf.fs", "ok"), check(PRIVILEGES_CHECK_ID, "fail", "not root")]


def check(id_: str, status: Any, detail: str = "detail") -> CheckResult:
    return CheckResult(
        id=id_,
        title=id_,
        status=status,
        required=True,
        detail=detail,
        remediation=None if status == "ok" else f"fix {id_}",
    )


def test_a_dry_run_works_without_privileges_and_a_real_run_is_refused(
    scenario: LoadedScenario, tmp_path: Path
) -> None:
    adapter = NeedsPrivileges()
    host = fake_host(root=FS / "ubuntu2404-nonroot")

    prepared = prepare(scenario, adapter, host)

    assert prepared.report.privileges.status == "missing"
    with pytest.raises(HostEnvironmentError, match="missing privileges"):
        execute(prepared, RunOptions(workdir=tmp_path / "work"), host)
    assert adapter.calls == []
    assert not (tmp_path / "work").exists()


def test_the_doctor_has_the_check_that_a_dry_run_lets_through() -> None:
    assert PRIVILEGES_CHECK_ID in {item.id for item in doctor.CHECKS}


def test_any_other_failed_probe_stops_the_run_before_the_plan(scenario: LoadedScenario) -> None:
    class Broken(FakeAdapter):
        def probe(self, ctx_root: Path, procs: object) -> list[CheckResult]:
            return [check("bpf.fs", "fail", "bpffs is not mounted")]

    with pytest.raises(HostEnvironmentError) as caught:
        prepare(scenario, Broken(), fake_host())

    assert "bpffs is not mounted" in str(caught.value)
    assert caught.value.hint == "fix bpf.fs"


def test_a_probe_warning_reaches_the_result(scenario: LoadedScenario, tmp_path: Path) -> None:
    class Warns(FakeAdapter):
        def probe(self, ctx_root: Path, procs: object) -> list[CheckResult]:
            return [check("bpf.jit", "warn", "JIT is hardened")]

    outcome = run(scenario, tmp_path, Warns())

    assert {"code": "bpf.jit", "message": "JIT is hardened"} in [
        warning.model_dump() for warning in outcome.result.warnings
    ]


# --- a good run ----------------------------------------------------------------------------------


def test_a_good_run_is_recorded_completely(scenario: LoadedScenario, tmp_path: Path) -> None:
    outcome = run(
        scenario,
        tmp_path,
        FakeAdapter(values=[20.0, 30.0, 10.0, 11.0, 12.0, 13.0, 14.0]),
        labels={"git_sha": "abc"},
        argv=["netbench", "run", "scenario.yaml"],
    )

    result = outcome.result
    assert outcome.exit_code == ExitCode.OK
    assert result.run.status == "success"
    assert result.run.exit_code == 0
    assert result.run.error is None
    assert result.run.id == RUN_ID
    assert result.run.started_at == "2026-11-02T10:00:00.000Z"
    assert result.run.finished_at > result.run.started_at
    assert result.run.argv_redacted == ["netbench", "run", "scenario.yaml"]
    assert result.tool.name == "netbench-ci"
    assert result.labels == {"git_sha": "abc"}
    assert result.scenario.name == "fake-run"
    assert result.scenario.file == "scenario.yaml"
    assert result.scenario.config_sha256 == scenario.config_sha256
    assert result.scenario.comparability_sha256 == scenario.comparability_sha256
    assert result.scenario.normalized["run"]["samples"] == 5
    assert result.program is None
    assert result.backend.name == "fake"
    assert result.backend.adapter_version == "test"
    assert result.environment.end is not None
    assert result.cleanup.status == "not_needed"
    assert outcome.cleanup_error is None
    assert outcome.save_error is None
    assert outcome.unexpected is None
    assert [case.name for case in result.cases] == ["a", "b"]
    assert result.cases[1].packet_size == 128
    assert result.cases[0].packet_sha256 == scenario.normalized.packets[0].sha256


def test_warm_up_values_are_kept_apart_and_left_out_of_the_summary(
    scenario: LoadedScenario, tmp_path: Path
) -> None:
    outcome = run(
        scenario, tmp_path, FakeAdapter(values=[900.0, 800.0, 10.0, 20.0, 30.0, 40.0, 50.0])
    )

    metric = outcome.result.cases[0].metrics[0]
    assert metric.name == "fake_ns"
    assert metric.warmup_values == [900.0, 800.0]
    assert metric.values == [10.0, 20.0, 30.0, 40.0, 50.0]
    assert metric.summary is not None
    assert metric.summary.n == 5
    assert metric.summary.median == 30.0
    assert metric.summary.max == 50.0


def test_metrics_carry_everything_the_spec_asks_for(
    scenario: LoadedScenario, tmp_path: Path
) -> None:
    metrics = run(scenario, tmp_path).result.cases[0].metrics

    assert [(m.name, m.unit, m.direction, m.derived, m.status) for m in metrics] == [
        ("fake_ns", "ns", "lower_is_better", False, "available"),
        ("fake_mpps", "Mpps", "higher_is_better", True, "available"),
        ("fake_action", "action", "informational", False, "available"),
        ("fake_extra", "ns", "lower_is_better", False, "available"),
    ]
    # The adapter's resolution is recorded per metric; a derived metric has none of its own.
    assert [m.resolution for m in metrics] == [0.5, None, None, None]


def test_a_primary_metric_the_scenario_did_not_select_is_left_out(tmp_path: Path) -> None:
    loaded = scenario_from(tmp_path, SCENARIO + "metrics: [fake_ns]\n")

    metrics = run(loaded, tmp_path).result.cases[0].metrics

    assert [metric.name for metric in metrics] == ["fake_ns", "fake_mpps", "fake_action"]


def test_a_derived_metric_is_computed_per_sample(scenario: LoadedScenario, tmp_path: Path) -> None:
    outcome = run(
        scenario, tmp_path, FakeAdapter(values=[100.0, 200.0, 10.0, 20.0, 40.0, 50.0, 80.0])
    )

    derived = outcome.result.cases[0].metrics[1]
    assert derived.warmup_values == [10.0, 5.0]
    assert derived.values == [100.0, 50.0, 25.0, 20.0, 12.5]
    assert derived.summary is not None
    assert derived.summary.median == 25.0


def test_a_derived_metric_that_cannot_be_computed_is_invalid_not_a_number(
    scenario: LoadedScenario, tmp_path: Path
) -> None:
    outcome = run(scenario, tmp_path, FakeAdapter(values=[0.0]))

    derived = outcome.result.cases[0].metrics[1]
    assert derived.status == "invalid"
    assert derived.reason
    assert derived.values == []
    assert derived.summary is None
    assert_failed(outcome, ExitCode.BACKEND_FAILURE, "fake_mpps")


def test_a_text_metric_has_no_summary(scenario: LoadedScenario, tmp_path: Path) -> None:
    action = run(scenario, tmp_path).result.cases[0].metrics[2]

    assert action.values == ["XDP_PASS"] * 5
    assert action.warmup_values == ["XDP_PASS"] * 2
    assert action.summary is None


class Recording(FakeAdapter):
    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.taken: list[tuple[int, str, str]] = []

    def run_sample(
        self, scenario: object, ctx: Any, index: int, phase: str, case: str
    ) -> SampleOutcome:
        self.taken.append((index, phase, case))
        return super().run_sample(scenario, ctx, index, phase, case)


def test_round_robin_runs_every_case_once_per_sample(tmp_path: Path) -> None:
    loaded = scenario_from(
        tmp_path, SCENARIO.replace("samples: 5", "samples: 2\n  order: round_robin")
    )
    adapter = Recording()

    run(loaded, tmp_path, adapter)

    assert adapter.taken == [
        (0, "warmup", "a"), (0, "warmup", "b"),
        (1, "warmup", "a"), (1, "warmup", "b"),
        (2, "measure", "a"), (2, "measure", "b"),
        (3, "measure", "a"), (3, "measure", "b"),
    ]  # fmt: skip


def test_sequential_finishes_one_case_before_the_next(tmp_path: Path) -> None:
    loaded = scenario_from(
        tmp_path, SCENARIO.replace("samples: 5", "samples: 2\n  order: sequential")
    )
    adapter = Recording()

    run(loaded, tmp_path, adapter)

    assert adapter.taken == [
        (0, "warmup", "a"), (1, "warmup", "a"), (2, "measure", "a"), (3, "measure", "a"),
        (0, "warmup", "b"), (1, "warmup", "b"), (2, "measure", "b"), (3, "measure", "b"),
    ]  # fmt: skip


def test_no_warm_up_is_fine(tmp_path: Path) -> None:
    outcome = run(
        scenario_from(tmp_path, SCENARIO.replace("warmup_samples: 2", "warmup_samples: 0")),
        tmp_path,
    )

    assert outcome.exit_code == ExitCode.OK
    assert outcome.result.cases[0].metrics[0].warmup_values == []
    assert {sample.phase for sample in outcome.result.samples} == {"measure"}


def test_every_sample_is_recorded_with_its_raw_output(
    scenario: LoadedScenario, tmp_path: Path
) -> None:
    outcome = run(scenario, tmp_path)

    samples = outcome.result.samples
    assert len(samples) == 14
    first = samples[0]
    assert (first.index, first.phase, first.case, first.status) == (0, "warmup", "a", "ok")
    assert first.elapsed_s == 0.001
    assert first.started_at.startswith("2026-11-02T10:00:")
    assert first.raw.stdout == f"runs/{RUN_ID}/samples/0000-warmup-a.stdout"
    assert first.raw.stderr == f"runs/{RUN_ID}/samples/0000-warmup-a.stderr"
    work = tmp_path / "work"
    for sample in samples:
        assert (work / sample.raw.stdout).is_file()
        assert (work / sample.raw.stderr).is_file()


def test_the_result_file_is_written_and_loads_back(
    scenario: LoadedScenario, tmp_path: Path
) -> None:
    outcome = run(scenario, tmp_path)

    assert outcome.result_path == (
        tmp_path / "work" / "results" / f"fake-run-20261102T100000Z-{RUN_ID[:8]}.json"
    )
    assert io.load_document(outcome.result_path) == outcome.result


def test_output_chooses_the_result_path(scenario: LoadedScenario, tmp_path: Path) -> None:
    target = tmp_path / "elsewhere" / "current.json"

    outcome = run(scenario, tmp_path, output=target)

    assert outcome.result_path == target
    assert target.is_file()
    assert not (tmp_path / "work" / "results").exists()


def test_cli_overrides_are_recorded(tmp_path: Path) -> None:
    loaded = scenario_from(tmp_path, SCENARIO, Overrides(samples=3, cpu=2))

    outcome = run(loaded, tmp_path)

    overrides = outcome.result.run.overrides
    assert (overrides.samples, overrides.cpu, overrides.repeat) == (3, 2, None)
    assert outcome.result.cases[0].metrics[0].summary.n == 3  # type: ignore[union-attr]


def test_scenario_warnings_reach_the_result(tmp_path: Path) -> None:
    loaded = scenario_from(tmp_path, SCENARIO.replace("samples: 5", "samples: 2"))
    assert loaded.warnings

    outcome = run(loaded, tmp_path)

    assert any(warning.code == "scenario" for warning in outcome.result.warnings)


def test_changes_during_the_run_reach_the_result(scenario: LoadedScenario, tmp_path: Path) -> None:
    loads = iter([(0.1, 0.1, 0.1), (5.0, 1.0, 1.0)])
    host = fake_host()
    host = replace(host, sources=replace(host.sources, loadavg=lambda: next(loads)))

    outcome = run(scenario, tmp_path, host=host)

    assert any(warning.code == "load_avg_increased" for warning in outcome.result.warnings)


def test_a_mean_of_zero_gives_a_warning_naming_the_case_and_metric(tmp_path: Path) -> None:
    class Cancelling(FakeAdapter):
        def run_sample(
            self, scenario: object, ctx: Any, index: int, phase: str, case: str
        ) -> SampleOutcome:
            outcome = super().run_sample(scenario, ctx, index, phase, case)
            value = MeasuredValue("fake_ns", [-1.0, 0.0, 1.0][index % 3], "available")
            return replace(outcome, values=(value, *outcome.values[1:]))

    loaded = scenario_from(
        tmp_path,
        SCENARIO.replace("warmup_samples: 2", "warmup_samples: 0").replace(
            "samples: 5", "samples: 3"
        ),
    )

    outcome = run(loaded, tmp_path, Cancelling())

    messages = [w.message for w in outcome.result.warnings if w.code == "cv_undefined"]
    assert any("case a" in message and "fake_ns" in message for message in messages)


def test_log_lines_carry_the_run_id(scenario: LoadedScenario, tmp_path: Path) -> None:
    seen: list[str] = []

    class Logging(FakeAdapter):
        def setup(self, scenario: object, ctx: Any) -> None:
            stream = StringIO()
            with configure_logging(stream=stream, verbose=1):
                logging.getLogger("netbench_ci.test").warning("hello")
            seen.append(stream.getvalue())
            super().setup(scenario, ctx)

    run(scenario, tmp_path, Logging())

    assert RUN_ID in seen[0]


def test_no_environment_variable_or_secret_argument_reaches_the_result(
    scenario: LoadedScenario, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NETBENCH_CANARY", "canary-value-1234")
    host = Host()  # the real environment snapshot and the real environment

    outcome = execute(
        prepare(scenario, FakeAdapter(), host),
        RunOptions(
            workdir=tmp_path / "work",
            argv=["netbench", "run", "s.yaml", "--secret=canary-value-1234"],
        ),
        host,
    )

    assert outcome.result_path is not None
    assert "canary-value-1234" not in outcome.result_path.read_text(encoding="utf-8")
    assert outcome.result.run.argv_redacted[-1] == "***"


@pytest.mark.parametrize(
    "labels",
    [{"api_token": "abc"}, {"db_pass": "abc"}, {"note": "password=abc"}, {"key": "abc"}],
    ids=["token", "pass", "in the value", "key"],
)
def test_a_label_that_looks_like_a_credential_is_refused_before_the_run(
    scenario: LoadedScenario, tmp_path: Path, labels: dict[str, str]
) -> None:
    adapter = FakeAdapter()

    with pytest.raises(InputError, match="credential"):
        run(scenario, tmp_path, adapter, labels=labels)

    assert_nothing_happened(adapter, tmp_path)


def test_the_hostname_is_recorded_only_when_asked_for(
    scenario: LoadedScenario, tmp_path: Path
) -> None:
    assert run(scenario, tmp_path).result.environment.hostname is None


def test_asking_for_the_hostname_records_it(scenario: LoadedScenario, tmp_path: Path) -> None:
    outcome = run(scenario, tmp_path, record_hostname=True)

    assert outcome.result.environment.hostname == "bench-01"


@pytest.mark.parametrize(
    ("argument", "kept"),
    [
        ("scenarios/a.yaml", True),
        ("git_sha=abc123", True),
        ("branch=main", True),
        ("token=abc", False),
        ("API_TOKEN=abc", False),
        ("my_secret=abc", False),
        ("password=abc", False),
        ("key=abc", False),
        ("--label=api_key=abc", False),
        ("db_pass=abc", False),
        ("pwd=abc", False),
        ("auth=abc", False),
    ],
)
def test_redaction(argument: str, kept: bool) -> None:
    assert redact_argv(["netbench", argument]) == ["netbench", argument if kept else "***"]


# --- refused before anything happens -------------------------------------------------------------


def assert_nothing_happened(adapter: FakeAdapter, tmp_path: Path) -> None:
    assert adapter.calls == []
    assert not (tmp_path / "work").exists()


class Sysctl(FakeAdapter):
    def plan(self, scenario: object, run_id: str) -> RunPlan:
        return RunPlan(
            actions=(
                PlannedAction(
                    "sysctl", "set x", changes_host=True, requires_opt_in="--allow-sysctl"
                ),
            ),
            required_capabilities=frozenset(),
        )


def test_a_missing_opt_in_stops_it_before_any_side_effect(
    scenario: LoadedScenario, tmp_path: Path
) -> None:
    adapter = Sysctl()

    with pytest.raises(HostEnvironmentError, match="--allow-sysctl"):
        run(scenario, tmp_path, adapter)

    assert_nothing_happened(adapter, tmp_path)


def test_opt_in_and_yes_let_it_run(scenario: LoadedScenario, tmp_path: Path) -> None:
    outcome = run(scenario, tmp_path, Sysctl(), grants=Grants(allow_sysctl=True, yes=True))

    assert outcome.exit_code == ExitCode.OK


def test_the_live_interface_flag_of_the_scenario_reaches_the_check(tmp_path: Path) -> None:
    class Live(FakeAdapter):
        def plan(self, scenario: object, run_id: str) -> RunPlan:
            return RunPlan(
                actions=(
                    PlannedAction(
                        "attach",
                        "attach to eth1",
                        changes_host=True,
                        requires_opt_in="--allow-live-interface",
                    ),
                ),
                required_capabilities=frozenset(),
            )

    grants = Grants(allow_live_interface=True, yes=True)
    loaded = scenario_from(tmp_path, SCENARIO)
    with pytest.raises(HostEnvironmentError, match=r"safety\.allow_live_interface"):
        run(loaded, tmp_path, Live(), grants=grants)

    allowed = scenario_from(tmp_path, SCENARIO + "safety:\n  allow_live_interface: true\n")
    assert run(allowed, tmp_path, Live(), grants=grants).exit_code == ExitCode.OK


@pytest.mark.parametrize(
    "labels",
    [{"Bad-Key": "x"}, {"": "x"}, {"note": "x" * 257}, {"note": b"x"}, {"note": "caf\udce9"}],
    ids=["uppercase", "empty", "long value", "bytes", "not UTF-8"],
)
def test_bad_labels_are_refused_before_any_side_effect(
    scenario: LoadedScenario, tmp_path: Path, labels: dict[str, str]
) -> None:
    adapter = FakeAdapter()

    with pytest.raises(InputError, match="label"):
        run(scenario, tmp_path, adapter, labels=labels)

    assert_nothing_happened(adapter, tmp_path)


def test_an_output_path_that_cannot_be_written_is_refused_first(
    scenario: LoadedScenario, tmp_path: Path
) -> None:
    blocker = tmp_path / "file"
    blocker.write_text("x")
    adapter = FakeAdapter()

    with pytest.raises(HostEnvironmentError, match="cannot write"):
        run(scenario, tmp_path, adapter, output=blocker / "result.json")

    assert_nothing_happened(adapter, tmp_path)


def test_an_output_path_that_is_a_directory_is_refused_first(
    scenario: LoadedScenario, tmp_path: Path
) -> None:
    target = tmp_path / "a-directory"
    target.mkdir()
    adapter = FakeAdapter()

    with pytest.raises(HostEnvironmentError, match="is a directory"):
        run(scenario, tmp_path, adapter, output=target)

    assert_nothing_happened(adapter, tmp_path)


def test_nothing_else_may_block_the_run_once_the_user_was_asked(
    scenario: LoadedScenario, tmp_path: Path
) -> None:
    asked: list[str] = []

    def ask(question: str) -> bool:
        asked.append(question)
        return True

    grants = Grants(allow_sysctl=True)
    with pytest.raises(InputError):
        run(scenario, tmp_path, Sysctl(), grants=grants, ask=ask, labels={"Bad": "x"})
    with pytest.raises(HostEnvironmentError, match="is a directory"):
        run(scenario, tmp_path, Sysctl(), grants=grants, ask=ask, output=tmp_path)

    assert asked == []


def test_a_workdir_owned_by_another_user_is_refused(
    scenario: LoadedScenario, tmp_path: Path
) -> None:
    (tmp_path / "work").mkdir()
    adapter = FakeAdapter()
    someone_else = os.geteuid() + 1

    with pytest.raises(HostEnvironmentError, match="owned by"):
        run(scenario, tmp_path, adapter, host=fake_host(euid=lambda: someone_else))

    assert adapter.calls == []


def test_under_sudo_the_invoking_users_workdir_is_fine(
    scenario: LoadedScenario, tmp_path: Path
) -> None:
    (tmp_path / "work").mkdir()
    host = fake_host(euid=lambda: 0, environ={"SUDO_UID": str(os.geteuid())})

    assert run(scenario, tmp_path, host=host).exit_code == ExitCode.OK


@pytest.mark.parametrize(
    ("owner", "euid", "sudo_uid", "foreign"),
    [
        (1000, 1000, None, False),
        (0, 1000, None, False),
        (0, 0, None, False),
        (1000, 0, 1000, False),
        (1001, 0, 1000, True),
        (1001, 1000, None, True),
        (1000, 0, None, True),
    ],
)
def test_who_may_own_the_workdir(
    owner: int, euid: int, sudo_uid: int | None, foreign: bool
) -> None:
    assert foreign_owner(owner, euid=euid, sudo_uid=sudo_uid) is foreign


# --- under sudo, what the run wrote goes back to the user (F-32) ----------------------------------
# The fake host says euid 0; the files really belong to the test user, who plays the sudo user.

ME = (os.geteuid(), os.getegid())
SUDO = {"SUDO_UID": str(ME[0]), "SUDO_GID": str(ME[1])}
needs_a_plain_user = pytest.mark.skipif(os.geteuid() == 0, reason="the test user plays SUDO_UID")


def chown_log(fail: str | None = None) -> tuple[list[Path], Any]:
    changed: list[Path] = []

    def fchown(descriptor: int, uid: int, gid: int) -> None:
        assert (uid, gid) == ME
        path = Path(f"/proc/self/fd/{descriptor}").readlink()
        if path.name == fail:
            raise PermissionError(1, "Operation not permitted")
        if fail == "bug":
            raise RuntimeError("bug")
        changed.append(path)

    return changed, fchown


def sudo_host(fchown: Any, environ: dict[str, str] = SUDO) -> Host:
    return fake_host(euid=lambda: 0, environ=environ, fchown=fchown)


@needs_a_plain_user
def test_under_sudo_everything_the_run_made_goes_back_children_first(
    scenario: LoadedScenario, tmp_path: Path
) -> None:
    changed, fchown = chown_log()

    outcome = run(scenario, tmp_path, host=sudo_host(fchown))

    work = tmp_path / "work"
    assert outcome.exit_code == ExitCode.OK
    assert outcome.result_path is not None
    assert set(changed) == set(work.rglob("*")) | {work}
    assert len(changed) == len(set(changed))
    for path in changed:
        for parent in path.parents:
            if parent in changed:
                assert changed.index(path) < changed.index(parent), (path, parent)
    assert tmp_path not in changed


@needs_a_plain_user
def test_under_sudo_a_directory_that_was_there_keeps_its_owner(
    scenario: LoadedScenario, tmp_path: Path
) -> None:
    work = tmp_path / "work"
    (work / "results").mkdir(parents=True)
    changed, fchown = chown_log()

    outcome = run(scenario, tmp_path, host=sudo_host(fchown))

    assert outcome.exit_code == ExitCode.OK
    assert work not in changed
    assert work / "results" not in changed
    assert work / "runs" in changed
    assert outcome.result_path in changed


@needs_a_plain_user
def test_under_sudo_new_parents_of_output_go_back_and_older_ones_do_not(
    scenario: LoadedScenario, tmp_path: Path
) -> None:
    changed, fchown = chown_log()
    output = tmp_path / "out" / "deep" / "result.json"

    run(scenario, tmp_path, host=sudo_host(fchown), output=output)

    assert (
        changed.index(output) < changed.index(output.parent) < changed.index(output.parent.parent)
    )
    assert tmp_path not in changed
    assert not (tmp_path / "work" / "results").exists()


@needs_a_plain_user
def test_under_sudo_dot_dot_in_output_never_gives_away_a_directory_that_was_there(
    scenario: LoadedScenario, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    changed, fchown = chown_log()

    outcome = run(scenario, tmp_path, host=sudo_host(fchown), output=Path("new/../r.json"))

    assert outcome.exit_code == ExitCode.OK
    assert tmp_path / "r.json" in changed
    assert tmp_path not in changed


@needs_a_plain_user
def test_under_sudo_nothing_outside_the_users_tree_changes_owner(
    scenario: LoadedScenario, tmp_path: Path
) -> None:
    # tmp_path is not the sudo user's here: like --output /etc/x.json as root.
    changed, fchown = chown_log()
    environ = {"SUDO_UID": str(ME[0] + 1), "SUDO_GID": str(ME[1])}

    outcome = run(scenario, tmp_path, host=sudo_host(fchown, environ))

    assert outcome.exit_code == ExitCode.OK
    assert changed == []


@pytest.mark.parametrize(
    ("euid", "environ"),
    [
        (lambda: 1000, SUDO),  # not root
        (lambda: 0, {}),  # root, not through sudo
        (lambda: 0, {"SUDO_UID": "0", "SUDO_GID": "0"}),
    ],
)
def test_without_a_user_behind_sudo_nothing_changes_owner(
    scenario: LoadedScenario, tmp_path: Path, euid: Any, environ: dict[str, str]
) -> None:
    changed, fchown = chown_log()

    run(scenario, tmp_path, host=fake_host(euid=euid, environ=environ, fchown=fchown))

    assert changed == []


@needs_a_plain_user
def test_a_failed_chown_is_a_warning_and_keeps_the_run_good(
    scenario: LoadedScenario, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    changed, fchown = chown_log(fail="samples")

    with caplog.at_level(logging.WARNING):
        outcome = run(scenario, tmp_path, host=sudo_host(fchown))

    assert outcome.exit_code == ExitCode.OK
    assert outcome.result_path in changed
    assert "some files stay owned by root" in caplog.text
    assert "samples: Operation not permitted" in caplog.text
    assert f"sudo chown -R {ME[0]}:{ME[1]}" in caplog.text


@needs_a_plain_user
def test_a_bug_while_giving_files_back_does_not_lose_the_outcome(
    scenario: LoadedScenario, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    _, fchown = chown_log(fail="bug")

    with caplog.at_level(logging.WARNING):
        outcome = run(scenario, tmp_path, host=sudo_host(fchown))

    assert outcome.exit_code == ExitCode.OK
    assert "RuntimeError: bug" in caplog.text


@needs_a_plain_user
def test_a_failed_run_under_sudo_still_gives_its_files_back(tmp_path: Path) -> None:
    loaded = scenario_from(tmp_path, SCENARIO)
    changed, fchown = chown_log()

    outcome = run(loaded, tmp_path, FakeAdapter(fail_in="sample:1"), host=sudo_host(fchown))

    assert outcome.exit_code == ExitCode.BACKEND_FAILURE
    assert outcome.result_path in changed
    assert tmp_path / "work" / "runs" / RUN_ID in changed


@needs_a_plain_user
def test_a_result_that_was_not_saved_is_not_given_back(
    scenario: LoadedScenario, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The review's case: --output names a file that exists, and the save fails (ENOSPC).
    output = tmp_path / "precious"
    output.write_text("precious")

    def refuse(document: Any, path: Path) -> None:
        raise HostEnvironmentError("cannot write it")

    monkeypatch.setattr(runner, "save_document", refuse)
    changed, fchown = chown_log()

    outcome = run(scenario, tmp_path, host=sudo_host(fchown), output=output)

    assert outcome.result_path is None
    assert output not in changed
    assert tmp_path / "work" / "runs" / RUN_ID in changed


# --- the CPU -------------------------------------------------------------------------------------


def affinity_log() -> tuple[list[set[int]], dict[str, Any]]:
    log: list[set[int]] = []
    return log, {
        "get_affinity": lambda: {0, 1, 2, 3},
        "set_affinity": lambda cpus: log.append(cpus),
    }


def test_the_run_is_pinned_and_the_affinity_restored(tmp_path: Path) -> None:
    loaded = scenario_from(tmp_path, SCENARIO.replace("samples: 5", "samples: 5\n  cpu: 2"))
    log, seams = affinity_log()

    class Checks(FakeAdapter):
        def setup(self, scenario: object, ctx: Any) -> None:
            assert log == [{2}]
            super().setup(scenario, ctx)

    outcome = run(loaded, tmp_path, Checks(), host=fake_host(**seams))

    assert outcome.exit_code == ExitCode.OK
    assert log == [{2}, {0, 1, 2, 3}]


def test_the_snapshot_sees_the_pinned_affinity(tmp_path: Path) -> None:
    loaded = scenario_from(tmp_path, SCENARIO.replace("samples: 5", "samples: 5\n  cpu: 2"))
    current = {0, 1, 2, 3}

    def set_affinity(cpus: set[int]) -> None:
        current.clear()
        current.update(cpus)

    host = fake_host(get_affinity=lambda: set(current), set_affinity=set_affinity)
    host = replace(host, sources=replace(host.sources, affinity=lambda: set(current)))

    outcome = run(loaded, tmp_path, host=host)

    assert outcome.result.environment.cpu.affinity == [2]
    assert current == {0, 1, 2, 3}


def test_no_cpu_in_the_scenario_leaves_the_affinity_alone(
    scenario: LoadedScenario, tmp_path: Path
) -> None:
    log, seams = affinity_log()

    run(scenario, tmp_path, host=fake_host(**seams))

    assert log == []


def test_the_affinity_is_restored_after_a_failure(tmp_path: Path) -> None:
    loaded = scenario_from(tmp_path, SCENARIO.replace("samples: 5", "samples: 5\n  cpu: 2"))
    log, seams = affinity_log()

    run(loaded, tmp_path, FakeAdapter(fail_in="setup"), host=fake_host(**seams))

    assert log == [{2}, {0, 1, 2, 3}]


@pytest.mark.parametrize(
    "error", [OSError(22, "Invalid argument"), ValueError("bad"), OverflowError()]
)
def test_a_cpu_that_cannot_be_used_is_refused(tmp_path: Path, error: Exception) -> None:
    loaded = scenario_from(tmp_path, SCENARIO.replace("samples: 5", "samples: 5\n  cpu: 99"))
    adapter = FakeAdapter()

    def refuse(cpus: set[int]) -> None:
        raise error

    with pytest.raises(HostEnvironmentError, match="CPU 99"):
        run(loaded, tmp_path, adapter, host=fake_host(set_affinity=refuse))

    assert_nothing_happened(adapter, tmp_path)


def test_a_run_on_the_real_host_works_without_root(
    scenario: LoadedScenario, tmp_path: Path
) -> None:
    # The real clock, UUIDs and environment snapshot. Only reads the host; the adapter is fake.
    host = Host()
    workdir = tmp_path / "work"

    outcome = execute(prepare(scenario, FakeAdapter(), host), RunOptions(workdir=workdir), host)

    assert outcome.exit_code == ExitCode.OK
    assert outcome.result_path is not None
    assert io.load_document(outcome.result_path) == outcome.result
    assert (workdir / "runs" / outcome.result.run.id).is_dir()


def test_real_affinity_calls_work_and_restore() -> None:
    before = os.sched_getaffinity(0)
    cpu = min(before)
    host = Host()

    host.set_affinity({cpu})
    assert host.get_affinity() == {cpu}
    host.set_affinity(before)

    assert os.sched_getaffinity(0) == before


# --- failures in each phase ----------------------------------------------------------------------


def registering(adapter_class: type[FakeAdapter], name: str = "a", status: str = "removed") -> Any:
    """A FakeAdapter subclass that registers one resource in setup and records its cleanup."""

    class Registering(adapter_class):  # type: ignore[valid-type,misc]
        cleaned: list[str]

        def __init__(self, **kwargs: Any) -> None:
            super().__init__(**kwargs)
            self.cleaned = []

        def setup(self, scenario: object, ctx: Any) -> None:
            ctx.tracker.register(
                Resource(
                    "bpffs_pin_dir",
                    f"{PIN}-{name}",
                    lambda: self._clean(status),
                    f"sudo rm -rf {PIN}-{name}",
                )
            )
            super().setup(scenario, ctx)

        def _clean(self, outcome: str) -> Any:
            self.cleaned.append(name)
            if outcome == "fail":
                raise OSError("busy")
            return outcome

    return Registering


def assert_failed(outcome: runner.RunOutcome, code: ExitCode, fragment: str) -> None:
    result = outcome.result
    assert outcome.exit_code == code
    assert result.run.exit_code == code
    assert result.run.status == "failed"
    assert result.run.error is not None
    assert fragment in result.run.error.message
    assert outcome.result_path is not None
    assert io.load_document(outcome.result_path) == result


def test_a_setup_failure_is_exit_4_with_a_result_and_cleanup(
    scenario: LoadedScenario, tmp_path: Path
) -> None:
    adapter = registering(FakeAdapter)(fail_in="setup")

    outcome = run(scenario, tmp_path, adapter)

    assert_failed(outcome, ExitCode.BACKEND_FAILURE, "injected failure in setup")
    assert outcome.result.run.error.type == "BackendError"  # type: ignore[union-attr]
    assert adapter.cleaned == ["a"]
    assert outcome.result.cleanup.status == "ok"
    assert outcome.result.samples == []
    assert "teardown" in adapter.calls
    for case in outcome.result.cases:
        assert case.checks[0].status == "skip"
        for metric in case.metrics:
            assert metric.status == "unavailable"
            assert "injected failure in setup" in str(metric.reason)
            assert metric.summary is None


def test_an_environment_error_in_setup_keeps_its_exit_code(
    scenario: LoadedScenario, tmp_path: Path
) -> None:
    class Denied(FakeAdapter):
        def setup(self, scenario: object, ctx: Any) -> None:
            raise HostEnvironmentError("the kernel said no", hint="try this")

    outcome = run(scenario, tmp_path, Denied())

    assert_failed(outcome, ExitCode.ENVIRONMENT, "the kernel said no")
    assert outcome.result.run.error.hint == "try this"  # type: ignore[union-attr]
    assert outcome.result.run.error.type == "HostEnvironmentError"  # type: ignore[union-attr]


@pytest.mark.parametrize(
    ("index", "phase"), [(0, "warmup"), (1, "warmup"), (2, "measure"), (4, "measure")]
)
def test_a_failed_sample_stops_the_run_at_once(
    scenario: LoadedScenario, tmp_path: Path, index: int, phase: str
) -> None:
    adapter = registering(FakeAdapter)(fail_in=f"sample:{index}")

    outcome = run(scenario, tmp_path, adapter)

    assert_failed(outcome, ExitCode.BACKEND_FAILURE, f"injected failure in sample {index}")
    last = outcome.result.samples[-1]
    assert (last.index, last.phase, last.status) == (index, phase, "error")
    assert last.error == f"injected failure in sample {index}"
    assert last.case == "a"
    assert adapter.calls.count(f"sample:{index}") == 1  # the second case never ran this index
    assert f"sample:{index + 1}" not in adapter.calls
    assert adapter.cleaned == ["a"]
    assert outcome.result.cases[0].metrics[0].status == "error"
    assert outcome.result.cases[0].metrics[0].values == []


def test_an_exception_from_a_sample_is_a_failed_run(
    scenario: LoadedScenario, tmp_path: Path
) -> None:
    class Raises(FakeAdapter):
        def run_sample(
            self, scenario: object, ctx: Any, index: int, phase: str, case: str
        ) -> SampleOutcome:
            raise BackendError("the program vanished")

    outcome = run(scenario, tmp_path, Raises())

    assert_failed(outcome, ExitCode.BACKEND_FAILURE, "the program vanished")


def values_adapter(value: Any, status: str = "available", ok: bool = True) -> FakeAdapter:
    class Scripted(FakeAdapter):
        def run_sample(
            self, scenario: object, ctx: Any, index: int, phase: str, case: str
        ) -> SampleOutcome:
            outcome = super().run_sample(scenario, ctx, index, phase, case)
            reason = None if status == "available" else "because"
            measured = MeasuredValue("fake_ns", value, status, reason)  # type: ignore[arg-type]
            return replace(outcome, values=(measured, *outcome.values[1:]), ok=ok)

    return Scripted()


@pytest.mark.parametrize(
    "value", [math.nan, math.inf, -math.inf, None, [1]], ids=["nan", "inf", "-inf", "none", "list"]
)
def test_a_value_that_is_not_a_number_never_becomes_one(
    scenario: LoadedScenario, tmp_path: Path, value: Any
) -> None:
    outcome = run(scenario, tmp_path, values_adapter(value))

    assert_failed(outcome, ExitCode.BACKEND_FAILURE, "fake_ns")
    metric = outcome.result.cases[0].metrics[0]
    assert metric.status == "invalid"
    assert metric.values == []
    assert metric.summary is None
    assert outcome.result.samples[-1].status == "error"


@pytest.mark.parametrize("status", ["invalid", "error"])
def test_an_invalid_or_error_value_fails_the_run(
    scenario: LoadedScenario, tmp_path: Path, status: str
) -> None:
    outcome = run(scenario, tmp_path, values_adapter(None, status))

    assert_failed(outcome, ExitCode.BACKEND_FAILURE, "because")
    assert outcome.result.cases[0].metrics[0].status == status
    assert outcome.result.cases[0].metrics[0].reason == "because"


@pytest.mark.parametrize("status", ["unsupported", "unavailable"])
def test_an_unsupported_metric_is_an_honest_answer_not_a_failure(
    scenario: LoadedScenario, tmp_path: Path, status: str
) -> None:
    outcome = run(scenario, tmp_path, values_adapter(None, status))

    assert outcome.exit_code == ExitCode.OK
    assert outcome.result.run.status == "success"
    metric, derived = outcome.result.cases[0].metrics[:2]
    assert metric.status == status
    assert metric.reason == "because"
    assert derived.status == status  # nothing to derive it from
    assert outcome.result.cases[0].metrics[3].status == "available"  # the case measured something


def test_a_failed_sample_without_a_reason_still_says_something(
    scenario: LoadedScenario, tmp_path: Path
) -> None:
    outcome = run(scenario, tmp_path, values_adapter(10.0, ok=False))

    assert outcome.exit_code == ExitCode.BACKEND_FAILURE
    assert outcome.result.samples[-1].error
    assert outcome.result.cases[0].metrics[0].status == "error"
    assert outcome.result.cases[0].metrics[0].reason == outcome.result.samples[-1].error


def test_a_metric_the_backend_did_not_report_has_a_status_and_a_reason(
    scenario: LoadedScenario, tmp_path: Path
) -> None:
    class Silent(FakeAdapter):
        def run_sample(
            self, scenario: object, ctx: Any, index: int, phase: str, case: str
        ) -> SampleOutcome:
            return replace(super().run_sample(scenario, ctx, index, phase, case), values=())

    outcome = run(scenario, tmp_path, Silent())

    metric = outcome.result.cases[0].metrics[0]
    assert metric.status == "error"
    assert "did not report" in str(metric.reason)
    assert outcome.exit_code == ExitCode.BACKEND_FAILURE


def test_a_metric_mixing_numbers_and_text_is_invalid(
    scenario: LoadedScenario, tmp_path: Path
) -> None:
    class Mixed(FakeAdapter):
        def run_sample(
            self, scenario: object, ctx: Any, index: int, phase: str, case: str
        ) -> SampleOutcome:
            outcome = super().run_sample(scenario, ctx, index, phase, case)
            value = "text" if index == 3 else 10.0
            return replace(
                outcome,
                values=(MeasuredValue("fake_ns", value, "available"), *outcome.values[1:]),
            )

    outcome = run(scenario, tmp_path, Mixed())

    metric = outcome.result.cases[0].metrics[0]
    assert metric.status == "invalid"
    assert metric.values == []
    assert outcome.exit_code == ExitCode.BACKEND_FAILURE


def test_a_teardown_failure_after_good_samples_fails_the_run_and_keeps_the_numbers(
    scenario: LoadedScenario, tmp_path: Path
) -> None:
    adapter = registering(FakeAdapter)(fail_in="teardown")

    outcome = run(scenario, tmp_path, adapter)

    assert_failed(outcome, ExitCode.BACKEND_FAILURE, "injected failure in teardown")
    assert outcome.result.cases[0].metrics[0].status == "available"
    assert adapter.cleaned == ["a"]


def test_a_teardown_failure_does_not_replace_the_first_error(
    scenario: LoadedScenario, tmp_path: Path
) -> None:
    class BothFail(FakeAdapter):
        def teardown(self, ctx: Any) -> None:
            raise BackendError("teardown also failed")

    outcome = run(scenario, tmp_path, BothFail(fail_in="setup"))

    assert_failed(outcome, ExitCode.BACKEND_FAILURE, "injected failure in setup")


@pytest.mark.parametrize("where", ["setup", "sample", "teardown"])
def test_a_bug_in_the_adapter_is_exit_70_with_a_result_and_cleanup(
    scenario: LoadedScenario, tmp_path: Path, where: str
) -> None:
    class Buggy(registering(FakeAdapter)):  # type: ignore[misc]
        def setup(self, scenario: object, ctx: Any) -> None:
            super().setup(scenario, ctx)
            if where == "setup":
                raise KeyError("oops")

        def run_sample(
            self, scenario: object, ctx: Any, index: int, phase: str, case: str
        ) -> SampleOutcome:
            if where == "sample":
                raise KeyError("oops")
            return super().run_sample(scenario, ctx, index, phase, case)

        def teardown(self, ctx: Any) -> None:
            if where == "teardown":
                raise KeyError("oops")

    adapter = Buggy()

    outcome = run(scenario, tmp_path, adapter)

    assert_failed(outcome, ExitCode.INTERNAL_ERROR, "KeyError")
    assert outcome.result.run.error.hint  # type: ignore[union-attr]
    assert isinstance(outcome.unexpected, KeyError)
    assert adapter.cleaned == ["a"]


def test_cleanup_failure_after_a_good_run_is_success_with_exit_6(
    scenario: LoadedScenario, tmp_path: Path
) -> None:
    adapter = registering(FakeAdapter, status="fail")()

    outcome = run(scenario, tmp_path, adapter)

    assert outcome.exit_code == ExitCode.CLEANUP_FAILED
    assert outcome.result.run.status == "success"
    assert outcome.result.run.exit_code == 6
    assert outcome.result.cleanup.status == "failed"
    resource = outcome.result.cleanup.resources[0]
    assert resource.status == "failed"
    assert resource.manual_hint == f"sudo rm -rf {PIN}-a"
    assert outcome.cleanup_error is not None
    assert f"sudo rm -rf {PIN}-a" in str(outcome.cleanup_error.hint)


def test_cleanup_failure_beats_a_backend_failure(scenario: LoadedScenario, tmp_path: Path) -> None:
    outcome = run(scenario, tmp_path, registering(FakeAdapter, status="fail")(fail_in="sample:2"))

    assert outcome.exit_code == ExitCode.CLEANUP_FAILED
    assert outcome.result.run.status == "failed"
    assert "injected failure" in outcome.result.run.error.message  # type: ignore[union-attr]
    assert outcome.cleanup_error is not None


def test_resources_are_cleaned_and_listed(scenario: LoadedScenario, tmp_path: Path) -> None:
    outcome = run(scenario, tmp_path, registering(FakeAdapter)())

    assert outcome.result.cleanup.status == "ok"
    resource = outcome.result.cleanup.resources[0]
    assert (resource.kind, resource.id, resource.status) == (
        "bpffs_pin_dir",
        f"{PIN}-a",
        "removed",
    )


# --- functional checks (FR-RUN-009) --------------------------------------------------------------


def test_a_matching_action_passes(scenario: LoadedScenario, tmp_path: Path) -> None:
    case = run(scenario, tmp_path).result.cases[0]

    check_ = case.checks[0]
    assert (check_.id, check_.expected, check_.observed, check_.status) == (
        "expect_action",
        "XDP_PASS",
        ["XDP_PASS"],
        "pass",
    )


def test_a_case_without_an_expectation_is_skipped(scenario: LoadedScenario, tmp_path: Path) -> None:
    check_ = run(scenario, tmp_path).result.cases[1].checks[0]

    assert (check_.expected, check_.observed, check_.status) == (None, ["XDP_PASS"], "skip")


def test_a_wrong_action_fails_the_run_and_keeps_the_numbers(
    scenario: LoadedScenario, tmp_path: Path
) -> None:
    outcome = run(scenario, tmp_path, FakeAdapter(actions=["XDP_DROP"]))

    assert_failed(outcome, ExitCode.BACKEND_FAILURE, "functional check failed")
    error = outcome.result.run.error
    assert error is not None
    assert "a expected XDP_PASS, observed XDP_DROP" in error.message
    assert error.type == "BackendError"
    assert error.hint
    case = outcome.result.cases[0]
    assert case.checks[0].status == "fail"
    assert case.metrics[0].status == "available"
    assert case.metrics[0].summary is not None


def test_a_wrong_action_in_warm_up_alone_still_fails(
    scenario: LoadedScenario, tmp_path: Path
) -> None:
    actions = ["XDP_DROP", "XDP_PASS", "XDP_PASS", "XDP_PASS", "XDP_PASS", "XDP_PASS", "XDP_PASS"]

    outcome = run(scenario, tmp_path, FakeAdapter(actions=actions))

    assert_failed(outcome, ExitCode.BACKEND_FAILURE, "functional check failed")
    assert outcome.result.cases[0].checks[0].observed == ["XDP_DROP", "XDP_PASS"]


def test_an_expectation_nobody_could_check_fails_a_finished_run(
    scenario: LoadedScenario, tmp_path: Path
) -> None:
    class NoAction(FakeAdapter):
        def run_sample(
            self, scenario: object, ctx: Any, index: int, phase: str, case: str
        ) -> SampleOutcome:
            outcome = super().run_sample(scenario, ctx, index, phase, case)
            unsupported = MeasuredValue("fake_action", None, "unsupported", "not here")
            return replace(outcome, values=(outcome.values[0], unsupported, outcome.values[2]))

    outcome = run(scenario, tmp_path, NoAction())

    assert_failed(outcome, ExitCode.BACKEND_FAILURE, "functional check failed")
    assert outcome.result.cases[0].checks[0].status == "fail"


# --- signals in each phase -----------------------------------------------------------------------


class Signals(FakeAdapter):
    """Sends real signals to this process at named steps."""

    def __init__(self, at: dict[str, list[int]], **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.at = at

    def _step(self, name: str) -> None:
        super()._step(name)
        for signum in self.at.get(name, []):
            os.kill(os.getpid(), signum)


@pytest.mark.parametrize("signum", [signal.SIGINT, signal.SIGTERM], ids=["SIGINT", "SIGTERM"])
@pytest.mark.parametrize(
    ("step", "phase", "measured"),
    [
        ("setup", "setup", False),
        ("sample:0", "warm-up", False),
        ("sample:3", "measurement", True),
        ("teardown", "teardown", True),
    ],
)
def test_a_signal_in_each_phase_stops_the_run_cleans_up_and_writes_the_result(
    scenario: LoadedScenario,
    tmp_path: Path,
    signum: signal.Signals,
    step: str,
    phase: str,
    measured: bool,
) -> None:
    before = signal.getsignal(signal.SIGINT), signal.getsignal(signal.SIGTERM)
    adapter = registering(Signals)(at={step: [signum]})

    outcome = run(scenario, tmp_path, adapter)

    result = outcome.result
    assert outcome.exit_code == ExitCode.INTERRUPTED
    assert result.run.status == "interrupted"
    assert result.run.exit_code == 130
    assert result.run.error is not None
    assert result.run.error.type == "Interrupted"
    assert result.run.error.message == f"{signum.name} received during {phase}"
    assert adapter.cleaned == ["a"]
    assert result.cleanup.status == "ok"
    assert outcome.result_path is not None
    assert io.load_document(outcome.result_path) == result
    assert (result.cases[0].metrics[0].status == "available") is measured
    assert (signal.getsignal(signal.SIGINT), signal.getsignal(signal.SIGTERM)) == before
    assert signal.getitimer(signal.ITIMER_REAL) == (0.0, 0.0)


@pytest.mark.parametrize("step", ["setup", "sample", "teardown"])
def test_a_signal_really_stops_an_adapter_call_that_is_running(
    scenario: LoadedScenario, tmp_path: Path, step: str
) -> None:
    survived: list[str] = []

    class Busy(FakeAdapter):
        def setup(self, scenario: object, ctx: Any) -> None:
            super().setup(scenario, ctx)
            self._busy("setup")

        def run_sample(
            self, scenario: object, ctx: Any, index: int, phase: str, case: str
        ) -> SampleOutcome:
            self._busy("sample")
            return super().run_sample(scenario, ctx, index, phase, case)

        def teardown(self, ctx: Any) -> None:
            self._busy("teardown")

        def _busy(self, name: str) -> None:
            if name == step:
                os.kill(os.getpid(), signal.SIGINT)
                survived.append(name)

    outcome = run(scenario, tmp_path, Busy())

    assert survived == []
    assert outcome.exit_code == ExitCode.INTERRUPTED


def test_a_simulated_ctrl_c_counts_too(scenario: LoadedScenario, tmp_path: Path) -> None:
    adapter = registering(FakeAdapter)(interrupt_at="sample:2")

    outcome = run(scenario, tmp_path, adapter)

    assert outcome.exit_code == ExitCode.INTERRUPTED
    assert outcome.result.run.status == "interrupted"
    assert outcome.result.run.error.message == "interrupted during measurement"  # type: ignore[union-attr]
    assert adapter.cleaned == ["a"]


def test_an_interrupted_run_keeps_what_it_measured(
    scenario: LoadedScenario, tmp_path: Path
) -> None:
    adapter = FakeAdapter(values=[1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0], interrupt_at="sample:5")

    outcome = run(scenario, tmp_path, adapter)

    case = outcome.result.cases[0]
    assert case.metrics[0].values == [3.0, 4.0, 5.0]
    assert case.metrics[0].summary.n == 3  # type: ignore[union-attr]
    assert case.checks[0].status == "pass"


def test_interrupted_during_warm_up_has_no_numbers_and_says_why(
    scenario: LoadedScenario, tmp_path: Path
) -> None:
    outcome = run(scenario, tmp_path, FakeAdapter(interrupt_at="sample:1"))

    metric = outcome.result.cases[0].metrics[0]
    assert metric.status == "unavailable"
    assert metric.warmup_values == []
    assert "interrupted during warm-up" in str(metric.reason)
    assert outcome.result.cases[0].checks[0].observed == ["XDP_PASS"]  # warm-up sample 0 ran


class SignalInCleanup(FakeAdapter):
    """Registers a resource whose cleanup sends signals and records whether it finished."""

    def __init__(self, signals: list[int], **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.signals = signals
        self.finished = False

    def setup(self, scenario: object, ctx: Any) -> None:
        def clean() -> Any:
            for signum in self.signals:
                os.kill(os.getpid(), signum)
            self.finished = True
            return "removed"

        ctx.tracker.register(Resource("bpffs_pin_dir", f"{PIN}-a", clean, f"sudo rm -rf {PIN}-a"))
        super().setup(scenario, ctx)


def test_a_signal_during_cleanup_does_not_stop_it(scenario: LoadedScenario, tmp_path: Path) -> None:
    adapter = SignalInCleanup([signal.SIGINT])

    outcome = run(scenario, tmp_path, adapter)

    assert adapter.finished
    assert outcome.exit_code == ExitCode.INTERRUPTED
    assert outcome.result.run.status == "interrupted"
    assert outcome.result.run.error.message == "SIGINT received during cleanup"  # type: ignore[union-attr]
    assert outcome.result.cleanup.status == "ok"
    assert outcome.result.cases[0].metrics[0].status == "available"


def test_a_signal_during_cleanup_keeps_the_error_of_a_failed_run(
    scenario: LoadedScenario, tmp_path: Path
) -> None:
    outcome = run(scenario, tmp_path, SignalInCleanup([signal.SIGINT], fail_in="sample:2"))

    assert outcome.exit_code == ExitCode.INTERRUPTED
    assert outcome.result.run.status == "failed"
    assert "injected failure" in outcome.result.run.error.message  # type: ignore[union-attr]


def test_three_signals_abort_cleanup_with_exit_6_and_the_leftovers(
    scenario: LoadedScenario, tmp_path: Path
) -> None:
    adapter = SignalInCleanup([signal.SIGINT, signal.SIGTERM, signal.SIGINT])

    outcome = run(scenario, tmp_path, adapter)

    assert not adapter.finished
    assert outcome.exit_code == ExitCode.CLEANUP_FAILED
    assert outcome.result.run.status == "interrupted"
    assert outcome.result.run.exit_code == 6
    assert outcome.result.cleanup.status == "failed"
    assert outcome.cleanup_error is not None
    assert f"sudo rm -rf {PIN}-a" in str(outcome.cleanup_error.hint)
    assert outcome.result_path is not None


def test_interrupted_with_a_cleanup_failure_is_130_with_the_leftovers(
    scenario: LoadedScenario, tmp_path: Path
) -> None:
    adapter = registering(Signals, status="fail")(at={"sample:1": [signal.SIGINT]})

    outcome = run(scenario, tmp_path, adapter)

    assert outcome.exit_code == ExitCode.INTERRUPTED
    assert outcome.result.cleanup.status == "failed"
    assert outcome.cleanup_error is not None


def fire(signum: int = signal.SIGINT) -> None:
    os.kill(os.getpid(), signum)


def test_a_signal_between_two_samples_stops_before_the_next_one(tmp_path: Path) -> None:
    # The clock is read by the runner's own code, outside any adapter call.
    loaded = scenario_from(tmp_path, SCENARIO)
    moments = clock()
    calls = {"count": 0}

    def signalling_clock() -> datetime:
        calls["count"] += 1
        if calls["count"] == 4:  # start, then samples 0 of a and b, then the next one
            fire()
        return moments()

    adapter = registering(FakeAdapter)()

    outcome = run(loaded, tmp_path, adapter, host=fake_host(clock=signalling_clock))

    assert outcome.exit_code == ExitCode.INTERRUPTED
    assert outcome.result.run.error.message == "SIGINT received during warm-up"  # type: ignore[union-attr]
    assert adapter.calls.count("sample:1") == 0
    assert "teardown" in adapter.calls
    assert adapter.cleaned == ["a"]
    assert outcome.result_path is not None


@pytest.mark.parametrize(
    ("entry", "never_called"), [(1, "setup"), (2, "sample:0")], ids=["setup", "sample"]
)
def test_a_signal_just_before_an_adapter_call_starts_stops_it(
    scenario: LoadedScenario,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    entry: int,
    never_called: str,
) -> None:
    # The signal lands after any check made before the block and before it can raise. Found by
    # a stress test that hung: a check outside the block lets the whole adapter call run.
    real = SignalState.stoppable
    entries = {"count": 0}

    @contextmanager
    def signal_first(self: SignalState) -> Iterator[None]:
        entries["count"] += 1
        if entries["count"] == entry:
            fire()
        with real(self):
            yield

    monkeypatch.setattr(SignalState, "stoppable", signal_first)
    adapter = FakeAdapter()

    outcome = run(scenario, tmp_path, adapter)

    assert never_called not in adapter.calls
    assert outcome.exit_code == ExitCode.INTERRUPTED


def test_a_signal_before_setup_means_setup_never_runs(
    scenario: LoadedScenario, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_context = runner.RunContext

    def signalling_context(**kwargs: Any) -> Any:
        fire()
        return real_context(**kwargs)

    monkeypatch.setattr(runner, "RunContext", signalling_context)
    adapter = FakeAdapter()

    outcome = run(scenario, tmp_path, adapter)

    assert "setup" not in adapter.calls
    assert outcome.exit_code == ExitCode.INTERRUPTED
    assert outcome.result.run.status == "interrupted"
    assert outcome.result_path is not None


@pytest.mark.parametrize("where", ["finish", "volatile_changes", "summary_warnings"])
def test_a_signal_while_the_result_is_built_cannot_lose_it(
    scenario: LoadedScenario, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, where: str
) -> None:
    real = getattr(runner, where)

    def signalling(*args: Any, **kwargs: Any) -> Any:
        fire()
        return real(*args, **kwargs)

    monkeypatch.setattr(runner, where, signalling)
    adapter = registering(FakeAdapter)()

    outcome = run(scenario, tmp_path, adapter)

    assert adapter.cleaned == ["a"]
    assert outcome.result_path is not None
    assert io.load_document(outcome.result_path) == outcome.result
    assert outcome.result.run.exit_code == outcome.exit_code
    assert outcome.unexpected is None  # a clean ending, not the fallback for a bug
    assert outcome.result.cases


def test_a_signal_at_the_very_end_cannot_make_status_and_exit_code_disagree(
    scenario: LoadedScenario, tmp_path: Path
) -> None:
    moments = clock()
    calls = {"count": 0}
    total = 2 + 2 * 7  # start, finish, and one per sample

    def signalling_clock() -> datetime:
        calls["count"] += 1
        if calls["count"] == total:
            fire()
        return moments()

    outcome = run(scenario, tmp_path, host=fake_host(clock=signalling_clock))

    assert calls["count"] == total
    assert outcome.result.run.exit_code == outcome.exit_code
    assert io.load_document(outcome.result_path) == outcome.result  # type: ignore[arg-type]


# --- anything an adapter can throw -------------------------------------------------------------


class Custom(BaseException):
    pass


class BadStrError(Exception):
    def __str__(self) -> str:
        raise ValueError("cannot be shown")


def throwing(error: BaseException, where: str) -> Any:
    class Throwing(registering(FakeAdapter)):  # type: ignore[misc]
        def setup(self, scenario: object, ctx: Any) -> None:
            super().setup(scenario, ctx)
            if where == "setup":
                raise error

        def run_sample(
            self, scenario: object, ctx: Any, index: int, phase: str, case: str
        ) -> SampleOutcome:
            if where == "sample":
                raise error
            return super().run_sample(scenario, ctx, index, phase, case)

        def teardown(self, ctx: Any) -> None:
            if where == "teardown":
                raise error

    return Throwing()


@pytest.mark.parametrize("where", ["setup", "sample", "teardown"])
@pytest.mark.parametrize(
    "error",
    [SystemExit(3), Custom("boom"), BadStrError(), KeyError("oops")],
    ids=["SystemExit", "BaseException", "bad str", "KeyError"],
)
def test_nothing_an_adapter_throws_can_skip_cleanup_or_the_result(
    scenario: LoadedScenario, tmp_path: Path, where: str, error: BaseException
) -> None:
    adapter = throwing(error, where)

    outcome = run(scenario, tmp_path, adapter)

    assert_failed(outcome, ExitCode.INTERNAL_ERROR, type(error).__name__)
    assert outcome.unexpected is error
    assert adapter.cleaned == ["a"]


def test_an_error_with_a_message_that_is_not_text_still_gives_a_result(
    scenario: LoadedScenario, tmp_path: Path
) -> None:
    adapter = throwing(BackendError(Path("/x")), "setup")  # type: ignore[arg-type]

    outcome = run(scenario, tmp_path, adapter)

    assert_failed(outcome, ExitCode.BACKEND_FAILURE, "/x")
    assert adapter.cleaned == ["a"]


def test_a_cleanup_error_from_an_adapter_is_a_bug_not_exit_6(
    scenario: LoadedScenario, tmp_path: Path
) -> None:
    outcome = run(scenario, tmp_path, throwing(CleanupError("not its job"), "setup"))

    assert_failed(outcome, ExitCode.INTERNAL_ERROR, "not its job")
    assert outcome.cleanup_error is None


def test_a_worse_later_error_decides_the_exit_code_and_the_first_stays_the_message(
    scenario: LoadedScenario, tmp_path: Path
) -> None:
    class Both(FakeAdapter):
        def setup(self, scenario: object, ctx: Any) -> None:
            raise HostEnvironmentError("first, exit 3")

        def teardown(self, ctx: Any) -> None:
            raise BackendError("second, exit 4")

    outcome = run(scenario, tmp_path, Both())

    assert_failed(outcome, ExitCode.BACKEND_FAILURE, "first, exit 3")


def test_a_bug_after_a_failure_is_still_kept_for_the_crash_log(
    scenario: LoadedScenario, tmp_path: Path
) -> None:
    bug = KeyError("oops")

    class Both(FakeAdapter):
        def teardown(self, ctx: Any) -> None:
            raise bug

    outcome = run(scenario, tmp_path, Both(fail_in="sample:2"))

    assert_failed(outcome, ExitCode.INTERNAL_ERROR, "injected failure")
    assert outcome.unexpected is bug


# --- text that could never be written ----------------------------------------------------------


def assert_saved(outcome: runner.RunOutcome) -> None:
    assert outcome.save_error is None
    assert outcome.result_path is not None
    assert io.load_document(outcome.result_path) == outcome.result


def test_a_scenario_path_that_is_not_utf8_does_not_lose_the_result(tmp_path: Path) -> None:
    path = tmp_path / "scenario.yaml"
    path.write_text(SCENARIO, encoding="utf-8")
    loaded = load_scenario(path, backends={"fake": FakeAdapter.info}, source="caf\udce9.yaml")

    outcome = run(loaded, tmp_path)

    assert_saved(outcome)
    assert outcome.exit_code == ExitCode.OK
    assert outcome.result.scenario.file == "caf\\udce9.yaml"


def test_an_argument_that_is_not_utf8_does_not_lose_the_result(
    scenario: LoadedScenario, tmp_path: Path
) -> None:
    outcome = run(scenario, tmp_path, argv=["netbench", "run", "caf\udce9.yaml"])

    assert_saved(outcome)
    assert outcome.result.run.argv_redacted[2] == "caf\\udce9.yaml"


def test_a_lone_surrogate_from_the_adapter_does_not_lose_the_result(
    scenario: LoadedScenario, tmp_path: Path
) -> None:
    outcome = run(scenario, tmp_path, throwing(BackendError("bad \udce9"), "setup"))

    assert_saved(outcome)
    assert outcome.exit_code == ExitCode.BACKEND_FAILURE


def test_a_lone_surrogate_in_a_reason_or_a_sample_error_does_not_lose_the_result(
    scenario: LoadedScenario, tmp_path: Path
) -> None:
    class Odd(FakeAdapter):
        def run_sample(
            self, scenario: object, ctx: Any, index: int, phase: str, case: str
        ) -> SampleOutcome:
            outcome = super().run_sample(scenario, ctx, index, phase, case)
            value = MeasuredValue("fake_ns", None, "error", "bad \udce9")
            return replace(outcome, values=(value,), ok=False, error="worse \udce9")

    outcome = run(scenario, tmp_path, Odd())

    assert_saved(outcome)
    assert outcome.exit_code == ExitCode.BACKEND_FAILURE


def test_a_lone_surrogate_in_a_text_metric_is_invalid_not_lost(
    scenario: LoadedScenario, tmp_path: Path
) -> None:
    outcome = run(scenario, tmp_path, FakeAdapter(actions=["XDP\udce9"]))

    assert_saved(outcome)
    assert outcome.result.cases[0].metrics[2].status == "invalid"
    assert outcome.exit_code == ExitCode.BACKEND_FAILURE


def test_a_lone_surrogate_in_a_cleanup_error_does_not_lose_the_result(
    scenario: LoadedScenario, tmp_path: Path
) -> None:
    class Odd(FakeAdapter):
        def setup(self, scenario: object, ctx: Any) -> None:
            def clean() -> Any:
                raise OSError("bad \udce9")

            ctx.tracker.register(Resource("bpffs_pin_dir", f"{PIN}-a", clean, "sudo rm \udce9"))
            super().setup(scenario, ctx)

    outcome = run(scenario, tmp_path, Odd())

    assert_saved(outcome)
    assert outcome.exit_code == ExitCode.CLEANUP_FAILED
    assert outcome.cleanup_error is not None


def test_an_environment_with_text_that_cannot_be_written_does_not_lose_the_result(
    scenario: LoadedScenario, tmp_path: Path
) -> None:
    host = fake_host()
    odd = Uname("Linux", "6.8.0-caf\udce9", "#45", "x86_64")
    host = replace(host, sources=replace(host.sources, uname=lambda: odd))

    outcome = run(scenario, tmp_path, host=host)

    assert_saved(outcome)
    assert outcome.exit_code == ExitCode.OK
    assert outcome.result.environment.kernel.release == "6.8.0-caf\\udce9"
    assert outcome.result.cases


def test_a_result_that_cannot_be_serialized_falls_back_to_the_essentials(
    scenario: LoadedScenario, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = Result.to_json
    calls = {"count": 0}

    def fails_once(self: Result) -> str:
        calls["count"] += 1
        if calls["count"] == 1:
            raise ValueError("cannot serialize")
        return real(self)

    monkeypatch.setattr(Result, "to_json", fails_once)

    outcome = run(scenario, tmp_path)

    assert_saved(outcome)
    assert outcome.exit_code == ExitCode.INTERNAL_ERROR
    assert outcome.result.cases == []


def test_a_result_that_cannot_be_built_falls_back_to_the_essentials(
    scenario: LoadedScenario, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(runner, "volatile_changes", lambda env: ["not a warning"])
    adapter = registering(FakeAdapter)()

    outcome = run(scenario, tmp_path, adapter)

    assert_saved(outcome)
    assert outcome.exit_code == ExitCode.INTERNAL_ERROR
    assert outcome.result.run.status == "failed"
    assert outcome.result.cases == []
    assert outcome.result.cleanup.status == "ok"
    assert adapter.cleaned == ["a"]
    assert outcome.unexpected is not None


# --- the values themselves ---------------------------------------------------------------------


def test_numbers_from_a_failed_sample_never_enter_the_summary(
    scenario: LoadedScenario, tmp_path: Path
) -> None:
    class Spike(FakeAdapter):
        def run_sample(
            self, scenario: object, ctx: Any, index: int, phase: str, case: str
        ) -> SampleOutcome:
            outcome = super().run_sample(scenario, ctx, index, phase, case)
            if index != 4:
                return outcome
            value = MeasuredValue("fake_ns", 99999.0, "available")
            return replace(outcome, values=(value,), ok=False, error="it failed")

    metric = run(scenario, tmp_path, Spike()).result.cases[0].metrics[0]

    assert metric.status == "error"
    assert metric.reason == "it failed"
    assert metric.values == []
    assert metric.summary is None


@pytest.mark.parametrize("value", ["N/A", "18"], ids=["word", "digits"])
def test_text_in_a_numeric_metric_fails_the_run(
    scenario: LoadedScenario, tmp_path: Path, value: str
) -> None:
    outcome = run(scenario, tmp_path, values_adapter(value))

    assert outcome.exit_code == ExitCode.BACKEND_FAILURE
    assert outcome.result.cases[0].metrics[0].status == "invalid"


def test_a_number_in_a_text_metric_is_invalid(scenario: LoadedScenario, tmp_path: Path) -> None:
    outcome = run(scenario, tmp_path, FakeAdapter(actions=[1]))  # type: ignore[list-item]

    assert outcome.exit_code == ExitCode.BACKEND_FAILURE
    assert outcome.result.cases[0].metrics[2].status == "invalid"


def test_a_number_too_large_for_a_float_is_invalid_not_a_bug(
    scenario: LoadedScenario, tmp_path: Path
) -> None:
    outcome = run(scenario, tmp_path, values_adapter(10**400))

    assert outcome.exit_code == ExitCode.BACKEND_FAILURE
    assert outcome.unexpected is None
    assert outcome.result.cases[0].metrics[0].status == "invalid"
    assert outcome.result.samples[-1].status == "error"


def test_a_metric_reported_twice_cannot_hide_a_failure(
    scenario: LoadedScenario, tmp_path: Path
) -> None:
    class Twice(FakeAdapter):
        def run_sample(
            self, scenario: object, ctx: Any, index: int, phase: str, case: str
        ) -> SampleOutcome:
            outcome = super().run_sample(scenario, ctx, index, phase, case)
            bad = MeasuredValue("fake_ns", None, "error", "really failed")
            return replace(outcome, values=(bad, *outcome.values))

    outcome = run(scenario, tmp_path, Twice())

    assert outcome.exit_code == ExitCode.BACKEND_FAILURE
    assert outcome.result.cases[0].metrics[0].status == "invalid"
    assert "twice" in str(outcome.result.cases[0].metrics[0].reason)


def test_a_case_that_measured_nothing_is_not_a_success(tmp_path: Path) -> None:
    loaded = scenario_from(tmp_path, SCENARIO + "metrics: [fake_ns]\n")

    outcome = run(loaded, tmp_path, values_adapter(None, "unsupported"))

    assert_failed(outcome, ExitCode.BACKEND_FAILURE, "measured nothing")
    assert "because" in outcome.result.run.error.message  # type: ignore[union-attr]


def test_an_action_seen_in_only_some_samples_does_not_pass(
    scenario: LoadedScenario, tmp_path: Path
) -> None:
    class Sometimes(FakeAdapter):
        def run_sample(
            self, scenario: object, ctx: Any, index: int, phase: str, case: str
        ) -> SampleOutcome:
            outcome = super().run_sample(scenario, ctx, index, phase, case)
            if index == 0:
                return outcome
            gone = MeasuredValue("fake_action", None, "unavailable", "not this time")
            return replace(outcome, values=(outcome.values[0], gone, outcome.values[2]))

    outcome = run(scenario, tmp_path, Sometimes())

    assert_failed(outcome, ExitCode.BACKEND_FAILURE, "only some samples")
    assert outcome.result.cases[0].checks[0].status == "fail"


# --- the result must not be lost -----------------------------------------------------------------


def test_a_result_that_cannot_be_written_is_reported_and_the_leftovers_too(
    scenario: LoadedScenario, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(document: Any, path: Path) -> None:
        raise HostEnvironmentError("cannot write it", hint="free some space")

    monkeypatch.setattr(runner, "save_document", refuse)

    outcome = run(scenario, tmp_path, registering(FakeAdapter, status="fail")())

    assert outcome.result_path is None
    assert outcome.save_error is not None
    assert outcome.cleanup_error is not None
    assert outcome.exit_code == ExitCode.CLEANUP_FAILED


def test_a_result_that_cannot_be_written_alone_is_exit_3(
    scenario: LoadedScenario, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(document: Any, path: Path) -> None:
        raise HostEnvironmentError("cannot write it")

    monkeypatch.setattr(runner, "save_document", refuse)

    outcome = run(scenario, tmp_path)

    assert outcome.exit_code == ExitCode.ENVIRONMENT
    assert outcome.result_path is None


def test_nonsense_from_the_adapter_still_gives_a_valid_result(
    scenario: LoadedScenario, tmp_path: Path
) -> None:
    class Nonsense(FakeAdapter):
        def run_sample(
            self, scenario: object, ctx: Any, index: int, phase: str, case: str
        ) -> SampleOutcome:
            outcome = super().run_sample(scenario, ctx, index, phase, case)
            return replace(outcome, elapsed_s=-1.0)

    outcome = run(scenario, tmp_path, Nonsense())

    assert outcome.exit_code == ExitCode.INTERNAL_ERROR
    assert outcome.result.run.status == "failed"
    assert outcome.result_path is not None
    assert io.load_document(outcome.result_path) == outcome.result


@pytest.mark.parametrize("fail_in", [None, "setup", "sample:3"])
def test_the_result_json_has_no_absolute_paths(tmp_path: Path, fail_in: str | None) -> None:
    (tmp_path / "x.bpf.o").write_bytes(b"\x7fELF" + b"\0" * 16)
    loaded = scenario_from(tmp_path, SCENARIO + "program:\n  object: x.bpf.o\n  name: p\n")

    outcome = run(
        loaded, tmp_path, FakeAdapter(fail_in=fail_in), host=fake_host(cwd=lambda: tmp_path)
    )

    assert str(tmp_path) not in outcome.result.to_json()


def test_raw_output_outside_the_workdir_is_still_a_relative_path(
    scenario: LoadedScenario, tmp_path: Path
) -> None:
    class Elsewhere(FakeAdapter):
        def run_sample(
            self, scenario: object, ctx: Any, index: int, phase: str, case: str
        ) -> SampleOutcome:
            outcome = super().run_sample(scenario, ctx, index, phase, case)
            return replace(outcome, stdout_path=tmp_path / "other" / "out.txt")

    outcome = run(scenario, tmp_path, Elsewhere())

    assert outcome.result.samples[0].raw.stdout == "../other/out.txt"


def test_it_refuses_nothing_when_the_workdir_does_not_exist_yet(
    scenario: LoadedScenario, tmp_path: Path
) -> None:
    assert not (tmp_path / "work").exists()

    assert run(scenario, tmp_path).exit_code == ExitCode.OK


def test_an_object_outside_the_working_directory_leaks_no_path(tmp_path: Path) -> None:
    # A relative path from here to there would spell out the home directory. The hash identifies it.
    (tmp_path / "x.bpf.o").write_bytes(b"\x7fELF" + b"\0" * 16)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    loaded = scenario_from(tmp_path, SCENARIO + "program:\n  object: x.bpf.o\n  name: p\n")

    outcome = run(loaded, tmp_path, host=fake_host(cwd=lambda: elsewhere))

    assert outcome.result.program is not None
    assert outcome.result.program.object_path == "x.bpf.o"


def test_the_object_path_is_relative_to_the_working_directory(tmp_path: Path) -> None:
    (tmp_path / "x.bpf.o").write_bytes(b"\x7fELF" + b"\0" * 16)
    loaded = scenario_from(tmp_path, SCENARIO + "program:\n  object: x.bpf.o\n  name: p\n")

    outcome = run(loaded, tmp_path, host=fake_host(cwd=lambda: tmp_path))

    assert outcome.result.program is not None
    assert outcome.result.program.object_path == "x.bpf.o"
    assert outcome.result.program.name == "p"
    assert outcome.result.program.object_sha256 == loaded.normalized.program.object_sha256  # type: ignore[union-attr]


def test_a_bug_while_building_the_cases_still_gives_a_result(
    scenario: LoadedScenario, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(values: object) -> None:
        raise RuntimeError("a bug in the statistics")

    monkeypatch.setattr(runner, "summarize", broken)

    outcome = run(scenario, tmp_path)

    assert outcome.exit_code == ExitCode.INTERNAL_ERROR
    assert outcome.result.run.status == "failed"
    assert outcome.result.cases == []
    assert isinstance(outcome.unexpected, RuntimeError)
    assert outcome.result_path is not None
    assert io.load_document(outcome.result_path) == outcome.result


# --- repeated loads (ADR-0011) -------------------------------------------------------------------
# Covers: FR-RUN-003, FR-RUN-013, FR-SAFE-005, FR-SAFE-006

TWO_LOADS = SCENARIO.replace("loads: 1", "loads: 2")


@pytest.mark.parametrize(
    ("samples", "loads", "shares"),
    [(10, 5, [2] * 5), (5, 2, [3, 2]), (7, 3, [3, 2, 2]), (5, 5, [1] * 5), (10, 1, [10])],
)
def test_load_shares_differ_by_at_most_one_earlier_loads_first(
    samples: int, loads: int, shares: list[int]
) -> None:
    assert runner.load_shares(samples, loads) == shares


def logged(adapter_class: type[FakeAdapter], status: str = "removed") -> Any:
    """``registering``, with each cleanup also in ``calls``, so the order of everything shows."""

    class Logged(registering(adapter_class, status=status)):  # type: ignore[misc]
        def _clean(self, outcome: str) -> Any:
            self.calls.append("cleanup")
            return super()._clean(outcome)

    return Logged


def lifecycle(calls: list[str]) -> list[str]:
    return [call for call in calls if not call.startswith("sample:")]


def test_each_load_is_set_up_warmed_up_measured_torn_down_and_cleaned_up(tmp_path: Path) -> None:
    adapter = logged(Recording)()

    outcome = run(scenario_from(tmp_path, TWO_LOADS), tmp_path, adapter)
    result = outcome.result

    assert outcome.exit_code == ExitCode.OK, result.run.error
    assert lifecycle(adapter.calls) == ["setup", "teardown", "cleanup"] * 2
    # 5 samples over 2 loads: 3 then 2, each load warmed up again; indexes count on.
    assert adapter.taken == [
        (0, "warmup", "a"), (0, "warmup", "b"), (1, "warmup", "a"), (1, "warmup", "b"),
        (2, "measure", "a"), (2, "measure", "b"), (3, "measure", "a"), (3, "measure", "b"),
        (4, "measure", "a"), (4, "measure", "b"),
        (5, "warmup", "a"), (5, "warmup", "b"), (6, "warmup", "a"), (6, "warmup", "b"),
        (7, "measure", "a"), (7, "measure", "b"), (8, "measure", "a"), (8, "measure", "b"),
    ]  # fmt: skip
    case_a = [sample for sample in result.samples if sample.case == "a"]
    assert [(s.index, s.load) for s in case_a] == [(i, 0) for i in range(5)] + [
        (i, 1) for i in range(5, 9)
    ]
    assert result.sample_loads("a", "measure") == [0, 0, 0, 1, 1]
    metric = result.cases[0].metrics[0]
    assert metric.summary is not None
    assert (len(metric.warmup_values), len(metric.values), metric.summary.n) == (4, 5, 5)
    assert result.scenario.normalized["run"]["loads"] == 2
    assert [r.status for r in result.cleanup.resources] == ["removed", "removed"]


def test_a_cleanup_failure_between_loads_stops_the_run_with_exit_6(tmp_path: Path) -> None:
    adapter = logged(FakeAdapter, status="fail")()

    outcome = run(scenario_from(tmp_path, TWO_LOADS), tmp_path, adapter)

    assert_failed(outcome, ExitCode.CLEANUP_FAILED, "after load 0: cleanup failed: 1 resource")
    result = outcome.result
    assert result.run.error is not None and result.run.error.type == "CleanupError"
    assert f"sudo rm -rf {PIN}-a" in str(result.run.error.hint)
    assert lifecycle(adapter.calls) == ["setup", "teardown", "cleanup"]  # no second load
    assert result.cleanup.status == "failed"
    assert outcome.cleanup_error is not None
    assert len(result.cases[0].metrics[0].values) == 3  # what the first load measured stays


def test_a_setup_failure_in_a_later_load_is_exit_4_and_both_loads_are_cleaned_up(
    tmp_path: Path,
) -> None:
    class SecondLoadFails(logged(FakeAdapter)):  # type: ignore[misc]
        def setup(self, scenario: object, ctx: Any) -> None:
            super().setup(scenario, ctx)
            if self.calls.count("setup") == 2:
                raise BackendError("the second load failed")

    adapter = SecondLoadFails()

    outcome = run(scenario_from(tmp_path, TWO_LOADS), tmp_path, adapter)

    assert_failed(outcome, ExitCode.BACKEND_FAILURE, "the second load failed")
    assert lifecycle(adapter.calls) == ["setup", "teardown", "cleanup"] * 2
    assert outcome.result.cleanup.status == "ok"


def test_a_signal_in_a_later_load_stops_the_run_and_cleans_up(tmp_path: Path) -> None:
    adapter = logged(FakeAdapter)(interrupt_at="sample:5")  # the first sample of the second load

    outcome = run(scenario_from(tmp_path, TWO_LOADS), tmp_path, adapter)

    assert outcome.exit_code == ExitCode.INTERRUPTED
    assert outcome.result.run.status == "interrupted"
    assert lifecycle(adapter.calls) == ["setup", "teardown", "cleanup"] * 2
    assert {s.load for s in outcome.result.samples} == {0}  # stopped before its first sample
