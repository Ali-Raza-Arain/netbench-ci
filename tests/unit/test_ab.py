# Covers: FR-AB-001, FR-RUN-010, FR-SAFE-005, FR-CMP-011, FR-CLI-006, F-32
"""``netbench ab`` with a fake backend: ABBA order, one session, both results, the comparison."""

import json
import os
import tempfile
from collections.abc import Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any

import pytest
from helpers.fake_adapter import FakeAdapter
from helpers.run_host import fake_host

from netbench_ci import cli, runner
from netbench_ci.adapters import registry
from netbench_ci.adapters.base import PlannedAction, RunContext, RunPlan, SampleOutcome
from netbench_ci.errors import InputError
from netbench_ci.exit_codes import ExitCode
from netbench_ci.resources import Resource
from netbench_ci.results.io import load_document
from netbench_ci.results.models import Comparison, PlanReport, Result
from netbench_ci.runner import Host, RunOptions, execute_ab, prepare_ab
from netbench_ci.safety import Grants
from netbench_ci.scenario import LoadedScenario, Overrides, ScenarioError, load_scenario
from netbench_ci.workspace import Owner

ID_A = "1a2b3c4d-5e6f-4a7b-8c9d-0e1f2a3b4c5d"
ID_B = "9f8e7d6c-5b4a-4c3d-8e2f-1a0b9c8d7e6f"
SCENARIO = """
schema_version: 1
name: fake-ab
backend: fake
program:
  object: not-read.o
  name: xdp_fake
packets:
  - name: p
    template: ipv4_udp
    expect_action: XDP_PASS
run:
  warmup_samples: 1
  samples: 4
  loads: 1  # these tests pin one load; the repeated-loads tests set their own
metrics: [fake_ns]
noise:
  min_samples: 2
"""
TWO_CASES = SCENARIO.replace(
    "    expect_action: XDP_PASS\n",
    "    expect_action: XDP_PASS\n  - name: q\n    template: ipv4_udp\n    size: 128\n",
)
Step = tuple[str, ...]


class Abba(FakeAdapter):
    """A fake backend that tells A from B by the object file, and logs every call to ``log``.

    ``values`` and ``fail`` are keyed by the object file name; ``fail`` takes ``fail_in`` names.
    """

    def __init__(
        self,
        log: list[Step],
        values: Mapping[str, Sequence[float]],
        fail: Mapping[str, str] | None = None,
        interrupt: Mapping[str, str] | None = None,
    ) -> None:
        super().__init__()
        self.log = log
        self.by_object = values
        self.fail = fail or {}
        self.interrupt = interrupt or {}

    def _become(self, name: str) -> None:
        self.values = list(self.by_object[name])
        self.fail_in = self.fail.get(name)
        self.interrupt_at = self.interrupt.get(name)

    def setup(self, scenario: Any, ctx: RunContext) -> None:
        name = scenario.object_path.name
        ctx.state["object"] = name
        self._become(name)
        self.log.append((name, "setup"))
        super().setup(scenario, ctx)
        ctx.tracker.register(
            Resource(
                "bpffs_pin_dir",
                f"/sys/fs/bpf/netbench-{ctx.run_id[:8]}",
                lambda: (self.log.append((name, "cleanup")), "removed")[1],  # type: ignore[arg-type,return-value]
                "rm by hand",
            )
        )

    def run_sample(
        self, scenario: Any, ctx: RunContext, index: int, phase: str, case: str
    ) -> SampleOutcome:
        name = str(ctx.state["object"])
        self._become(name)
        self.log.append((name, str(index), case))
        return super().run_sample(scenario, ctx, index, phase, case)

    def teardown(self, ctx: RunContext) -> None:
        name = str(ctx.state.get("object", "?"))
        self._become(name) if name != "?" else None
        self.log.append((name, "teardown"))
        super().teardown(ctx)


def ids(*run_ids: str) -> Iterator[str]:
    yield from run_ids


def ab_host(*run_ids: str) -> Host:
    given = ids(*(run_ids or (ID_A, ID_B)))
    return fake_host(new_run_id=lambda: next(given))


def objects(path: Path) -> tuple[Path, Path]:
    a, b = path / "a.o", path / "b.o"
    a.write_bytes(b"\x7fELF-the-base-build")
    b.write_bytes(b"\x7fELF-the-head-build")
    return a, b


