# Covers: FR-RUN-006, FR-RUN-007, FR-RUN-010, FR-SAFE-004, FR-SAFE-005, FR-SAFE-006, FR-EXT-004
# Covers: NFR-REL-002
"""Every command and every file change of a real adapter, failing in every way (T6.1).

One good run counts the commands. Then each command in turn fails in each way, in a run of its own
through the real engine. Whatever fails and wherever, the same rules hold: see ``check``.
"""

import itertools
import json
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import pytest
from helpers.fault_hosts import (
    BREAKING,
    GARBLING,
    INTERRUPTING,
    MICRO_NS,
    NAPI_NS,
    PROG_NS,
    Fault,
    FileFaults,
    Injector,
    LabHost,
    MicroHost,
    Reply,
    SimulatedHost,
)
from helpers.run_host import FS, RUN_ID, clock, fake_host
from helpers.tool_output import ALL_TOOLS, VERSION_PROBES, canned_runner, fake_which

from netbench_ci import environment
from netbench_ci.adapters.base import Adapter, RunContext
from netbench_ci.adapters.bpf_test_run import LOAD_TIMEOUT_SECONDS, BpfTestRunAdapter
from netbench_ci.adapters.lab_veth import LabVethAdapter
from netbench_ci.doctor import CheckContext, run_checks
from netbench_ci.errors import HostEnvironmentError
from netbench_ci.exit_codes import ExitCode
from netbench_ci.lab.topology import VethTopology
from netbench_ci.procs import ProcResult, SubprocessRunner
from netbench_ci.results import io
from netbench_ci.results.models import CheckResult
from netbench_ci.runner import (
    Host,
    RunOptions,
    RunOutcome,
    execute,
    execute_ab,
    prepare,
    prepare_ab,
)
from netbench_ci.safety import Grants
from netbench_ci.scenario import LoadedScenario, load_scenario

OBJECT = Path(__file__).parents[1] / "fixtures/scenarios/objects/xdp_dummy.bpf.o"
OTHER_RUN_ID = "2b3c4d5e-6f70-4a7b-8c9d-0e1f2a3b4c5d"
SAMPLE_TIMEOUT_S = 7
HARMLESS = ("iterdir cpu/vulnerabilities", "rmdir run/netbench")
"""A read whose failure the environment explains, and an empty directory on a tmpfs."""
GRANTS = Grants(allow_sysctl=True, yes=True)

MICRO = {
    "schema_version": 1,
    "name": "faults",
    "backend": "bpf_test_run",
    "program": {"object": str(OBJECT), "name": "xdp_parse_drop"},
    "packets": [{"name": "udp", "template": "ipv4_udp", "expect_action": "XDP_DROP"}],
    "run": {
        "warmup_samples": 1, "samples": 4, "loads": 2, "sample_timeout_s": SAMPLE_TIMEOUT_S,
    },
}  # fmt: skip
LAB = {
    "schema_version": 1,
    "name": "faults",
    "backend": "lab_veth",
    "program": {"object": str(OBJECT), "name": "xdp_drop"},
    "lab": {"dut_cpus": [2], "generator_cpus": [1], "duration_s": 1},
    "traffic": {"rate_pps": 200_000},
    "metrics": ["dut_napi_ns_per_packet", "prog_run_ns_per_packet"],
    "run": {
        "warmup_samples": 0, "samples": 2, "loads": 2, "sample_timeout_s": SAMPLE_TIMEOUT_S,
    },
}  # fmt: skip


class Micro(BpfTestRunAdapter):
    """The real adapter; the host checks are tested in test_doctor."""

    def probe(self, ctx_root: Path, procs: Any) -> list[CheckResult]:
        return []

    def tool_versions(self, procs: Any) -> dict[str, str | None]:
        return {}


class Lab(LabVethAdapter):
    """The real adapter, with the simulated host's CPUs and clock."""

    def __init__(self, host: LabHost) -> None:
        self.host = host

    def probe(self, ctx_root: Path, procs: Any) -> list[CheckResult]:
        return []

    def tool_versions(self, procs: Any) -> dict[str, str | None]:
        return {}

    def _topology(self, ctx: RunContext) -> VethTopology:
        def sleep(seconds: float) -> None:
            self.host.now_ns += int(seconds * 1e9)

        return VethTopology(
            ctx.run_id, ctx.tracker, ctx.procs, root=ctx.fs_root, affinity=self.host.affinity,
            sleep=sleep, clock=lambda: self.host.now_ns / 1e9,
        )  # fmt: skip

    def setup(self, scenario: LoadedScenario, ctx: RunContext) -> None:
        super().setup(scenario, ctx)
        state: Any = ctx.state["lab_veth"]
        state.counters._clock_ns = lambda: self.host.now_ns


