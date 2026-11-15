"""``bpf_test_run``: per-packet cost of an XDP program via ``BPF_PROG_TEST_RUN`` (ADAPTER_SPEC § 3).

T1.4 provides ``info``, ``probe`` and ``tool_versions``. Planning and running come in T2.6.
"""

import dataclasses
from pathlib import Path
from typing import TYPE_CHECKING

from netbench_ci import doctor, toolversions
from netbench_ci.adapters.base import (
    Adapter,
    AdapterInfo,
    Direction,
    MetricSpec,
    RunContext,
    RunPlan,
    SampleOutcome,
)
from netbench_ci.errors import HostEnvironmentError
from netbench_ci.procs import ProcessRunner

if TYPE_CHECKING:
    from netbench_ci.results.models import CheckResult
    from netbench_ci.scenario import LoadedScenario

NAME = "bpf_test_run"


class BpfTestRunAdapter(Adapter):
    """Runs ``bpftool prog run`` on a loaded XDP program; never attaches to an interface."""

    info = AdapterInfo(
        name=NAME,
        adapter_version="1",
        metrics=(
            MetricSpec(
                "prog_ns_per_packet",
                "ns",
                Direction.LOWER_IS_BETTER,
                derived=False,
                method="bpf_prog_test_run duration (kernel average over repeat), via bpftool "
                "prog run",
            ),
            MetricSpec(
                "prog_mpps_single_core",
                "Mpps",
                Direction.HIGHER_IS_BETTER,
                derived=True,
                method="1000 / prog_ns_per_packet per sample",
                derive_from="prog_ns_per_packet",
                derive=lambda ns: 1000 / ns,
            ),
            MetricSpec(
                "xdp_action",
                "action",
                Direction.INFORMATIONAL,
                derived=False,
                method="retval mapped to the XDP action name",
            ),
        ),
        required_tools=("bpftool",),
        # CAP_PERFMON: the verifier refuses packet pointer arithmetic without it (ADAPTER_SPEC § 3).
        required_capabilities=frozenset({"CAP_BPF", "CAP_NET_ADMIN", "CAP_PERFMON"}),
        min_kernel="5.15",
    )

    def probe(self, ctx_root: Path, procs: ProcessRunner) -> list["CheckResult"]:
        """The doctor checks this backend requires, all evaluated as required."""
        ctx = dataclasses.replace(doctor.CheckContext.from_host(), root=ctx_root, procs=procs)
        return [doctor.evaluate(check, ctx, NAME) for check in doctor.checks_for(NAME)]

    def tool_versions(self, procs: ProcessRunner) -> dict[str, str | None]:
        """``bpftool`` and its ``libbpf`` version; ``None`` when they cannot be read."""
        try:
            output = toolversions.probe(procs, ["bpftool", "-j", "version"])
        except HostEnvironmentError:  # bpftool is not installed
            output = None
        parsed = toolversions.parse_bpftool_version(output) if output is not None else None
        bpftool, libbpf = parsed if parsed else (None, None)
        return {"bpftool": bpftool, "libbpf": libbpf}

    def plan(self, scenario: "LoadedScenario", run_id: str) -> RunPlan:
        """Not implemented yet."""
        raise NotImplementedError("bpf_test_run planning comes in T2.6")

    def setup(self, scenario: "LoadedScenario", ctx: RunContext) -> None:
        """Not implemented yet."""
        raise NotImplementedError("bpf_test_run setup comes in T2.6")

    def run_sample(
        self, scenario: "LoadedScenario", ctx: RunContext, index: int, phase: str, case: str
    ) -> SampleOutcome:
        """Not implemented yet."""
        raise NotImplementedError("bpf_test_run samples come in T2.6")
