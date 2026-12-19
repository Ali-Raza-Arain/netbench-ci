"""One benchmark run, from the plan to the result file (ARCHITECTURE § 5).

``prepare`` only reads: it is all a dry run does. ``execute`` refuses whatever it must before its
first side effect. After that it always cleans up and always writes a result, whatever happens in
between (FR-RUN-010, NFR-REL-002).

``prepare_ab`` and ``execute_ab`` do the same for two runs of one scenario with two program objects,
in one session, their samples interleaved in ABBA order (FR-AB-001, BENCHMARK_METHODOLOGY § 6).
"""

import logging
import math
import os
import re
import uuid
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import AbstractContextManager, contextmanager, nullcontext
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import Literal, NamedTuple, cast

from pydantic import TypeAdapter, ValidationError

from netbench_ci import __version__, fsread
from netbench_ci.adapters.base import (
    Adapter,
    MeasuredValue,
    MetricSpec,
    RunContext,
    RunPlan,
    SampleOutcome,
)
from netbench_ci.environment import Sources, collect, finish, volatile_changes
from netbench_ci.errors import (
    BackendError,
    CleanupError,
    HostEnvironmentError,
    InputError,
    NetbenchError,
)
from netbench_ci.exit_codes import ExitCode, most_severe
from netbench_ci.issues import printable
from netbench_ci.logsetup import run_id_context
from netbench_ci.procs import ProcessRunner, SubprocessRunner
from netbench_ci.resources import (
    CleanupOutcome,
    ResourceTracker,
    SignalState,
    cleanup_error,
    final_exit_code,
    short_prefix,
    signal_policy,
)
from netbench_ci.results.io import check_writable, default_result_path, save_document
from netbench_ci.results.models import (
    Case,
    CaseCheck,
    CleanupReport,
    Environment,
    Labels,
    Metric,
    MetricSummary,
    PlanPrivileges,
    PlanReport,
    RawOutput,
    ResourceOutcome,
    Result,
    ResultBackend,
    ResultProgram,
    ResultScenario,
    ResultWarning,
    RunError,
    RunInfo,
    RunOverrides,
    Sample,
    ToolInfo,
    format_timestamp,
)
from netbench_ci.safety import (
    PRIVILEGES_CHECK_ID,
    Ask,
    Grants,
    authorize,
    plan_report,
    read_privileges,
)
from netbench_ci.scenario import LoadedScenario, NormalizedPacket
from netbench_ci.stats import summarize, summary_warnings
from netbench_ci.workspace import (
    DEFAULT_WORKDIR,
    Destination,
    FChown,
    Owner,
    check_workdir,
    destination,
    give_back,
    portable_path,
    sudo_owner,
)

logger = logging.getLogger(__name__)

_SECRET_ARGUMENT = re.compile(r"(?i)(token|secret|passw(or)?d|pass|pwd|key|auth|credential)=")
_LABELS: TypeAdapter[dict[str, str]] = TypeAdapter(Labels)
_RUN_FAILING_STATUSES = ("invalid", "error")
_ADAPTER_EXIT_CODES = (ExitCode.BACKEND_FAILURE, ExitCode.ENVIRONMENT)
_PHASE_NAMES = {"warmup": "warm-up", "measure": "measurement"}
_BUG_HINT = "this is a bug in NetBench CI; please report it"
AB_SIDES = ("a", "b")
"""How ``netbench ab`` names its two runs, in setup order."""
_RUN_ID_ATTEMPTS = 3


def _set_affinity(cpus: set[int]) -> None:
    os.sched_setaffinity(0, cpus)


def _get_affinity() -> set[int]:
    return os.sched_getaffinity(0)


def _now() -> datetime:
    return datetime.now(UTC)


def _new_run_id() -> str:
    return str(uuid.uuid4())


@dataclass(frozen=True, slots=True)
class Host:
    """What a run takes from the outside world. Tests replace any of it."""

    procs: ProcessRunner = field(default_factory=SubprocessRunner)
    sources: Sources = field(default_factory=Sources)
    root: Path = fsread.ROOT
    clock: Callable[[], datetime] = _now
    new_run_id: Callable[[], str] = _new_run_id
    get_affinity: Callable[[], set[int]] = _get_affinity
    set_affinity: Callable[[set[int]], None] = _set_affinity
    cwd: Callable[[], Path] = Path.cwd
    euid: Callable[[], int] = os.geteuid
    environ: Mapping[str, str] = field(default_factory=lambda: os.environ)
    fchown: FChown = os.fchown

    @classmethod
    def of_this_process(cls) -> "Host":
        """The real machine."""
        return cls()


@dataclass(frozen=True, slots=True)
class RunOptions:
    """What the command line asks of one run (CLI_SPEC § 3.3)."""

    workdir: Path = DEFAULT_WORKDIR
    output: Path | None = None
    labels: Mapping[str, str] = field(default_factory=dict)
    argv: Sequence[str] = ()
    record_hostname: bool = False
    grants: Grants = field(default_factory=Grants)
    ask: Ask | None = None


@dataclass(frozen=True, slots=True)
class PreparedRun:
    """A checked plan, ready to show or to execute."""

    scenario: LoadedScenario
    adapter: Adapter
    run_id: str
    plan: RunPlan
    privileges: PlanPrivileges
    report: PlanReport
    warnings: tuple[ResultWarning, ...]


