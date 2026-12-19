"""Scenario files (SCENARIO_SPEC, ``schema_version: 1``): load, validate, normalize and hash.

Everything here is read-only. A scenario is fully validated before anything else happens
(FR-CFG-002), and every problem is reported at once with its field path (FR-CFG-003):

1. The file is read (at most 1 MiB) and parsed with a safe YAML loader that also rejects
   duplicate keys (FR-CFG-008).
2. CLI overrides are applied to ``run`` (FR-CFG-009).
3. Two passes run, and both always run: the Pydantic models check structure, types, ranges and
   unknown keys (FR-CFG-004); semantic checks look at backends, metrics, threshold keys,
   packets and referenced files (FR-CFG-005).
4. A valid scenario is normalized (defaults filled, packet bytes built, sha256 of every packet
   and of the program object) and hashed (FR-CFG-007, RESULT_SCHEMA § Hashes).

``builtin:<name>`` names a scenario shipped in the package (SCENARIO_SPEC § 6): ``resolve_builtin``
finds its file, which then loads like any other.

This module imports only ``packets``, ``issues`` and ``errors`` from NetBench. Backend metric
lists are passed in, so it never imports ``adapters`` (ARCHITECTURE § 6).
"""

import hashlib
import json
import re
import sys
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field, replace
from importlib import resources
from pathlib import Path
from typing import Annotated, Any, Literal, Protocol

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SerializerFunctionWrapHandler,
    ValidationError,
    model_serializer,
)

from netbench_ci import packets
from netbench_ci.errors import HostEnvironmentError
from netbench_ci.issues import DocumentError, Issue, dedupe_sorted, issue_from_pydantic, shown

MAX_FILE_BYTES = 1024 * 1024
SCHEMA_VERSION = 1
ELF_MAGIC = b"\x7fELF"
LAB_BACKEND = "lab_veth"
REQUIRED_SECTIONS = {
    "bpf_test_run": ("program", "packets"),
    LAB_BACKEND: ("program", "lab", "traffic"),
}
"""Sections a backend needs (SCENARIO_SPEC § 2: "backend-dependent")."""
UNUSED_SECTIONS = {"bpf_test_run": ("lab", "traffic"), LAB_BACKEND: ("packets",)}
"""Sections a backend would ignore: refused, so nobody believes they did something."""
PROG_RUN_METRIC = "prog_run_ns_per_packet"
"""Selecting it turns BPF run-time stats on (``--allow-sysctl``)."""
LAB_CASE = "default"
"""The one case of a lab run (RESULT_SCHEMA § 4)."""
LAB_PACKET_FIELDS = ("src_port", "dst_port")
"""``traffic.packet.fields`` pktgen can set. The addresses belong to the lab's own veths."""
LAB_MIN_SIZE = 60  # the shortest Ethernet frame; pktgen also needs 16 bytes of payload
TIMEOUT_MARGIN_S = 5.0
DEFAULT_LOADS = 5
"""``run.loads`` when neither the scenario nor ``--loads`` sets it, capped at ``run.samples``."""

Template = Literal["ipv4_udp", "ipv6_udp", "ipv4_tcp", "ipv6_tcp"]
XdpAction = Literal["XDP_ABORTED", "XDP_DROP", "XDP_PASS", "XDP_TX", "XDP_REDIRECT"]


class MetricLike(Protocol):
    """What the loader needs to know about a backend metric (``adapters.base.MetricSpec``)."""

    @property
    def name(self) -> str: ...  # noqa: D102
    @property
    def derived(self) -> bool: ...  # noqa: D102
    @property
    def direction(self) -> str: ...  # noqa: D102
    @property
    def gates_at(self) -> str | None: ...  # noqa: D102
    @property
    def on_request(self) -> bool: ...  # noqa: D102


class BackendLike(Protocol):
    """What the loader needs to know about a backend (``adapters.base.AdapterInfo``)."""

    @property
    def metrics(self) -> Sequence[MetricLike]: ...  # noqa: D102


# --- models -------------------------------------------------------------------------------------


