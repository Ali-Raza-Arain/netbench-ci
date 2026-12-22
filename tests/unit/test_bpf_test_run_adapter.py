# Covers: FR-EXT-001, FR-EXT-004, FR-RUN-005, FR-RUN-006, FR-RUN-007, FR-RUN-009, FR-SAFE-001,
# FR-SAFE-004, ADAPTER_SPEC § 3
"""The ``bpf_test_run`` adapter, replaying what real bpftool printed (T2.2). No root needed."""

import dataclasses
import json
import os
import stat
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from helpers.elf import elf_object
from helpers.fake_runner import FakeRunner
from helpers.tool_output import TOOL_OUTPUT

from netbench_ci import resources
from netbench_ci.adapters import bpf_test_run
from netbench_ci.adapters.base import MeasuredValue, RunContext, SampleOutcome
from netbench_ci.adapters.bpf_test_run import (
    BpfTestRunAdapter,
    ProgRun,
    ProgRunError,
    UnreadableOutputError,
    loader_error_summary,
    parse_prog_run_json,
)
from netbench_ci.environment import Sources, Uname
from netbench_ci.errors import BackendError, HostEnvironmentError
from netbench_ci.exit_codes import ExitCode
from netbench_ci.resources import ResourceTracker
from netbench_ci.results.models import CheckResult
from netbench_ci.runner import Host, RunOptions, execute, prepare
from netbench_ci.safety import plan_report, read_privileges
from netbench_ci.scenario import LoadedScenario, Overrides, load_scenario

FIXTURES = Path(__file__).parents[1] / "fixtures"
CAPTURED = TOOL_OUTPUT / "bpftool" / "7.4.0"
SCENARIO = FIXTURES / "scenarios" / "valid" / "micro-parse-drop.yaml"
RUN_ID = "1a2b3c4d-5e6f-4a7b-8c9d-0e1f2a3b4c5d"
PIN_DIR = "/sys/fs/bpf/netbench-1a2b3c4d"
PIN = f"{PIN_DIR}/xdp_parse_drop"
CASES = ("udp-64", "udp-1500", "udp-other-port")
LOADALL = ("bpftool", "prog", "loadall")
PROG_RUN = ("bpftool", "-j", "prog", "run")


def captured(name: str) -> str:
    return (CAPTURED / name).read_text(encoding="utf-8")


def exit_of(name: str) -> int:
    meta = json.loads((CAPTURED / f"{name}.txt.meta.json").read_text(encoding="utf-8"))
    code: int = meta["exit_code"]
    return code


@pytest.fixture
def loaded() -> LoadedScenario:
    return load_scenario(
        SCENARIO,
        backends={"bpf_test_run": BpfTestRunAdapter.info},
        overrides=Overrides(samples=2, warmup_samples=1),
        source="micro-parse-drop.yaml",
    )


@pytest.fixture
def root(tmp_path: Path) -> Path:
    path = tmp_path / "root"
    (path / "sys/fs/bpf").mkdir(parents=True)
    return path


def pins_of(root: Path, *names: str) -> Callable[[tuple[str, ...]], None]:
    """What a real ``prog loadall`` leaves: one pin per program, in the pin dir."""

    def effect(argv: tuple[str, ...]) -> None:
        pin_dir = root / argv[4].lstrip("/")
        for name in names:
            (pin_dir / name).write_text("pin", encoding="utf-8")

    return effect


def runner_for(
    root: Path,
    *,
    run_stdout: str | None = None,
    run_returncode: int = 0,
    run_stderr: str = "",
    run_hangs: bool = False,
) -> FakeRunner:
    """A load that pins the program, and samples that print ``run_stdout``."""
    procs = FakeRunner()
    procs.add(LOADALL, effect=pins_of(root, "xdp_parse_drop"))
    if run_hangs:
        procs.add_timeout(PROG_RUN)
    else:
        stdout = captured("prog-run.drop.txt") if run_stdout is None else run_stdout
        procs.add(PROG_RUN, returncode=run_returncode, stdout=stdout, stderr=run_stderr)
    return procs