@dataclass(frozen=True)
class Backend:
    """One way to run NetBench on a simulated host."""

    document: dict[str, Any]
    make_host: Callable[[Path], SimulatedHost]
    make_adapter: Callable[[Any], Adapter]
    truth: dict[str, float]
    ab: bool = False


MICRO_TRUTH = {"prog_ns_per_packet": float(MICRO_NS), "prog_mpps_single_core": 1000 / MICRO_NS}
LAB_TRUTH = {
    "dut_napi_ns_per_packet": float(NAPI_NS),
    "prog_run_ns_per_packet": float(PROG_NS),
    "dut_rx_pps": 191_491 / 0.957445,
    "gen_tx_pps": 191_491 / 0.957445,
    "dut_rx_dropped_pps": 0.0,
    "gen_tx_errors_pps": 0.0,
    "offered_vs_received_pct": 100.0,
}
BACKENDS = {
    "bpf_test_run": Backend(MICRO, MicroHost, lambda _: Micro(), MICRO_TRUTH),
    "bpf_test_run ab": Backend(MICRO, MicroHost, lambda _: Micro(), MICRO_TRUTH, ab=True),
    "lab_veth": Backend(LAB, LabHost, Lab, LAB_TRUTH),
}


class Bench:
    """Runs one backend again and again, each time in a directory and on a host of its own."""

    def __init__(self, backend: Backend, tmp_path: Path) -> None:
        self.backend = backend
        self.tmp_path = tmp_path
        self.count = itertools.count()
        path = tmp_path / "scenario.yaml"
        path.write_text(json.dumps(backend.document))
        infos = {"bpf_test_run": BpfTestRunAdapter.info, "lab_veth": LabVethAdapter.info}
        self.scenario = load_scenario(path, backends=infos, source="scenario.yaml")

    def host(self) -> SimulatedHost:
        return self.backend.make_host(self.tmp_path / f"host{next(self.count)}")

    def run(self, simulated: SimulatedHost) -> list[RunOutcome]:
        ids = itertools.cycle([RUN_ID, OTHER_RUN_ID])
        host: Host = fake_host(
            procs=simulated, root=simulated.root, euid=lambda: 0, clock=clock(),
            new_run_id=lambda: next(ids),
        )  # fmt: skip
        options = RunOptions(workdir=self.tmp_path / f"work{next(self.count)}", grants=GRANTS)
        if self.backend.ab:
            adapters = (
                self.backend.make_adapter(simulated),
                self.backend.make_adapter(simulated),
            )
            prepared = prepare_ab(self.scenario, self.scenario, adapters, host)
            return list(execute_ab(prepared, options, host))
        adapter = self.backend.make_adapter(simulated)
        return [execute(prepare(self.scenario, adapter, host), options, host)]

    def good_run(self) -> SimulatedHost:
        """A run without a fault: every check below would mean nothing if this one failed."""
        simulated = self.host()
        for outcome in self.run(simulated):
            assert outcome.exit_code == ExitCode.OK, outcome.result.run.error
            check_numbers(outcome, self.backend.truth)
            for metric in outcome.result.cases[0].metrics:
                assert metric.status == "available", metric
        assert simulated.leftovers() == set()
        assert simulated.foreign_intact()
        return simulated

    def faults(
        self, inject: Injector, *, lasting: bool = False
    ) -> Iterator[tuple[str, SimulatedHost, list[RunOutcome]]]:
        for at, (argv, _) in enumerate(self.good_run().calls):
            simulated = self.host()
            simulated.fault = Fault(at, inject, lasting)
            yield f"command {at}: {' '.join(argv)}", simulated, self.run(simulated)


@pytest.fixture(params=list(BACKENDS))
def bench(request: pytest.FixtureRequest, tmp_path: Path) -> Bench:
    return Bench(BACKENDS[request.param], tmp_path)


def check_numbers(outcome: RunOutcome, truth: dict[str, float]) -> None:
    """Every number in the result is the one the host really had: nothing is made up."""
    for case in outcome.result.cases:
        for metric in case.metrics:
            if metric.unit != "action":
                for value in [*metric.warmup_values, *metric.values]:
                    assert value == pytest.approx(truth[metric.name]), metric.name
            assert metric.status == "available" or metric.reason, metric.name