class _Strict(BaseModel):
    # strict: "10" is not an int and true is not a number; an int is accepted for a float.
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class Program(_Strict):
    """``program``: the BPF object and the program inside it."""

    object: str = Field(min_length=1)
    name: str = Field(pattern=r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
    type: Literal["xdp"] = "xdp"


class Packet(_Strict):
    """``packets[]``: exactly one of ``template`` or ``file`` (checked semantically)."""

    name: str = Field(pattern=r"^[a-z0-9][a-z0-9._-]{0,31}$")
    template: Template | None = None
    size: int | None = None  # bounds depend on the template: packets.validate
    fields: dict[str, Any] = Field(default_factory=dict)  # Any: values checked by packets.validate
    file: str | None = None
    expect_action: XdpAction | None = None


class Run(_Strict):
    """``run``: how samples are taken."""

    warmup_samples: int = Field(3, ge=0, le=100)
    samples: int = Field(10, ge=1, le=1000)
    loads: int = Field(DEFAULT_LOADS, ge=1, le=100)
    repeat: int = Field(1_000_000, ge=1, le=4_294_967_295)
    sample_timeout_s: float = Field(30.0, ge=1, le=3600)
    cpu: int | None = Field(None, ge=0)
    order: Literal["round_robin", "sequential"] = "round_robin"


Cpu = Annotated[int, Field(ge=0, le=8191)]


class Threshold(_Strict):
    """One entry of ``thresholds``."""

    regression_pct: float = Field(5.0, gt=0)
    regression_abs: float = Field(0.0, ge=0)
    improvement_pct: float | None = Field(None, gt=0)


class Noise(_Strict):
    """``noise``: when a comparison is inconclusive."""

    max_cv_pct: float = Field(5.0, gt=0)
    min_samples: int = Field(5, ge=2)


class Safety(_Strict):
    """``safety``."""

    allow_live_interface: bool = False


class Lab(_Strict):
    """``lab``: where the generator and the DUT run (SCENARIO_SPEC § 5, ADR-0013)."""

    topology: Literal["veth_pair"] = "veth_pair"
    xdp_mode: Literal["native"] = "native"
    dut_cpus: list[Cpu] = Field(min_length=1, max_length=64)
    generator_cpus: list[Cpu] = Field(min_length=1, max_length=1)
    duration_s: float = Field(10.0, ge=1, le=600)


class TrafficPacket(_Strict):
    """``traffic.packet``: the one packet pktgen repeats."""

    template: Literal["ipv4_udp"] = "ipv4_udp"
    size: int = Field(packets.MIN_DEFAULT_SIZE, ge=LAB_MIN_SIZE, le=packets.MAX_FRAME)
    fields: dict[str, Any] = Field(default_factory=dict)  # Any: values checked by packets.validate


class Traffic(_Strict):
    """``traffic``: what the generator sends. ``rate_pps`` null means as fast as it can."""

    generator: Literal["pktgen"] = "pktgen"
    packet: TrafficPacket = Field(default_factory=TrafficPacket)
    rate_pps: int | None = Field(None, ge=1_000, le=10_000_000)


class Scenario(_Strict):
    """A scenario file as written (SCENARIO_SPEC § 2)."""

    schema_version: int
    name: str = Field(pattern=r"^[a-z0-9][a-z0-9._-]{0,63}$")
    description: str = Field("", max_length=500)
    backend: str
    program: Program | None = None
    packets: list[Packet] | None = Field(None, min_length=1, max_length=16)
    lab: Lab | None = None
    traffic: Traffic | None = None
    run: Run = Field(default_factory=Run)
    metrics: list[str] | None = Field(None, min_length=1)
    thresholds: dict[str, Threshold] | None = None
    noise: Noise = Field(default_factory=Noise)
    safety: Safety = Field(default_factory=Safety)


class NormalizedProgram(Program):
    """``program`` with the sha256 of the object file."""

    object_sha256: str


class NormalizedPacket(Packet):
    """A packet with every default filled and the sha256 of its bytes."""

    sha256: str


class NormalizedScenario(_Strict):
    """The scenario with defaults filled and hashes of its inputs (stored in the result)."""

    schema_version: int
    name: str
    description: str
    backend: str
    program: NormalizedProgram | None
    packets: list[NormalizedPacket]
    lab: Lab | None = None
    traffic: Traffic | None = None
    run: Run
    metrics: list[str]
    thresholds: dict[str, Threshold]
    noise: Noise
    safety: Safety

    @model_serializer(mode="wrap")
    def _only_what_the_backend_uses(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        """No lab keys in a micro scenario, so its hashes stay what 0.2 wrote into baselines.

        A lab scenario has no ``run.repeat``: pktgen sends for ``lab.duration_s``.
        """
        document: dict[str, Any] = handler(self)
        if self.lab is None:
            del document["lab"], document["traffic"]
        else:
            del document["run"]["repeat"]
        return document


# --- results and errors -------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Overrides:
    """CLI overrides of ``run``: --samples, --loads, --warmup, --repeat and --cpu."""

    samples: int | None = None
    loads: int | None = None
    warmup_samples: int | None = None
    repeat: int | None = None
    cpu: int | None = None


class ScenarioError(DocumentError):
    """The scenario is invalid. The message lists every issue (CLI_SPEC § 3.2 layout)."""


@dataclass(frozen=True)
class LoadedScenario:
    """A validated, normalized scenario, ready to plan and run."""

    source: str
    path: Path
    normalized: NormalizedScenario
    object_path: Path | None
    packet_bytes: dict[str, bytes]
    config_sha256: str
    comparability_sha256: str
    overrides: Overrides = field(default_factory=Overrides)
    warnings: tuple[str, ...] = ()
    builtin_root: Path | None = None
    """The ``_builtin`` directory of a built-in scenario: recorded paths are relative to it."""


# --- built-in scenarios (SCENARIO_SPEC § 6) -----------------------------------------------------

BUILTIN_PREFIX = "builtin:"
BUILTIN_NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
"""Checked with ``fullmatch`` before any path is built from the name."""
_BUILTIN_NAME_RULE = (
    "lowercase letters, digits and '-', starting with a letter or digit, at most 64"
)


@dataclass(frozen=True, slots=True)
class BuiltinScenario:
    """A built-in scenario file and the ``_builtin`` directory it belongs to."""

    path: Path
    root: Path


def is_builtin(argument: str) -> bool:
    """Whether a ``SCENARIO`` argument names a built-in scenario (``builtin:<name>``)."""
    return argument.startswith(BUILTIN_PREFIX)


def packaged_builtin_root() -> Path | None:
    """Where the built-in data is: see ``builtin_root_for``. None if the package is not on disk."""
    package = resources.files("netbench_ci")
    return builtin_root_for(package) if isinstance(package, Path) else None


def builtin_root_for(package: Path) -> Path:
    """The ``_builtin`` directory of the package at ``package``, as a wheel installs it.

    A package that runs from a source checkout (``src/netbench_ci`` next to ``pyproject.toml`` and
    ``scenarios/``, as an editable install does) has no ``_builtin``. The checkout's root has the
    same layout, so it is used instead, always current (SCENARIO_SPEC § 6).
    """
    packaged = package / "_builtin"
    if _is_dir(packaged):
        return packaged
    checkout = package.parent.parent
    if (
        package.parent.name == "src"
        and _is_file(checkout / "pyproject.toml")
        and _is_dir(checkout / "scenarios")
    ):
        return checkout
    return packaged


def builtin_names(root: Path) -> list[str]:
    """The built-in scenarios in ``root``: ``scenarios/<name>.yaml`` files with a valid name."""
    try:
        return sorted(
            entry.stem
            for entry in (root / "scenarios").iterdir()
            if entry.suffix == ".yaml" and BUILTIN_NAME.fullmatch(entry.stem) and entry.is_file()
        )
    except OSError:  # missing, or no permission to look: nothing usable
        return []


def _is_file(path: Path) -> bool:
    try:
        return path.is_file()
    except OSError:
        return False


def _is_dir(path: Path) -> bool:
    try:
        return path.is_dir()
    except OSError:  # for example no permission to look: the data cannot be used either
        return False


def resolve_builtin(
    argument: str, *, root: Path | None = None, byteorder: str | None = None
) -> BuiltinScenario:
    """Find the file of ``builtin:<name>`` (SCENARIO_SPEC § 6). Reads only a directory listing.

    The checks run in this order: the name's pattern, the data directory, the byte order, and
    whether the name is one of the files.

    Args:
        argument: ``builtin:<name>`` as given on the command line.
        root: The ``_builtin`` directory (default: the one in the installed package).
        byteorder: The host's byte order (default: ``sys.byteorder``).

    Raises:
        ScenarioError: exit 2: the name is malformed or unknown. The hint lists the available names.
        HostEnvironmentError: exit 3: this install has no built-in data, or the host is big-endian
            (the packaged objects are little-endian, ADR-0008).
    """
    name = argument.removeprefix(BUILTIN_PREFIX)
    if root is None:
        root = packaged_builtin_root()
    installed = root is not None and _is_dir(root / "scenarios")
    names = builtin_names(root) if root is not None else []
    if not BUILTIN_NAME.fullmatch(name):
        available = f"; available: {', '.join(names)}" if names else ""
        raise ScenarioError(
            argument,
            [
                Issue(
                    "",
                    f"{shown(name)} is not a valid built-in scenario name",
                    f"names use {_BUILTIN_NAME_RULE}{available}",
                )
            ],
        )
    if root is None or not installed:
        raise HostEnvironmentError(
            "built-in scenarios are not installed: this NetBench has no packaged scenario data",
            hint=f"in a source checkout, run make -C bpf and use scenarios/{name}.yaml",
        )
    if (sys.byteorder if byteorder is None else byteorder) == "big":
        raise HostEnvironmentError(
            "the built-in BPF objects are little-endian and this host is big-endian",
            hint=f"build the samples from source (make -C bpf) and use scenarios/{name}.yaml",
        )
    if name not in names:
        raise ScenarioError(
            argument,
            [
                Issue(
                    "",
                    f"there is no built-in scenario named {shown(name)}",
                    f"available: {', '.join(names) or 'none'}",
                )
            ],
        )
    return BuiltinScenario(path=root / "scenarios" / f"{name}.yaml", root=root)


# --- loading ------------------------------------------------------------------------------------


def load_scenario(
    path: Path,
    *,
    backends: Mapping[str, BackendLike],
    overrides: Overrides | None = None,
    source: str | None = None,
    builtin_root: Path | None = None,
    program_object: Path | None = None,
) -> LoadedScenario:
    """Load, validate and normalize a scenario file. Has no side effects.

    Args:
        path: The scenario file. Relative paths inside it resolve against its directory.
        backends: Registered backends by name (``{name: AdapterInfo}``).
        overrides: CLI overrides, applied to ``run`` before validation.
        source: How the user named the file (default: ``str(path)``).
        builtin_root: The ``_builtin`` directory, for a built-in scenario (``resolve_builtin``).
        program_object: An object file named on the command line (``netbench ab --a``), in place
            of ``program.object``. Relative to the working directory, and recorded as given.

    Raises:
        ScenarioError: the file cannot be read or parsed, or the scenario is invalid, or it has no
            ``program`` section to put ``program_object`` in.
    """
    source = str(path) if source is None else source
    overrides = overrides or Overrides()
    doc = _read_document(path, source)
    object_dir = path.parent
    if program_object is not None:
        program = doc.get("program")
        if not isinstance(program, dict):
            raise ScenarioError(
                source,
                [Issue("program", "required: this command replaces program.object, so the "
                       "scenario must name the program")],
            )  # fmt: skip
        doc["program"] = {**program, "object": str(program_object)}
        object_dir = Path.cwd()
    run_overrides = {key: value for key, value in asdict(overrides).items() if value is not None}
    if run_overrides:
        run = doc.get("run")
        doc["run"] = {**(run if isinstance(run, dict) else {}), **run_overrides}
    issues = _structural_issues(doc) + _semantic_issues(doc, path.parent, backends, object_dir)
    if issues:
        raise ScenarioError(source, dedupe_sorted(issues))
    scenario = Scenario.model_validate(doc)
    loaded = _normalize(scenario, path, backends[scenario.backend], overrides, source, object_dir)
    # An object from the command line is not under _builtin/, so it is recorded like any CLI path.
    return replace(loaded, builtin_root=builtin_root if program_object is None else None)


class _UniqueKeyLoader(yaml.SafeLoader):
    """A safe loader that refuses duplicate keys (plain safe_load keeps the last one) and aliases.

    A few lines of aliases can build a value of billions of entries or one that contains itself
    (threat T6). Scenarios are short enough to write out, so there is nothing to limit.
    """

    def compose_node(self, parent: yaml.Node | None, index: Any) -> yaml.Node | None:
        """Compose as usual, refusing an alias (Any: PyYAML passes a node or an int here)."""
        if self.check_event(yaml.events.AliasEvent):
            raise yaml.composer.ComposerError(
                None,
                None,
                "aliases (*name) are not allowed in a scenario: write the value out",
                self.peek_event().start_mark,  # type: ignore[no-untyped-call]
            )
        return super().compose_node(parent, index)


def _construct_unique_mapping(loader: _UniqueKeyLoader, node: yaml.MappingNode) -> dict[Any, Any]:
    seen: set[object] = set()
    for key_node, _ in node.value:
        key = loader.construct_object(key_node)
        try:
            duplicate = key in seen
            seen.add(key)
        except TypeError:  # unhashable key: let the default constructor report it
            continue
        if duplicate:
            raise yaml.constructor.ConstructorError(
                None, None, f"duplicate key {key!r}", key_node.start_mark
            )
    return loader.construct_mapping(node)


_UniqueKeyLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _construct_unique_mapping
)


def _read_document(path: Path, source: str) -> dict[str, Any]:
    """Read and parse the file; the result is the raw YAML mapping (Any: arbitrary YAML)."""

    def fail(problem: str, hint: str | None = None) -> ScenarioError:
        return ScenarioError(source, [Issue("", problem, hint)])

    try:
        with path.open("rb") as file:
            data = file.read(MAX_FILE_BYTES + 1)
    except OSError as err:
        raise fail(f"cannot read {path}: {err.strerror or err}") from err
    if len(data) > MAX_FILE_BYTES:
        raise fail("the file is larger than the 1 MiB limit for scenarios")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as err:
        raise fail("the file is not UTF-8 text") from err
    try:
        doc = yaml.load(text, Loader=_UniqueKeyLoader)  # noqa: S506  (a SafeLoader subclass)
    except yaml.MarkedYAMLError as err:
        mark = err.problem_mark
        where = f"line {mark.line + 1}, column {mark.column + 1}: " if mark else ""
        raise fail(f"YAML: {where}{err.problem}") from err
    except yaml.YAMLError as err:
        raise fail(f"YAML: {err}") from err
    except RecursionError as err:
        raise fail("YAML: the file is nested too deeply") from err
    except (ValueError, OverflowError) as err:  # PyYAML builds ints and dates without checking
        raise fail(
            "YAML: a value cannot be read: a number with too many digits, or an impossible date"
        ) from err
    if doc is None:
        raise fail("the file is empty")
    if not isinstance(doc, dict):
        raise fail(f"a scenario must be a mapping of keys, not a {type(doc).__name__}")
    return doc


# --- pass 1: structure --------------------------------------------------------------------------


def _section_keys(loc: Sequence[int | str]) -> list[str]:
    """Allowed keys of the mapping that contains ``loc`` (for "unknown key" hints)."""
    parent = [part for part in loc[:-1] if not isinstance(part, int)]
    models: dict[tuple[str, ...], type[BaseModel]] = {
        (): Scenario,
        ("program",): Program,
        ("packets",): Packet,
        ("lab",): Lab,
        ("traffic",): Traffic,
        ("traffic", "packet"): TrafficPacket,
        ("run",): Run,
        ("noise",): Noise,
        ("safety",): Safety,
    }
    model = (
        Threshold
        if parent[:1] == ["thresholds"] and len(parent) == 2
        else models.get(tuple(parent))
    )
    return list(model.model_fields) if model else []


_SLUG = "lowercase letters, digits, '.', '_' and '-', starting with a letter or digit"
_NAME_RULES = {
    "name": f"{_SLUG}, at most 64",
    "packets.name": f"{_SLUG}, at most 32",
    "program.name": "a C identifier (letters, digits, '_'; not starting with a digit), at most 64",
}


def _issue_from_pydantic(error: Mapping[str, Any]) -> Issue:
    """The generic translation, plus the hints only a scenario author needs."""
    issue = issue_from_pydantic(error)
    kind = error["type"]
    if kind == "extra_forbidden":
        return replace(issue, hint=f"allowed keys: {', '.join(_section_keys(error['loc']))}")
    if issue.path == "lab.xdp_mode" and error.get("input") == "generic":
        return replace(
            issue,
            hint="in generic mode veth has no NAPI, so the DUT would run on the generator's CPU "
            "(ADR-0013)",
        )
    if issue.path == "lab.generator_cpus" and kind == "too_long":
        return replace(issue, hint="pktgen sends from one CPU")
    if kind == "string_pattern_mismatch":
        rule = _NAME_RULES.get(re.sub(r"\[\d+\]", "", issue.path))
        return replace(issue, problem=f"{error['input']!r} is not a valid name", hint=rule)
    if issue.path == "run.samples" and kind == "greater_than_equal":
        return replace(
            issue,
            hint="use at least 5 samples if you want regression verdicts (noise.min_samples)",
        )
    return issue


def _structural_issues(doc: Mapping[str, Any]) -> list[Issue]:
    try:
        Scenario.model_validate(doc)
    except ValidationError as err:
        return [_issue_from_pydantic(error) for error in err.errors()]
    return []


# --- pass 2: meaning ----------------------------------------------------------------------------


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_number(value: object) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool)