@dataclass(frozen=True, slots=True)
class RunOutcome:
    """How a run ended. ``exit_code`` is the process exit code (CLI_SPEC § Exit codes).

    ``result.run.exit_code`` says how the run went, and is what the file holds. The process can end
    differently if the file could not be written. ``unexpected`` is a bug that ended the run, kept
    for the crash log. ``cleanup_error`` and ``save_error`` must be shown to the user, whatever the
    exit code is (FR-SAFE-006).
    """

    result: Result
    result_path: Path | None
    exit_code: ExitCode
    cleanup_error: CleanupError | None
    save_error: HostEnvironmentError | None
    unexpected: BaseException | None


@dataclass(frozen=True, slots=True)
class PreparedAb:
    """Two checked plans for one session (``netbench ab``), and what they need together."""

    a: PreparedRun
    b: PreparedRun
    plan: RunPlan
    privileges: PlanPrivileges


def redact_argv(argv: Sequence[str]) -> list[str]:
    """``argv`` for the result: any argument that looks like a credential becomes ``***``."""
    return ["***" if _SECRET_ARGUMENT.search(arg) else printable(arg) for arg in argv]


def prepare(scenario: LoadedScenario, adapter: Adapter, host: Host | None = None) -> PreparedRun:
    """Probe the backend and build the plan. Changes nothing: this is all a dry run does.

    Raises:
        HostEnvironmentError: a requirement other than privileges is missing. Missing privileges
            are left to ``execute``, so a dry run works without root (ADR-0010).
    """
    host = Host() if host is None else host
    checks = adapter.probe(host.root, host.procs)
    blocking = [c for c in checks if c.status == "fail" and c.id != PRIVILEGES_CHECK_ID]
    if blocking:
        raise HostEnvironmentError(
            "\n  ".join(
                [
                    f"backend {adapter.info.name} cannot run here:",
                    *(f"{check.title}: {check.detail}" for check in blocking),
                ]
            ),
            hint="; ".join(check.remediation for check in blocking if check.remediation) or None,
        )
    run_id = host.new_run_id()
    plan = adapter.plan(scenario, run_id)
    privileges = read_privileges(plan.required_capabilities, host.root)
    return PreparedRun(
        scenario=scenario,
        adapter=adapter,
        run_id=run_id,
        plan=plan,
        privileges=privileges,
        report=plan_report(
            plan,
            scenario=scenario.normalized.name,
            backend=adapter.info.name,
            run_id=run_id,
            privileges=privileges,
        ),
        warnings=tuple(
            ResultWarning(code=check.id, message=check.detail)
            for check in checks
            if check.status == "warn"
        ),
    )


def prepare_ab(
    a: LoadedScenario,
    b: LoadedScenario,
    adapters: tuple[Adapter, Adapter],
    host: Host | None = None,
) -> PreparedAb:
    """Prepare both runs of ``netbench ab``. Changes nothing, like ``prepare``.

    ``a`` and ``b`` are one scenario loaded with two program objects: everything that makes results
    comparable must be the same.

    Raises:
        HostEnvironmentError: as ``prepare``.
        ValueError: a bug: ``a`` and ``b`` differ in more than the object.
    """
    host = Host() if host is None else host
    if a.comparability_sha256 != b.comparability_sha256 or a.normalized.run != b.normalized.run:
        raise ValueError("an A/B session needs one scenario with two objects")
    side_a = prepare(a, adapters[0], host)
    side_b = prepare(b, adapters[1], host)
    for _ in range(_RUN_ID_ATTEMPTS):
        # Resource names start with the run id, so two runs that share a prefix would collide.
        if short_prefix(side_b.run_id) != short_prefix(side_a.run_id):
            break
        side_b = prepare(b, adapters[1], host)
    else:
        raise ValueError(f"no distinct run id after {_RUN_ID_ATTEMPTS} attempts")
    required = side_a.plan.required_capabilities | side_b.plan.required_capabilities
    return PreparedAb(
        a=side_a,
        b=side_b,
        plan=RunPlan(actions=side_a.plan.actions + side_b.plan.actions,
                     required_capabilities=required),
        privileges=read_privileges(required, host.root),
    )  # fmt: skip


def execute(
    prepared: PreparedRun, options: RunOptions | None = None, host: Host | None = None
) -> RunOutcome:
    """Run the plan, clean up and write the result.

    Raises:
        HostEnvironmentError: refused before any side effect (privilege, opt-in, confirmation, CPU,
            workdir or output path).
        InputError: a label is invalid, also before any side effect.
    """
    options = RunOptions() if options is None else options
    host = Host() if host is None else host
    (outcome,) = _execute((prepared,), prepared.plan, prepared.privileges, options, host)
    return outcome


def execute_ab(
    prepared: PreparedAb, options: RunOptions | None = None, host: Host | None = None
) -> tuple[RunOutcome, RunOutcome]:
    """Run both plans in one session, samples in ABBA order. Writes two results, A's and B's.

    Both go to the default result paths: ``options.output`` must be None. Raises as ``execute``.
    """
    options = RunOptions() if options is None else options
    host = Host() if host is None else host
    if options.output is not None:
        raise ValueError("an A/B session writes two results: options.output must be None")
    a, b = _execute((prepared.a, prepared.b), prepared.plan, prepared.privileges, options, host)
    return a, b


