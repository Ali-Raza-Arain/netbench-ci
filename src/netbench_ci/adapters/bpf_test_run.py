"""``bpf_test_run``: per-packet cost of an XDP program via ``BPF_PROG_TEST_RUN`` (ADAPTER_SPEC § 3).

Load the object into a pin dir under bpffs, then run ``bpftool -j prog run`` on each packet. The
program is never attached to an interface. What bpftool prints was captured from a real kernel
(``tests/fixtures/tool-output/bpftool/7.4.0/``), and the parsers here are written against that.
"""

import dataclasses
import json
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from netbench_ci import bpfobject, doctor, toolversions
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
    ValueStatus,
)
from netbench_ci.errors import BackendError, HostEnvironmentError
from netbench_ci.issues import short_and_printable
from netbench_ci.procs import ProcessRunner, ProcResult
from netbench_ci.resources import CleanupStatus, Resource, run_prefix

if TYPE_CHECKING:
    from netbench_ci.results.models import CheckResult
    from netbench_ci.scenario import LoadedScenario

NAME = "bpf_test_run"
BPFFS = "/sys/fs/bpf"
LOAD_TIMEOUT_SECONDS = 60.0
XDP_ACTIONS = ("XDP_ABORTED", "XDP_DROP", "XDP_PASS", "XDP_TX", "XDP_REDIRECT")
"""The action names, by ``retval``."""

_COST = "prog_ns_per_packet"
_ACTION = "xdp_action"
_PIN_STATE = "bpf_test_run.pin"
_DIR_STATE = "bpf_test_run.pin_dir"
_FOREIGN = "already there"
_MAX_REASON = 300
_MAX_SUMMARY = 600
_END_OF_LOG = "-- END PROG LOAD LOG --"


# --- parsing: pure, and tested against captured output -----------------------------------------


@dataclass(frozen=True, slots=True)
class ProgRun:
    """What a successful ``bpftool -j prog run`` printed."""

    retval: Any  # Any: as printed. Checked by the caller, which reports each metric on its own
    duration: Any


@dataclass(frozen=True, slots=True)
class ProgRunError:
    """What a failed ``bpftool -j prog run`` printed: its reason."""

    message: str


class UnreadableOutputError(ValueError):
    """The output is neither of the shapes bpftool prints."""


def parse_prog_run_json(text: str) -> ProgRun | ProgRunError:
    """Read ``bpftool -j prog run`` output: ``{"retval": 2, "duration": 35}`` or ``{"error": ...}``.

    Keys that a later version may add are ignored.

    Raises:
        UnreadableOutputError: neither shape. The message says what was wrong.
    """
    try:
        document = json.loads(text)
    except (ValueError, RecursionError) as err:  # ValueError: also a number with too many digits
        raise UnreadableOutputError("it is not JSON") from err
    if not isinstance(document, dict):
        raise UnreadableOutputError(f"it is a JSON {type(document).__name__}, not an object")
    if "error" in document:
        if not isinstance(document["error"], str):
            raise UnreadableOutputError("its error is not text")
        return ProgRunError(document["error"])
    if "retval" not in document and "duration" not in document:
        raise UnreadableOutputError("it has neither retval nor duration")
    return ProgRun(document.get("retval"), document.get("duration"))


def loader_error_summary(stderr: str) -> str:
    """The lines of a failed ``bpftool prog loadall`` that say why, from what can be hundreds.

    The verifier's verdict, the most specific ``libbpf`` line and bpftool's ``Error:`` line.
    """
    lines = [line.strip() for line in stderr.splitlines() if line.strip()]
    if not lines:
        return "no output"
    parts = []
    if _END_OF_LOG in lines:
        log = lines[: lines.index(_END_OF_LOG)]
        verdicts = [i for i, line in enumerate(log) if line.startswith("processed ")]
        if verdicts and verdicts[-1] > 0:
            parts.append(log[verdicts[-1] - 1])
    specific = [
        line
        for line in lines
        if line.startswith("libbpf:") and not line.startswith("libbpf: failed to load object")
    ]
    if specific:
        parts.append(specific[-1])
    errors = [line for line in lines if line.startswith("Error:")]
    parts.append(errors[-1] if errors else lines[-1])
    return "; ".join(dict.fromkeys(parts))