def _primary_metrics(info: BackendLike, rate_pps: object = None) -> list[str]:
    """Default ``metrics``: what the backend measures without an opt-in and can gate on.

    In lab mode the rate decides: cost at a fixed rate, throughput at max rate (ADR-0013).
    """
    mode = "max_rate" if rate_pps is None else "fixed_rate"
    return [
        m.name
        for m in info.metrics
        if not m.derived
        and m.direction != "informational"
        and not m.on_request
        and m.gates_at in (None, mode)
    ]


def _semantic_issues(
    doc: Mapping[str, Any],
    base_dir: Path,
    backends: Mapping[str, BackendLike],
    object_dir: Path,
) -> list[Issue]:
    issues: list[Issue] = []
    version = doc.get("schema_version")
    if _is_int(version) and version != SCHEMA_VERSION:
        issues.append(
            Issue("schema_version", f"{version} is not supported; this NetBench reads version 1")
        )

    info = None
    backend = doc.get("backend")
    if isinstance(backend, str):
        info = backends.get(backend)
        if info is None:
            issues.append(
                Issue(
                    "backend",
                    f"{backend!r} is not a registered backend",
                    f"available backends: {', '.join(sorted(backends))}",
                )
            )
        else:
            issues += [
                Issue(section, f"required for backend {backend}")
                for section in REQUIRED_SECTIONS.get(backend, ())
                if section not in doc
            ]
            issues += [
                Issue(section, f"not used by backend {backend}", "remove it")
                for section in UNUSED_SECTIONS.get(backend, ())
                if section in doc
            ]
    if backend == LAB_BACKEND:
        issues += _lab_issues(doc)

    program = doc.get("program")
    if isinstance(program, dict) and isinstance(program.get("object"), str) and program["object"]:
        issues += _object_issues(program["object"], object_dir)

    packet_list = doc.get("packets")
    if isinstance(packet_list, list):
        issues += _packet_issues(packet_list, base_dir)

    run = doc.get("run")
    if isinstance(run, dict) and _is_int(run.get("loads")):
        samples = run.get("samples", Run.model_fields["samples"].default)
        if _is_int(samples) and run["loads"] > samples:
            issues.append(
                Issue(
                    "run.loads",
                    f"{run['loads']} is more than run.samples ({samples})",
                    "each load takes at least one measured sample (ADR-0011)",
                )
            )

    if info is not None:
        known = [m.name for m in info.metrics]
        traffic = doc.get("traffic")
        selected = _primary_metrics(
            info, traffic.get("rate_pps") if isinstance(traffic, dict) else None
        )
        metrics = doc.get("metrics")
        if isinstance(metrics, list):
            selected = [m for m in metrics if isinstance(m, str) and m in known]
            issues += [
                Issue(
                    f"metrics[{i}]",
                    f"{m!r} is not a metric of backend {backend}",
                    f"metrics of {backend}: {', '.join(known)}",
                )
                for i, m in enumerate(metrics)
                if isinstance(m, str) and m not in known
            ]
        thresholds = doc.get("thresholds")
        if isinstance(thresholds, dict):
            issues += [
                Issue(
                    f"thresholds.{key}",
                    "is neither 'default' nor a selected metric",
                    f"selected metrics: {', '.join(selected)}",
                )
                for key in thresholds
                if key != "default" and key not in selected
            ]
    return issues