def _execute(
    sides: Sequence[PreparedRun],
    plan: RunPlan,
    privileges: PlanPrivileges,
    options: RunOptions,
    host: Host,
) -> list[RunOutcome]:
    """One session: one run, or the two runs of an A/B session. An outcome for each, in order."""
    scenario = sides[0].scenario
    check_labels(options.labels)
    check_workdir(options.workdir, euid=host.euid(), environ=host.environ)
    # The file name needs the start time, which must not include waiting for an answer below.
    check_writable(options.output or options.workdir / "results" / "result.json")
    cpu = scenario.normalized.run.cpu
    with _pinned(cpu, host):
        # Last of the refusals: nobody should answer a question and then be refused anyway.
        authorize(
            plan,
            privileges,
            options.grants,
            scenario_allows_live_interface=scenario.normalized.safety.allow_live_interface,
            ask=options.ask,
        )
        started_at = format_timestamp(host.clock())
        paths = [
            options.output
            or default_result_path(
                options.workdir, side.scenario.normalized.name, started_at, side.run_id
            )
            for side in sides
        ]
        identities = [_Identity.of(side, host) for side in sides]
        environment = collect(host.sources, pinned_cpu=cpu, record_hostname=options.record_hostname)
        owner = sudo_owner(euid=host.euid(), environ=host.environ)
        # Seen before the run writes anything: what exists now is not the run's to give away.
        places = (destination(options.workdir / "runs"), destination(paths[0].parent))
        run_dirs = [_created_run_dir(options.workdir, side.run_id) for side in sides]
        trackers = [ResourceTracker(side.run_id) for side in sides]
        # Two runs log their own id in their own steps (_Measurement.attempt).
        tagged: AbstractContextManager[None] = (
            run_id_context(sides[0].run_id) if len(sides) == 1 else nullcontext()
        )
        with tagged, signal_policy(trackers) as signals:
            measurements = [
                _Measurement(
                    side,
                    RunContext(
                        run_id=side.run_id,
                        run_dir=run_dir,
                        tracker=tracker,
                        procs=host.procs,
                        fs_root=host.root,
                    ),
                    host,
                    options.workdir,
                    signals,
                )
                for side, run_dir, tracker in zip(sides, run_dirs, trackers, strict=True)
            ]
            try:
                _drive(measurements)
            finally:
                outcomes = _cleanup_all(sides, trackers)
            environment = _writable(_with_end_snapshot(environment, host, cpu))
            finished = [
                _finish(
                    side,
                    options,
                    host,
                    path,
                    identity,
                    measurement,
                    environment,
                    started_at,
                    side_outcomes,
                    tracker,
                    signals,
                )
                for side, path, identity, measurement, side_outcomes, tracker in zip(
                    sides, paths, identities, measurements, outcomes, trackers, strict=True
                )
            ]
            if owner is not None:
                targets: list[tuple[Destination, list[str]]] = [
                    (places[0], [run_dir.name for run_dir in run_dirs])
                ]
                saved = [each.result_path.name for each in finished if each.result_path is not None]
                if saved:
                    targets.append((places[1], saved))
                _give_back(owner, targets, options.workdir, host)
            return finished


def _cleanup_all(
    sides: Sequence[PreparedRun], trackers: Sequence[ResourceTracker]
) -> list[list[CleanupOutcome]]:
    """Clean up the last run set up first (LIFO across the session). Never raises."""
    outcomes: list[list[CleanupOutcome]] = [[] for _ in trackers]
    for index in reversed(range(len(trackers))):
        with run_id_context(sides[index].run_id):
            outcomes[index] = trackers[index].cleanup_all()
    return outcomes


def check_labels(labels: Mapping[str, str]) -> None:
    """Refuse a label a result cannot hold, or one that looks like a credential.

    Raises:
        InputError: exit 2.
    """
    hint = "a key matches ^[a-z][a-z0-9_.-]{0,63}$; a value has at most 256 characters"
    try:
        _LABELS.validate_python(dict(labels), strict=True)
        for key, value in labels.items():
            value.encode("utf-8")
            if _SECRET_ARGUMENT.search(f"{key}={value}"):
                raise InputError(
                    f"--label {printable(key)}: this looks like a credential, and a result is "
                    "meant to be shared",
                    hint="never put a credential in a label; if it is not one, rename the label",
                )
    except ValidationError as err:
        raise InputError("invalid --label", hint=hint) from err
    except UnicodeEncodeError as err:
        raise InputError("invalid --label: the value is not valid UTF-8", hint=hint) from err


def _give_back(
    owner: Owner, targets: list[tuple[Destination, list[str]]], workdir: Path, host: Host
) -> None:
    """Give what this run wrote back to the user behind sudo (F-32). Never stops the run."""
    try:
        problems = give_back(targets, owner, host.fchown)
    except Exception as err:  # a bug: the result is written, and must not be lost now
        logger.debug("giving the files back failed", exc_info=True)
        problems = [f"{type(err).__name__}: {_safe_text(err)}"]
    if problems:
        shown = "; ".join(problems[:3]) + ("; …" if len(problems) > 3 else "")
        logger.warning(
            "some files stay owned by root: %s; fix it with: sudo chown -R %d:%d %s",
            _safe_text(shown),
            owner.uid,
            owner.gid,
            _safe_text(str(workdir)),
        )


