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

This module imports only ``packets`` and ``errors`` from NetBench. Backend metric lists are passed
in, so it never imports ``adapters`` (ARCHITECTURE § 6).
"""

import hashlib
import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Literal, Protocol

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from netbench_ci import packets
from netbench_ci.errors import InputError

MAX_FILE_BYTES = 1024 * 1024
SCHEMA_VERSION = 1
ELF_MAGIC = b"\x7fELF"
REQUIRED_SECTIONS = {"bpf_test_run": ("program", "packets")}
"""Sections a backend needs (SCENARIO_SPEC § 2: "backend-dependent")."""
PLANNED_KEYS = {"lab", "traffic"}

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
    repeat: int = Field(1_000_000, ge=1, le=4_294_967_295)
    sample_timeout_s: float = Field(30.0, ge=1, le=3600)
    cpu: int | None = Field(None, ge=0)
    order: Literal["round_robin", "sequential"] = "round_robin"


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


class Scenario(_Strict):
    """A scenario file as written (SCENARIO_SPEC § 2)."""

    schema_version: int
    name: str = Field(pattern=r"^[a-z0-9][a-z0-9._-]{0,63}$")
    description: str = Field("", max_length=500)
    backend: str
    program: Program | None = None
    packets: list[Packet] | None = Field(None, min_length=1, max_length=16)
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
    run: Run
    metrics: list[str]
    thresholds: dict[str, Threshold]
    noise: Noise
    safety: Safety


# --- results and errors -------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Overrides:
    """CLI overrides of ``run`` (``--samples``, ``--warmup``, ``--repeat``, ``--cpu``)."""

    samples: int | None = None
    warmup_samples: int | None = None
    repeat: int | None = None
    cpu: int | None = None


@dataclass(frozen=True, slots=True)
class Issue:
    """One validation problem. An empty ``path`` means the file as a whole."""

    path: str
    problem: str
    hint: str | None = None


class ScenarioError(InputError):
    """The scenario is invalid. The message lists every issue (CLI_SPEC § 3.2 layout)."""

    def __init__(self, source: str, issues: Sequence[Issue]) -> None:
        """Render ``issues`` for ``source`` (the path as given, or ``builtin:<name>``)."""
        self.issues = tuple(issues)
        count = len(self.issues)
        lines = [f"{source}: {count} error{'' if count == 1 else 's'}"]
        for issue in self.issues:
            lines.append(f"  {issue.path}: {issue.problem}" if issue.path else f"  {issue.problem}")
            if issue.hint:
                lines.append(f"      hint: {issue.hint}")
        super().__init__("\n".join(lines))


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


# --- loading ------------------------------------------------------------------------------------


def load_scenario(
    path: Path,
    *,
    backends: Mapping[str, BackendLike],
    overrides: Overrides | None = None,
    source: str | None = None,
) -> LoadedScenario:
    """Load, validate and normalize a scenario file. Has no side effects.

    Args:
        path: The scenario file. Relative paths inside it resolve against its directory.
        backends: Registered backends by name (``{name: AdapterInfo}``).
        overrides: CLI overrides, applied to ``run`` before validation.
        source: How the user named the file (default: ``str(path)``).

    Raises:
        ScenarioError: the file cannot be read or parsed, or the scenario is invalid.
    """
    source = str(path) if source is None else source
    overrides = overrides or Overrides()
    doc = _read_document(path, source)
    run_overrides = {key: value for key, value in asdict(overrides).items() if value is not None}
    if run_overrides:
        run = doc.get("run")
        doc["run"] = {**(run if isinstance(run, dict) else {}), **run_overrides}
    issues = _structural_issues(doc) + _semantic_issues(doc, path.parent, backends)
    if issues:
        raise ScenarioError(source, _dedupe_sorted(issues))
    scenario = Scenario.model_validate(doc)
    return _normalize(scenario, path, backends[scenario.backend], overrides, source)


class _UniqueKeyLoader(yaml.SafeLoader):
    """A safe loader that refuses duplicate mapping keys (plain safe_load keeps the last one)."""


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
    if doc is None:
        raise fail("the file is empty")
    if not isinstance(doc, dict):
        raise fail(f"a scenario must be a mapping of keys, not a {type(doc).__name__}")
    return doc


# --- pass 1: structure --------------------------------------------------------------------------


def _format_path(loc: Sequence[int | str]) -> str:
    path = ""
    for part in loc:
        path += f"[{part}]" if isinstance(part, int) else (f".{part}" if path else str(part))
    return path


def _section_keys(loc: Sequence[int | str]) -> list[str]:
    """Allowed keys of the mapping that contains ``loc`` (for "unknown key" hints)."""
    parent = [part for part in loc[:-1] if not isinstance(part, int)]
    models: dict[tuple[str, ...], type[BaseModel]] = {
        (): Scenario,
        ("program",): Program,
        ("packets",): Packet,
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


_TYPE_NAMES = {
    "int_type": "an integer",
    "float_type": "a number",
    "string_type": "a string",
    "bool_type": "true or false",
    "dict_type": "a mapping",
    "model_type": "a mapping",
    "model_attributes_type": "a mapping",
    "list_type": "a list",
}
_SLUG = "lowercase letters, digits, '.', '_' and '-', starting with a letter or digit"
_NAME_RULES = {
    "name": f"{_SLUG}, at most 64",
    "packets.name": f"{_SLUG}, at most 32",
    "program.name": "a C identifier (letters, digits, '_'; not starting with a digit), at most 64",
}


def _number(value: object) -> str:
    """``5.0`` → ``5`` for messages; other values unchanged."""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def _issue_from_pydantic(error: Mapping[str, Any]) -> Issue:
    loc = error["loc"]
    path = _format_path(loc)
    kind = error["type"]
    value = error.get("input")
    ctx = error.get("ctx") or {}
    hint = None
    if kind == "missing":
        problem = "required field is missing"
    elif kind == "extra_forbidden":
        problem = "unknown key"
        if path in PLANNED_KEYS:
            hint = "lab mode is planned for M5; v1 scenarios use backend bpf_test_run"
        else:
            hint = f"allowed keys: {', '.join(_section_keys(loc))}"
    elif kind in _TYPE_NAMES:
        problem = f"{value!r} is not {_TYPE_NAMES[kind]}"
        if isinstance(value, str) and re.fullmatch(r"-?\d+(\.\d+)?", value):
            hint = "remove the quotes to write a number"
    elif kind == "greater_than_equal":
        problem = f"{value!r} is less than the minimum of {_number(ctx['ge'])}"
    elif kind == "greater_than":
        problem = f"{value!r} must be greater than {_number(ctx['gt'])}"
    elif kind == "less_than_equal":
        problem = f"{value!r} is more than the maximum of {_number(ctx['le'])}"
    elif kind == "literal_error":
        expected = str(ctx.get("expected", "")).replace("'", "").replace(" or ", ", ")
        problem = f"{value!r} is not one of {expected}"
    elif kind == "string_pattern_mismatch":
        rule_key = re.sub(r"\[\d+\]", "", path)
        problem = f"{value!r} is not a valid name"
        hint = _NAME_RULES.get(rule_key)
    elif kind == "string_too_long":
        problem = f"is longer than {ctx['max_length']} characters"
    elif kind == "string_too_short":
        problem = "must not be empty"
    elif kind == "too_short":
        problem = (
            f"needs at least {ctx['min_length']} entr{'y' if ctx['min_length'] == 1 else 'ies'}"
        )
    elif kind == "too_long":
        problem = f"has more than {ctx['max_length']} entries"
    else:
        problem = str(error["msg"])
    if path == "run.samples" and kind == "greater_than_equal":
        hint = "use at least 5 samples if you want regression verdicts (noise.min_samples)"
    return Issue(path, problem, hint)


def _structural_issues(doc: Mapping[str, Any]) -> list[Issue]:
    try:
        Scenario.model_validate(doc)
    except ValidationError as err:
        return [_issue_from_pydantic(error) for error in err.errors()]
    return []


# --- pass 2: meaning ----------------------------------------------------------------------------


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _primary_metrics(info: BackendLike) -> list[str]:
    """Default ``metrics``: the backend's measured, non-informational metrics."""
    return [m.name for m in info.metrics if not m.derived and m.direction != "informational"]


