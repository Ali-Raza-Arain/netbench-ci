"""Whether a planned run may start, and how the plan is shown (ADR-0005, ADR-0010).

Everything here only reads. It never starts a process, so it can never call ``sudo``. The plan text
comes from the same document as the JSON, so the two cannot disagree.
"""

import re
import shlex
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TextIO

from netbench_ci import __version__, fsread
from netbench_ci.adapters.base import PlannedAction, RunPlan
from netbench_ci.errors import HostEnvironmentError
from netbench_ci.results.models import PlanAction, PlanPrivileges, PlanReport, ToolInfo

ALLOW_SYSCTL = "--allow-sysctl"
ALLOW_LIVE_INTERFACE = "--allow-live-interface"
_OPT_IN_FLAGS = (ALLOW_SYSCTL, ALLOW_LIVE_INTERFACE)
_CAP_BITS = {
    "CAP_BPF": fsread.CAP_BPF,
    "CAP_NET_ADMIN": fsread.CAP_NET_ADMIN,
    "CAP_PERFMON": fsread.CAP_PERFMON,
    "CAP_SYS_ADMIN": fsread.CAP_SYS_ADMIN,
}
_ALWAYS_CHANGES = ("sysctl", "attach")
_PLACEHOLDER = re.compile(r"<[a-z_]+>")

Ask = Callable[[str], bool]


@dataclass(frozen=True, slots=True)
class Grants:
    """What the user allowed on the command line (CLI_SPEC § 3.3)."""

    allow_sysctl: bool = False
    allow_live_interface: bool = False
    yes: bool = False


def read_privileges(required: frozenset[str], root: Path = fsread.ROOT) -> PlanPrivileges:
    """Compare what a plan needs with this process's effective capabilities.

    The capabilities decide, not the user ID: root in a restricted container may lack them. Same
    rule as ``doctor``: CAP_SYS_ADMIN also satisfies the BPF capabilities (ADAPTER_SPEC § 3).

    Raises:
        ValueError: a bug in the adapter: it asked for a capability this module does not know.
    """
    unknown = sorted(required - _CAP_BITS.keys())
    if unknown:
        raise ValueError(f"the plan requires unknown capabilities: {', '.join(unknown)}")
    names = sorted(required)
    uid = fsread.read_effective_uid(root)
    as_root = None if isinstance(uid, fsread.Unavailable) else uid == 0
    if not names:
        return PlanPrivileges(
            required=[], status="ok", running_as_root=as_root, have=[], missing=[], reason=None
        )
    caps = fsread.read_cap_eff(root)
    if isinstance(caps, fsread.Unavailable):
        return PlanPrivileges(
            required=names,
            status="unknown",
            running_as_root=as_root,
            have=[],
            missing=[],
            reason=caps.reason,
        )
    have = [name for name, bit in sorted(_CAP_BITS.items()) if caps >> bit & 1]
    missing = [] if "CAP_SYS_ADMIN" in have else [name for name in names if name not in have]
    return PlanPrivileges(
        required=names,
        status="missing" if missing else "ok",
        running_as_root=as_root,
        have=have,
        missing=missing,
        reason=None,
    )


def _check_plan(plan: RunPlan) -> None:
    """Refuse a plan that breaks ADAPTER_SPEC § 1: a bug in the adapter, not the user's mistake."""
    for action in plan.actions:
        where = f"plan action {action.kind} ({action.description!r})"
        if action.requires_opt_in not in (None, *_OPT_IN_FLAGS):
            raise ValueError(f"{where}: unknown opt-in flag {action.requires_opt_in}")
        if action.kind == "sysctl" and action.requires_opt_in != ALLOW_SYSCTL:
            raise ValueError(f"{where}: a sysctl change needs {ALLOW_SYSCTL} (FR-SAFE-003)")
        if not action.changes_host and (action.requires_opt_in or action.kind in _ALWAYS_CHANGES):
            raise ValueError(f"{where}: must set changes_host")
        if action.kind == "exec" and not action.argv:
            raise ValueError(f"{where}: an exec action must give its command (FR-SAFE-001)")
        if action.times < 1:
            raise ValueError(f"{where}: times must be at least 1")


def plan_report(
    plan: RunPlan, *, scenario: str, backend: str, run_id: str, privileges: PlanPrivileges
) -> PlanReport:
    """Build the plan document, the source of both the JSON and the text.

    Raises:
        ValueError: a bug in the adapter: the plan breaks ADAPTER_SPEC § 1.
    """
    _check_plan(plan)
    return PlanReport(
        tool=ToolInfo(version=__version__),
        scenario=scenario,
        backend=backend,
        run_id=run_id,
        privileges=privileges,
        actions=[
            PlanAction(
                kind=action.kind,
                description=action.description,
                argv=None if action.argv is None else list(action.argv),
                times=action.times,
                changes_host=action.changes_host,
                requires_opt_in=action.requires_opt_in,
            )
            for action in plan.actions
        ],
    )


def render_plan_text(report: PlanReport) -> str:
    """The plan as CLI_SPEC § 3.3 shows it, one line per action, ending in a newline."""
    rows = [("privileges", _privileges_text(report.privileges))]
    rows += [(action.kind, _action_text(action)) for action in report.actions]
    return "".join(["Plan\n", *(_row(kind, text) for kind, text in rows)])


