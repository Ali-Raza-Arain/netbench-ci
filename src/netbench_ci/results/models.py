"""Pydantic models of the documents in RESULT_SCHEMA.

This module imports only the standard library and pydantic (ARCHITECTURE § 6). A corrupt or
hand-edited file fails here: the models check types strictly and enforce the rules that span
fields, for example that a metric which is not ``available`` carries no numbers (FR-RUN-006).
"""

import math
from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Annotated, Any, Literal, Self

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    PlainValidator,
    StringConstraints,
    ValidationError,
    ValidationInfo,
    WithJsonSchema,
    model_validator,
)

SCHEMA_VERSION = "1.0"
IGNORE_UNKNOWN_FIELDS = "ignore_unknown_fields"
"""Validation context key: drop unknown keys instead of rejecting them (a newer minor version)."""

Status = Literal["ok", "warn", "fail", "skip"]
Direction = Literal["lower_is_better", "higher_is_better", "informational"]
SchemaVersion = Annotated[str, StringConstraints(pattern=r"^\d+\.\d+$")]
Sha256 = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
RunId = Annotated[
    str,
    StringConstraints(
        pattern=r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$"
    ),
]
Labels = dict[
    Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_.-]{0,63}$")],
    Annotated[str, StringConstraints(max_length=256)],
]


def _real_instant(value: str) -> str:
    try:
        datetime.strptime(value, "%Y-%m-%dT%H:%M:%S.%fZ")
    except ValueError as err:
        raise ValueError(f"{value!r} is not a real date and time") from err
    return value


Timestamp = Annotated[
    str,
    StringConstraints(pattern=r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$"),
    AfterValidator(_real_instant),
]
"""UTC, RFC 3339 with ``Z``, millisecond precision (RESULT_SCHEMA § 1)."""


def format_timestamp(moment: datetime) -> str:
    """Format an aware datetime as a ``Timestamp``.

    Raises:
        ValueError: ``moment`` has no timezone, so the instant is unknown.
    """
    if moment.tzinfo is None:
        raise ValueError("a timestamp needs a timezone")
    utc = moment.astimezone(UTC)
    return f"{utc:%Y-%m-%dT%H:%M:%S}.{utc.microsecond // 1000:03d}Z"


def _metric_value(value: object) -> float | str:
    if isinstance(value, str):
        return value
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ValueError(f"a {type(value).__name__} is not a number or a string")
    try:
        number = float(value)
    except OverflowError as err:
        raise ValueError("the number is too large") from err
    if not math.isfinite(number):
        raise ValueError(f"{number} is not a number or a string")
    return number


MetricValue = Annotated[
    float | str,
    PlainValidator(_metric_value),
    WithJsonSchema({"anyOf": [{"type": "number"}, {"type": "string"}]}),
]


class _Section(BaseModel):
    # strict: "3" is not an int. allow_inf_nan: pydantic would write NaN as null, a fake "missing".
    # The schema export lists fields with defaults as required, because we always write them.
    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        populate_by_name=True,
        strict=True,
        allow_inf_nan=False,
        json_schema_serialization_defaults_required=True,
    )

    @model_validator(mode="before")
    @classmethod
    def _drop_unknown_keys_of_a_newer_minor(cls, data: Any, info: ValidationInfo) -> Any:
        # Any: raw input of the model. Only results.io asks for this (FR-RES-005).
        if isinstance(data, dict) and info.context and info.context.get(IGNORE_UNKNOWN_FIELDS):
            known = set(cls.model_fields)
            known |= {field.alias for field in cls.model_fields.values() if field.alias}
            return {key: value for key, value in data.items() if key in known}
        return data

    def to_json(self) -> str:
        """Serialize in field order with 2-space indentation and raw UTF-8 (RESULT_SCHEMA § 1)."""
        return self.model_dump_json(indent=2, by_alias=True)


class OsInfo(_Section):
    """``environment.os``."""

    name: str | None
    distro_id: str | None
    distro_version: str | None
    pretty_name: str | None