def loaded_pair(
    tmp_path: Path, text: str = SCENARIO, overrides: Overrides | None = None
) -> tuple[LoadedScenario, LoadedScenario]:
    path = tmp_path / "scenario.yaml"
    path.write_text(text, encoding="utf-8")
    a, b = objects(tmp_path)
    return tuple(  # type: ignore[return-value]
        load_scenario(
            path,
            backends={"fake": FakeAdapter.info},
            overrides=overrides,
            source="scenario.yaml",
            program_object=obj,
        )
        for obj in (a, b)
    )


def session(
    tmp_path: Path,
    log: list[Step],
    values: Mapping[str, Sequence[float]] | None = None,
    *,
    text: str = SCENARIO,
    host: Host | None = None,
    **adapter: Any,
) -> tuple[runner.RunOutcome, runner.RunOutcome]:
    values = values or {"a.o": [10.0], "b.o": [10.0]}
    pair = loaded_pair(tmp_path, text)
    host = ab_host() if host is None else host
    prepared = prepare_ab(*pair, (Abba(log, values, **adapter), Abba(log, values, **adapter)), host)
    return execute_ab(prepared, RunOptions(workdir=tmp_path / "work"), host)


def samples_only(log: list[Step]) -> list[Step]:
    return [step for step in log if len(step) == 3]


# --- the order: ABBA, one session -----------------------------------------------------------------


def test_samples_alternate_in_abba_blocks_and_measurement_starts_a_new_block(
    tmp_path: Path,
) -> None:
    log: list[Step] = []

    session(tmp_path, log)

    order = [(obj[0], int(index)) for obj, index, _ in samples_only(log)]
    # One warm-up sample (index 0): A B. Measurement (1-4) starts again at A B: A B B A A B B A.
    assert order == [
        ("a", 0), ("b", 0),
        ("a", 1), ("b", 1), ("b", 2), ("a", 2), ("a", 3), ("b", 3), ("b", 4), ("a", 4),
    ]  # fmt: skip


@pytest.mark.parametrize(
    ("run_order", "expected"),
    [
        (
            "round_robin",
            [("a", 0, "p"), ("b", 0, "p"), ("a", 0, "q"), ("b", 0, "q"),
             ("b", 1, "p"), ("a", 1, "p"), ("b", 1, "q"), ("a", 1, "q")],
        ),
        (
            "sequential",
            [("a", 0, "p"), ("b", 0, "p"), ("b", 1, "p"), ("a", 1, "p"),
             ("a", 0, "q"), ("b", 0, "q"), ("b", 1, "q"), ("a", 1, "q")],
        ),
    ],
)  # fmt: skip
def test_each_case_gets_abba_order_under_both_run_orders(
    tmp_path: Path, run_order: str, expected: list[tuple[str, int, str]]
) -> None:
    log: list[Step] = []
    text = TWO_CASES.replace(
        "  warmup_samples: 1\n  samples: 4\n", "  warmup_samples: 0\n  samples: 2\n"
    )

    session(tmp_path, log, text=text.replace("run:\n", f"run:\n  order: {run_order}\n"))

    assert [(obj[0], int(index), case) for obj, index, case in samples_only(log)] == expected


def test_setup_runs_a_then_b_and_teardown_and_cleanup_run_b_then_a(tmp_path: Path) -> None:
    log: list[Step] = []

    session(tmp_path, log)

    lifecycle = [step for step in log if len(step) == 2]
    assert lifecycle == [
        ("a.o", "setup"),
        ("b.o", "setup"),
        ("b.o", "teardown"),
        ("a.o", "teardown"),
        ("b.o", "cleanup"),
        ("a.o", "cleanup"),
    ]


def test_both_plans_are_confirmed_with_one_question(tmp_path: Path) -> None:
    class Sysctl(FakeAdapter):
        def plan(self, scenario: object, run_id: str) -> RunPlan:
            change = PlannedAction(
                "sysctl",
                f"set x for {run_id[:8]}",
                changes_host=True,
                requires_opt_in="--allow-sysctl",
            )
            return RunPlan(actions=(change,), required_capabilities=frozenset())

    questions: list[str] = []

    def ask(text: str) -> bool:
        questions.append(text)
        return True

    host = ab_host()
    prepared = prepare_ab(*loaded_pair(tmp_path), (Sysctl(), Sysctl()), host)
    options = RunOptions(workdir=tmp_path / "work", grants=Grants(allow_sysctl=True), ask=ask)

    a, b = execute_ab(prepared, options, host)

    assert (a.exit_code, b.exit_code) == (ExitCode.OK, ExitCode.OK)
    assert len(questions) == 1
    assert f"set x for {ID_A[:8]}" in questions[0] and f"set x for {ID_B[:8]}" in questions[0]