def _created_run_dir(workdir: Path, run_id: str) -> Path:
    run_dir = workdir / "runs" / run_id
    try:
        run_dir.mkdir(parents=True)
    except OSError as err:
        raise HostEnvironmentError(
            f"cannot create {run_dir}: {err.strerror or err}",
            hint="check that the workdir is writable and has space",
        ) from err
    return run_dir


@contextmanager
def _pinned(cpu: int | None, host: Host) -> Iterator[None]:
    """Pin this process, and so its children, to ``cpu`` (FR-RUN-008), then restore the affinity."""
    if cpu is None:
        yield
        return
    try:
        previous = host.get_affinity()
        host.set_affinity({cpu})
    except (OSError, ValueError, OverflowError) as err:
        raise HostEnvironmentError(
            f"cannot pin the run to CPU {cpu}: {err}",
            hint="use a CPU that exists and that this process may use (taskset -p $$)",
        ) from err
    try:
        yield
    finally:
        try:
            host.set_affinity(previous)
        except OSError as err:
            logger.warning("could not restore the CPU affinity: %s", err)


def _with_end_snapshot(environment: Environment, host: Host, cpu: int | None) -> Environment:
    try:
        return finish(environment, host.sources, pinned_cpu=cpu)
    except Exception:
        # Only a bug can get here: the result is worth more than the end snapshot.
        logger.warning("could not take the end-of-run snapshot", exc_info=True)
        return environment


def _writable(environment: Environment) -> Environment:
    """The environment, with any text that could not be written to a file escaped."""
    try:
        environment.to_json()
    except Exception:  # a kernel or host name that is not valid UTF-8
        logger.debug("the environment holds text that cannot be written", exc_info=True)
        return Environment.model_validate(_escaped(environment.model_dump(by_alias=True)))
    return environment


def _escaped(node: object) -> object:
    if isinstance(node, str):
        return printable(node)
    if isinstance(node, dict):
        return {key: _escaped(value) for key, value in node.items()}
    if isinstance(node, list):
        return [_escaped(value) for value in node]
    return node


def _safe_text(value: object) -> str:
    """Text that can always be written to a result, whatever an adapter or the system gave us."""
    try:
        return printable(str(value))
    except Exception:  # its __str__ raises
        return f"a {type(value).__name__} that cannot be shown"


# --- identity: what the result says about the run, checked before anything happens ----------------


@dataclass(frozen=True, slots=True)
class _Identity:
    scenario: ResultScenario
    program: ResultProgram | None
    backend: ResultBackend
    overrides: RunOverrides

    @classmethod
    def of(cls, prepared: PreparedRun, host: Host) -> "_Identity":
        loaded = prepared.scenario
        normalized = loaded.normalized
        program = None
        if normalized.program is not None and loaded.object_path is not None:
            # A built-in object is recorded relative to _builtin/, never the install path
            # (SCENARIO_SPEC § 6).
            base = host.cwd() if loaded.builtin_root is None else loaded.builtin_root
            program = ResultProgram(
                name=normalized.program.name,
                type=normalized.program.type,
                object_path=_safe_text(portable_path(loaded.object_path, base)),
                object_sha256=normalized.program.object_sha256,
            )
        info = prepared.adapter.info
        return cls(
            scenario=ResultScenario(
                name=normalized.name,
                file=printable(loaded.source),
                config_sha256=loaded.config_sha256,
                comparability_sha256=loaded.comparability_sha256,
                normalized=normalized.model_dump(mode="json"),
            ),
            program=program,
            backend=ResultBackend(
                name=info.name,
                adapter_version=info.adapter_version,
                tools={
                    tool: None if version is None else _safe_text(version)
                    for tool, version in prepared.adapter.tool_versions(host.procs).items()
                },
            ),
            overrides=RunOverrides(**asdict(loaded.overrides)),
        )


# --- the measurement ------------------------------------------------------------------------------


_ProblemStatus = Literal["unsupported", "unavailable", "invalid", "error"]


class _Problem(NamedTuple):
    """Why a metric has no number from a sample."""

    status: _ProblemStatus
    reason: str


@dataclass(frozen=True, slots=True)
class _Taken:
    """What one sample of one case returned."""

    phase: str
    values: Mapping[str, MeasuredValue]
    error: str | None


@dataclass(frozen=True, slots=True)
class _Stop:
    """Why a run did not end well."""

    status: Literal["failed", "interrupted"]
    code: ExitCode
    error: RunError
    unexpected: BaseException | None = None


def _interrupted(phase: str, signals: SignalState) -> _Stop:
    what = f"{signals.first_signal} received" if signals.first_signal else "interrupted"
    return _Stop(
        "interrupted",
        ExitCode.INTERRUPTED,
        RunError(type="Interrupted", message=f"{what} during {phase}", hint=None),
    )


def _bug(err: BaseException) -> _Stop:
    return _Stop(
        "failed",
        ExitCode.INTERNAL_ERROR,
        RunError(
            type="InternalError",
            message=f"{type(err).__name__}: {_safe_text(err)}",
            hint=_BUG_HINT,
        ),
        unexpected=err,
    )