class KernelInfo(_Section):
    """``environment.kernel``."""

    release: str | None
    version: str | None
    cmdline: str | None


class CpuInfo(_Section):
    """``environment.cpu``. ``governors`` maps a governor to a CPU list, e.g. ``"0-15"``."""

    model: str | None
    logical_count: int | None
    online: str | None
    smt_active: bool | None
    governors: dict[str, str] | None
    boost: Literal["enabled", "disabled"] | None
    freq_mhz: int | None
    affinity: list[int] | None


class NumaInfo(_Section):
    """``environment.numa``."""

    nodes: str | None


class MemoryInfo(_Section):
    """``environment.memory``."""

    total_bytes: int | None


class BpfInfo(_Section):
    """``environment.bpf``: BPF sysctls."""

    jit_enable: int | None
    jit_harden: int | None
    stats_enabled: int | None
    unprivileged_disabled: int | None


class SecurityInfo(_Section):
    """``environment.security``: vulnerability name → status before the first ``:``."""

    mitigations: dict[str, str] | None


class PythonInfo(_Section):
    """``environment.python``."""

    version: str | None
    implementation: str | None


class VolatileSnapshot(_Section):
    """The fields that can change during a run, as in ``environment.end``."""

    governors: dict[str, str] | None = Field(alias="cpu.governors")
    freq_mhz: int | None = Field(alias="cpu.freq_mhz")
    load_avg: list[float] | None = Field(alias="load_avg")


NEVER_COLLECTED_WITHOUT_ASKING = frozenset({"hostname"})
"""Null fields that need no ``collection_errors`` entry, because ``null`` is the default."""


def _null_leaves(value: Any, prefix: str) -> list[str]:
    if value is None:
        return [prefix]
    if isinstance(value, dict):
        return [
            path for key, item in value.items() for path in _null_leaves(item, f"{prefix}.{key}")
        ]
    return []


class Environment(_Section):
    """``result.environment`` (RESULT_SCHEMA § 2.1).

    Every ``null`` field must have a ``collection_errors`` entry with the reason (FR-ENV-002),
    except ``hostname`` (only recorded on request) and ``end`` (set when the run finishes).
    """

    os: OsInfo
    kernel: KernelInfo
    arch: str | None
    cpu: CpuInfo
    numa: NumaInfo
    memory: MemoryInfo
    virtualization: str | None
    bpf: BpfInfo
    security: SecurityInfo
    load_avg: list[float] | None
    tools: dict[str, str | None]
    python: PythonInfo
    hostname: str | None
    collection_errors: dict[str, str]
    end: VolatileSnapshot | None = None

    @model_validator(mode="after")
    def _every_null_has_a_reason(self) -> Self:
        data = self.model_dump(by_alias=True, exclude={"collection_errors", "end"})
        missing = [
            path
            for key, value in data.items()
            if key not in NEVER_COLLECTED_WITHOUT_ASKING
            for path in _null_leaves(value, key)
            if path not in self.collection_errors
        ]
        if self.end is not None:
            end = self.end.model_dump(by_alias=True)
            missing += [
                f"end.{key}"
                for key, value in end.items()
                if value is None and f"end.{key}" not in self.collection_errors
            ]
        if missing:
            raise ValueError(f"null without a collection_errors reason: {', '.join(missing)}")
        return self


class ResultWarning(_Section):
    """An entry of ``result.warnings``."""

    code: str
    message: str


class ToolInfo(_Section):
    """The program that wrote a document."""

    name: Literal["netbench-ci"] = "netbench-ci"
    version: str


class ValidationIssue(_Section):
    """One problem in ``netbench validate --json`` output."""

    path: str
    problem: str
    hint: str | None


class ValidationReport(_Section):
    """``netbench validate --json`` (RESULT_SCHEMA § Validation report)."""

    kind: Literal["netbench.validation"] = "netbench.validation"
    schema_version: SchemaVersion = SCHEMA_VERSION
    file: str
    valid: bool
    config_sha256: Sha256 | None
    comparability_sha256: Sha256 | None
    normalized: dict[str, Any] | None  # Any: the normalized scenario as JSON (SCENARIO_SPEC § 3)
    warnings: list[str]
    errors: list[ValidationIssue]


