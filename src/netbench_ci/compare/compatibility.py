"""Whether two results can be compared at all (BENCHMARK_METHODOLOGY § 5).

``RULES`` is that table, as data. A test checks it against the document, and another makes sure
every field of the environment snapshot is either in it or deliberately left out.
"""

import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Any, Literal

from netbench_ci.errors import InputError
from netbench_ci.issues import shown
from netbench_ci.results.models import Compatibility, Mismatch, Result

Severity = Literal["blocking", "strict", "warn", "info"]
_ENVIRONMENT = "environment."
_NOT_DOCUMENTS = {"cases", "samples"}
_FAMILY_MEMBER = re.compile(r"[A-Za-z0-9_.-]{1,64}")


def _major_minor(version: Any) -> Any:
    match = re.match(r"\d+\.\d+", version) if isinstance(version, str) else None
    return match.group() if match else version


def _as_is(value: Any) -> Any:
    return value


@dataclass(frozen=True, slots=True)
class Rule:
    """One row of the table. ``name`` is what ``--allow-mismatch`` takes. ``x.*`` is a family."""

    name: str
    severity: Severity
    in_environment: bool = True
    compared: Callable[[Any], Any] = _as_is

    @property
    def is_family(self) -> bool:
        """Whether this row stands for every key under its name."""
        return self.name.endswith(".*")

    @property
    def path(self) -> str:
        """Where the value is in a result, as reports show it."""
        return f"{_ENVIRONMENT}{self.name}" if self.in_environment else self.name


RULES: tuple[Rule, ...] = (
    Rule("scenario.comparability_sha256", "blocking", in_environment=False),
    Rule("arch", "blocking"),
    Rule("kernel.release", "strict"),
    Rule("cpu.model", "strict"),
    Rule("bpf.jit_enable", "strict"),
    Rule("virtualization", "strict"),
    Rule("cpu.affinity", "warn"),
    Rule("cpu.smt_active", "warn"),
    Rule("cpu.boost", "warn"),
    Rule("cpu.governors", "warn"),
    Rule("cpu.logical_count", "warn"),
    Rule("security.mitigations", "warn"),
    Rule("kernel.cmdline", "warn"),
    Rule("bpf.jit_harden", "warn"),
    Rule("bpf.stats_enabled", "warn"),
    Rule("tools.*", "warn"),
    Rule("backend.adapter_version", "warn", in_environment=False),
    Rule("os.distro_version", "warn"),
    Rule("tool.version", "warn", in_environment=False, compared=_major_minor),
    Rule("python.*", "info"),
    Rule("memory.total_bytes", "info"),
    Rule("load_avg", "info"),
    Rule("hostname", "info"),
    Rule("labels.*", "info", in_environment=False),
)


def allowed_names(names: Iterable[str]) -> frozenset[str]:
    """``--allow-mismatch`` values as table names.

    Raises:
        InputError: exit 2: a blocking field, or a name the table does not have. A typo must not
            leave someone believing a mismatch was allowed.
    """
    by_name = {rule.name: rule for rule in RULES}
    families = [rule.name[:-1] for rule in RULES if rule.is_family]
    allowed = set()
    for written in names:
        name = written.removeprefix(_ENVIRONMENT)
        rule = by_name.get(name)
        if (
            name == "schema_version"
            or name.startswith("metrics.")
            or (rule is not None and rule.severity == "blocking")
        ):
            raise InputError(
                f"--allow-mismatch {shown(written)}: this field cannot be allowed",
                hint="results that differ there are not comparable (BENCHMARK_METHODOLOGY § 5)",
            )
        member = any(
            name.startswith(family) and _FAMILY_MEMBER.fullmatch(name.removeprefix(family))
            for family in families
        )
        if rule is None and not member:
            known = ", ".join(rule.name for rule in RULES if rule.severity != "blocking")
            raise InputError(
                f"--allow-mismatch {shown(written)}: unknown field", hint=f"the fields are: {known}"
            )
        allowed.add(name)
    return frozenset(allowed)


def _dig(document: Mapping[str, Any], path: str) -> Any:
    node: Any = document
    for key in path.split("."):
        if not isinstance(node, Mapping):
            return None
        node = node.get(key)
    return node