def _from_exception(err: BaseException) -> _Stop:
    """Why the run stopped, from what an adapter threw. Building this must never raise."""
    if isinstance(err, NetbenchError) and err.exit_code in _ADAPTER_EXIT_CODES:
        return _Stop(
            "failed",
            err.exit_code,
            RunError(
                type=type(err).__name__,
                message=_safe_text(err.message),
                hint=None if err.hint is None else _safe_text(err.hint),
            ),
        )
    return _bug(err)


def _merged(first: _Stop | None, later: _Stop) -> _Stop:
    """Keep the first message, usually the cause. The exit code follows the precedence."""
    if first is None:
        return later
    logger.warning("%s, after the run had already stopped", later.error.message)
    return replace(
        first,
        code=most_severe([first.code, later.code]),
        unexpected=first.unexpected or later.unexpected,
    )


def _sample_order(
    cases: Sequence[str], warmup: int, samples: int, order: str
) -> Iterator[tuple[int, str, str]]:
    """``(index, phase, case)`` in running order. ``index`` counts warm-up and measured samples."""
    indexes = range(warmup + samples)
    pairs = (
        ((index, case) for index in indexes for case in cases)
        if order == "round_robin"
        else ((index, case) for case in cases for index in indexes)
    )
    for index, case in pairs:
        yield index, "warmup" if index < warmup else "measure", case


def _turns(sides: int, index: int, warmup: int) -> tuple[int, ...]:
    """Which run takes sample ``index`` first: ABBA blocks (BENCHMARK_METHODOLOGY § 6).

    Warm-up and measurement each start with A B, so the measured samples form whole ABBA blocks
    whatever the number of warm-up samples.
    """
    if sides == 1:
        return (0,)
    position = index if index < warmup else index - warmup
    return (0, 1) if position % 2 == 0 else (1, 0)


def _stopped_by(name: str, cause: _Stop) -> _Stop:
    """Why a run that did nothing wrong stopped: the other run of its A/B session did."""
    if cause.status == "interrupted":
        return replace(cause, unexpected=None)
    return _Stop(
        "failed",
        cause.code,
        RunError(
            type="PartnerFailed",
            message=f"stopped because run {name} failed: {cause.error.message}",
            hint=cause.error.hint,
        ),
    )


def load_shares(samples: int, loads: int) -> list[int]:
    """Measured samples per case of each load: they differ by at most one, earlier loads first."""
    base, extra = divmod(samples, loads)
    return [base + (1 if load < extra else 0) for load in range(loads)]


def _drive(measurements: Sequence["_Measurement"]) -> None:
    """Load, sample, tear down and clean up every run, ``run.loads`` times (ADR-0011).

    One run, or the two runs of an A/B session (a block loads both), sample by sample in ABBA order.
    Each load takes its warm-up samples, then its share of the measured ones. The first failure
    stops them all: a comparison needs both, so more samples would only cost time. Nothing an
    adapter throws leaves this. The last load is cleaned up by the caller, with the rest of the run.
    """

    def stopped() -> bool:
        return any(measurement.stop is not None for measurement in measurements)

    run = measurements[0].scenario.normalized.run
    cases = list(measurements[0].taken)
    started: list[_Measurement] = []
    first_index = 0  # sample indexes count on across loads, so every sample has its own
    for load, share in enumerate(load_shares(run.samples, run.loads)):
        if load:
            _unload(started)
            started = []
            if stopped():
                break
        for measurement in measurements:
            started.append(measurement)
            measurement.attempt(partial(measurement.setup, load))
            if measurement.stop is not None:
                break
        if stopped():
            break
        for position, phase, case in _sample_order(cases, run.warmup_samples, share, run.order):
            for side in _turns(len(measurements), position, run.warmup_samples):
                measurement = measurements[side]
                index = first_index + position
                measurement.attempt(partial(measurement.sample, index, phase, case))
                if measurement.stop is not None:
                    break
            if stopped():
                break
        if stopped():
            break
        first_index += run.warmup_samples + share
    for measurement in reversed(started):  # never the teardown of a run that was not set up
        measurement.attempt_teardown()
    for measurement in measurements:
        measurement.note_interrupt()
    stops = [(AB_SIDES[n], m.stop) for n, m in enumerate(measurements) if m.stop is not None]
    if stops and len(measurements) > 1:
        name, cause = stops[0]
        for measurement in measurements:
            if measurement.stop is None:
                measurement.stop = _stopped_by(name, cause)


def _unload(started: Sequence["_Measurement"]) -> None:
    """End one load: tear down, then clean up what it registered, last set up first."""
    for measurement in reversed(started):
        measurement.attempt_teardown()
    for measurement in reversed(started):
        measurement.clean_load()


def _wanted(spec: MetricSpec, selected: Sequence[str]) -> bool:
    """The scenario selects primary metrics. Derived and informational ones always come along."""
    return spec.derived or spec.direction == "informational" or spec.name in selected


