"""``lab_veth``: an XDP program under real packet flow over a veth pair (ADAPTER_SPEC § 4).

The parts are in ``netbench_ci.lab``: the topology, the pktgen generator and the counters. This
module joins them into an adapter: what the run will do, one setup per load, one window per sample.
"""

import dataclasses
from pathlib import Path
from typing import TYPE_CHECKING, cast

from netbench_ci import doctor, toolversions
from netbench_ci.adapters.base import (
    Adapter,
    AdapterInfo,
    Direction,
    MeasuredValue,
    MetricSpec,
    PlannedAction,
    RunContext,
    RunPlan,
    SampleOutcome,
)
from netbench_ci.errors import HostEnvironmentError, InputError, NetbenchError
from netbench_ci.fsread import Unavailable, read_int
from netbench_ci.lab.counters import BPF_STATS_SYSCTL, LabCounters, Window, dut_values, window
from netbench_ci.lab.pktgen import Pktgen, Sent, Stream, load_module, traffic_argv
from netbench_ci.lab.topology import Topology, TopologyNames, VethTopology
from netbench_ci.procs import ProcessRunner
from netbench_ci.resources import CleanupStatus, Resource

if TYPE_CHECKING:
    from netbench_ci.results.models import CheckResult
    from netbench_ci.scenario import Lab, LoadedScenario, Traffic

NAME = "lab_veth"
PROG_RUN = "prog_run_ns_per_packet"
_STATS_NAME = "kernel.bpf_stats_enabled"
_STATE = "lab_veth"
_NS_PER_S = 1_000_000_000
_CROSS_CHECK = 0.01
"""How much of what pktgen sent may be missing from the veth's own count."""


@dataclasses.dataclass(frozen=True, slots=True)
class _Lab:
    """What one load of the program set up."""

    maker: VethTopology
    topology: Topology
    pktgen: Pktgen
    counters: LabCounters


@dataclasses.dataclass(frozen=True, slots=True)
class _Parts:
    """The sections of a lab scenario, all present."""

    lab: "Lab"
    traffic: "Traffic"
    program: str
    object_path: Path