# --- the adapter -------------------------------------------------------------------------------


def _pin_dir(run_id: str) -> str:
    """Where this run pins its program. Always under bpffs: elsewhere bpftool mounts one (T11)."""
    return f"{BPFFS}/{run_prefix(run_id)}"


def _below(root: Path, path: str) -> Path:
    return root / path.lstrip("/")


def _short(text: str) -> str:
    return short_and_printable(text.strip(), _MAX_REASON)


class BpfTestRunAdapter(Adapter):
    """Runs ``bpftool prog run`` on a loaded XDP program; never attaches to an interface."""

    info = AdapterInfo(
        name=NAME,
        adapter_version="1",
        metrics=(
            MetricSpec(
                _COST,
                "ns",
                Direction.LOWER_IS_BETTER,
                derived=False,
                method="bpf_prog_test_run duration (kernel average over repeat), via bpftool "
                "prog run",
                resolution=1.0,  # the kernel reports the average in whole nanoseconds
            ),
            MetricSpec(
                "prog_mpps_single_core",
                "Mpps",
                Direction.HIGHER_IS_BETTER,
                derived=True,
                method="1000 / prog_ns_per_packet per sample",
                derive_from=_COST,
                derive=lambda ns: 1000 / ns,
            ),
            MetricSpec(
                _ACTION,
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
        output = toolversions.probe(procs, ["bpftool", "-j", "version"])
        parsed = toolversions.parse_bpftool_version(output) if output is not None else None
        bpftool, libbpf = parsed if parsed else (None, None)
        return {"bpftool": bpftool, "libbpf": libbpf}

    @staticmethod
    def _program(scenario: "LoadedScenario") -> tuple[str, Path]:
        program = scenario.normalized.program
        if program is None or scenario.object_path is None:  # the scenario loader requires both
            raise ValueError("a bpf_test_run scenario has a program")
        return program.name, scenario.object_path

    def plan(self, scenario: "LoadedScenario", run_id: str) -> RunPlan:
        """Every command, with ``<pkt>`` for the packet files. Changes nothing."""
        name, object_path = self._program(scenario)
        run = scenario.normalized.run
        pin_dir = _pin_dir(run_id)
        # Each load is fresh, so it warms up again (ADR-0011).
        samples = (run.warmup_samples * run.loads + run.samples) * len(scenario.normalized.packets)
        return RunPlan(
            actions=(
                PlannedAction("create", "packet files in the run directory"),
                PlannedAction(
                    "create",
                    f"bpffs dir {pin_dir} (mode 0700), once per load",
                    changes_host=True,
                    times=run.loads,
                ),
                PlannedAction(
                    "exec",
                    "load the program",
                    argv=("bpftool", "prog", "loadall", str(object_path), pin_dir, "type", "xdp"),
                    changes_host=True,
                    times=run.loads,
                ),
                PlannedAction(
                    "exec",
                    "run one sample",
                    argv=(
                        *("bpftool", "-j", "prog", "run", "pinned", f"{pin_dir}/{name}"),
                        *("data_in", "<pkt>", "repeat", str(run.repeat)),
                    ),
                    times=samples,
                ),
                PlannedAction(
                    "cleanup",
                    f"remove {pin_dir} and the pins in it, after each load",
                    changes_host=True,
                    times=run.loads,
                ),
            ),
            required_capabilities=self.info.required_capabilities,
        )

    def setup(self, scenario: "LoadedScenario", ctx: RunContext) -> None:
        """Write the packets, make the pin dir, load the program and find its pin.

        Raises:
            HostEnvironmentError: exit 3: a file or the pin dir cannot be made or read.
            BackendError: exit 4: the program does not load, or its pin is not there.
        """
        name, object_path = self._program(scenario)
        self._write_packets(scenario, ctx)
        pin_dir = _pin_dir(ctx.run_id)
        self._make_pin_dir(pin_dir, ctx)
        argv = ("bpftool", "prog", "loadall", str(object_path), pin_dir, "type", "xdp")
        done = ctx.procs.run(argv, timeout=LOAD_TIMEOUT_SECONDS)
        saved = ctx.run_dir / "prog-loadall"
        self._save(saved, done)
        if done.timed_out:
            raise BackendError(f"bpftool prog loadall timed out after {LOAD_TIMEOUT_SECONDS:g} s")
        if done.returncode != 0:
            raise BackendError(
                short_and_printable(
                    f"bpftool prog loadall failed (exit {done.returncode}): "
                    f"{loader_error_summary(done.stderr)}",
                    _MAX_SUMMARY,
                ),
                hint=f"the whole output is in {saved.with_suffix('.stderr')}",
            )
        try:
            pins = sorted(entry.name for entry in _below(ctx.fs_root, pin_dir).iterdir())
        except OSError as err:
            raise HostEnvironmentError(
                f"cannot read {pin_dir} after loading: {err.strerror or err}"
            ) from err
        pin = name
        if name not in pins:  # bpftool 5.15 pins by section, with / as _
            pin = (bpfobject.only_program_section(object_path, name) or name).replace("/", "_")
        if pin not in pins:
            raise BackendError(
                short_and_printable(
                    f"no program {name} in {object_path.name}; found: {', '.join(pins) or 'none'}",
                    _MAX_SUMMARY,
                ),
                hint="program.name must be the name of the function in the object",
            )
        ctx.state[_PIN_STATE] = f"{pin_dir}/{pin}"

    @staticmethod
    def _write_packets(scenario: "LoadedScenario", ctx: RunContext) -> None:
        folder = ctx.run_dir / "packets"
        try:
            folder.mkdir(exist_ok=True)
            (ctx.run_dir / "samples").mkdir(exist_ok=True)
            for packet, data in scenario.packet_bytes.items():
                (folder / f"{packet}.bin").write_bytes(data)
        except OSError as err:
            raise HostEnvironmentError(
                f"cannot write the packets to {folder}: {err.strerror or err}"
            ) from err

    @staticmethod
    def _make_pin_dir(pin_dir: str, ctx: RunContext) -> None:
        """Register first, then create (FR-SAFE-004): a signal may come right after ``mkdir``."""
        path = _below(ctx.fs_root, pin_dir)

        def remove() -> CleanupStatus:
            if ctx.state.get(_DIR_STATE) == _FOREIGN:
                return "already_gone"  # this run's dir never appeared; that one is not ours
            try:
                shutil.rmtree(path)  # it does not follow links
            except FileNotFoundError:
                return "already_gone"
            return "removed"

        ctx.tracker.register(
            Resource("bpffs_pin_dir", pin_dir, remove, manual_hint=f"sudo rm -rf {pin_dir}")
        )
        try:
            path.mkdir(mode=0o700)
        except FileExistsError as err:
            ctx.state[_DIR_STATE] = _FOREIGN
            raise HostEnvironmentError(
                f"{pin_dir} already exists, and this run did not make it",
                hint="a crashed run may have left it: netbench cleanup --stale",
            ) from err
        except PermissionError as err:
            raise HostEnvironmentError(
                f"cannot create {pin_dir}: {err.strerror or err}",
                hint="bpffs is usually writable by root only: sudo netbench run …",
            ) from err
        except FileNotFoundError as err:
            raise HostEnvironmentError(
                f"cannot create {pin_dir}: {err.strerror or err}",
                hint="bpffs must be mounted at /sys/fs/bpf: sudo mount -t bpf bpf /sys/fs/bpf",
            ) from err
        except OSError as err:
            raise HostEnvironmentError(f"cannot create {pin_dir}: {err.strerror or err}") from err

    @staticmethod
    def _save(stem: Path, done: ProcResult) -> None:
        try:
            stem.with_suffix(".stdout").write_text(done.stdout, encoding="utf-8")
            stem.with_suffix(".stderr").write_text(done.stderr, encoding="utf-8")
        except OSError as err:
            raise HostEnvironmentError(f"cannot write {stem}: {err.strerror or err}") from err

    def run_sample(
        self, scenario: "LoadedScenario", ctx: RunContext, index: int, phase: str, case: str
    ) -> SampleOutcome:
        """Run the packet of ``case`` through the program once, ``run.repeat`` times in the kernel.

        An expected failure is ``ok=False`` with both metrics ``error``; output that cannot be
        read is ``invalid``. Never a made-up number (FR-EXT-004).
        """
        run = scenario.normalized.run
        packet = ctx.run_dir / "packets" / f"{case}.bin"
        pin = str(ctx.state[_PIN_STATE])
        argv = (
            *("bpftool", "-j", "prog", "run", "pinned", pin),
            *("data_in", str(packet), "repeat", str(run.repeat)),
        )
        done = ctx.procs.run(argv, timeout=run.sample_timeout_s)
        stem = ctx.run_dir / "samples" / f"{index:04d}-{phase}-{case}"
        self._save(stem, done)
        stdout, stderr = stem.with_suffix(".stdout"), stem.with_suffix(".stderr")

        def failed(reason: str) -> SampleOutcome:
            values = tuple(MeasuredValue(name, None, "error", reason) for name in (_COST, _ACTION))
            return SampleOutcome(
                case, values, stdout, stderr, done.elapsed_s, ok=False, error=reason
            )

        if done.timed_out:
            return failed(f"bpftool prog run timed out after {run.sample_timeout_s:g} s")
        try:
            parsed = parse_prog_run_json(done.stdout)
        except UnreadableOutputError as err:
            if done.returncode != 0:
                return failed(self._exit_reason(done))
            reason = _short(f"unreadable bpftool output: {err}: {done.stdout or 'nothing'}")
            values = tuple(
                MeasuredValue(name, None, "invalid", reason) for name in (_COST, _ACTION)
            )
            return SampleOutcome(case, values, stdout, stderr, done.elapsed_s, ok=True)
        if isinstance(parsed, ProgRunError):
            return failed(_short(f"bpftool prog run failed: {parsed.message}"))
        if done.returncode != 0:
            return failed(self._exit_reason(done))
        values = (_cost_of(parsed.duration), _action_of(parsed.retval))
        return SampleOutcome(case, values, stdout, stderr, done.elapsed_s, ok=True)

    @staticmethod
    def _exit_reason(done: ProcResult) -> str:
        lines = [line for line in done.stderr.splitlines() if line.strip()]
        detail = lines[-1] if lines else f"exit code {done.returncode}"
        return _short(f"bpftool prog run failed (exit code {done.returncode}): {detail}")


def _is_whole(value: Any) -> bool:  # Any: a JSON value
    return isinstance(value, int) and not isinstance(value, bool)


def _cost_of(duration: Any) -> MeasuredValue:  # Any: a JSON value
    if _is_whole(duration) and duration > 0:
        return MeasuredValue(_COST, float(duration), "available")
    return _invalid(_COST, f"duration {duration!r} is not a positive whole number of ns")


def _action_of(retval: Any) -> MeasuredValue:  # Any: a JSON value
    if _is_whole(retval) and 0 <= retval < len(XDP_ACTIONS):
        return MeasuredValue(_ACTION, XDP_ACTIONS[retval], "available")
    return _invalid(_ACTION, f"retval {retval!r} is not an XDP action")


def _invalid(metric: str, reason: str) -> MeasuredValue:
    status: ValueStatus = "invalid"
    return MeasuredValue(metric, None, status, _short(reason))