class _Measurement:
    """Setup, samples and teardown of one run. Notes why it stopped instead of raising."""

    def __init__(
        self,
        prepared: PreparedRun,
        context: RunContext,
        host: Host,
        workdir: Path,
        signals: SignalState,
    ) -> None:
        self._prepared = prepared
        self._context = context
        self._host = host
        self._workdir = workdir
        self._signals = signals
        self._phase = "setup"
        normalized = prepared.scenario.normalized
        self._specs = [
            spec
            for spec in prepared.adapter.metrics_for(prepared.scenario)
            if _wanted(spec, normalized.metrics)
        ]
        self.samples: list[Sample] = []
        self.taken: dict[str, list[_Taken]] = {packet.name: [] for packet in normalized.packets}
        self.stop: _Stop | None = None
        self._load = 0

    @property
    def scenario(self) -> LoadedScenario:
        """The scenario this run measures."""
        return self._prepared.scenario

    def attempt(self, step: Callable[[], None]) -> None:
        """Run one step. What it throws becomes ``stop``: cleanup and the result come next."""
        with run_id_context(self._context.run_id):
            try:
                step()
            except KeyboardInterrupt:
                self.stop = _merged(self.stop, _interrupted(self._phase, self._signals))
            except BaseException as err:  # also SystemExit: a resource may exist, so clean it up
                logger.debug("%s stopped the run", type(err).__name__, exc_info=True)
                self.stop = _merged(self.stop, _from_exception(err))

    def setup(self, load: int) -> None:
        """Create the run's resources for one fresh load of the program."""
        self._phase = "setup"
        self._load = load
        with self._signals.stoppable():
            self._raise_if_interrupted()
            self._prepared.adapter.setup(self.scenario, self._context)

    def clean_load(self) -> None:
        """Clean up what this load registered. A failure stops the run: a resource may remain."""
        self._phase = "cleanup between loads"
        with run_id_context(self._context.run_id):
            failed = [o for o in self._context.tracker.cleanup_load() if o.status == "failed"]
        error = cleanup_error(failed)
        if error is not None and self.stop is None:
            self.stop = _Stop(
                "failed",
                ExitCode.CLEANUP_FAILED,
                RunError(
                    type="CleanupError",
                    message=f"after load {self._load}: {error.message}",
                    hint=error.hint,
                ),
            )

    def sample(self, index: int, phase: str, case: str) -> None:
        """Take one sample of one case.

        Raises:
            BackendError: the sample failed. A failed run cannot be compared.
        """
        self._phase = _PHASE_NAMES[phase]
        started_at = format_timestamp(self._host.clock())
        with self._signals.stoppable():
            self._raise_if_interrupted()
            outcome = self._prepared.adapter.run_sample(
                self.scenario, self._context, index, phase, case
            )
        problem = self._record(index, phase, case, started_at, outcome)
        if problem is not None:
            raise BackendError(f"sample {index} of case {case} failed: {problem}")

    def attempt_teardown(self) -> None:
        """The adapter's teardown. No check first: a run that was stopped still needs it."""
        self._phase = "teardown"

        def teardown() -> None:
            with self._signals.stoppable():
                self._prepared.adapter.teardown(self._context)

        self.attempt(teardown)

    def note_interrupt(self) -> None:
        """A signal after the last adapter call raised nothing: the run still stopped for it."""
        if self._signals.interrupted and self.stop is None:
            self.stop = _interrupted(self._phase, self._signals)

    def _raise_if_interrupted(self) -> None:
        """Stop for a signal that landed before this block, where it only got counted.

        Call this inside ``stoppable``: from there on a signal raises, so none can slip between the
        check and the adapter call.
        """
        if self._signals.interrupted:
            raise KeyboardInterrupt

    def _record(
        self, index: int, phase: str, case: str, started_at: str, outcome: SampleOutcome
    ) -> str | None:
        values: dict[str, MeasuredValue] = {}
        for measured in outcome.values:
            values[measured.metric] = (
                MeasuredValue(measured.metric, None, "invalid", "the backend reported it twice")
                if measured.metric in values
                else measured
            )
        problem = self._failing_value(values)
        if not outcome.ok:
            problem = _safe_text(outcome.error or "the backend reported a failure without a reason")
        self.samples.append(
            Sample(
                index=index,
                phase=cast(Literal["warmup", "measure"], phase),
                case=case,
                load=self._load,
                started_at=started_at,
                elapsed_s=outcome.elapsed_s,
                status="error" if problem else "ok",
                error=problem,
                raw=RawOutput(
                    stdout=self._raw_path(outcome.stdout_path),
                    stderr=self._raw_path(outcome.stderr_path),
                ),
            )
        )
        self.taken[case].append(_Taken(phase, values, problem))
        return problem

    def _failing_value(self, values: Mapping[str, MeasuredValue]) -> str | None:
        for spec in self._specs:
            if spec.derive is None:
                value = _usable(values.get(spec.name), spec.unit)
                if isinstance(value, _Problem) and value.status in _RUN_FAILING_STATUSES:
                    return f"{spec.name}: {value.reason}"
        return None

    def _raw_path(self, path: Path) -> str:
        return _safe_text(Path(os.path.relpath(path, self._workdir)).as_posix())

    @property
    def specs(self) -> list[MetricSpec]:
        """The metrics this run records."""
        return self._specs