class LabVethAdapter(Adapter):
    """pktgen in one namespace, the program on the veth of another, each on its own CPUs."""

    info = AdapterInfo(
        name=NAME,
        adapter_version="1",
        metrics=(
            MetricSpec(
                "dut_rx_pps",
                "pps",
                Direction.HIGHER_IS_BETTER,
                derived=False,
                method="packets the DUT veth received / the time pktgen sent",
                gates_at="max_rate",
            ),
            MetricSpec(
                "dut_napi_ns_per_packet",
                "ns",
                Direction.LOWER_IS_BETTER,
                derived=False,
                method="run time of the DUT veth's NAPI kthread (schedstat) / packets received",
                gates_at="fixed_rate",
            ),
            MetricSpec(
                PROG_RUN,
                "ns",
                Direction.LOWER_IS_BETTER,
                derived=False,
                method="BPF stats run_time_ns / run_cnt, via bpftool prog show",
                gates_at="fixed_rate",
                on_request=True,
            ),
            MetricSpec(
                "dut_rx_dropped_pps",
                "pps",
                Direction.INFORMATIONAL,
                derived=False,
                method="rx_dropped of the DUT veth / the time pktgen sent",
            ),
            MetricSpec(
                "gen_tx_pps",
                "pps",
                Direction.INFORMATIONAL,
                derived=False,
                method="packets pktgen sent / the time it sent",
            ),
            MetricSpec(
                "gen_tx_errors_pps",
                "pps",
                Direction.INFORMATIONAL,
                derived=False,
                method="packets pktgen offered that the veth did not take / the time it sent",
            ),
            MetricSpec(
                "offered_vs_received_pct",
                "percent",
                Direction.INFORMATIONAL,
                derived=True,
                method="packets received / packets offered (sent + errors) x 100",
            ),
        ),
        required_tools=("ip", "bpftool", "modprobe"),
        # CAP_SYS_ADMIN: network namespaces. The others load and attach the program.
        required_capabilities=frozenset(
            {"CAP_BPF", "CAP_NET_ADMIN", "CAP_PERFMON", "CAP_SYS_ADMIN"}
        ),
        min_kernel="5.15",
    )

    def metrics_for(self, scenario: "LoadedScenario") -> tuple[MetricSpec, ...]:
        """Cost gates at a fixed rate, throughput at max rate; the other is informational."""
        traffic = _parts(scenario).traffic
        mode = "max_rate" if traffic.rate_pps is None else "fixed_rate"
        return tuple(
            spec
            if spec.gates_at in (None, mode)
            else dataclasses.replace(spec, direction=Direction.INFORMATIONAL)
            for spec in self.info.metrics
        )

    def probe(self, ctx_root: Path, procs: ProcessRunner) -> list["CheckResult"]:
        """The doctor checks this backend requires, all evaluated as required."""
        ctx = dataclasses.replace(doctor.CheckContext.from_host(), root=ctx_root, procs=procs)
        return [doctor.evaluate(check, ctx, NAME) for check in doctor.checks_for(NAME)]

    def tool_versions(self, procs: ProcessRunner) -> dict[str, str | None]:
        """``bpftool`` with its ``libbpf``, and ``iproute2``, which loads the program here."""

        def output(*argv: str) -> str | None:
            try:
                return toolversions.probe(procs, list(argv))
            except HostEnvironmentError:  # not installed
                return None

        bpftool = toolversions.parse_bpftool_version(output("bpftool", "-j", "version") or "")
        iproute2 = toolversions.parse_iproute2_version(output("ip", "-V") or "")
        return {
            "bpftool": bpftool[0] if bpftool else None,
            "iproute2": iproute2[0] if iproute2 else None,
            "libbpf": iproute2[1] if iproute2 else None,
        }

    def plan(self, scenario: "LoadedScenario", run_id: str) -> RunPlan:
        """Everything the run changes on the host, once per load. Changes nothing."""
        parts = _parts(scenario)
        lab, traffic = parts.lab, parts.traffic
        run = scenario.normalized.run
        names = TopologyNames.for_run(run_id)
        rate = "max rate" if traffic.rate_pps is None else f"{traffic.rate_pps} pps"
        packet = traffic.packet

        def change(kind: str, description: str, opt_in: str | None = None) -> PlannedAction:
            return PlannedAction(
                kind,  # type: ignore[arg-type]
                description,
                changes_host=True,
                requires_opt_in=opt_in,
                times=run.loads,
            )

        actions = [
            change("create", "kernel module pktgen, if it is not loaded"),
            change("create", f"network namespaces {names.gen_ns} and {names.dut_ns}"),
            change("create", f"veth pair {names.gen_if} (generator) and {names.dut_if} (DUT)"),
            change("attach", f"{parts.program} to {names.dut_if}, native XDP"),
            change(
                "create",
                f"threaded NAPI on {names.dut_if}, its kernel thread on CPU "
                f"{','.join(map(str, lab.dut_cpus))}",
            ),
            change(
                "create",
                f"pktgen device {names.gen_if} on CPU {lab.generator_cpus[0]}: {packet.size} B "
                f"UDP to port {packet.fields['dst_port']}, {rate}",
            ),
        ]
        if _wants_bpf_stats(scenario):
            actions.append(
                change("sysctl", f"{_STATS_NAME}=1 for {PROG_RUN}, then restore", "--allow-sysctl")
            )
        actions += [
            PlannedAction(
                "exec",
                "send traffic for one sample",
                argv=traffic_argv(names.gen_ns, lab.duration_s),
                times=run.warmup_samples * run.loads + run.samples,
            ),
            change("cleanup", "undo all of the above, after each load"),
        ]
        return RunPlan(tuple(actions), self.info.required_capabilities)

    def setup(self, scenario: "LoadedScenario", ctx: RunContext) -> None:
        """Build the lab for one load: generator module, topology, pktgen device, BPF stats.

        Raises:
            HostEnvironmentError: exit 3: the host refused something, or lacks a CPU.
            BackendError: exit 4: the program does not attach, or the lab is not as asked.
        """
        parts = _parts(scenario)
        lab, traffic = parts.lab, parts.traffic
        try:
            (ctx.run_dir / "samples").mkdir(exist_ok=True)
        except OSError as err:
            raise HostEnvironmentError(
                f"cannot write to {ctx.run_dir}: {err.strerror or err}"
            ) from err
        load_module(ctx.tracker, ctx.procs, ctx.fs_root)
        maker = self._topology(ctx)
        try:
            topology = maker.create(lab.dut_cpus, parts.object_path, parts.program)
        except InputError as err:  # the scenario is valid, but not on this host
            raise HostEnvironmentError(err.message, hint=err.hint) from err
        pktgen = Pktgen(topology, lab.generator_cpus[0], ctx.procs)
        packet = traffic.packet
        pktgen.configure(
            Stream(
                size=packet.size,
                src_port=packet.fields["src_port"],
                dst_port=packet.fields["dst_port"],
                rate_pps=traffic.rate_pps,
            )
        )
        if _wants_bpf_stats(scenario):
            _enable_bpf_stats(ctx)
        counters = LabCounters(topology, ctx.procs, root=ctx.fs_root)
        ctx.state[_STATE] = _Lab(maker, topology, pktgen, counters)

    def _topology(self, ctx: RunContext) -> VethTopology:
        """Tests replace this to bring a fake CPU affinity."""
        return VethTopology(ctx.run_id, ctx.tracker, ctx.procs, root=ctx.fs_root)

    def run_sample(
        self, scenario: "LoadedScenario", ctx: RunContext, index: int, phase: str, case: str
    ) -> SampleOutcome:
        """Read the counters, send for ``lab.duration_s``, read them again.

        An expected failure is ``ok=False`` with every metric ``error``, never a number.
        """
        lab = _parts(scenario).lab
        state = cast(_Lab, ctx.state[_STATE])
        stem = ctx.run_dir / "samples" / f"{index:04d}-{phase}-{case}"
        stdout, stderr = stem.with_suffix(".stdout"), stem.with_suffix(".stderr")

        before = state.counters.snapshot()
        done = state.pktgen.send(lab.duration_s, timeout=scenario.normalized.run.sample_timeout_s)
        after = state.counters.snapshot()
        _save(stderr, done.stderr)
        _save(stdout, "")

        def failed(reason: str) -> SampleOutcome:
            values = tuple(
                MeasuredValue(spec.name, None, "error", reason) for spec in self.info.metrics
            )
            return SampleOutcome(
                case, values, stdout, stderr, done.elapsed_s, ok=False, error=reason
            )

        if done.timed_out:
            return failed(
                f"pktgen did not finish within {scenario.normalized.run.sample_timeout_s:g} s"
            )
        if done.returncode != 0:
            return failed(f"pktgen failed: {done.stderr.strip() or f'exit {done.returncode}'}")
        try:
            text = state.pktgen.read_device()
            _save(stdout, text)
            sent = state.pktgen.result(text, lab.duration_s)
            state.maker.check_cpus(state.topology)
        except NetbenchError as err:
            return failed(err.message)
        win = window(before, after)
        if sent.duration_ns > win.duration_ns:
            return failed("pktgen says it sent for longer than the sample took")
        values = (*dut_values(win, sent.duration_ns), *generator_values(win, sent))
        return SampleOutcome(case, values, stdout, stderr, done.elapsed_s, ok=True)


