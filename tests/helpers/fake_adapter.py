"""An adapter for tests: scripted values, injectable failures and interrupts (ADAPTER_SPEC § 5)."""

from collections.abc import Sequence
from pathlib import Path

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
from netbench_ci.errors import BackendError
from netbench_ci.procs import ProcessRunner
from netbench_ci.results.models import CheckResult


class FakeAdapter(Adapter):
    """Returns ``values[index]`` for metric ``fake_ns`` and records every call in ``calls``.

    ``fail_in``: ``"setup"``, ``"teardown"`` or ``"sample:N"``. Setup and teardown raise
    ``BackendError``; a failing sample returns ``ok=False`` like a real expected failure.
    ``interrupt_at``: the same names; raises ``KeyboardInterrupt`` there (simulated Ctrl-C).
    """

    info = AdapterInfo(
        name="fake",
        adapter_version="test",
        metrics=(MetricSpec("fake_ns", "ns", Direction.LOWER_IS_BETTER, False, "scripted"),),
        required_tools=(),
        required_capabilities=frozenset(),
        min_kernel="0",
    )

    def __init__(
        self,
        values: Sequence[float] = (10.0,),
        *,
        fail_in: str | None = None,
        interrupt_at: str | None = None,
    ) -> None:
        self.values = list(values)
        self.fail_in = fail_in
        self.interrupt_at = interrupt_at
        self.calls: list[str] = []

    def _step(self, name: str) -> None:
        self.calls.append(name)
        if self.interrupt_at == name:
            raise KeyboardInterrupt

    def probe(self, ctx_root: Path, procs: ProcessRunner) -> list[CheckResult]:
        return [
            CheckResult(
                id="fake.ready",
                title="Fake ready",
                status="ok",
                required=True,
                detail="ok",
                remediation=None,
            )
        ]

    def tool_versions(self, procs: ProcessRunner) -> dict[str, str | None]:
        return {}

    def plan(self, scenario: object, run_id: str) -> RunPlan:
        return RunPlan(
            actions=(
                PlannedAction("create", f"create fake resource for {run_id}"),
                PlannedAction("exec", "run fake samples", argv=("fake", "run")),
                PlannedAction("cleanup", "remove fake resource"),
            ),
            required_capabilities=frozenset(),
        )

    def setup(self, scenario: object, ctx: RunContext) -> None:
        self._step("setup")
        if self.fail_in == "setup":
            raise BackendError("injected failure in setup")
        (ctx.run_dir / "samples").mkdir(parents=True, exist_ok=True)

    def run_sample(
        self, scenario: object, ctx: RunContext, index: int, phase: str, case: str
    ) -> SampleOutcome:
        name = f"sample:{index}"
        self._step(name)
        stdout = ctx.run_dir / "samples" / f"{index:04d}-{phase}-{case}.stdout"
        stderr = stdout.with_suffix(".stderr")
        stdout.write_text(f"fake sample {index}\n")
        stderr.write_text("")
        if self.fail_in == name:
            error = f"injected failure in sample {index}"
            value = MeasuredValue("fake_ns", None, "error", error)
            return SampleOutcome(case, (value,), stdout, stderr, 0.001, ok=False, error=error)
        value = MeasuredValue("fake_ns", self.values[index % len(self.values)], "available")
        return SampleOutcome(case, (value,), stdout, stderr, 0.001, ok=True)

    def teardown(self, ctx: RunContext) -> None:
        self._step("teardown")
        if self.fail_in == "teardown":
            raise BackendError("injected failure in teardown")
