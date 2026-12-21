# Covers: FR-LAB-001, FR-LAB-002, FR-LAB-003, FR-SAFE-001, FR-SAFE-003, FR-EXT-004
"""The ``lab_veth`` adapter: plan, opt-in, setup order, samples and what gates (ADR-0013, T5.3)."""

import json
import sys
from pathlib import Path

import pytest
from helpers.fake_runner import FakeRunner
from helpers.tool_output import TOOL_OUTPUT, canned_runner
from test_lab_topology import FakeAffinity, add_task

from netbench_ci.adapters import registry
from netbench_ci.adapters.base import MeasuredValue, RunContext
from netbench_ci.adapters.lab_veth import LabVethAdapter, generator_values
from netbench_ci.errors import HostEnvironmentError
from netbench_ci.fsread import Unavailable
from netbench_ci.lab.counters import Window
from netbench_ci.lab.pktgen import Sent
from netbench_ci.lab.topology import VethTopology
from netbench_ci.resources import ResourceTracker
from netbench_ci.safety import Grants, _check_plan, authorize, read_privileges
from netbench_ci.scenario import LoadedScenario, load_scenario

OBJECT = Path(__file__).parents[1] / "fixtures/scenarios/objects/xdp_dummy.bpf.o"
RUN_ID = "c" * 32
PKTGEN = TOOL_OUTPUT / "pktgen" / "6.8.0"
BACKENDS = {name: registry.get_adapter(name).info for name in registry.available()}
COST = ["dut_napi_ns_per_packet", "prog_run_ns_per_packet"]


def loaded(
    tmp_path: Path, rate: int | None = 200_000, metrics: list[str] | None = None, **lab: object
) -> LoadedScenario:
    document: dict[str, object] = {
        "schema_version": 1,
        "name": "lab",
        "backend": "lab_veth",
        "program": {"object": str(OBJECT), "name": "xdp_drop"},
        "lab": {"dut_cpus": [2], "generator_cpus": [1], "duration_s": 1, **lab},
        "traffic": {"rate_pps": rate},
        "run": {"warmup_samples": 1, "samples": 4, "loads": 2},
    }
    if metrics:
        document["metrics"] = metrics
    path = tmp_path / "lab.yaml"
    path.write_text(json.dumps(document))
    return load_scenario(path, backends=BACKENDS)


class Bench:
    """A fake host: a ``/proc`` and ``/sys`` tree and canned commands from captured output."""

    def __init__(self, tmp_path: Path, *, stats: str = "0\n") -> None:
        self.root = tmp_path / "root"
        self.sysctl = self.root / "proc/sys/kernel/bpf_stats_enabled"
        self.sysctl.parent.mkdir(parents=True)
        self.sysctl.write_text(stats)
        run_dir = tmp_path / "run"
        run_dir.mkdir()
        self.runner = FakeRunner()
        self.device = (PKTGEN / "device.configured.txt").read_text()
        self.packets = 0
        self.after_traffic = (PKTGEN / "device.fixed-rate.txt").read_text()
        self.affinity = FakeAffinity({0, 1, 2, 3})
        self.ctx = RunContext(
            RUN_ID, run_dir, ResourceTracker(RUN_ID), self.runner, fs_root=self.root
        )
        self.adapter = LabVethAdapter()
        self.adapter._topology = self._topology  # type: ignore[method-assign]
        self._answer()

    def _topology(self, ctx: RunContext) -> VethTopology:
        return VethTopology(
            ctx.run_id, ctx.tracker, self, root=self.root, affinity=self.affinity,
            sleep=lambda _: None,
        )  # fmt: skip

    def run(self, args, *, timeout, cwd=None):  # type: ignore[no-untyped-def]
        """The runner, with output that follows what the commands did."""
        argv = tuple(args)
        self._answer()
        if argv[-2:-1] == ("traffic",):
            self.packets += 191_491
            self.device = self.after_traffic
        return self.runner.run(argv, timeout=timeout, cwd=cwd)

    def _answer(self) -> None:
        runner, module = self.runner, self.root / "sys/module/pktgen"
        runner._canned.clear()
        mac = self.device.split("dst_mac: ")[1].split()[0]
        runner.add(("modprobe", "pktgen"), effect=lambda _: module.mkdir(parents=True))
        runner.add(("modprobe", "-r"), effect=lambda _: module.rmdir())
        runner.add(("ip",))
        for ns, dev in (("nbccccccg", "nbcccccca"), ("nbccccccd", "nbccccccb")):
            link = {
                "ifname": dev,
                "address": mac,
                "xdp": {"prog": {"id": 535}},
                "stats64": {
                    "rx": {"packets": self.packets, "dropped": 0},
                    "tx": {"packets": self.packets},
                },
            }
            runner.add(("ip", "-n", ns, "-j"), stdout=json.dumps([link]))
        prog = {"id": 535, "run_cnt": self.packets, "run_time_ns": self.packets * 20}
        runner.add(("bpftool",), stdout=json.dumps(prog if self.packets else {"id": 535}))
        for ns in ("nbccccccg", "nbccccccd"):
            base = ("ip", "netns", "exec", ns)
            runner.add(base, effect=self._kthread)
        head = next(iter(self._nsfile("nbccccccd")))
        runner.add((*head, "read"), stdout="1\n")
        head = next(iter(self._nsfile("nbccccccg")))
        runner.add((*head, "read", "/proc/net/pktgen/nbcccccca"), stdout=self.device)
        runner.add(
            (*head, "read", "/proc/net/pktgen/kpktgend_1"),
            stdout=(PKTGEN / "thread.device.txt").read_text(),
        )

    def _nsfile(self, ns: str) -> list[tuple[str, ...]]:
        argv = ("ip", "netns", "exec", ns, sys.executable, "-I", "-B", "-m")
        return [(*argv, "netbench_ci.lab.nsfile")]

    def _kthread(self, _: tuple[str, ...]) -> None:
        add_task(self.root, 4242, "napi/nbccccccb-8213")
        spent = 1_000 + self.packets * 900
        (self.root / "proc/4242/schedstat").write_text(f"{spent} 0 {5 + self.packets}\n")


