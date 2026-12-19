"""The adapter contract (ADAPTER_SPEC § 1).

An adapter owns everything backend-specific: commands, output parsing and resources. It never
computes statistics or verdicts, never imports ``stats``, ``compare`` or ``report``, and runs every
command through ``ctx.procs``.
"""

from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, ClassVar, Literal

from netbench_ci.procs import ProcessRunner
from netbench_ci.resources import ResourceTracker

if TYPE_CHECKING:
    from netbench_ci.results.models import CheckResult
    from netbench_ci.scenario import LoadedScenario

ValueStatus = Literal["available", "unsupported", "unavailable", "invalid", "error"]


RateMode = Literal["fixed_rate", "max_rate"]


class Direction(StrEnum):
    """Which way a metric is better."""

    LOWER_IS_BETTER = "lower_is_better"
    HIGHER_IS_BETTER = "higher_is_better"
    INFORMATIONAL = "informational"


@dataclass(frozen=True, slots=True)
class MetricSpec:
    """A metric an adapter produces (METRICS.md). The runner computes a derived one per sample."""

    name: str
    unit: str
    direction: Direction
    derived: bool
    method: str
    derive_from: str | None = None
    derive: Callable[[float], float] | None = None
    resolution: float | None = None
    """The smallest step the source can report, in ``unit``; None if it is fine enough to ignore.

    A spread below one step is not noise anyone can see (BENCHMARK_METHODOLOGY § 4.2 rule 4)."""
    gates_at: RateMode | None = None
    """The traffic rate at which this metric gates; informational at the other one (ADR-0013)."""
    on_request: bool = False
    """Never a default of ``metrics``: measuring it needs an opt-in, so a scenario must name it."""


@dataclass(frozen=True, slots=True)
class AdapterInfo:
    """What a backend measures and what it needs (FR-EXT-002)."""

    name: str
    adapter_version: str
    metrics: tuple[MetricSpec, ...]
    required_tools: tuple[str, ...]
    required_capabilities: frozenset[str]
    min_kernel: str


@dataclass(frozen=True, slots=True)
class PlannedAction:
    """One step of a run, shown by ``--dry-run`` before anything happens."""

    kind: Literal["create", "exec", "sysctl", "attach", "cleanup"]
    description: str
    argv: tuple[str, ...] | None = None
    changes_host: bool = False
    requires_opt_in: str | None = None
    times: int = 1


@dataclass(frozen=True, slots=True)
class RunPlan:
    """Every action of a run, and the capabilities it needs."""

    actions: tuple[PlannedAction, ...]
    required_capabilities: frozenset[str]


@dataclass
class RunContext:
    """Per-run state handed to ``setup`` and ``run_sample``."""

    run_id: str
    run_dir: Path
    tracker: ResourceTracker
    procs: ProcessRunner
    fs_root: Path = Path("/")
    state: dict[str, object] = field(default_factory=dict)  # adapter-private


@dataclass(frozen=True, slots=True)
class MeasuredValue:
    """One metric value from one sample. ``value`` is None unless ``status`` is available."""

    metric: str
    value: float | str | None
    status: ValueStatus
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class SampleOutcome:
    """The result of one sample of one case."""

    case: str
    values: tuple[MeasuredValue, ...]
    stdout_path: Path
    stderr_path: Path
    elapsed_s: float
    ok: bool
    error: str | None = None


class Adapter(ABC):
    """Base class of every backend. ``info`` is declared on the class."""

    info: ClassVar[AdapterInfo]

    def metrics_for(self, scenario: "LoadedScenario") -> tuple[MetricSpec, ...]:
        """The metrics of a run of ``scenario``. A backend may adapt their direction to it."""
        return self.info.metrics

    @abstractmethod
    def probe(self, ctx_root: Path, procs: ProcessRunner) -> list["CheckResult"]:
        """Read-only requirement checks (used by doctor --backend and run preflight)."""

    @abstractmethod
    def tool_versions(self, procs: ProcessRunner) -> dict[str, str | None]:
        """Versions of tools this backend uses (recorded in result.backend.tools)."""

    @abstractmethod
    def plan(self, scenario: "LoadedScenario", run_id: str) -> RunPlan:
        """Pure: describe every action. No side effects. Used by --dry-run."""

    @abstractmethod
    def setup(self, scenario: "LoadedScenario", ctx: RunContext) -> None:
        """Create resources. Register each with ctx.tracker immediately after creating it."""

    @abstractmethod
    def run_sample(
        self, scenario: "LoadedScenario", ctx: RunContext, index: int, phase: str, case: str
    ) -> SampleOutcome:
        """Execute one sample for one case. Must respect run.sample_timeout_s."""

    def teardown(self, ctx: RunContext) -> None:  # noqa: B027  (optional hook, empty on purpose)
        """Optional extra teardown. The tracker's LIFO cleanup always runs afterwards."""