def _semantic_issues(
    doc: Mapping[str, Any], base_dir: Path, backends: Mapping[str, BackendLike]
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

    program = doc.get("program")
    if isinstance(program, dict) and isinstance(program.get("object"), str) and program["object"]:
        issues += _object_issues(program["object"], base_dir)

    packet_list = doc.get("packets")
    if isinstance(packet_list, list):
        issues += _packet_issues(packet_list, base_dir)

    if info is not None:
        known = [m.name for m in info.metrics]
        selected = _primary_metrics(info)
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


def _resolve(written: str, base_dir: Path) -> Path:
    return (base_dir / written).resolve()


def _object_issues(written: str, base_dir: Path) -> list[Issue]:
    resolved = _resolve(written, base_dir)
    if not resolved.is_file():
        return [Issue("program.object", f"{written!r} not found (looked at {resolved})")]
    try:
        with resolved.open("rb") as file:
            magic = file.read(4)
    except OSError as err:
        return [Issue("program.object", f"cannot read {resolved}: {err.strerror or err}")]
    if magic != ELF_MAGIC:
        return [
            Issue(
                "program.object",
                f"{written!r} is not an ELF object",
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
    resolved = _resolve(written, base_dir)
    if not resolved.is_file():
        return [Issue(f"{prefix}.file", f"{written!r} not found (looked at {resolved})")]
    try:
        packets.read_frame(resolved)
    except packets.PacketError as err:
        return [Issue(f"{prefix}.file", err.problem)]
    return []


def _template_issues(prefix: str, packet: Mapping[str, Any]) -> list[Issue]:
    size = packet.get("size", 64)
    fields = packet.get("fields", {})
    if not isinstance(fields, dict):
        fields = {}  # pydantic reports the type
    size_is_int = _is_int(size)
    issues = []
    template = packet["template"]
    for error in packets.validate(template, size if size_is_int else 64, fields):
        if error.field == "size" and not size_is_int:
            continue
        hint = None
        problem = error.problem
        if error.field == "size" and "size" not in packet:
            minimum = packets.HEADER_LENGTH[template]
            problem = (
                f"the default size 64 is smaller than the {template} headers ({minimum} bytes)"
            )
            hint = f"set size to at least {minimum}"
        name = error.field.removeprefix("fields.")
        if name in ("src_mac", "dst_mac") and _is_int(fields.get(name)):
            hint = (
                'quote MAC addresses in YAML ("aa:bb:cc:dd:ee:ff"); '
                "unquoted digits and colons are read as a number"
            )
        issues.append(Issue(f"{prefix}.{error.field}", problem, hint))
    return issues


def _path_sort_key(issue: Issue) -> list[object]:
    return [int(part) if part.isdigit() else part for part in re.split(r"(\d+)", issue.path)]


def _dedupe_sorted(issues: list[Issue]) -> list[Issue]:
    """One issue per path (the first one, so structure beats meaning), in path order."""
    unique: dict[str, Issue] = {}
    for issue in issues:
        unique.setdefault(issue.path, issue)
    return sorted(unique.values(), key=_path_sort_key)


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
    packet names, bytes and expected actions, ``run.repeat`` and ``run.order``. It excludes the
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
    if normalized.program is not None:
        comparable["program"] = {"name": normalized.program.name, "type": normalized.program.type}
    return _sha256(canonical_json(config)), _sha256(canonical_json(comparable))


def _normalize(
    scenario: Scenario, path: Path, info: BackendLike, overrides: Overrides, source: str
) -> LoadedScenario:
    base_dir = path.parent
    program = None
    object_path = None
    if scenario.program is not None:
        object_path = _resolve(scenario.program.object, base_dir)
        program = NormalizedProgram(
            **scenario.program.model_dump(), object_sha256=_sha256(object_path.read_bytes())
        )

    normalized_packets = []
    packet_bytes = {}
    for packet in scenario.packets or []:
        if packet.template is not None:
            size = 64 if packet.size is None else packet.size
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

    thresholds = {"default": Threshold(), **(scenario.thresholds or {})}
    normalized = NormalizedScenario(
        schema_version=scenario.schema_version,
        name=scenario.name,
        description=scenario.description,
        backend=scenario.backend,
        program=program,
        packets=normalized_packets,
        run=scenario.run,
        metrics=scenario.metrics or _primary_metrics(info),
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