@pytest.fixture
def bench(tmp_path: Path) -> Bench:
    made = Bench(tmp_path)
    made.ctx.procs = made  # type: ignore[assignment]
    return made


# --- what gates ---------------------------------------------------------------------------


def directions(scenario: LoadedScenario) -> dict[str, str]:
    return {m.name: m.direction.value for m in LabVethAdapter().metrics_for(scenario)}


def test_cost_gates_at_a_fixed_rate_and_throughput_at_max_rate(tmp_path: Path) -> None:
    fixed, fastest = loaded(tmp_path), loaded(tmp_path, rate=None)

    gating = [name for name, way in directions(fixed).items() if way != "informational"]
    assert gating == ["dut_napi_ns_per_packet", "prog_run_ns_per_packet"]
    gating = [name for name, way in directions(fastest).items() if way != "informational"]
    assert gating == ["dut_rx_pps"]
    # The defaults follow, without the metric that needs --allow-sysctl.
    assert fixed.normalized.metrics == ["dut_napi_ns_per_packet"]
    assert fastest.normalized.metrics == ["dut_rx_pps"]


# --- plan ---------------------------------------------------------------------------------


def test_the_plan_lists_every_change_once_per_load(tmp_path: Path) -> None:
    plan = LabVethAdapter().plan(loaded(tmp_path), RUN_ID)

    _check_plan(plan)
    text = "\n".join(action.description for action in plan.actions)
    for part in ("pktgen, if it is not loaded", "nbccccccg and nbccccccd", "nbcccccca (generator)",
                 "xdp_drop to nbccccccb", "kernel thread on CPU 2", "on CPU 1: 64 B UDP to port 9, "
                 "200000 pps"):  # fmt: skip
        assert part in text
    changes = [action for action in plan.actions if action.changes_host]
    assert {action.times for action in changes} == {2}
    (traffic,) = [action for action in plan.actions if action.kind == "exec"]
    assert traffic.argv is not None
    assert traffic.argv[-2:] == ("traffic", "1")
    assert traffic.times == 6  # a warm-up per load, then the 4 samples
    assert not [action for action in plan.actions if action.requires_opt_in]


def test_only_a_scenario_that_names_the_program_cost_needs_the_sysctl(tmp_path: Path) -> None:
    plan = LabVethAdapter().plan(loaded(tmp_path, metrics=COST), RUN_ID)
    root = Path(__file__).parents[1] / "fixtures/fs/ubuntu2404-root"
    privileges = read_privileges(frozenset(), root)

    with pytest.raises(HostEnvironmentError, match="needs --allow-sysctl"):
        authorize(plan, privileges, Grants())
    authorize(plan, privileges, Grants(allow_sysctl=True, yes=True))


# --- setup and samples --------------------------------------------------------------------


def values_of(values: tuple[MeasuredValue, ...]) -> dict[str, MeasuredValue]:
    return {value.metric: value for value in values}


def test_a_result_longer_than_the_sample_is_refused(tmp_path: Path, bench: Bench) -> None:
    scenario = loaded(tmp_path, metrics=COST)
    bench.adapter.setup(scenario, bench.ctx)
    assert bench.sysctl.read_text() == "1\n"
    assert [p.name for p in (bench.root / "run/netbench").iterdir()] == [
        f"bpf-stats-{bench.ctx.run_id[:8]}"
    ]

    outcome = bench.adapter.run_sample(scenario, bench.ctx, 0, "measure", "default")

    # The fake traffic takes no time, so the window is shorter than pktgen's captured second.
    assert outcome.error == "pktgen says it sent for longer than the sample took"
    assert {value.status for value in outcome.values} == {"error"}
    assert outcome.stdout_path.read_text() == bench.after_traffic