def _usable(measured: MeasuredValue | None, unit: str) -> float | str | _Problem:
    """The value of one metric in one sample, or why there is none. Never a made-up number."""
    if measured is None:
        return _Problem("error", "the backend did not report it")
    if measured.status != "available":
        reason = _safe_text(measured.reason) if measured.reason else "the backend gave no reason"
        return _Problem(measured.status, reason)
    value = measured.value
    if unit == "action":
        if not isinstance(value, str) or not value.isprintable():
            return _Problem("invalid", f"{_safe_text(value)} is not an action name")
        return value
    if isinstance(value, bool) or not isinstance(value, int | float):
        return _Problem("invalid", f"a {type(value).__name__} is not a number")
    try:
        number = float(value)
    except OverflowError:
        return _Problem("invalid", "the number is too large")
    if not math.isfinite(number):
        return _Problem("invalid", f"{number} is not a finite number")
    return number


def _sample_value(spec: MetricSpec, sample: _Taken) -> float | str | _Problem:
    """A metric's value in one sample. A failed sample gives no numbers, whatever it returned."""
    source = spec.derive_from if spec.derive is not None and spec.derive_from else spec.name
    if source not in sample.values and sample.error:
        return _Problem("error", sample.error)
    if spec.derive is None or spec.derive_from is None:
        value = _usable(sample.values.get(spec.name), spec.unit)
    else:
        base = _usable(sample.values.get(spec.derive_from), "")
        if isinstance(base, _Problem):
            return base
        if sample.error:
            return _Problem("error", sample.error)
        try:
            value = spec.derive(cast(float, base))
        except ArithmeticError as err:
            return _Problem("invalid", f"cannot be computed from {base}: {err}")
        if not math.isfinite(value):
            return _Problem("invalid", f"{value} is not a finite number")
    if not isinstance(value, _Problem) and sample.error:
        return _Problem("error", sample.error)
    return value


def _no_numbers(spec: MetricSpec, problem: _Problem) -> Metric:
    return _metric_of(spec, problem.status, problem.reason, [], [], None)


def _metric_of(
    spec: MetricSpec,
    status: Literal["available", "unsupported", "unavailable", "invalid", "error"],
    reason: str | None,
    warmup: list[float | str],
    values: list[float | str],
    summary: MetricSummary | None,
) -> Metric:
    return Metric(
        name=spec.name,
        unit=spec.unit,
        direction=spec.direction.value,
        derived=spec.derived,
        method=spec.method,
        resolution=spec.resolution,
        status=status,
        reason=reason,
        warmup_values=warmup,
        values=values,
        summary=summary,
    )


def _metric(spec: MetricSpec, taken: Sequence[_Taken], no_samples: str) -> Metric:
    warmup: list[float | str] = []
    values: list[float | str] = []
    for sample in taken:
        value = _sample_value(spec, sample)
        if isinstance(value, _Problem):
            return _no_numbers(spec, value)
        (warmup if sample.phase == "warmup" else values).append(value)
    if not values:
        return _no_numbers(spec, _Problem("unavailable", no_samples))
    summary = None
    if not isinstance(values[0], str):
        summary = MetricSummary(**asdict(summarize(cast(list[float], values))))
    return _metric_of(spec, "available", None, warmup, values, summary)


def _action_check(
    packet: NormalizedPacket,
    taken: Sequence[_Taken],
    action: MetricSpec | None,
    *,
    finished: bool,
) -> CaseCheck:
    """``expect_action`` over warm-up and measured samples (BENCHMARK_METHODOLOGY § 3)."""
    observed: list[str] = []
    incomplete = action is None or not taken
    if action is not None:
        for sample in taken:
            value = _usable(sample.values.get(action.name), action.unit)
            if isinstance(value, _Problem):
                incomplete = True
            elif value not in observed:
                observed.append(cast(str, value))
    expected = packet.expect_action
    status: Literal["pass", "fail", "skip"]
    if expected is None:
        status = "skip"
    elif any(value != expected for value in observed):
        status = "fail"
    elif incomplete:
        # On a finished run, an expectation that could not be checked must not pass silently.
        status = "fail" if finished else "skip"
    else:
        status = "pass"
    return CaseCheck(id="expect_action", expected=expected, observed=observed, status=status)


def _cases_and_warnings(
    prepared: PreparedRun, measurement: _Measurement
) -> tuple[list[Case], list[ResultWarning]]:
    loaded = prepared.scenario
    specs = measurement.specs
    action = next((spec for spec in specs if spec.unit == "action"), None)
    stop = measurement.stop
    no_samples = f"no measured sample: {stop.error.message}" if stop else "no measured sample"
    cases = []
    warnings = []
    for packet in loaded.normalized.packets:
        taken = measurement.taken[packet.name]
        metrics = [_metric(spec, taken, no_samples) for spec in specs]
        for spec, metric in zip(specs, metrics, strict=True):
            # An informational metric never gates, so its spread is nobody's problem: 0 drops per
            # second is what a healthy lab run shows.
            if metric.summary is not None and spec.direction != "informational":
                summary = summarize(cast(list[float], metric.values))
                warnings += [
                    ResultWarning(
                        code=warning.code,
                        message=f"case {packet.name}, metric {spec.name}: {warning.message}",
                    )
                    for warning in summary_warnings(summary)
                ]
        cases.append(
            Case(
                name=packet.name,
                packet_sha256=packet.sha256,
                packet_size=len(loaded.packet_bytes[packet.name]),
                checks=[_action_check(packet, taken, action, finished=stop is None)],
                metrics=metrics,
            )
        )
    return cases, warnings