def _row(kind: str, text: str) -> str:
    return f"  {kind:<12}{_printable(text)}\n"


def _printable(text: str) -> str:
    # Scenario values reach the plan. A newline or a terminal escape could forge or hide a line.
    return "".join(
        char if char.isprintable() else char.encode("unicode_escape").decode("ascii")
        for char in text
    )


def _privileges_text(privileges: PlanPrivileges) -> str:
    if not privileges.required:
        return "none"
    needs = ", ".join(privileges.required)
    if privileges.status == "missing":
        return f"{needs} (missing: {', '.join(privileges.missing)})"
    if privileges.status == "unknown":
        return f"{needs} (could not check: {privileges.reason})"
    have = "root" if privileges.running_as_root else ", ".join(privileges.have)
    return f"{needs} (have: {have})"


def _action_text(action: PlanAction | PlannedAction) -> str:
    text = _command(action.argv) if action.argv else action.description
    if action.times > 1:
        text += f"  ×{action.times}"  # noqa: RUF001  (the sign CLI_SPEC § 3.3 shows)
    if action.requires_opt_in:
        text += f"  (needs {action.requires_opt_in})"
    return text


def _command(argv: Iterable[str]) -> str:
    return " ".join(arg if _PLACEHOLDER.fullmatch(arg) else shlex.quote(arg) for arg in argv)


def authorize(
    plan: RunPlan,
    privileges: PlanPrivileges,
    grants: Grants,
    *,
    scenario_allows_live_interface: bool = False,
    ask: Ask | None = None,
) -> None:
    """Return if the run may start. Asks only once nothing else blocks it (ADR-0010).

    Args:
        plan: what the run would do.
        privileges: from ``read_privileges``.
        grants: the flags on the command line.
        scenario_allows_live_interface: ``safety.allow_live_interface`` of the scenario.
        ask: from ``prompter``; None where prompting is not allowed.

    Raises:
        HostEnvironmentError: exit 3, listing everything that blocks the run.
        ValueError: a bug in the adapter: the plan breaks ADAPTER_SPEC § 1.
    """
    _check_plan(plan)
    problems, hints = _privilege_problems(privileges)
    for flag, granted in ((ALLOW_SYSCTL, grants.allow_sysctl),
                          (ALLOW_LIVE_INTERFACE, grants.allow_live_interface)):  # fmt: skip
        wanted = _descriptions(plan, flag)
        if wanted and not granted:
            problems.append(f"needs {flag}: {wanted}")
            hints.append(f"pass {flag} if you accept this")
    live = _descriptions(plan, ALLOW_LIVE_INTERFACE)
    if live and not scenario_allows_live_interface:
        problems.append(f"needs safety.allow_live_interface: true in the scenario: {live}")
        hints.append("set it in the scenario, on a dedicated lab machine only")
    if problems:
        raise HostEnvironmentError(
            "\n  ".join(["this run cannot start:", *problems]), hint="; ".join(hints)
        )
    _confirm(plan, grants, ask)


def _privilege_problems(privileges: PlanPrivileges) -> tuple[list[str], list[str]]:
    if privileges.status == "unknown":
        return (
            [f"could not check privileges: {_printable(str(privileges.reason))}"],
            ["check that /proc is mounted and /proc/self/status is readable"],
        )
    if privileges.status == "ok":
        return [], []
    problem = f"missing privileges: {', '.join(privileges.missing)}"
    if privileges.running_as_root:
        return [problem], ["this root lacks them (a restricted container?); grant them to it"]
    return [problem], ["run it with: sudo netbench run …"]


def _descriptions(plan: RunPlan, flag: str) -> str:
    return "; ".join(
        _printable(action.description) for action in plan.actions if action.requires_opt_in == flag
    )


def _confirm(plan: RunPlan, grants: Grants, ask: Ask | None) -> None:
    risky = [action for action in plan.actions if action.requires_opt_in]
    if not risky or grants.yes:
        return
    if ask is None:
        raise HostEnvironmentError(
            "this run needs a confirmation, and cannot ask: stdin is not a terminal or CI is set",
            hint="pass --yes to confirm the plan",
        )
    question = "".join(
        ["This run changes state it does not own:\n"]
        + [_row(action.kind, _action_text(action)) for action in risky]
        + ["Continue?"]
    )
    if not ask(question):
        raise HostEnvironmentError(
            "the plan was not confirmed, so nothing was changed",
            hint="run it again and answer y, or pass --yes",
        )


def prompter(stdin: TextIO | None, stream: TextIO, env: Mapping[str, str]) -> Ask | None:
    """A function that asks the user, or None where FR-CLI-006 forbids prompting.

    Args:
        stdin: where the answer comes from. None when stdin is closed.
        stream: where the question goes: stderr, since stdout carries only results.
        env: the environment. Having ``CI`` set at all means no prompt.
    """
    if stdin is None or "CI" in env or not stdin.isatty():
        return None
    answers = stdin

    def ask(question: str) -> bool:
        stream.write(f"{question} [y/N] ")
        stream.flush()
        return answers.readline().strip().lower() in ("y", "yes")

    return ask