def test_a_sample_divides_by_the_time_pktgen_sent(tmp_path: Path, bench: Bench) -> None:
    scenario = loaded(tmp_path, metrics=COST)
    ticks = iter(range(0, 10**12, 2 * 10**9))
    bench.adapter.setup(scenario, bench.ctx)
    state = bench.ctx.state["lab_veth"]
    state.counters._clock_ns = lambda: next(ticks)  # type: ignore[attr-defined]

    outcome = bench.adapter.run_sample(scenario, bench.ctx, 0, "measure", "default")

    assert outcome.ok, outcome.error
    values = values_of(outcome.values)
    assert set(values) == {spec.name for spec in LabVethAdapter.info.metrics}
    assert values["dut_rx_pps"].value == pytest.approx(200_002, abs=1)  # 191491 / 0.957445 s
    assert values["gen_tx_pps"].value == values["dut_rx_pps"].value
    assert values["prog_run_ns_per_packet"].value == 20.0
    assert values["dut_napi_ns_per_packet"].value == 900.0
    assert values["offered_vs_received_pct"].value == 100.0


def test_cleanup_undoes_everything_in_reverse(tmp_path: Path, bench: Bench) -> None:
    bench.adapter.setup(loaded(tmp_path, metrics=COST), bench.ctx)

    outcomes = bench.ctx.tracker.cleanup_all()

    assert [(o.kind, o.status) for o in outcomes] == [
        ("sysctl", "restored"),
        ("veth", "removed"),
        ("netns", "removed"),
        ("netns", "removed"),
        ("kernel_module", "removed"),
    ]
    assert bench.sysctl.read_text() == "0\n"
    assert not (bench.root / "run/netbench").exists()


def test_stats_that_were_on_are_not_turned_off(tmp_path: Path) -> None:
    bench = Bench(tmp_path, stats="1\n")
    bench.ctx.procs = bench  # type: ignore[assignment]
    bench.adapter.setup(loaded(tmp_path, metrics=COST), bench.ctx)

    assert not (bench.root / "run/netbench").exists()  # nothing for a later cleanup to turn off
    assert "sysctl" not in {outcome.kind for outcome in bench.ctx.tracker.cleanup_all()}
    assert bench.sysctl.read_text() == "1\n"


def test_a_dut_cpu_this_host_lacks_is_exit_3(tmp_path: Path, bench: Bench) -> None:
    with pytest.raises(HostEnvironmentError, match="names CPU 9"):
        bench.adapter.setup(loaded(tmp_path, dut_cpus=[9]), bench.ctx)


def test_a_kthread_that_moved_fails_the_sample(tmp_path: Path, bench: Bench) -> None:
    scenario = loaded(tmp_path)
    bench.adapter.setup(scenario, bench.ctx)
    bench.affinity.cpus[4242] = frozenset({0, 1, 2, 3})

    outcome = bench.adapter.run_sample(scenario, bench.ctx, 0, "measure", "default")

    assert not outcome.ok
    assert "may run on CPUs 0,1,2,3" in str(outcome.error)


# --- the generator's metrics --------------------------------------------------------------


def win(received: int | Unavailable, sent: int | Unavailable) -> Window:
    return Window(2 * 10**9, sent, received, 0, 0, 0, 0)


def test_lost_packets_show_in_the_share_received() -> None:
    # veth refuses what its full ring cannot take: pktgen counts an error, nothing is "dropped".
    values = values_of(generator_values(win(900, 900), Sent(0, 1_000_000, 900, 100)))

    assert values["gen_tx_pps"].value == 900.0
    assert values["gen_tx_errors_pps"].value == 100.0
    assert values["offered_vs_received_pct"].value == 90.0


def test_packets_only_pktgen_saw_are_not_a_rate() -> None:
    values = values_of(generator_values(win(900, 900), Sent(0, 1_000_000, 1000, 0)))

    assert values["gen_tx_pps"].status == "unavailable"
    assert "its veth only 900" in str(values["gen_tx_pps"].reason)
    assert values["offered_vs_received_pct"].value == 90.0


def test_a_counter_command_that_failed_is_an_error_with_its_reason() -> None:
    gone = Unavailable("error", "ip failed")
    values = values_of(generator_values(win(gone, gone), Sent(0, 1_000_000, 1000, 0)))

    for name in ("gen_tx_pps", "offered_vs_received_pct"):
        assert (values[name].value, values[name].status) == (None, "error")  # FR-EXT-004
        assert values[name].reason == "ip failed"


def test_tool_versions() -> None:
    versions = LabVethAdapter().tool_versions(canned_runner())
    assert versions == {"bpftool": "7.7.0", "iproute2": "6.1.0", "libbpf": "1.3.0"}