def generator_values(win: Window, sent: Sent) -> tuple[MeasuredValue, ...]:
    """The generator's metrics for one sample (METRICS § 4).

    What pktgen counts as sent must also be in the veth's own count. If it is not, the kernel
    counted drops as sent, and the rate would be too high.
    """

    def per_second(metric: str, count: int) -> MeasuredValue:
        return MeasuredValue(metric, count * _NS_PER_S / sent.duration_ns, "available")

    def missing(metric: str, reason: str) -> MeasuredValue:
        return MeasuredValue(metric, None, "unavailable", reason)

    seen = win.gen_tx_packets
    if isinstance(seen, Unavailable):
        sent_rate = missing("gen_tx_pps", seen.reason)
    elif seen < sent.packets * (1 - _CROSS_CHECK):
        sent_rate = missing(
            "gen_tx_pps", f"pktgen counted {sent.packets} packets sent, its veth only {seen}"
        )
    else:
        sent_rate = per_second("gen_tx_pps", sent.packets)

    received = win.dut_rx_packets
    ratio = "offered_vs_received_pct"
    if isinstance(received, Unavailable):
        share = missing(ratio, received.reason)
    elif sent.offered == 0:
        share = missing(ratio, "pktgen offered no packets")
    else:
        share = MeasuredValue(ratio, received * 100 / sent.offered, "available")
    return sent_rate, per_second("gen_tx_errors_pps", sent.errors), share


def _parts(scenario: "LoadedScenario") -> _Parts:
    normalized = scenario.normalized
    lab, traffic, program = normalized.lab, normalized.traffic, normalized.program
    if lab is None or traffic is None or program is None or scenario.object_path is None:
        raise ValueError("a lab_veth scenario has program, lab and traffic")  # the loader checks
    return _Parts(lab, traffic, program.name, scenario.object_path)


def _wants_bpf_stats(scenario: "LoadedScenario") -> bool:
    return PROG_RUN in scenario.normalized.metrics


def _enable_bpf_stats(ctx: RunContext) -> None:
    """Turn BPF run-time stats on, and register putting the old value back.

    Raises:
        HostEnvironmentError: the sysctl cannot be read or written.
    """
    path = ctx.fs_root / BPF_STATS_SYSCTL.lstrip("/")
    old = read_int(BPF_STATS_SYSCTL, ctx.fs_root)
    if isinstance(old, Unavailable):
        raise HostEnvironmentError(f"cannot turn on BPF run-time stats: {old.reason}")
    if old != 0:
        return  # on already, and not this run's to turn off

    def restore() -> CleanupStatus:
        path.write_text(f"{old}\n", encoding="ascii")
        return "restored"

    ctx.tracker.register(
        Resource("sysctl", _STATS_NAME, restore, manual_hint=f"sudo sysctl -w {_STATS_NAME}={old}")
    )
    try:
        path.write_text("1\n", encoding="ascii")
    except OSError as err:
        raise HostEnvironmentError(f"cannot set {_STATS_NAME}: {err.strerror or err}") from err


def _save(path: Path, text: str) -> None:
    try:
        path.write_text(text, encoding="utf-8")
    except OSError as err:
        raise HostEnvironmentError(f"cannot write {path}: {err.strerror or err}") from err