# --- the two results ------------------------------------------------------------------------------


def test_both_results_are_written_as_ordinary_results_of_one_session(tmp_path: Path) -> None:
    log: list[Step] = []

    a, b = session(tmp_path, log, {"a.o": [10.0], "b.o": [12.0]})

    assert a.exit_code == b.exit_code == ExitCode.OK
    assert a.result_path is not None and b.result_path is not None
    assert a.result_path.name == f"fake-ab-20261102T100000Z-{ID_A[:8]}.json"
    assert b.result_path.name == f"fake-ab-20261102T100000Z-{ID_B[:8]}.json"
    results = [
        load_document(p, expect=["netbench.result"], source=str(p))
        for p in (a.result_path, b.result_path)
    ]
    first, second = (r for r in results if isinstance(r, Result))
    assert (first.run.id, second.run.id) == (ID_A, ID_B)
    assert first.environment == second.environment  # one snapshot: same session
    assert first.scenario.comparability_sha256 == second.scenario.comparability_sha256
    assert first.program is not None and second.program is not None
    assert first.program.object_sha256 != second.program.object_sha256
    assert first.scenario.normalized["program"]["object"] == str(tmp_path / "a.o")
    values = {r.run.id: r.cases[0].metrics[0].values for r in (first, second)}
    assert values == {ID_A: [10.0] * 4, ID_B: [12.0] * 4}
    assert sorted(p.name for p in (tmp_path / "work" / "runs").iterdir()) == [ID_A, ID_B]


def test_a_failed_sample_stops_both_runs_and_the_other_says_why(tmp_path: Path) -> None:
    log: list[Step] = []

    a, b = session(tmp_path, log, fail={"a.o": "sample:2"})

    assert a.exit_code == b.exit_code == ExitCode.BACKEND_FAILURE
    assert a.result.run.error is not None and b.result.run.error is not None
    assert a.result.run.error.type == "BackendError"
    assert "injected failure in sample 2" in a.result.run.error.message
    assert b.result.run.error.type == "PartnerFailed"
    assert b.result.run.error.message.startswith("stopped because run a failed: sample 2")
    # Index 2 is B A: B's sample came first, then A failed; nothing after it ran.
    assert samples_only(log)[-2:] == [("b.o", "2", "p"), ("a.o", "2", "p")]
    assert [s for s in log if s[1] == "teardown"] == [("b.o", "teardown"), ("a.o", "teardown")]


def test_a_failed_setup_of_a_means_b_is_never_set_up_or_torn_down(tmp_path: Path) -> None:
    log: list[Step] = []

    a, b = session(tmp_path, log, fail={"a.o": "setup"})

    assert [step for step in log if len(step) == 2] == [("a.o", "setup"), ("a.o", "teardown")]
    assert a.result.run.status == b.result.run.status == "failed"
    assert b.result.run.error is not None and b.result.run.error.type == "PartnerFailed"
    assert b.result.samples == []


def test_a_failed_setup_of_b_stops_a_and_both_are_torn_down(tmp_path: Path) -> None:
    log: list[Step] = []

    a, b = session(tmp_path, log, fail={"b.o": "setup"})

    assert [step for step in log if len(step) == 2] == [
        ("a.o", "setup"),
        ("b.o", "setup"),
        ("b.o", "teardown"),
        ("a.o", "teardown"),
        ("a.o", "cleanup"),
    ]
    assert a.result.run.error is not None
    assert a.result.run.error.message.startswith("stopped because run b failed: injected")
    assert a.exit_code == b.exit_code == ExitCode.BACKEND_FAILURE


def test_an_interrupt_in_one_run_marks_both_interrupted(tmp_path: Path) -> None:
    log: list[Step] = []

    a, b = session(tmp_path, log, interrupt={"b.o": "sample:1"})

    assert a.exit_code == b.exit_code == ExitCode.INTERRUPTED
    assert a.result.run.status == b.result.run.status == "interrupted"
    assert ("a.o", "cleanup") in log and ("b.o", "cleanup") in log