def _lab_issues(doc: Mapping[str, Any]) -> list[Issue]:
    """What the models cannot see: rules between fields of a lab scenario (SCENARIO_SPEC § 5)."""
    issues: list[Issue] = []
    lab = doc.get("lab")
    lab = lab if isinstance(lab, dict) else {}
    cpus = {}
    for key in ("dut_cpus", "generator_cpus"):
        listed = lab.get(key)
        cpus[key] = [cpu for cpu in listed if _is_int(cpu)] if isinstance(listed, list) else []
        if len(set(cpus[key])) != len(cpus[key]):
            issues.append(Issue(f"lab.{key}", "names a CPU more than once"))
    shared = sorted(set(cpus["dut_cpus"]) & set(cpus["generator_cpus"]))
    if shared:
        issues.append(
            Issue(
                "lab.generator_cpus",
                f"CPU {', '.join(map(str, shared))} is also in lab.dut_cpus",
                "the generator must not run on the CPUs it measures (FR-LAB-003)",
            )
        )

    run = doc.get("run")
    run = run if isinstance(run, dict) else {}
    if "repeat" in run:
        issues.append(
            Issue("run.repeat", "not used by backend lab_veth", "set lab.duration_s instead")
        )
    if run.get("cpu") is not None:
        issues.append(
            Issue(
                "run.cpu",
                "not used by backend lab_veth",
                "set lab.dut_cpus and lab.generator_cpus instead",
            )
        )
    duration = lab.get("duration_s", Lab.model_fields["duration_s"].default)
    timeout = run.get("sample_timeout_s", Run.model_fields["sample_timeout_s"].default)
    if _is_number(duration) and _is_number(timeout) and timeout < duration + TIMEOUT_MARGIN_S:
        issues.append(
            Issue(
                "run.sample_timeout_s",
                f"{timeout:g} is too short for lab.duration_s {duration:g}",
                f"at least {duration + TIMEOUT_MARGIN_S:g}",
            )
        )

    traffic = doc.get("traffic")
    packet = traffic.get("packet") if isinstance(traffic, dict) else None
    fields = packet.get("fields") if isinstance(packet, dict) else None
    if isinstance(fields, dict):
        for name in fields:
            if name not in LAB_PACKET_FIELDS:
                issues.append(
                    Issue(
                        f"traffic.packet.fields.{name}",
                        "cannot be set in lab mode",
                        f"allowed: {', '.join(LAB_PACKET_FIELDS)}",
                    )
                )
        known = {name: fields[name] for name in LAB_PACKET_FIELDS if name in fields}
        issues += [
            Issue(f"traffic.packet.{error.field}", error.problem)
            for error in packets.validate("ipv4_udp", None, known)
        ]
    return issues