class CheckResult(_Section):
    """One line of the doctor report. Anything but ``ok`` needs a remediation (FR-DIAG-001)."""

    id: str
    title: str
    status: Status
    required: bool
    detail: str
    remediation: str | None

    @model_validator(mode="after")
    def _remediation_unless_ok(self) -> Self:
        if self.status != "ok" and not self.remediation:
            raise ValueError(f"check {self.id}: status {self.status} needs a remediation")
        return self


class DoctorSummary(_Section):
    """How many checks ended in each status."""

    ok: int
    warn: int
    fail: int
    skip: int


class DoctorReport(_Section):
    """``netbench doctor --json`` (RESULT_SCHEMA § Doctor report)."""

    kind: Literal["netbench.doctor"] = "netbench.doctor"
    schema_version: SchemaVersion = SCHEMA_VERSION
    tool: ToolInfo
    backend: str | None
    strict: bool
    checks: list[CheckResult]
    summary: DoctorSummary
    exit_code: int


class PlanPrivileges(_Section):
    """What a plan needs, and whether this process has it (RESULT_SCHEMA § Plan)."""

    required: list[str]
    status: Literal["ok", "missing", "unknown"]
    running_as_root: bool | None
    have: list[str]
    missing: list[str]
    reason: str | None

    @model_validator(mode="after")
    def _status_matches_the_details(self) -> Self:
        if self.status == "ok" and (self.missing or self.reason):
            raise ValueError("status ok cannot have missing capabilities or a reason")
        if self.status == "missing" and not self.missing:
            raise ValueError("status missing must name the missing capabilities")
        if self.status == "unknown" and not self.reason:
            raise ValueError("status unknown needs a reason")
        if self.status == "unknown" and self.missing:
            raise ValueError("status unknown cannot name missing capabilities")
        return self


class PlanAction(_Section):
    """One step of a run. ``argv`` may hold placeholders such as ``<pkt>`` for generated values."""

    kind: Literal["create", "exec", "sysctl", "attach", "cleanup"]
    description: str
    argv: list[str] | None
    times: int = Field(ge=1)
    changes_host: bool
    requires_opt_in: str | None


class PlanReport(_Section):
    """``netbench run --dry-run --json`` (RESULT_SCHEMA § Plan)."""

    kind: Literal["netbench.plan"] = "netbench.plan"
    schema_version: SchemaVersion = SCHEMA_VERSION
    tool: ToolInfo
    scenario: str
    backend: str
    run_id: RunId
    privileges: PlanPrivileges
    actions: list[PlanAction]


# --- result -------------------------------------------------------------------------------------


class RunError(_Section):
    """Why a run failed or was interrupted."""

    type: str
    message: str
    hint: str | None


class RunOverrides(_Section):
    """CLI overrides of ``run`` (FR-CFG-009); ``null`` when not given."""

    samples: int | None
    warmup_samples: int | None
    repeat: int | None
    cpu: int | None
    loads: int | None = None  # ADR-0011; absent in a result written before it


class RunInfo(_Section):
    """``result.run``. Exit code 6 with ``success``: measured fine, but cleanup failed."""

    id: RunId
    started_at: Timestamp
    finished_at: Timestamp
    status: Literal["success", "failed", "interrupted"]
    exit_code: int
    error: RunError | None
    overrides: RunOverrides
    argv_redacted: list[str]

    @model_validator(mode="after")
    def _status_rules(self) -> Self:
        if self.status == "success":
            if self.error is not None:
                raise ValueError("a successful run has no error")
            if self.exit_code not in (0, 6):
                raise ValueError(f"a successful run cannot have exit code {self.exit_code}")
        else:
            if self.error is None:
                raise ValueError(f"a {self.status} run needs an error")
            if self.exit_code == 0:
                raise ValueError(f"a {self.status} run has a non-zero exit code")
        return self