def _backend_failure(message: str, hint: str | None = None) -> _Stop:
    return _Stop(
        "failed",
        ExitCode.BACKEND_FAILURE,
        RunError(type="BackendError", message=message, hint=hint),
    )


def _failure_in(cases: Sequence[Case], selected: Sequence[str]) -> _Stop | None:
    """A finished run can still have failed: a wrong action, a bad metric, or no numbers at all."""
    for case in cases:
        for check in case.checks:
            if check.status == "fail":
                seen = ", ".join(check.observed) or "nothing"
                if check.observed == [check.expected]:
                    seen += " in only some samples"
                return _backend_failure(
                    f"functional check failed: {case.name} expected {check.expected}, "
                    f"observed {seen}",
                    "the program's action changed; numbers from this run are not compared",
                )
    for case in cases:
        for metric in case.metrics:
            if metric.status in _RUN_FAILING_STATUSES:
                return _backend_failure(f"case {case.name}, metric {metric.name}: {metric.reason}")
        primary = [metric for metric in case.metrics if metric.name in selected]
        if primary and all(metric.status != "available" for metric in primary):
            reasons = "; ".join(f"{metric.name}: {metric.reason}" for metric in primary)
            return _backend_failure(f"case {case.name} measured nothing: {reasons}")
    return None


def _finish(
    prepared: PreparedRun,
    options: RunOptions,
    host: Host,
    path: Path,
    identity: _Identity,
    measurement: _Measurement,
    environment: Environment,
    started_at: str,
    outcomes: Sequence[CleanupOutcome],
    tracker: ResourceTracker,
    signals: SignalState,
) -> RunOutcome:
    stop = measurement.stop
    warnings: list[ResultWarning] = [
        *prepared.warnings,
        *(
            ResultWarning(code="scenario", message=_safe_text(text))
            for text in prepared.scenario.warnings
        ),
    ]
    cases: list[Case] = []
    try:
        cases, summary_notes = _cases_and_warnings(prepared, measurement)
        warnings += summary_notes
    except Exception as err:
        logger.debug("building the cases failed", exc_info=True)
        stop = _merged(stop, _bug(err))
    stop = stop or _failure_in(cases, prepared.scenario.normalized.metrics)
    # One reading of the signals decides both the status and the exit code, so they always agree.
    seen = SignalState(count=signals.count, first_signal=signals.first_signal)
    if stop is None and seen.interrupted:
        stop = _interrupted("cleanup", seen)
    try:
        warnings += volatile_changes(environment)
    except Exception as err:
        logger.debug("comparing the snapshots failed", exc_info=True)
        stop = _merged(stop, _bug(err))

    def assembled(stop: _Stop | None, exit_code: ExitCode, *, complete: bool) -> Result:
        return Result(
            tool=ToolInfo(version=__version__),
            run=RunInfo(
                id=prepared.run_id,
                started_at=started_at,
                finished_at=format_timestamp(host.clock()),
                status=stop.status if stop else "success",
                exit_code=int(exit_code),
                error=stop.error if stop else None,
                overrides=identity.overrides,
                argv_redacted=redact_argv(options.argv) if complete else [],
            ),
            labels=dict(options.labels) if complete else {},
            scenario=identity.scenario,
            program=identity.program,
            backend=identity.backend,
            environment=environment,
            cases=cases if complete else [],
            samples=measurement.samples if complete else [],
            warnings=warnings if complete else [],
            cleanup=_cleanup_report(outcomes),
        )

    exit_code = final_exit_code(stop.code if stop else ExitCode.OK, seen, tracker)
    try:
        result = assembled(stop, exit_code, complete=True)
        result.to_json()  # find out now: FR-RUN-010 wants a file, even if it holds less
    except Exception as err:
        logger.debug("building the result failed", exc_info=True)
        stop = _merged(stop, _bug(err))
        exit_code = final_exit_code(stop.code, seen, tracker)
        result = assembled(stop, exit_code, complete=False)
    saved: Path | None = path
    save_error = None
    try:
        save_document(result, path)
    except HostEnvironmentError as err:
        logger.debug("the result was not saved: %s", err.message)  # the caller shows save_error
        saved = None
        save_error = err
        exit_code = most_severe([exit_code, err.exit_code])
    return RunOutcome(
        result=result,
        result_path=saved,
        exit_code=exit_code,
        cleanup_error=cleanup_error(outcomes),
        save_error=save_error,
        unexpected=stop.unexpected if stop else None,
    )


def _cleanup_report(outcomes: Sequence[CleanupOutcome]) -> CleanupReport:
    resources = [
        ResourceOutcome(
            kind=outcome.kind,
            id=_safe_text(outcome.id),
            status=outcome.status,
            error=None if outcome.error is None else _safe_text(outcome.error),
            manual_hint=None if outcome.manual_hint is None else _safe_text(outcome.manual_hint),
        )
        for outcome in outcomes
    ]
    status: Literal["ok", "failed", "not_needed"] = "not_needed"
    if resources:
        status = "failed" if any(r.status == "failed" for r in resources) else "ok"
    return CleanupReport(status=status, resources=resources)
