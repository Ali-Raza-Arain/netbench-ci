"""Pydantic models of the documents in RESULT_SCHEMA.

This module imports only the standard library and pydantic (ARCHITECTURE § 6). T1.3 adds the
environment section; T1.7 adds the result, baseline, comparison and doctor documents.
"""

from typing import Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator


class _Section(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, populate_by_name=True)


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

    def to_json(self) -> str:
        """Serialize in field order with 2-space indentation (RESULT_SCHEMA § 1)."""
        return self.model_dump_json(indent=2, by_alias=True)


class ResultWarning(_Section):
    """An entry of ``result.warnings``."""

    code: str
    message: str


class ValidationIssue(_Section):
    """One problem in ``netbench validate --json`` output."""

    path: str
    problem: str
    hint: str | None


class ValidationReport(_Section):
    """``netbench validate --json`` (kind ``netbench.validation``)."""

    kind: Literal["netbench.validation"] = "netbench.validation"
    schema_version: str = "1.0"
    file: str
    valid: bool
    config_sha256: str | None
    comparability_sha256: str | None
    normalized: dict[str, Any] | None  # Any: the normalized scenario as JSON (SCENARIO_SPEC § 3)
    warnings: list[str]
    errors: list[ValidationIssue]

    def to_json(self) -> str:
        """Serialize in field order with 2-space indentation (RESULT_SCHEMA § 1)."""
        return self.model_dump_json(indent=2)