class ResultScenario(_Section):
    """``result.scenario``: identity and hashes (RESULT_SCHEMA § Hashes)."""

    name: str
    file: str
    config_sha256: Sha256
    comparability_sha256: Sha256
    normalized: dict[str, Any]  # Any: the normalized scenario as JSON (SCENARIO_SPEC § 3)

    @model_validator(mode="after")
    def _compare_can_use_it(self, info: ValidationInfo) -> Self:
        """``compare`` and ``report`` read these: a damaged file must fail here, with its path."""
        metrics = self.normalized.get("metrics")
        if not isinstance(metrics, list) or not all(isinstance(name, str) for name in metrics):
            raise ValueError("normalized.metrics must be a list of metric names")
        thresholds = self.normalized.get("thresholds")
        if not isinstance(thresholds, dict) or "default" not in thresholds:
            raise ValueError("normalized.thresholds must have a default")
        for name, threshold in thresholds.items():
            try:
                ThresholdPolicy.model_validate(threshold, context=info.context)
            except ValidationError as err:
                raise ValueError(f"normalized.thresholds.{name} is not usable") from err
        try:
            NoisePolicy.model_validate(self.normalized.get("noise"), context=info.context)
        except ValidationError as err:
            raise ValueError("normalized.noise is not usable") from err
        run = self.normalized.get("run")
        repeat = run.get("repeat") if isinstance(run, dict) else "no run section"
        if repeat is not None and (type(repeat) is not int):
            raise ValueError("normalized.run.repeat must be a whole number or null")
        return self


class ResultProgram(_Section):
    """``result.program``."""

    name: str
    type: str
    object_path: str
    object_sha256: Sha256


class ResultBackend(_Section):
    """``result.backend``."""

    name: str
    adapter_version: str
    tools: dict[str, str | None]


class CaseCheck(_Section):
    """A functional check of one case (``expect_action``)."""

    id: str
    expected: str | None
    observed: list[str]
    status: Literal["pass", "fail", "skip"]


class MetricSummary(_Section):
    """Per-metric statistics (BENCHMARK_METHODOLOGY § 4.1). ``cv_pct`` is null if the mean is 0."""

    n: int = Field(ge=1)
    median: float
    mean: float
    stdev: float
    min: float
    max: float
    q1: float
    q3: float
    iqr: float
    mad: float
    cv_pct: float | None = Field(ge=0)  # a negative CV would always pass the noise gate
    outliers: list[int]


class Metric(_Section):
    """One metric of one case. Text metrics (unit ``action``) have values but no summary."""

    name: str
    unit: str
    direction: Direction
    derived: bool
    method: str
    resolution: float | None = Field(None, gt=0)
    """Smallest step the source reports, in ``unit``, or null. Rule 4 ignores a smaller spread."""
    status: Literal["available", "unsupported", "unavailable", "invalid", "error"]
    reason: str | None
    # The limits of run.warmup_samples and run.samples: a huge file must not mean a huge bootstrap.
    warmup_values: list[MetricValue] = Field(max_length=10_000)  # warm-up runs per load
    values: list[MetricValue] = Field(max_length=1000)
    summary: MetricSummary | None

    @property
    def is_primary(self) -> bool:
        """Whether this metric can gate (FR-CMP-009)."""
        return not self.derived and self.direction != "informational"

    @model_validator(mode="after")
    def _status_rules(self) -> Self:
        if self.status != "available":
            if self.values or self.warmup_values or self.summary is not None:
                raise ValueError(f"status {self.status} must not carry numbers")
            if not self.reason:
                raise ValueError(f"status {self.status} needs a reason")
            return self
        if self.reason is not None:
            raise ValueError("an available metric has no reason")
        if not self.values:
            raise ValueError("an available metric needs values")
        kinds = {isinstance(value, str) for value in (*self.values, *self.warmup_values)}
        if len(kinds) > 1:
            raise ValueError("a metric that mixes numbers and text is invalid")
        if kinds == {True}:
            if self.summary is not None:
                raise ValueError("a text metric has no summary")
            return self
        if self.summary is None:
            raise ValueError("a numeric metric needs a summary")
        if self.summary.n != len(self.values):
            raise ValueError(
                f"summary.n is {self.summary.n} but there are {len(self.values)} values"
            )
        for index in self.summary.outliers:
            if not 0 <= index < len(self.values):
                raise ValueError(f"outlier index {index} is out of range")
        return self