def context(root: Path, tmp_path: Path, procs: FakeRunner) -> RunContext:
    run_dir = tmp_path / "work" / "runs" / RUN_ID
    run_dir.mkdir(parents=True)
    return RunContext(
        run_id=RUN_ID,
        run_dir=run_dir,
        tracker=ResourceTracker(RUN_ID),
        procs=procs,
        fs_root=root,
    )


def set_up(loaded: LoadedScenario, root: Path, tmp_path: Path, procs: FakeRunner) -> RunContext:
    ctx = context(root, tmp_path, procs)
    BpfTestRunAdapter().setup(loaded, ctx)
    return ctx


def by_metric(outcome: SampleOutcome) -> dict[str, MeasuredValue]:
    return {value.metric: value for value in outcome.values}


# --- the plan (FR-SAFE-001) --------------------------------------------------------------------


def test_the_plan_lists_every_command(loaded: LoadedScenario) -> None:
    plan = BpfTestRunAdapter().plan(loaded, RUN_ID)
    actions = plan.actions

    assert [action.kind for action in actions] == ["create", "create", "exec", "exec", "cleanup"]
    assert actions[1].description == f"bpffs dir {PIN_DIR} (mode 0700), once per load"
    assert actions[2].argv == (*LOADALL, str(loaded.object_path), PIN_DIR, "type", "xdp")
    assert actions[3].argv == (*PROG_RUN, "pinned", PIN, "data_in", "<pkt>", "repeat", "1000000")
    # ADR-0011: 2 samples give 2 loads (the default, capped), and each load warms up again.
    assert [action.times for action in actions] == [1, 2, 2, (1 * 2 + 2) * 3, 2]
    assert PIN_DIR in actions[4].description
    assert plan.required_capabilities == BpfTestRunAdapter.info.required_capabilities


def test_the_plan_says_what_changes_the_host(loaded: LoadedScenario) -> None:
    # Pin dir, load and cleanup do. Packet files in the run dir and test runs do not.
    actions = BpfTestRunAdapter().plan(loaded, RUN_ID).actions

    assert [action.changes_host for action in actions] == [False, True, True, False, True]
    assert all(action.requires_opt_in is None for action in actions)  # nothing it does not own