def _reason(name: str, *sides: tuple[str, Any, Mapping[str, Any]]) -> str | None:
    """Why a value is missing on one side, if that side's snapshot recorded a reason."""
    for side, value, document in sides:
        if value is None:
            why = _dig(document, "environment.collection_errors") or {}
            if name in why:
                return f"{side}: {why[name]}"
    return None


def _status(
    mismatches: list[Mismatch],
) -> Literal["compatible", "compatible_with_warnings", "incompatible"]:
    for mismatch in mismatches:
        if mismatch.severity == "blocking" or (
            mismatch.severity == "strict" and not mismatch.allowed
        ):
            return "incompatible"
    if any(mismatch.severity == "warn" or mismatch.allowed for mismatch in mismatches):
        return "compatible_with_warnings"
    return "compatible"


def _mismatches_of(
    rule: Rule,
    baseline: Mapping[str, Any],
    current: Mapping[str, Any],
    allowed: frozenset[str],
) -> list[Mismatch]:
    if rule.is_family:
        family = rule.path[:-2]
        members = (_dig(baseline, family) or {}, _dig(current, family) or {})
        # By key, not by path: a key may hold a dot, such as the label ci.job.
        rows = [
            (f"{rule.name[:-1]}{key}", f"{family}.{key}", members[0].get(key), members[1].get(key))
            for key in sorted({*members[0], *members[1]})
        ]
    else:
        rows = [(rule.name, rule.path, _dig(baseline, rule.path), _dig(current, rule.path))]
    found = []
    for name, path, old, new in rows:
        before = rule.compared(old)
        after = rule.compared(new)
        if before == after:
            continue
        found.append(
            Mismatch(
                field=path,
                baseline=before,
                current=after,
                severity=rule.severity,
                allowed=rule.severity != "blocking" and (name in allowed or rule.name in allowed),
                reason=(
                    _reason(name, ("baseline", old, baseline), ("current", new, current))
                    if rule.in_environment
                    else None
                ),
            )
        )
    return found


def _metric_mismatches(baseline: Result, current: Result) -> list[Mismatch]:
    """A metric that changed what it is. Blocking if it can gate; a warning if it never does."""
    before = {
        (case.name, metric.name): metric for case in baseline.cases for metric in case.metrics
    }
    found = []
    for case in current.cases:
        for metric in case.metrics:
            old = before.get((case.name, metric.name))
            if old is None:
                continue  # missing on one side: BENCHMARK_METHODOLOGY § 4.2, rule 1
            meaning: Severity = "blocking" if old.is_primary or metric.is_primary else "warn"
            for key, was, now, severity in (
                ("unit", old.unit, metric.unit, meaning),
                ("direction", old.direction, metric.direction, meaning),
                ("derived", old.derived, metric.derived, meaning),
                ("method", old.method, metric.method, "warn"),
            ):
                if was != now:
                    found.append(
                        Mismatch(
                            field=f"metrics.{case.name}.{metric.name}.{key}",
                            baseline=was,
                            current=now,
                            severity=severity,
                            allowed=False,
                            reason=None,
                        )
                    )
    return found


def evaluate_compatibility(
    baseline: Result, current: Result, allow_mismatch: Iterable[str] = ()
) -> Compatibility:
    """Compare what must match, in table order (FR-CMP-002). Allowed mismatches stay listed.

    Raises:
        InputError: exit 2: another major schema version, or a bad ``--allow-mismatch``.
    """
    if baseline.schema_version.split(".")[0] != current.schema_version.split(".")[0]:
        raise InputError(
            f"cannot compare schema versions {baseline.schema_version} and "
            f"{current.schema_version}: the major versions differ"
        )
    allowed = allowed_names(allow_mismatch)
    before = baseline.model_dump(by_alias=True, exclude=_NOT_DOCUMENTS)
    after = current.model_dump(by_alias=True, exclude=_NOT_DOCUMENTS)
    mismatches = [
        mismatch for rule in RULES for mismatch in _mismatches_of(rule, before, after, allowed)
    ]
    mismatches += _metric_mismatches(baseline, current)
    return Compatibility(status=_status(mismatches), mismatches=mismatches)