class Case(_Section):
    """One packet of the scenario, with its checks and metrics."""

    name: str
    packet_sha256: Sha256
    packet_size: int
    checks: list[CaseCheck]
    metrics: list[Metric] = Field(max_length=32)  # with 16 cases: bounds the bootstrap's work

    @model_validator(mode="after")
    def _metric_names_are_unique(self) -> Self:
        names = [metric.name for metric in self.metrics]
        if len(set(names)) != len(names):
            raise ValueError(f"case {self.name}: a metric name appears more than once")
        return self


class RawOutput(_Section):
    """Where a sample's raw output is kept (FR-RUN-004), relative to the working data directory."""

    stdout: str
    stderr: str


class Sample(_Section):
    """One sample of one case (FR-RUN-013). A failed sample says why."""

    index: int = Field(ge=0)
    phase: Literal["warmup", "measure"]
    case: str
    load: int = Field(0, ge=0)  # which fresh load of the program (ADR-0011); 0 in older results
    started_at: Timestamp
    elapsed_s: float = Field(ge=0)
    status: Literal["ok", "error"]
    error: str | None
    raw: RawOutput

    @model_validator(mode="after")
    def _error_rules(self) -> Self:
        if self.status == "error" and not self.error:
            raise ValueError("a failed sample needs an error")
        if self.status == "ok" and self.error is not None:
            raise ValueError("an ok sample has no error")
        return self


class ResourceOutcome(_Section):
    """What cleanup did to one resource."""

    kind: str
    id: str
    status: Literal["removed", "restored", "failed", "already_gone"]
    error: str | None
    manual_hint: str | None

    @model_validator(mode="after")
    def _failure_says_why(self) -> Self:
        if self.status == "failed" and not self.error:
            raise ValueError("a failed resource needs an error")
        return self


class CleanupReport(_Section):
    """``result.cleanup``. It can never hide a failed resource."""

    status: Literal["ok", "failed", "not_needed"]
    resources: list[ResourceOutcome]

    @model_validator(mode="after")
    def _status_rules(self) -> Self:
        if self.status == "not_needed" and self.resources:
            raise ValueError("status not_needed has no resources")
        any_failed = any(resource.status == "failed" for resource in self.resources)
        if any_failed != (self.status == "failed"):
            raise ValueError(f"status {self.status} does not match its resources")
        return self


class Result(_Section):
    """``kind: netbench.result`` (RESULT_SCHEMA § 2)."""

    kind: Literal["netbench.result"] = "netbench.result"
    schema_version: SchemaVersion = SCHEMA_VERSION
    tool: ToolInfo
    run: RunInfo
    labels: Labels
    scenario: ResultScenario
    program: ResultProgram | None
    backend: ResultBackend
    environment: Environment
    cases: list[Case] = Field(max_length=16)  # one per packet, and a scenario has at most 16
    samples: list[Sample]
    warnings: list[ResultWarning]
    cleanup: CleanupReport

    @model_validator(mode="after")
    def _case_rules(self) -> Self:
        names = [case.name for case in self.cases]
        if len(set(names)) != len(names):
            raise ValueError("a case name appears more than once")
        if self.run.status != "success":
            return self
        if not self.cases:
            raise ValueError("a successful run has at least one case")
        if any(check.status == "fail" for case in self.cases for check in case.checks):
            raise ValueError("a successful run cannot have a failed check")
        for case in self.cases:
            held = {metric.name for metric in case.metrics}
            for name in self.scenario.normalized["metrics"]:
                if name not in held:
                    raise ValueError(f"case {case.name} lacks the selected metric {name}")
        return self

    def sample_loads(self, case: str, phase: Literal["warmup", "measure"]) -> list[int]:
        """The load of each sample of ``case`` in ``phase``, in running order (ADR-0011).

        A metric's values come from these samples in the same order, so when the lengths match,
        ``sample_loads(...)[i]`` is the load of ``values[i]``. A result whose samples were left
        out gives an empty list.
        """
        return [s.load for s in self.samples if s.case == case and s.phase == phase]