def _resolve(written: str, base_dir: Path) -> Path:
    return (base_dir / written).resolve()


def _locate(written: str, base_dir: Path, where: str) -> Path | Issue:
    """The file a scenario names, or what is wrong with the name: it can hold anything."""
    try:
        resolved = _resolve(written, base_dir)
        if resolved.is_file():
            return resolved
    except (OSError, ValueError):  # too long, a NUL byte, or not encodable
        return Issue(where, f"{shown(written)} is not a usable path")
    return Issue(where, f"{shown(written)} not found (looked at {resolved})")


def _object_issues(written: str, base_dir: Path) -> list[Issue]:
    resolved = _locate(written, base_dir, "program.object")
    if isinstance(resolved, Issue):
        return [resolved]
    try:
        with resolved.open("rb") as file:
            magic = file.read(4)
    except OSError as err:
        return [Issue("program.object", f"cannot read {resolved}: {err.strerror or err}")]
    if magic != ELF_MAGIC:
        return [
            Issue(
                "program.object",
                f"{shown(written)} is not an ELF object",
                "build BPF objects with clang -target bpf (make -C bpf)",
            )
        ]
    return []


def _packet_issues(packet_list: list[Any], base_dir: Path) -> list[Issue]:
    issues: list[Issue] = []
    first_index: dict[str, int] = {}
    for i, packet in enumerate(packet_list):
        if not isinstance(packet, dict):
            continue
        prefix = f"packets[{i}]"
        name = packet.get("name")
        if isinstance(name, str):
            if name in first_index:
                issues.append(
                    Issue(
                        f"{prefix}.name",
                        f"duplicate name {name!r} (also packets[{first_index[name]}])",
                    )
                )
            else:
                first_index[name] = i
        has_template, has_file = "template" in packet, "file" in packet
        if has_template and has_file:
            issues.append(Issue(prefix, "has both template and file; use exactly one"))
        elif not has_template and not has_file:
            issues.append(Issue(prefix, "needs a template or a file"))
        elif has_file:
            issues += [
                Issue(
                    f"{prefix}.{key}", "allowed only with a template; a file packet uses its bytes"
                )
                for key in ("size", "fields")
                if key in packet
            ]
            if isinstance(packet["file"], str):
                issues += _frame_file_issues(prefix, packet["file"], base_dir)
        elif packet["template"] in packets.TEMPLATES:
            issues += _template_issues(prefix, packet)
    return issues