def test_the_plan_passes_the_safety_rules_and_is_pure(
    loaded: LoadedScenario, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    plan = BpfTestRunAdapter().plan(loaded, RUN_ID)

    privileges = read_privileges(plan.required_capabilities, FIXTURES / "fs" / "ubuntu2404-root")
    plan_report(plan, scenario="s", backend="bpf_test_run", run_id=RUN_ID, privileges=privileges)
    assert list(tmp_path.iterdir()) == []


def test_the_plan_follows_the_scenario(tmp_path: Path) -> None:
    text = SCENARIO.read_text(encoding="utf-8").replace("repeat: 1000000", "repeat: 500")
    path = tmp_path / "s.yaml"
    path.write_text(text.replace("../objects/", f"{FIXTURES}/scenarios/objects/"))
    other = load_scenario(path, backends={"bpf_test_run": BpfTestRunAdapter.info})

    actions = BpfTestRunAdapter().plan(other, "ffffffff-5e6f-4a7b-8c9d-0e1f2a3b4c5d").actions

    assert actions[3].argv is not None
    assert actions[3].argv[-1] == "500"
    assert "/sys/fs/bpf/netbench-ffffffff/xdp_parse_drop" in actions[3].argv
    assert actions[3].times == (3 * 5 + 10) * 3  # 5 loads, 3 warm-up samples each


# --- setup -------------------------------------------------------------------------------------


def test_setup_writes_every_packet_and_loads_the_program(
    loaded: LoadedScenario, root: Path, tmp_path: Path
) -> None:
    procs = runner_for(root)
    ctx = set_up(loaded, root, tmp_path, procs)

    for case in CASES:
        assert (ctx.run_dir / "packets" / f"{case}.bin").read_bytes() == loaded.packet_bytes[case]
    pin_dir = root / PIN_DIR.lstrip("/")
    assert stat.S_IMODE(pin_dir.stat().st_mode) == 0o700
    [call] = procs.calls
    assert call.args == (*LOADALL, str(loaded.object_path), PIN_DIR, "type", "xdp")
    assert call.timeout == 60


def test_the_pin_dir_is_registered_before_it_is_created(
    loaded: LoadedScenario, root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # FR-SAFE-004: a signal right after mkdir must not leave it unknown to cleanup.
    ctx = context(root, tmp_path, runner_for(root))
    real_mkdir = os.mkdir

    def mkdir(path: Any, mode: int = 0o777) -> None:
        if str(path).endswith("netbench-1a2b3c4d"):
            real_mkdir(path, mode)
            raise KeyboardInterrupt  # right after the directory appeared
        real_mkdir(path, mode)

    monkeypatch.setattr(os, "mkdir", mkdir)

    with pytest.raises(KeyboardInterrupt):
        BpfTestRunAdapter().setup(loaded, ctx)

    [outcome] = ctx.tracker.cleanup_all()
    assert (outcome.kind, outcome.id, outcome.status) == ("bpffs_pin_dir", PIN_DIR, "removed")
    assert not (root / PIN_DIR.lstrip("/")).exists()


def test_cleanup_removes_the_pins_and_the_dir(
    loaded: LoadedScenario, root: Path, tmp_path: Path
) -> None:
    ctx = set_up(loaded, root, tmp_path, runner_for(root))

    [outcome] = ctx.tracker.cleanup_all()

    assert outcome.status == "removed"
    assert outcome.manual_hint is None
    assert list((root / "sys/fs/bpf").iterdir()) == []


def test_cleanup_of_a_dir_that_never_appeared_is_already_gone(
    loaded: LoadedScenario, root: Path, tmp_path: Path
) -> None:
    ctx = set_up(loaded, root, tmp_path, runner_for(root))
    (root / PIN_DIR.lstrip("/") / "xdp_parse_drop").unlink()
    (root / PIN_DIR.lstrip("/")).rmdir()

    [outcome] = ctx.tracker.cleanup_all()

    assert outcome.status == "already_gone"


def test_the_manual_hint_is_the_command_to_remove_it(
    loaded: LoadedScenario, root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx = set_up(loaded, root, tmp_path, runner_for(root))

    def refused(path: Any) -> None:
        raise PermissionError(1, "Operation not permitted")

    monkeypatch.setattr(bpf_test_run.shutil, "rmtree", refused)

    [outcome] = ctx.tracker.cleanup_all()

    assert outcome.status == "failed"
    assert outcome.manual_hint == f"sudo rm -rf {PIN_DIR}"


def test_a_dir_that_was_already_there_is_not_ours_to_remove(
    loaded: LoadedScenario, root: Path, tmp_path: Path
) -> None:
    pin_dir = root / PIN_DIR.lstrip("/")
    pin_dir.mkdir()
    (pin_dir / "someone").write_text("x", encoding="utf-8")
    ctx = context(root, tmp_path, runner_for(root))

    with pytest.raises(HostEnvironmentError) as caught:
        BpfTestRunAdapter().setup(loaded, ctx)

    assert caught.value.exit_code == ExitCode.ENVIRONMENT
    assert "cleanup --stale" in str(caught.value.hint)
    [outcome] = ctx.tracker.cleanup_all()
    assert outcome.status == "already_gone"
    assert (pin_dir / "someone").exists()
    assert ctx.procs.calls == []  # type: ignore[attr-defined]


@pytest.mark.parametrize(
    ("error", "hint"),
    [
        (PermissionError(13, "Permission denied"), "sudo netbench run"),
        (FileNotFoundError(2, "No such file or directory"), "mount -t bpf"),
        (OSError(28, "No space left on device"), None),
    ],
)
def test_a_pin_dir_that_cannot_be_made_is_exit_3(
    loaded: LoadedScenario,
    root: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    error: OSError,
    hint: str | None,
) -> None:
    ctx = context(root, tmp_path, runner_for(root))

    real_mkdir = os.mkdir

    def mkdir(path: Any, mode: int = 0o777) -> None:
        if str(path).endswith("netbench-1a2b3c4d"):
            raise error
        real_mkdir(path, mode)

    monkeypatch.setattr(os, "mkdir", mkdir)

    with pytest.raises(HostEnvironmentError) as caught:
        BpfTestRunAdapter().setup(loaded, ctx)

    assert PIN_DIR in caught.value.message
    assert error.strerror is not None
    assert error.strerror in caught.value.message
    if hint is not None:
        assert hint in str(caught.value.hint)
    assert ctx.procs.calls == []  # type: ignore[attr-defined]
    assert [outcome.status for outcome in ctx.tracker.cleanup_all()] == ["already_gone"]


@pytest.mark.parametrize(
    ("name", "says"),
    [
        (
            "caps.bpf-net_admin.loadall.xdp_parse_drop",
            [
                "R1 has pointer with unsupported alu operation",
                "prog 'xdp_parse_drop': failed to load: -13",
            ],
        ),
        ("prog-loadall.error-bad-object", ["is not a proper ELF object"]),
        ("prog-loadall.error-pin-exists", ["failed to pin at", "File exists"]),
        ("prog-loadall.error-not-root", ["Operation not permitted"]),
    ],
)
def test_a_failed_load_is_exit_4_with_the_reason_and_the_whole_log_kept(
    loaded: LoadedScenario, root: Path, tmp_path: Path, name: str, says: list[str]
) -> None:
    stderr = captured(f"{name}.stderr.txt")
    procs = FakeRunner()
    procs.add(LOADALL, returncode=exit_of(name), stderr=stderr)
    ctx = context(root, tmp_path, procs)

    with pytest.raises(BackendError) as caught:
        BpfTestRunAdapter().setup(loaded, ctx)

    assert caught.value.exit_code == ExitCode.BACKEND_FAILURE
    for text in says:
        assert text in caught.value.message
    assert len(caught.value.message) < 1000
    saved = ctx.run_dir / "prog-loadall.stderr"
    assert saved.read_text(encoding="utf-8") == stderr
    assert str(saved) in str(caught.value.hint)
    assert [outcome.status for outcome in ctx.tracker.cleanup_all()] == ["removed"]


def test_a_load_that_hangs_is_exit_4(loaded: LoadedScenario, root: Path, tmp_path: Path) -> None:
    procs = FakeRunner()
    procs.add_timeout(LOADALL)
    ctx = context(root, tmp_path, procs)

    with pytest.raises(BackendError, match="timed out after 60 s"):
        BpfTestRunAdapter().setup(loaded, ctx)


def test_a_program_that_is_not_in_the_object_names_what_is(
    loaded: LoadedScenario, root: Path, tmp_path: Path
) -> None:
    procs = FakeRunner()
    procs.add(LOADALL, effect=pins_of(root, "xdp_pass", "other"))
    ctx = context(root, tmp_path, procs)

    with pytest.raises(BackendError) as caught:
        BpfTestRunAdapter().setup(loaded, ctx)

    assert "xdp_parse_drop" in caught.value.message
    assert "found: other, xdp_pass" in caught.value.message
    assert [outcome.status for outcome in ctx.tracker.cleanup_all()] == ["removed"]


def test_a_pin_named_after_the_section_is_found_as_bpftool_5_15_makes_it(
    loaded: LoadedScenario, root: Path, tmp_path: Path
) -> None:
    captured_5_15 = TOOL_OUTPUT / "bpftool" / "5.15.225"
    pin = (captured_5_15 / "ls-pins.xdp_parse_drop.txt").read_text(encoding="utf-8").strip()
    path = tmp_path / "xdp_parse_drop.bpf.o"
    path.write_bytes(elf_object([("xdp_parse_drop", "xdp")]))
    procs = FakeRunner()
    procs.add(LOADALL, effect=pins_of(root, pin))
    procs.add(PROG_RUN, stdout=(captured_5_15 / "prog-run.pass.txt").read_text(encoding="utf-8"))
    scenario = dataclasses.replace(loaded, object_path=path)

    ctx = set_up(scenario, root, tmp_path, procs)
    outcome = BpfTestRunAdapter().run_sample(scenario, ctx, 0, "measure", "udp-64")

    assert outcome.ok, outcome.error
    assert procs.calls[-1].args[:6] == (*PROG_RUN, "pinned", f"{PIN_DIR}/xdp")
    assert by_metric(outcome)["prog_ns_per_packet"].value == 6.0


def test_loader_output_is_kept_on_success_too(
    loaded: LoadedScenario, root: Path, tmp_path: Path
) -> None:
    ctx = set_up(loaded, root, tmp_path, runner_for(root))

    assert (ctx.run_dir / "prog-loadall.stdout").exists()
    assert (ctx.run_dir / "prog-loadall.stderr").exists()


def test_a_missing_bpftool_is_an_environment_error(
    loaded: LoadedScenario, root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    procs = FakeRunner()

    def missing(*args: object, **kwargs: object) -> None:
        raise HostEnvironmentError("cannot run bpftool: No such file or directory")

    monkeypatch.setattr(procs, "run", missing)
    ctx = context(root, tmp_path, procs)

    with pytest.raises(HostEnvironmentError):
        BpfTestRunAdapter().setup(loaded, ctx)
    assert [outcome.status for outcome in ctx.tracker.cleanup_all()] == ["removed"]


# --- one sample --------------------------------------------------------------------------------


def sample(
    loaded: LoadedScenario, root: Path, tmp_path: Path, procs: FakeRunner, case: str = "udp-64"
) -> tuple[SampleOutcome, RunContext]:
    ctx = set_up(loaded, root, tmp_path, procs)
    return BpfTestRunAdapter().run_sample(loaded, ctx, 3, "measure", case), ctx


@pytest.mark.parametrize(
    ("name", "action", "duration"),
    [("prog-run.drop", "XDP_DROP", 23), ("prog-run.pass", "XDP_PASS", 35)],
)
def test_a_sample_reports_the_cost_and_the_action(
    loaded: LoadedScenario, root: Path, tmp_path: Path, name: str, action: str, duration: int
) -> None:
    stdout = captured(f"{name}.txt")
    assert json.loads(stdout)["duration"] == duration
    procs = runner_for(root, run_stdout=stdout)

    outcome, ctx = sample(loaded, root, tmp_path, procs)
    values = by_metric(outcome)

    assert outcome.ok
    assert outcome.case == "udp-64"
    assert values["prog_ns_per_packet"] == MeasuredValue(
        "prog_ns_per_packet", float(duration), "available"
    )
    assert values["xdp_action"] == MeasuredValue("xdp_action", action, "available")
    assert "prog_mpps_single_core" not in values  # the runner derives it
    run_call = procs.calls[-1]
    packet = ctx.run_dir / "packets" / "udp-64.bin"
    assert run_call.args == (*PROG_RUN, "pinned", PIN, "data_in", str(packet), "repeat", "1000000")
    assert run_call.timeout == 30
    assert outcome.stdout_path == ctx.run_dir / "samples" / "0003-measure-udp-64.stdout"
    assert outcome.stdout_path.read_text(encoding="utf-8") == stdout
    assert outcome.stderr_path == ctx.run_dir / "samples" / "0003-measure-udp-64.stderr"


def test_each_case_runs_its_own_packet(loaded: LoadedScenario, root: Path, tmp_path: Path) -> None:
    procs = runner_for(root)
    ctx = set_up(loaded, root, tmp_path, procs)

    for case in CASES:
        BpfTestRunAdapter().run_sample(loaded, ctx, 0, "warmup", case)

    used = [call.args[call.args.index("data_in") + 1] for call in procs.calls[1:]]
    assert used == [str(ctx.run_dir / "packets" / f"{case}.bin") for case in CASES]


@pytest.mark.parametrize(
    ("name", "says"),
    [
        ("prog-run.error-missing-program", "No such file or directory"),
        ("prog-run.error-missing-frame", "failed to open"),
        ("prog-run.error-frame-too-small", "Invalid argument"),
        ("prog-run.error-frame-too-big", "No space left on device"),
        ("prog-run.error-not-root", "not in bpf file system"),
    ],
)
def test_a_failed_run_is_an_error_never_a_value(
    loaded: LoadedScenario, root: Path, tmp_path: Path, name: str, says: str
) -> None:
    # FR-EXT-004. With -j the reason is JSON on stdout (T2.2).
    procs = runner_for(root, run_returncode=exit_of(name), run_stdout=captured(f"{name}.txt"))

    outcome, _ = sample(loaded, root, tmp_path, procs)
    values = by_metric(outcome)

    assert not outcome.ok
    assert outcome.error is not None
    assert says in outcome.error
    for metric in ("prog_ns_per_packet", "xdp_action"):
        assert values[metric].status == "error"
        assert values[metric].value is None
        assert values[metric].reason == outcome.error


def test_a_failed_run_without_json_uses_stderr_then_the_exit_code(
    loaded: LoadedScenario, root: Path, tmp_path: Path
) -> None:
    procs = runner_for(
        root, run_returncode=1, run_stdout="", run_stderr="libbpf: something\nError: the reason\n"
    )
    outcome, _ = sample(loaded, root, tmp_path, procs)
    assert outcome.error is not None
    assert "Error: the reason" in outcome.error

    again = tmp_path / "again"
    (again / "root/sys/fs/bpf").mkdir(parents=True)
    procs = runner_for(again / "root", run_returncode=3, run_stdout="")
    outcome, _ = sample(loaded, again / "root", again, procs)
    assert outcome.error is not None
    assert "exit code 3" in outcome.error


def test_a_sample_that_hangs_is_an_error(
    loaded: LoadedScenario, root: Path, tmp_path: Path
) -> None:
    # FR-RUN-007: procs kills the process group; here it is reported.
    procs = runner_for(root, run_hangs=True)

    outcome, _ = sample(loaded, root, tmp_path, procs)

    assert not outcome.ok
    assert outcome.error is not None
    assert "timed out after 30 s" in outcome.error
    assert {value.status for value in outcome.values} == {"error"}


@pytest.mark.parametrize(
    ("stdout", "cost", "action"),
    [
        ("garbage", "invalid", "invalid"),
        ("", "invalid", "invalid"),
        ("[1, 2]", "invalid", "invalid"),
        ('{"retval": 2}', "invalid", "available"),
        ('{"retval": 2, "duration": 0}', "invalid", "available"),
        ('{"retval": 2, "duration": -5}', "invalid", "available"),
        ('{"retval": 2, "duration": 3.5}', "invalid", "available"),
        ('{"retval": 2, "duration": true}', "invalid", "available"),
        ('{"retval": 2, "duration": "30"}', "invalid", "available"),
        ('{"duration": 30}', "available", "invalid"),
        ('{"retval": 7, "duration": 30}', "available", "invalid"),
        ('{"retval": 5, "duration": 30}', "available", "invalid"),
        ('{"retval": -1, "duration": 30}', "available", "invalid"),
        ('{"retval": true, "duration": 30}', "available", "invalid"),
        ('{"retval": 1, "duration": 30, "new_in_a_later_version": 1}', "available", "available"),
    ],
)
def test_output_that_cannot_be_read_is_invalid_never_a_value(
    loaded: LoadedScenario, root: Path, tmp_path: Path, stdout: str, cost: str, action: str
) -> None:
    outcome, _ = sample(loaded, root, tmp_path, runner_for(root, run_stdout=stdout))
    values = by_metric(outcome)

    # The command worked and its output is the problem: the runner stops on an invalid value.
    assert outcome.ok
    assert values["prog_ns_per_packet"].status == cost
    assert values["xdp_action"].status == action
    for value in values.values():
        assert (value.value is None) == (value.status != "available")
        assert (value.reason is None) == (value.status == "available")


def test_numbers_printed_with_a_failing_exit_are_not_taken(
    loaded: LoadedScenario, root: Path, tmp_path: Path
) -> None:
    procs = runner_for(root, run_returncode=1, run_stdout='{"retval": 2, "duration": 30}')

    outcome, _ = sample(loaded, root, tmp_path, procs)

    assert not outcome.ok
    assert {value.status for value in outcome.values} == {"error"}
    assert outcome.error is not None
    assert "exit code 1" in outcome.error


def test_a_sample_uses_the_scenario_repeat_and_timeout(root: Path, tmp_path: Path) -> None:
    text = SCENARIO.read_text(encoding="utf-8")
    text = text.replace("repeat: 1000000", "repeat: 500").replace(
        "sample_timeout_s: 30", "sample_timeout_s: 7"
    )
    path = tmp_path / "s.yaml"
    path.write_text(text.replace("../objects/", f"{FIXTURES}/scenarios/objects/"), encoding="utf-8")
    other = load_scenario(path, backends={"bpf_test_run": BpfTestRunAdapter.info})
    procs = runner_for(root)

    outcome, _ = sample(other, root, tmp_path, procs)

    assert outcome.ok
    assert procs.calls[-1].args[-2:] == ("repeat", "500")
    assert procs.calls[-1].timeout == 7


def test_an_error_reported_with_exit_0_is_still_an_error(
    loaded: LoadedScenario, root: Path, tmp_path: Path
) -> None:
    stdout = captured("prog-run.error-frame-too-small.txt")

    outcome, _ = sample(loaded, root, tmp_path, runner_for(root, run_stdout=stdout))

    assert not outcome.ok
    assert {value.status for value in outcome.values} == {"error"}


def test_hostile_output_is_shortened_in_a_reason(
    loaded: LoadedScenario, root: Path, tmp_path: Path
) -> None:
    stdout = json.dumps({"error": "x" * 100_000})
    procs = runner_for(root, run_returncode=255, run_stdout=stdout)

    outcome, _ = sample(loaded, root, tmp_path, procs)

    assert outcome.error is not None
    assert len(outcome.error) < 1000


# --- the parsers, on what bpftool printed ------------------------------------------------------


def test_parse_reads_a_captured_success() -> None:
    assert parse_prog_run_json(captured("prog-run.pass.txt")) == ProgRun(retval=2, duration=35)
    assert parse_prog_run_json(captured("prog-run.drop-1500.txt")) == ProgRun(1, 27)


def test_parse_reads_a_captured_error() -> None:
    parsed = parse_prog_run_json(captured("prog-run.error-frame-too-big.txt"))

    assert parsed == ProgRunError("failed to run program: No space left on device")


@pytest.mark.parametrize("text", ["", "{", "null", "[]", '"x"', '{"other": 1}', '{"error": 5}'])
def test_parse_refuses_what_it_cannot_read(text: str) -> None:
    with pytest.raises(UnreadableOutputError):
        parse_prog_run_json(text)


def test_the_loader_summary_finds_the_verifier_reason() -> None:
    summary = loader_error_summary(captured("caps.bpf-net_admin.loadall.xdp_parse_drop.stderr.txt"))

    assert summary.startswith("R1 has pointer with unsupported alu operation")
    assert "Error: failed to load object file" in summary
    assert "processed 31 insns" not in summary


def test_the_loader_summary_of_empty_output_says_so() -> None:
    assert loader_error_summary("") == "no output"


# --- through the run engine --------------------------------------------------------------------


class Probed(BpfTestRunAdapter):
    """The real adapter, with the host checks taken as passed: they are tested in test_doctor."""

    def probe(self, ctx_root: Path, procs: Any) -> list[CheckResult]:
        return []

    def tool_versions(self, procs: Any) -> dict[str, str | None]:
        return {"bpftool": "7.4.0", "libbpf": "1.4"}


def fake_host(root: Path, procs: FakeRunner) -> Host:
    moments = iter(
        datetime(2026, 11, 10, 10, 0, tzinfo=UTC) + timedelta(seconds=s) for s in range(999)
    )
    sources = Sources(
        root=root,
        procs=FakeRunner(),
        which=lambda name: None,
        uname=lambda: Uname("Linux", "6.8.0-147-generic", "#147", "x86_64"),
        cpu_count=lambda: 4,
        affinity=lambda: {0, 1, 2, 3},
        loadavg=lambda: (0.1, 0.1, 0.1),
        hostname=lambda: "bench",
        python_version=lambda: "3.12.3",
        python_implementation=lambda: "CPython",
    )
    return Host(
        procs=procs,
        sources=sources,
        root=root,
        clock=lambda: next(moments),
        new_run_id=lambda: RUN_ID,
        get_affinity=lambda: {0, 1, 2, 3},
        set_affinity=lambda cpus: None,
        euid=lambda: 0,
        environ={},
    )


@pytest.fixture
def host_root(tmp_path: Path) -> Path:
    import shutil

    path = tmp_path / "host"
    shutil.copytree(FIXTURES / "fs" / "ubuntu2404-root", path)
    (path / "sys/fs/bpf").mkdir(parents=True, exist_ok=True)
    return path


def test_a_whole_run_gives_a_result_and_leaves_nothing(
    loaded: LoadedScenario, host_root: Path, tmp_path: Path
) -> None:
    workdir = tmp_path / "work"
    procs = runner_for(host_root)
    passing = workdir / "runs" / RUN_ID / "packets" / "udp-other-port.bin"
    pass_output = captured("prog-run.pass.txt")
    procs.add((*PROG_RUN, "pinned", PIN, "data_in", str(passing)), stdout=pass_output)
    host = fake_host(host_root, procs)
    prepared = prepare(loaded, Probed(), host)

    outcome = execute(prepared, RunOptions(workdir=workdir), host)
    result = outcome.result

    assert outcome.exit_code == ExitCode.OK, result.run.error
    assert result.run.status == "success"
    assert [case.name for case in result.cases] == list(CASES)
    expected = {
        "udp-64": (23, "XDP_DROP"),
        "udp-1500": (23, "XDP_DROP"),
        "udp-other-port": (35, "XDP_PASS"),
    }
    for case in result.cases:
        ns, action = expected[case.name]
        metrics = {metric.name: metric for metric in case.metrics}
        assert metrics["prog_ns_per_packet"].values == [float(ns)] * 2
        assert metrics["prog_ns_per_packet"].warmup_values == [float(ns)] * 2  # one per load
        assert metrics["prog_mpps_single_core"].values == [1000 / ns] * 2
        assert metrics["xdp_action"].values == [action] * 2
        assert case.checks[0].status == "pass"
    assert result.backend.tools == {"bpftool": "7.4.0", "libbpf": "1.4"}
    # Two loads (ADR-0011): the pin dir is made, loaded and removed twice, with the same name.
    assert [(r.id, r.status) for r in result.cleanup.resources] == [(PIN_DIR, "removed")] * 2
    assert result.cleanup.status == "ok"
    assert list((host_root / "sys/fs/bpf").iterdir()) == []
    assert len([call for call in procs.calls if call.args[:3] == LOADALL]) == 2
    assert len([call for call in procs.calls if call.args[:4] == PROG_RUN]) == 4 * 3
    assert [(s.load, s.phase) for s in result.samples if s.case == "udp-64"] == [
        (0, "warmup"),
        (0, "measure"),
        (1, "warmup"),
        (1, "measure"),
    ]


def test_a_whole_run_whose_check_fails_is_exit_4(
    loaded: LoadedScenario, host_root: Path, tmp_path: Path
) -> None:
    # FR-RUN-009: udp-other-port expects XDP_PASS, and every replayed sample says XDP_DROP.
    procs = runner_for(host_root)
    host = fake_host(host_root, procs)

    outcome = execute(prepare(loaded, Probed(), host), RunOptions(workdir=tmp_path / "w"), host)
    result = outcome.result

    assert result.run.status == "failed"
    assert outcome.exit_code == ExitCode.BACKEND_FAILURE
    checks = {case.name: case.checks[0].status for case in result.cases}
    assert checks == {"udp-64": "pass", "udp-1500": "pass", "udp-other-port": "fail"}
    assert result.cleanup.status == "ok"


def test_a_whole_run_that_fails_to_load_still_cleans_up(
    loaded: LoadedScenario, host_root: Path, tmp_path: Path
) -> None:
    procs = FakeRunner()
    name = "prog-loadall.error-bad-object"
    procs.add(LOADALL, returncode=exit_of(name), stderr=captured(f"{name}.stderr.txt"))
    host = fake_host(host_root, procs)

    outcome = execute(prepare(loaded, Probed(), host), RunOptions(workdir=tmp_path / "w"), host)

    assert outcome.exit_code == ExitCode.BACKEND_FAILURE
    assert outcome.result.run.error is not None
    assert "is not a proper ELF object" in outcome.result.run.error.message
    assert [r.status for r in outcome.result.cleanup.resources] == ["removed"]
    assert list((host_root / "sys/fs/bpf").iterdir()) == []


def test_the_resource_names_match_what_cleanup_stale_looks_for() -> None:
    # A run that crashed must be findable by `netbench cleanup --stale` (T4.6).
    from netbench_ci import stale

    assert stale._PIN_DIR.fullmatch(PIN_DIR.rsplit("/", 1)[1])
    assert PIN_DIR.rsplit("/", 1)[1] == resources.run_prefix(RUN_ID)


def test_nothing_else_is_kept_between_runs() -> None:
    # One adapter object, several runs: all run state lives in the context.
    adapter = BpfTestRunAdapter()

    assert vars(adapter) == {}