class BaselineEnvelope(_Section):
    """``kind: netbench.baseline`` (RESULT_SCHEMA § 3): a successful result, unchanged."""

    kind: Literal["netbench.baseline"] = "netbench.baseline"
    schema_version: SchemaVersion = SCHEMA_VERSION
    name: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")]
    saved_at: Timestamp
    saved_by_tool_version: str
    source_path: str
    result: Result

    @model_validator(mode="after")
    def _only_success(self) -> Self:
        if self.result.run.status != "success":
            raise ValueError("a baseline holds only a successful result")
        return self


class BaselineEntry(_Section):
    """One line of ``netbench baseline list``. A broken file says why, and has no details."""

    name: str
    status: Literal["ok", "invalid"]
    reason: str | None
    saved_at: Timestamp | None
    scenario: str | None
    backend: str | None

    @model_validator(mode="after")
    def _status_rules(self) -> Self:
        details = (self.saved_at, self.scenario, self.backend)
        if self.status == "ok" and (self.reason is not None or None in details):
            raise ValueError("an ok baseline has its details and no reason")
        if self.status == "invalid" and (not self.reason or any(d is not None for d in details)):
            raise ValueError("an invalid baseline has a reason and no details")
        return self


class BaselineList(_Section):
    """``netbench baseline list --json`` (RESULT_SCHEMA § 3)."""

    kind: Literal["netbench.baseline_list"] = "netbench.baseline_list"
    schema_version: SchemaVersion = SCHEMA_VERSION
    baselines: list[BaselineEntry]


# --- comparison ---------------------------------------------------------------------------------


class ComparisonSide(_Section):
    """Which result one side of a comparison is."""

    ref: str
    run_id: RunId
    labels: Labels
    program_sha256: Sha256 | None  # null: the backend ran no program
    repeat: int | None  # null: the backend has no repeat


class ThresholdPolicy(_Section):
    """One threshold used by a comparison (SCENARIO_SPEC § 2 ``thresholds``)."""

    regression_pct: float = Field(gt=0)
    regression_abs: float = Field(ge=0)
    improvement_pct: float | None = Field(gt=0)


class NoisePolicy(_Section):
    """Noise settings used by a comparison."""

    max_cv_pct: float = Field(gt=0)
    min_samples: int = Field(ge=2)


class BootstrapPolicy(_Section):
    """Bootstrap settings used by a comparison (BENCHMARK_METHODOLOGY § 4.3)."""

    resamples: int = Field(ge=1)
    seed: int
    confidence: float = Field(gt=0, lt=1)


class ComparisonPolicy(_Section):
    """Everything that decided the verdicts."""

    thresholds: dict[str, ThresholdPolicy]
    noise: NoisePolicy
    allow_mismatch: list[str]
    allow_inconclusive: bool
    bootstrap: BootstrapPolicy


class Mismatch(_Section):
    """One field that differs between baseline and current. A value missing on one side says why."""

    field: str
    baseline: Any  # Any: the compared field's JSON value, or null when missing on that side
    current: Any  # Any: as above
    severity: Literal["blocking", "strict", "warn", "info"]
    allowed: bool
    reason: str | None


class Compatibility(_Section):
    """Result of the compatibility rules (BENCHMARK_METHODOLOGY § 5)."""

    status: Literal["compatible", "compatible_with_warnings", "incompatible"]
    mismatches: list[Mismatch]


class MetricSide(_Section):
    """The statistics of one side of a metric comparison (METHODOLOGY § 8)."""

    n: int
    median: float
    cv_pct: float | None
    iqr: float
    warmup_count: int
    outlier_count: int