def check(
    where: str,
    simulated: SimulatedHost,
    outcomes: list[RunOutcome],
    truth: dict[str, float],
    codes: set[ExitCode],
) -> None:
    """What holds after any fault: an honest result, and nothing left that it does not name."""
    reported: set[str] = set()
    for outcome in outcomes:
        result = outcome.result
        assert outcome.unexpected is None, f"{where}: {outcome.unexpected!r}"
        assert outcome.exit_code in codes, f"{where}: {outcome.exit_code!r} {result.run.error}"
        if outcome.result_path is None:
            assert outcome.save_error is not None, where
        else:
            assert io.load_document(outcome.result_path) == result, where
        if result.run.status != "success":
            assert result.run.error is not None, where
            assert result.run.error.message, where
        failed = [r for r in result.cleanup.resources if r.status == "failed"]
        assert all(r.manual_hint and r.error for r in failed), where
        assert (outcome.cleanup_error is not None) == bool(failed), where
        if failed:
            assert outcome.exit_code in (ExitCode.CLEANUP_FAILED, ExitCode.INTERRUPTED), where
        reported |= {r.id for r in failed}
        check_numbers(outcome, truth)
    unreported = simulated.leftovers() - reported
    assert not unreported, f"{where}: left behind without a word: {unreported}"
    assert simulated.foreign_intact(), where


def is_cleanup(where: str) -> bool:
    return any(text in where for text in (" delete ", "modprobe -r"))


# --- commands ----------------------------------------------------------------------------------


@pytest.mark.parametrize("name", BREAKING)
def test_a_command_that_breaks_never_passes_for_a_good_run(bench: Bench, name: str) -> None:
    codes = {ExitCode.ENVIRONMENT, ExitCode.BACKEND_FAILURE, ExitCode.CLEANUP_FAILED}
    for where, simulated, outcomes in bench.faults(BREAKING[name]):
        check(where, simulated, outcomes, bench.backend.truth, codes)
        if not is_cleanup(where):
            assert {o.result.run.status for o in outcomes} == {"failed"}, where


@pytest.mark.parametrize("name", BREAKING)
def test_when_every_later_command_breaks_too_the_leftovers_are_named(
    bench: Bench, name: str
) -> None:
    codes = {ExitCode.ENVIRONMENT, ExitCode.BACKEND_FAILURE, ExitCode.CLEANUP_FAILED}
    for where, simulated, outcomes in bench.faults(BREAKING[name], lasting=True):
        check(where, simulated, outcomes, bench.backend.truth, codes)


@pytest.mark.parametrize("name", GARBLING)
def test_output_nobody_expects_is_never_a_number_or_a_crash(bench: Bench, name: str) -> None:
    codes = {ExitCode.OK, ExitCode.ENVIRONMENT, ExitCode.BACKEND_FAILURE}
    for where, simulated, outcomes in bench.faults(GARBLING[name]):
        check(where, simulated, outcomes, bench.backend.truth, codes)


@pytest.mark.parametrize("name", INTERRUPTING)
def test_ctrl_c_during_any_command_is_130_and_cleans_up(bench: Bench, name: str) -> None:
    for where, simulated, outcomes in bench.faults(INTERRUPTING[name]):
        check(where, simulated, outcomes, bench.backend.truth, {ExitCode.INTERRUPTED})
        assert simulated.leftovers() == set(), where


def test_every_command_has_a_timeout_and_a_sample_has_the_scenarios(bench: Bench) -> None:
    samples = 0
    for argv, timeout in bench.good_run().calls:
        if argv[:4] == ("bpftool", "-j", "prog", "run") or "traffic" in argv:
            samples += 1
            assert timeout == SAMPLE_TIMEOUT_S, argv
        else:
            assert timeout <= LOAD_TIMEOUT_SECONDS, argv
    assert samples > 0


# --- before the run: doctor and the environment snapshot -----------------------------------------


class ProbedHost(SimulatedHost):
    """Answers the version probes from captured output."""

    def __init__(self) -> None:  # no tree of its own: probes change nothing
        self.root = FS / "ubuntu2404-root"
        self.now_ns = 0
        self.calls = []
        self.fault = None
        self.working = False

    def command(self, argv: tuple[str, ...]) -> Reply:
        done = canned_runner().run(argv, timeout=1)
        return Reply(0, done.stdout)