def test_a_failed_check_after_the_run_fails_only_that_run(tmp_path: Path) -> None:
    class DropsInB(Abba):
        def run_sample(
            self, scenario: Any, ctx: RunContext, index: int, phase: str, case: str
        ) -> SampleOutcome:
            self.actions = ["XDP_DROP" if ctx.state["object"] == "b.o" else "XDP_PASS"]
            return super().run_sample(scenario, ctx, index, phase, case)

    log: list[Step] = []
    pair = loaded_pair(tmp_path)
    host = ab_host()
    values = {"a.o": [10.0], "b.o": [10.0]}
    prepared = prepare_ab(*pair, (DropsInB(log, values), DropsInB(log, values)), host)

    a, b = execute_ab(prepared, RunOptions(workdir=tmp_path / "work"), host)

    assert a.result.run.status == "success"
    assert b.result.run.status == "failed"
    assert b.exit_code == ExitCode.BACKEND_FAILURE


# --- preparing: ids, and what an A/B session refuses ----------------------------------------------


def test_run_ids_that_share_a_prefix_are_drawn_again(tmp_path: Path) -> None:
    same_prefix = ID_A[:6] + "ff" + ID_A[8:]
    host = ab_host(ID_A, same_prefix, ID_B)

    prepared = prepare_ab(*loaded_pair(tmp_path), (FakeAdapter(), FakeAdapter()), host)

    assert (prepared.a.run_id, prepared.b.run_id) == (ID_A, ID_B)


def test_run_ids_that_never_differ_are_a_bug(tmp_path: Path) -> None:
    host = fake_host(new_run_id=lambda: ID_A)

    with pytest.raises(ValueError, match="no distinct run id"):
        prepare_ab(*loaded_pair(tmp_path), (FakeAdapter(), FakeAdapter()), host)


def test_two_different_scenarios_are_not_an_ab_session(tmp_path: Path) -> None:
    a, _ = loaded_pair(tmp_path)
    _, b = loaded_pair(tmp_path, overrides=Overrides(repeat=7))

    with pytest.raises(ValueError, match="one scenario with two objects"):
        prepare_ab(a, b, (FakeAdapter(), FakeAdapter()), ab_host())


def test_an_ab_session_writes_no_single_output_file(tmp_path: Path) -> None:
    host = ab_host()
    prepared = prepare_ab(*loaded_pair(tmp_path), (FakeAdapter(), FakeAdapter()), host)

    with pytest.raises(ValueError, match="output must be None"):
        execute_ab(prepared, RunOptions(workdir=tmp_path / "w", output=tmp_path / "x.json"), host)


# --- loading the scenario with an object from the command line -----------------------------------


def test_the_object_replaces_program_object_and_is_recorded_as_given(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "scenarios").mkdir()
    path = tmp_path / "scenarios" / "s.yaml"
    path.write_text(SCENARIO, encoding="utf-8")
    objects(tmp_path)
    monkeypatch.chdir(tmp_path)

    loaded = load_scenario(
        path, backends={"fake": FakeAdapter.info}, program_object=Path("a.o"), builtin_root=tmp_path
    )

    assert loaded.object_path == tmp_path / "a.o"  # from the working directory, not scenarios/
    assert loaded.normalized.program is not None
    assert loaded.normalized.program.object == "a.o"
    assert loaded.builtin_root is None  # the object is not under _builtin/


def test_a_scenario_without_a_program_cannot_take_an_object(tmp_path: Path) -> None:
    path = tmp_path / "s.yaml"
    path.write_text(SCENARIO.replace("program:\n  object: not-read.o\n  name: xdp_fake\n", ""))
    a, _ = objects(tmp_path)

    with pytest.raises(ScenarioError, match="program: required"):
        load_scenario(path, backends={"fake": FakeAdapter.info}, program_object=a)


def test_an_object_that_is_not_elf_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "s.yaml"
    path.write_text(SCENARIO)
    (tmp_path / "x.o").write_bytes(b"text")

    with pytest.raises(ScenarioError, match="is not an ELF object"):
        load_scenario(path, backends={"fake": FakeAdapter.info}, program_object=tmp_path / "x.o")


# --- the command ----------------------------------------------------------------------------------