class MetricComparison(_Section):
    """One metric of one case. Sides and deltas are null when they do not exist."""

    case: str
    name: str
    unit: str
    method: str
    direction: Direction
    gating: bool
    baseline: MetricSide | None
    current: MetricSide | None
    abs_delta: float | None
    rel_delta_pct: float | None
    rel_delta_ci95_pct: list[float] | None = Field(min_length=2, max_length=2)
    threshold: ThresholdPolicy | None
    verdict: Literal["pass", "regression", "improvement", "inconclusive", "error", "info"]
    reasons: list[str]

    @model_validator(mode="after")
    def _verdict_fits_gating(self) -> Self:
        if self.gating and self.verdict == "info":
            raise ValueError("a gating metric needs a verdict other than info")
        if not self.gating and self.verdict not in ("info", "error"):
            raise ValueError(f"a metric that does not gate cannot be {self.verdict}")
        return self


OverallVerdict = Literal["error", "regression", "inconclusive", "improvement", "pass"]
_VERDICT_PRECEDENCE: tuple[OverallVerdict, ...] = (
    "error",
    "regression",
    "inconclusive",
    "improvement",
    "pass",
)


def overall_verdict(metric_verdicts: Iterable[str]) -> OverallVerdict:
    """The verdict of a comparison (FR-CMP-008). With no gating metric: ``pass`` would be untrue."""
    verdicts = set(metric_verdicts)
    return next((v for v in _VERDICT_PRECEDENCE if v in verdicts), "inconclusive")


def comparison_judged(compatibility: Compatibility, metrics: Iterable[MetricComparison]) -> bool:
    """Whether anything was compared: comparable results, and a gating metric with two sides."""
    return compatibility.status != "incompatible" and any(
        metric.gating and metric.baseline is not None and metric.current is not None
        for metric in metrics
    )


def comparison_exit_code(verdict: OverallVerdict, *, allow_inconclusive: bool, judged: bool) -> int:
    """The exit code a comparison must have (CLI_SPEC § 3.5).

    ``--allow-inconclusive`` tolerates noise. If nothing was compared (``comparison_judged``), that
    stays exit 5: a green check on nothing is what it must never become.
    """
    if verdict == "regression":
        return 1
    if verdict == "error":
        return 4
    if verdict == "inconclusive" and not (allow_inconclusive and judged):
        return 5
    return 0


class Comparison(_Section):
    """``kind: netbench.comparison`` (RESULT_SCHEMA § 4)."""

    kind: Literal["netbench.comparison"] = "netbench.comparison"
    schema_version: SchemaVersion = SCHEMA_VERSION
    tool: ToolInfo
    created_at: Timestamp
    baseline: ComparisonSide
    current: ComparisonSide
    policy: ComparisonPolicy
    compatibility: Compatibility
    metrics: list[MetricComparison]
    verdict: OverallVerdict
    exit_code: int
    warnings: list[ResultWarning]

    @model_validator(mode="after")
    def _verdict_follows_the_metrics(self) -> Self:
        expected = overall_verdict(metric.verdict for metric in self.metrics)
        if self.verdict != expected:
            raise ValueError(f"verdict {self.verdict} does not follow its metrics: {expected}")
        code = comparison_exit_code(
            self.verdict,
            allow_inconclusive=self.policy.allow_inconclusive,
            judged=comparison_judged(self.compatibility, self.metrics),
        )
        if self.exit_code != code:
            raise ValueError(f"exit code {self.exit_code} does not follow verdict {self.verdict}")
        return self


Document = (
    Result
    | BaselineEnvelope
    | Comparison
    | DoctorReport
    | ValidationReport
    | PlanReport
    | BaselineList
)

DOCUMENT_MODELS: dict[str, type[Document]] = {
    "netbench.result": Result,
    "netbench.baseline": BaselineEnvelope,
    "netbench.comparison": Comparison,
    "netbench.doctor": DoctorReport,
    "netbench.validation": ValidationReport,
    "netbench.plan": PlanReport,
    "netbench.baseline_list": BaselineList,
}
"""Every document kind NetBench writes, by its ``kind`` value."""