@pytest.mark.parametrize("name", [*BREAKING, *GARBLING])
@pytest.mark.parametrize("at", range(len(VERSION_PROBES)))
def test_a_version_probe_that_fails_is_a_reason_not_a_crash(name: str, at: int) -> None:
    inject = {**BREAKING, **GARBLING}[name]
    simulated = ProbedHost()
    simulated.fault = Fault(at, inject)
    sources = replace(fake_host().sources, procs=simulated, which=fake_which(ALL_TOOLS))

    tools = environment.collect(sources, pinned_cpu=None, record_hostname=False).tools

    # The others are still read.
    assert len([version for version in tools.values() if version is None]) in (1, 2)

    simulated = ProbedHost()
    simulated.fault = Fault(at, inject)
    ctx = CheckContext(
        system="Linux", release="6.8.0-45-generic", machine="x86_64", python_version=(3, 12, 3),
        which=fake_which(ALL_TOOLS), root=simulated.root, procs=simulated,
    )  # fmt: skip
    report = run_checks(ctx)
    assert not [check for check in report.checks if "bug" in str(check.remediation)]
    assert [check.status for check in report.checks if check.status != "ok"] == ["warn"]


# --- files -------------------------------------------------------------------------------------


@pytest.mark.parametrize("lasting", [False, True], ids=["once", "from then on"])
def test_a_file_change_that_fails_is_exit_3_or_6_and_nothing_is_forgotten(
    bench: Bench, monkeypatch: pytest.MonkeyPatch, lasting: bool
) -> None:
    simulated = bench.host()
    counting = FileFaults(simulated)
    with counting.active(monkeypatch):
        bench.run(simulated)
    codes = {ExitCode.ENVIRONMENT, ExitCode.CLEANUP_FAILED}

    for at, what in enumerate(counting.seen):
        simulated = bench.host()
        faults = replace(counting, host=simulated, at=at, lasting=lasting, seen=[])
        try:
            with faults.active(monkeypatch):
                outcomes = bench.run(simulated)
        except HostEnvironmentError:  # refused: then nothing may have happened yet
            assert simulated.calls == [], what
            assert simulated.leftovers() == set(), what
        else:
            # One run of an A/B session can be saved and the other not.
            where = f"file change {at}: {what}"
            check(where, simulated, outcomes, bench.backend.truth, codes | {ExitCode.OK})
            if what not in HARMLESS:
                assert any(outcome.exit_code in codes for outcome in outcomes), where


# --- real processes ----------------------------------------------------------------------------


def test_a_real_tool_that_hangs_is_killed_with_its_children_and_the_run_is_exit_4(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The same through ``SubprocessRunner``: a ``bpftool`` that loads, then never answers."""

    class Real(MicroHost):
        def run(self, args: Any, *, timeout: float, cwd: Path | None = None) -> ProcResult:
            return SubprocessRunner().run(args, timeout=timeout, cwd=cwd)

    simulated = Real(tmp_path / "host")
    document = {**MICRO, "run": {"warmup_samples": 0, "samples": 2, "sample_timeout_s": 1}}
    tools, pids = tmp_path / "bin", tmp_path / "pids"
    tools.mkdir()
    script = tools / "bpftool"
    script.write_text(
        "#!/bin/sh\n"
        f'if [ "$2" = loadall ]; then echo pin > "{simulated.root}$4/xdp_parse_drop"; exit; fi\n'
        f'sleep 60 & echo $$ $! > "{pids}"; echo partial; wait\n'
    )
    script.chmod(0o755)
    monkeypatch.setenv("PATH", str(tools), prepend=":")
    bench = Bench(replace(BACKENDS["bpf_test_run"], document=document), tmp_path)

    start = time.monotonic()
    (outcome,) = bench.run(simulated)

    assert time.monotonic() - start < 5
    check("real", simulated, [outcome], MICRO_TRUTH, {ExitCode.BACKEND_FAILURE})
    (sample,) = outcome.result.samples
    assert sample.error == "bpftool prog run timed out after 1 s"
    assert sample.raw is not None
    raw = outcome.result_path.parents[1] / sample.raw.stdout  # type: ignore[union-attr]
    assert raw.read_text() == "partial\n"
    assert simulated.leftovers() == set()
    deadline = time.monotonic() + 2
    while any(is_running(int(pid)) for pid in pids.read_text().split()):
        assert time.monotonic() < deadline, "a process outlived the run"
        time.sleep(0.02)


def is_running(pid: int) -> bool:
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
    except OSError:
        return False
    return stat.rsplit(")", 1)[1].split()[0] not in ("Z", "X")