class Bench:
    """A working directory with a scenario, two objects, a fake backend and a fake host."""

    def __init__(self, path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.path = path
        self.log: list[Step] = []
        self.values: dict[str, Sequence[float]] = {"a.o": [10.0], "b.o": [10.0]}
        self.fail: dict[str, str] = {}
        self.host = ab_host()
        monkeypatch.chdir(path)
        monkeypatch.setattr(tempfile, "tempdir", str(path / "tmp"))
        (path / "tmp").mkdir()
        (path / "scenario.yaml").write_text(SCENARIO, encoding="utf-8")
        objects(path)
        monkeypatch.setitem(
            registry._REGISTRY,
            "fake",
            lambda: Abba(self.log, self.values, self.fail),  # type: ignore[arg-type,dict-item]
        )
        monkeypatch.setattr(runner.Host, "of_this_process", classmethod(lambda cls: self.host))

    def results(self) -> list[Path]:
        return sorted((self.path / ".netbench" / "results").glob("*.json"))


@pytest.fixture
def bench(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Bench:
    return Bench(tmp_path, monkeypatch)


def ab(*argv: str) -> int:
    return cli.main(["ab", "scenario.yaml", "--a", "a.o", "--b", "b.o", *argv])


def test_the_same_object_twice_passes(bench: Bench, capsys: pytest.CaptureFixture[str]) -> None:
    code = cli.main(["ab", "scenario.yaml", "--a", "a.o", "--b", "a.o"])

    out = capsys.readouterr().out
    assert code == ExitCode.OK
    assert "Run a: a.o" in out and "Run b: a.o" in out
    assert "PASS" in out
    assert len(bench.results()) == 2


def test_a_slower_b_is_a_regression_and_the_comparison_is_written(
    bench: Bench, capsys: pytest.CaptureFixture[str]
) -> None:
    bench.values["b.o"] = [13.0, 13.1, 12.9, 13.2, 13.0]
    bench.values["a.o"] = [10.0, 10.1, 9.9, 10.2, 10.0]

    code = ab("--output", "cmp.json", "--pairs", "10")

    assert code == ExitCode.REGRESSION
    comparison = load_document(Path("cmp.json"), expect=["netbench.comparison"], source="cmp.json")
    assert isinstance(comparison, Comparison)
    assert comparison.verdict == "regression"
    assert comparison.compatibility.status == "compatible"
    names = [p.name for p in bench.results()]
    assert comparison.baseline.ref == f".netbench/results/{names[0]}"
    assert comparison.current.ref == f".netbench/results/{names[1]}"
    result = load_document(bench.results()[0], expect=["netbench.result"], source="r")
    assert isinstance(result, Result)
    assert result.run.overrides.samples == 10  # --pairs is the samples override
    assert result.run.argv_redacted[:2] == ["netbench", "ab"]


def test_under_sudo_the_comparison_file_goes_to_the_user(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The runs' own files are given back by the run engine; --output is written after it.
    given: list[int] = []
    monkeypatch.setattr(cli, "sudo_owner", lambda **_: Owner(os.getuid(), os.getgid()))
    monkeypatch.setattr(os, "fchown", lambda fd, uid, gid: given.append(os.fstat(fd).st_ino))

    ab("--output", "cmp.json")

    assert given == [Path("cmp.json").stat().st_ino]


def test_json_puts_only_the_comparison_on_stdout(
    bench: Bench, capsys: pytest.CaptureFixture[str]
) -> None:
    code = ab("--json")

    captured = capsys.readouterr()
    assert code == ExitCode.OK
    assert json.loads(captured.out)["kind"] == "netbench.comparison"
    assert "Run a:" in captured.err and "Plan" in captured.err


def test_a_dry_run_prints_both_plans_and_runs_nothing(
    bench: Bench, capsys: pytest.CaptureFixture[str]
) -> None:
    code = ab("--dry-run", "--json")

    plans = json.loads(capsys.readouterr().out)
    assert code == ExitCode.OK
    assert [PlanReport.model_validate(p).run_id for p in plans] == [ID_A, ID_B]
    assert bench.log == []
    assert not (bench.path / ".netbench").exists()


def test_a_failed_run_gives_its_code_and_no_comparison(
    bench: Bench, capsys: pytest.CaptureFixture[str]
) -> None:
    bench.fail["b.o"] = "sample:3"

    code = ab("--output", "cmp.json")

    err = capsys.readouterr().err
    assert code == ExitCode.BACKEND_FAILURE
    assert "No comparison: run a and b did not succeed." in err
    assert not Path("cmp.json").exists()
    assert len(bench.results()) == 2  # both results are still written (FR-RUN-010)


@pytest.mark.parametrize(
    ("argv", "message"),
    [
        (["--a", "missing.o", "--b", "b.o"], "--a missing.o: no such file"),
        (["--a", "a.o", "--b", "missing.o"], "--b missing.o: no such file"),
        (["--a", "a.o", "--b", "b.o", "--threshold", "fake_extra=5"], "no metric of that name"),
        (["--a", "a.o", "--b", "b.o", "--threshold", "fake_ns=x"], "not METRIC=PCT"),
        (["--a", "a.o", "--b", "b.o", "--allow-mismatch", "arch"], "cannot be allowed"),
        (["--a", "a.o", "--b", "b.o", "--output", "a.o"], "is a file the scenario reads"),
        (["--a", "a.o", "--b", "b.o", "--label", "Bad=1"], "invalid --label"),
    ],
)
def test_bad_input_is_refused_before_anything_runs(
    bench: Bench, capsys: pytest.CaptureFixture[str], argv: list[str], message: str
) -> None:
    code = cli.main(["ab", "scenario.yaml", *argv])

    assert code == ExitCode.INVALID_INPUT
    assert message in capsys.readouterr().err
    assert bench.log == []


def test_both_objects_are_required(bench: Bench, capsys: pytest.CaptureFixture[str]) -> None:
    code = cli.main(["ab", "scenario.yaml", "--a", "a.o"])

    assert code == ExitCode.INVALID_INPUT
    assert "--b" in capsys.readouterr().err


def test_check_comparison_options_matches_what_compare_refuses() -> None:
    from netbench_ci.compare.comparison import check_comparison_options

    check_comparison_options({"fake_ns"}, {"default"}, written_thresholds=["fake_ns=5:1"])
    with pytest.raises(InputError, match="would change nothing"):
        check_comparison_options(
            {"fake_ns"}, {"default", "fake_ns"}, written_thresholds=["default=5"]
        )


def test_a_text_dry_run_shows_each_plan_under_its_object(
    bench: Bench, capsys: pytest.CaptureFixture[str]
) -> None:
    code = ab("--dry-run")

    out = capsys.readouterr().out
    assert code == ExitCode.OK
    assert out.startswith("NetBench CI ")
    assert out.index("Run a: a.o\nPlan\n") < out.index("Run b: b.o\nPlan\n")
    assert bench.log == []


def test_a_scenario_warning_is_shown_once_not_once_per_object(
    bench: Bench, caplog: pytest.LogCaptureFixture
) -> None:
    ab("--dry-run", "--pairs", "1")

    below = [r for r in caplog.records if "below noise.min_samples" in r.getMessage()]
    assert len(below) == 1


# --- repeated loads: blocks that load both objects (ADR-0011) -------------------------------------


def test_each_block_loads_both_objects_and_restarts_abba(tmp_path: Path) -> None:
    log: list[Step] = []

    a, b = session(tmp_path, log, text=SCENARIO.replace("loads: 1", "loads: 2"))

    assert (a.exit_code, b.exit_code) == (ExitCode.OK, ExitCode.OK)
    block = [
        ("a.o", "setup"),
        ("b.o", "setup"),
        ("b.o", "teardown"),
        ("a.o", "teardown"),
        ("b.o", "cleanup"),
        ("a.o", "cleanup"),
    ]
    assert [step for step in log if len(step) == 2] == block * 2
    # 4 pairs over 2 blocks: each block warms up (A B), then starts its measurement at A B.
    order = [(obj[0], int(index)) for obj, index, _ in samples_only(log)]
    assert order == [
        ("a", 0), ("b", 0), ("a", 1), ("b", 1), ("b", 2), ("a", 2),
        ("a", 3), ("b", 3), ("a", 4), ("b", 4), ("b", 5), ("a", 5),
    ]  # fmt: skip
    for outcome in (a, b):
        assert outcome.result.sample_loads("p", "measure") == [0, 0, 1, 1]
        assert outcome.result.scenario.normalized["run"]["loads"] == 2