def _frame_file_issues(prefix: str, written: str, base_dir: Path) -> list[Issue]:
    resolved = _locate(written, base_dir, f"{prefix}.file")
    if isinstance(resolved, Issue):
        return [resolved]
    try:
        packets.read_frame(resolved)
    except packets.PacketError as err:
        return [Issue(f"{prefix}.file", err.problem)]
    return []


def _template_issues(prefix: str, packet: Mapping[str, Any]) -> list[Issue]:
    size = packet.get("size")
    fields = packet.get("fields", {})
    if not isinstance(fields, dict):
        fields = {}  # pydantic reports the type
    size_is_int = _is_int(size)
    issues = []
    template = packet["template"]
    # A size that is not an int is pydantic's to report; check the rest with the default.
    for error in packets.validate(template, size if size_is_int else None, fields):
        if error.field == "size" and not size_is_int:
            continue
        hint = None
        problem = error.problem
        name = error.field.removeprefix("fields.")
        if name in ("src_mac", "dst_mac") and _is_int(fields.get(name)):
            hint = (
                'quote MAC addresses in YAML ("aa:bb:cc:dd:ee:ff"); '
                "unquoted digits and colons are read as a number"
            )
        issues.append(Issue(f"{prefix}.{error.field}", problem, hint))
    return issues


# --- normalization and hashes -------------------------------------------------------------------


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def canonical_json(obj: object) -> bytes:
    """Canonical JSON (RESULT_SCHEMA § Hashes): sorted keys, no spaces, UTF-8."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def compute_hashes(normalized: NormalizedScenario) -> tuple[str, str]:
    """``(config_sha256, comparability_sha256)`` of a normalized scenario.

    ``config_sha256`` covers everything except ``description``. ``comparability_sha256`` covers
    only what must match for two results to be comparable: backend, program name and type,
    packet names, bytes and expected actions, ``run.repeat`` and ``run.order``. In lab mode also
    the topology, the XDP mode, the rate and whether BPF stats are on, which cost time on every
    packet; ``run.repeat`` is not used there. It excludes the
    program object (that is what changes between baseline and candidate), thresholds, noise
    settings, sample counts and labels.
    """
    config = normalized.model_dump(mode="json")
    del config["description"]
    comparable: dict[str, object] = {
        "backend": normalized.backend,
        "packets": [
            {"name": p.name, "sha256": p.sha256, "expect_action": p.expect_action}
            for p in normalized.packets
        ],
        "run": {"repeat": normalized.run.repeat, "order": normalized.run.order},
    }
    if normalized.lab is not None and normalized.traffic is not None:
        comparable["run"] = {"order": normalized.run.order}
        comparable["lab"] = {
            "topology": normalized.lab.topology,
            "xdp_mode": normalized.lab.xdp_mode,
            "traffic": {
                "generator": normalized.traffic.generator,
                "rate_pps": normalized.traffic.rate_pps,
            },
            "bpf_stats": PROG_RUN_METRIC in normalized.metrics,
        }
    if normalized.program is not None:
        comparable["program"] = {"name": normalized.program.name, "type": normalized.program.type}
    return _sha256(canonical_json(config)), _sha256(canonical_json(comparable))


def _with_loads(run: Run) -> Run:
    """``run`` with the loads it will use: a default never exceeds ``samples`` (ADR-0011 § 1)."""
    if "loads" in run.model_fields_set:
        return run
    return run.model_copy(update={"loads": min(DEFAULT_LOADS, run.samples)})


def _lab_packet(packet: TrafficPacket) -> tuple[NormalizedPacket, bytes]:
    """The traffic packet as the run's one case, and the frame that stands for it.

    pktgen builds its own frames: the MAC addresses are the veths', and the payload starts with a
    sequence number and a time. The frame here has everything else the same, so its hash changes
    exactly when the scenario's packet does.
    """
    fields = {
        **packets.defaults(packet.template),
        "src_ip": packets.LAB_GEN_IP,
        "dst_ip": packets.LAB_DUT_IP,
        "ttl": packets.LAB_TTL,
        **packet.fields,
    }
    data = packets.build(packet.template, packet.size, fields)
    described = {key: value for key, value in fields.items() if not key.endswith("_mac")}
    del described["payload_byte"]
    return (
        NormalizedPacket(
            name=LAB_CASE,
            template=packet.template,
            size=packet.size,
            fields=described,
            sha256=_sha256(data),
        ),
        data,
    )


def _normalize(
    scenario: Scenario,
    path: Path,
    info: BackendLike,
    overrides: Overrides,
    source: str,
    object_dir: Path,
) -> LoadedScenario:
    base_dir = path.parent
    program = None
    object_path = None
    if scenario.program is not None:
        object_path = _resolve(scenario.program.object, object_dir)
        program = NormalizedProgram(
            **scenario.program.model_dump(), object_sha256=_sha256(object_path.read_bytes())
        )

    normalized_packets = []
    packet_bytes = {}
    for packet in scenario.packets or []:
        if packet.template is not None:
            size = packets.default_size(packet.template) if packet.size is None else packet.size
            fields = {**packets.defaults(packet.template), **packet.fields}
            data = packets.build(packet.template, size, fields)
        else:
            data = packets.read_frame(_resolve(str(packet.file), base_dir))
            size, fields = len(data), {}
        packet_bytes[packet.name] = data
        normalized_packets.append(
            NormalizedPacket(
                **{**packet.model_dump(), "size": size, "fields": fields}, sha256=_sha256(data)
            )
        )

    traffic = scenario.traffic
    if traffic is not None:
        lab_packet, data = _lab_packet(traffic.packet)
        packet_bytes[LAB_CASE] = data
        normalized_packets.append(lab_packet)
        ports = {name: lab_packet.fields[name] for name in LAB_PACKET_FIELDS}
        traffic = traffic.model_copy(
            update={"packet": traffic.packet.model_copy(update={"fields": ports})}
        )

    thresholds = {"default": Threshold(), **(scenario.thresholds or {})}
    normalized = NormalizedScenario(
        schema_version=scenario.schema_version,
        name=scenario.name,
        description=scenario.description,
        backend=scenario.backend,
        program=program,
        packets=normalized_packets,
        lab=scenario.lab,
        traffic=traffic,
        run=_with_loads(scenario.run),
        metrics=scenario.metrics
        or _primary_metrics(info, None if traffic is None else traffic.rate_pps),
        thresholds=thresholds,
        noise=scenario.noise,
        safety=scenario.safety,
    )
    warnings = []
    if normalized.run.samples < normalized.noise.min_samples:
        warnings.append(
            f"run.samples is {normalized.run.samples}, below noise.min_samples "
            f"({normalized.noise.min_samples}): compare will report inconclusive"
        )
    config_sha256, comparability_sha256 = compute_hashes(normalized)
    return LoadedScenario(
        source=source,
        path=path,
        normalized=normalized,
        object_path=object_path,
        packet_bytes=packet_bytes,
        config_sha256=config_sha256,
        comparability_sha256=comparability_sha256,
        overrides=overrides,
        warnings=tuple(warnings),
    )
