# Covers: FR-SAFE-001, FR-SAFE-002, FR-SAFE-003, FR-SAFE-007, FR-CLI-006
"""Whether a planned run may start, and how the plan is shown."""

import io
import itertools
import json
import subprocess
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from helpers.fake_adapter import FakeAdapter
from pydantic import ValidationError

from netbench_ci import doctor, fsread
from netbench_ci.adapters.base import PlannedAction, RunPlan
from netbench_ci.errors import HostEnvironmentError
from netbench_ci.exit_codes import ExitCode
from netbench_ci.results.models import PlanPrivileges, PlanReport
from netbench_ci.safety import (
    Grants,
    authorize,
    plan_report,
    prompter,
    read_privileges,
    render_plan_text,
)

FS = Path(__file__).parents[1] / "fixtures" / "fs"
CLI_SPEC = Path(__file__).parents[2] / "docs" / "design" / "CLI_SPEC.md"
RUN_ID = "1a2b3c4d-5e6f-4a7b-8c9d-0e1f2a3b4c5d"
PIN = "/sys/fs/bpf/netbench-1a2b3c4d"
NEEDS = frozenset({"CAP_BPF", "CAP_NET_ADMIN", "CAP_PERFMON"})
BPF_CAPS = (fsread.CAP_BPF, fsread.CAP_NET_ADMIN, fsread.CAP_PERFMON)

# The wording of the bpf_test_run adapter, as CLI_SPEC § 3.3 shows it.
PACKETS = PlannedAction("create", "packet files in the run directory")
CREATE = PlannedAction("create", f"bpffs dir {PIN} (mode 0700)", changes_host=True)
LOAD = PlannedAction(
    "exec",
    "load the programs",
    argv=(
        "bpftool",
        "prog",
        "loadall",
        "/work/repo/bpf/build/xdp_parse_drop.bpf.o",
        PIN,
        "type",
        "xdp",
    ),
    changes_host=True,
)
SAMPLE = PlannedAction(
    "exec",
    "run one sample",
    argv=(
        "bpftool", "-j", "prog", "run", "pinned", f"{PIN}/xdp_parse_drop",
        "data_in", "<pkt>", "repeat", "1000000",
    ),
    times=26,
)  # fmt: skip
CLEANUP = PlannedAction("cleanup", f"remove {PIN} and the pins in it", changes_host=True)
SYSCTL = PlannedAction(
    "sysctl",
    "enable kernel.bpf_stats_enabled (restored afterwards)",
    changes_host=True,
    requires_opt_in="--allow-sysctl",
)
LIVE = PlannedAction(
    "attach", "attach to eth1", changes_host=True, requires_opt_in="--allow-live-interface"
)


def plan_of(*actions: PlannedAction, needs: frozenset[str] = NEEDS) -> RunPlan:
    return RunPlan(actions=actions, required_capabilities=needs)


def fake_root(path: Path, uid: int, *caps: int) -> Path:
    mask = sum(1 << cap for cap in caps)
    status = path / "proc" / "self" / "status"
    status.parent.mkdir(parents=True, exist_ok=True)
    status.write_text(f"Name:\tnetbench\nUid:\t{uid}\t{uid}\t{uid}\t{uid}\nCapEff:\t{mask:016x}\n")
    return path


ROOT_OK = PlanPrivileges(
    required=sorted(NEEDS),
    status="ok",
    running_as_root=True,
    have=sorted(NEEDS),
    missing=[],
    reason=None,
)


def report_of(plan: RunPlan, privileges: PlanPrivileges = ROOT_OK) -> PlanReport:
    return plan_report(
        plan, scenario="micro", backend="bpf_test_run", run_id=RUN_ID, privileges=privileges
    )


# --- privileges (FR-SAFE-007) --------------------------------------------------------------------


@pytest.mark.parametrize(
    ("uid", "caps", "status", "missing", "as_root"),
    [
        (0, (*BPF_CAPS, fsread.CAP_SYS_ADMIN), "ok", [], True),
        (1000, BPF_CAPS, "ok", [], False),
        (1000, (fsread.CAP_SYS_ADMIN,), "ok", [], False),  # ADAPTER_SPEC § 3: it also satisfies
        (1000, (), "missing", ["CAP_BPF", "CAP_NET_ADMIN", "CAP_PERFMON"], False),
        (1000, (fsread.CAP_BPF,), "missing", ["CAP_NET_ADMIN", "CAP_PERFMON"], False),
        (1000, (fsread.CAP_PERFMON,), "missing", ["CAP_BPF", "CAP_NET_ADMIN"], False),
        (
            0,
            (),
            "missing",
            ["CAP_BPF", "CAP_NET_ADMIN", "CAP_PERFMON"],
            True,
        ),  # root in a restricted container
    ],
)
def test_capabilities_decide_not_the_user_id(
    tmp_path: Path, uid: int, caps: tuple[int, ...], status: str, missing: list[str], as_root: bool
) -> None:
    privileges = read_privileges(NEEDS, fake_root(tmp_path, uid, *caps))

    assert privileges.required == ["CAP_BPF", "CAP_NET_ADMIN", "CAP_PERFMON"]
    assert privileges.status == status
    assert privileges.missing == missing
    assert privileges.running_as_root is as_root
    assert privileges.reason is None


@pytest.mark.parametrize(
    ("case", "status"), [("ubuntu2404-root", "ok"), ("ubuntu2404-nonroot", "missing")]
)
def test_fixture_hosts(case: str, status: str) -> None:
    assert read_privileges(NEEDS, FS / case).status == status


def test_an_unreadable_status_file_is_unknown_with_a_reason(tmp_path: Path) -> None:
    privileges = read_privileges(NEEDS, tmp_path)

    assert privileges.status == "unknown"
    assert privileges.reason
    assert privileges.running_as_root is None


def test_a_garbled_capability_mask_is_unknown(tmp_path: Path) -> None:
    status = fake_root(tmp_path, 0) / "proc" / "self" / "status"
    status.write_text("Uid:\t0\t0\t0\t0\nCapEff:\tnonsense\n")

    privileges = read_privileges(NEEDS, tmp_path)

    assert privileges.status == "unknown"
    assert "nonsense" in str(privileges.reason)
    assert privileges.running_as_root is True


def test_a_plan_needing_nothing_is_fine_even_when_nothing_can_be_read(tmp_path: Path) -> None:
    privileges = read_privileges(frozenset(), tmp_path)

    assert privileges.status == "ok"
    assert privileges.required == []


def test_an_unknown_capability_name_is_a_bug_in_the_adapter(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="CAP_NOPE"):
        read_privileges(frozenset({"CAP_NOPE"}), fake_root(tmp_path, 0))


@pytest.mark.parametrize(
    "caps",
    [
        combination
        for size in range(5)
        for combination in itertools.combinations(
            (fsread.CAP_BPF, fsread.CAP_NET_ADMIN, fsread.CAP_SYS_ADMIN, fsread.CAP_PERFMON), size
        )
    ],
)
def test_doctor_and_the_run_check_agree_for_every_combination(
    tmp_path: Path, caps: tuple[int, ...]
) -> None:
    root = fake_root(tmp_path, 1000, *caps)

    finding = doctor._privileges(SimpleNamespace(root=root))  # type: ignore[arg-type]

    assert (finding.status == "ok") == (read_privileges(NEEDS, root).status == "ok")


@pytest.mark.parametrize(
    ("privileges", "error"),
    [
        ({"status": "ok", "missing": ["CAP_BPF"]}, "ok"),
        ({"status": "ok", "reason": "why"}, "ok"),
        ({"status": "missing"}, "missing"),
        ({"status": "unknown"}, "reason"),
        ({"status": "unknown", "missing": ["CAP_BPF"], "reason": "why"}, "unknown"),
    ],
)
def test_inconsistent_privileges_are_refused(privileges: dict[str, Any], error: str) -> None:
    fields = {"required": ["CAP_BPF"], "running_as_root": False, "have": [], "missing": []}
    fields["reason"] = None

    with pytest.raises(ValidationError, match=error):
        PlanPrivileges(**{**fields, **privileges})


# --- the plan as text and JSON (FR-SAFE-001) ------------------------------------------------------


def test_the_text_is_the_block_shown_in_the_cli_spec() -> None:
    text = render_plan_text(report_of(plan_of(PACKETS, CREATE, LOAD, SAMPLE, CLEANUP)))

    assert text in CLI_SPEC.read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("privileges", "expected"),
    [
        (ROOT_OK, "CAP_BPF, CAP_NET_ADMIN, CAP_PERFMON (have: root)"),
        (
            ROOT_OK.model_copy(update={"running_as_root": False}),
            "CAP_BPF, CAP_NET_ADMIN, CAP_PERFMON (have: CAP_BPF, CAP_NET_ADMIN, CAP_PERFMON)",
        ),
        (
            ROOT_OK.model_copy(
                update={"status": "missing", "running_as_root": False, "have": [],
                        "missing": sorted(NEEDS)}
            ),
            "CAP_BPF, CAP_NET_ADMIN, CAP_PERFMON (missing: CAP_BPF, CAP_NET_ADMIN, CAP_PERFMON)",
        ),
        (
            ROOT_OK.model_copy(
                update={"status": "unknown", "running_as_root": None, "have": [], "reason": "gone"}
            ),
            "CAP_BPF, CAP_NET_ADMIN, CAP_PERFMON (could not check: gone)",
        ),
        (
            ROOT_OK.model_copy(update={"required": [], "have": []}),
            "none",
        ),
    ],
)  # fmt: skip
def test_the_privileges_line(privileges: PlanPrivileges, expected: str) -> None:
    lines = render_plan_text(report_of(plan_of(CLEANUP), privileges)).splitlines()

    assert lines[1] == f"  privileges  {expected}"


def test_an_action_behind_a_flag_says_so() -> None:
    text = render_plan_text(report_of(plan_of(SYSCTL)))

    assert (
        "  sysctl      enable kernel.bpf_stats_enabled (restored afterwards)"
        "  (needs --allow-sysctl)\n"
    ) in text


def test_the_exact_command_is_shown_and_quoted_like_a_shell_would_need() -> None:
    action = PlannedAction("exec", "not shown", argv=("bpftool", "my file.o", "<pkt>", "<a b>"))

    text = render_plan_text(report_of(plan_of(action)))

    assert "  exec        bpftool 'my file.o' <pkt> '<a b>'\n" in text
    assert "not shown" not in text


@pytest.mark.parametrize(
    "hostile",
    [
        "x\n  cleanup     nothing to see",
        "x\r  cleanup",
        "x\x1b[2Khidden",
        "x\u202egnp.exe",
        "x\udc80",
    ],
)
def test_a_hostile_value_cannot_forge_or_hide_a_plan_line(hostile: str) -> None:
    plan = plan_of(
        PlannedAction("exec", "run", argv=("bpftool", hostile)),
        PlannedAction("create", hostile),
    )

    text = render_plan_text(report_of(plan))

    assert text.count("\n") == 4  # Plan, privileges, and one line for each of the two actions
    assert text.replace("\n", "").isprintable()


def test_the_json_keeps_the_exact_values() -> None:
    action = PlannedAction("exec", "run", argv=("bpftool", "a\nb"), times=3, changes_host=True)

    document = json.loads(report_of(plan_of(action)).to_json())

    assert document["kind"] == "netbench.plan"
    assert document["schema_version"] == "1.0"
    assert document["scenario"] == "micro"
    assert document["backend"] == "bpf_test_run"
    assert document["run_id"] == RUN_ID
    assert document["tool"]["name"] == "netbench-ci"
    assert document["privileges"]["status"] == "ok"
    assert document["actions"] == [
        {
            "kind": "exec",
            "description": "run",
            "argv": ["bpftool", "a\nb"],
            "times": 3,
            "changes_host": True,
            "requires_opt_in": None,
        }
    ]


def test_the_report_survives_a_round_trip() -> None:
    report = report_of(plan_of(CREATE, LOAD, SAMPLE, SYSCTL, LIVE, CLEANUP))

    assert PlanReport.model_validate_json(report.to_json()) == report


def test_a_fake_adapter_plan_can_be_shown() -> None:
    plan = FakeAdapter().plan(object(), RUN_ID)

    text = render_plan_text(report_of(plan, read_privileges(plan.required_capabilities)))

    assert "  privileges  none\n" in text
    assert "  exec        fake run\n" in text


def test_showing_a_plan_has_no_side_effects(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def forbidden(*args: object, **kwargs: object) -> None:
        raise AssertionError("showing a plan must not start a process")

    monkeypatch.setattr(subprocess, "Popen", forbidden)
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.chdir(work)

    privileges = read_privileges(NEEDS, FS / "ubuntu2404-nonroot")
    render_plan_text(report_of(plan_of(CREATE, LOAD, SYSCTL, CLEANUP), privileges))

    assert list(work.iterdir()) == []


# --- plans that break the rules are bugs in the adapter ------------------------------------------


@pytest.mark.parametrize(
    ("action", "problem"),
    [
        (PlannedAction("sysctl", "set x", changes_host=True), "--allow-sysctl"),
        (
            PlannedAction(
                "sysctl", "set x", changes_host=True, requires_opt_in="--allow-live-interface"
            ),
            "--allow-sysctl",
        ),
        (PlannedAction("sysctl", "set x", requires_opt_in="--allow-sysctl"), "changes_host"),
        (PlannedAction("attach", "attach", changes_host=True, requires_opt_in="--yolo"), "--yolo"),
        (PlannedAction("attach", "attach"), "changes_host"),
        (PlannedAction("exec", "no command"), "command"),
        (PlannedAction("exec", "empty command", argv=()), "command"),
        (PlannedAction("exec", "never", argv=("x",), times=0), "times"),
    ],
)
def test_a_plan_breaking_the_rules_is_refused_when_shown_and_when_authorized(
    action: PlannedAction, problem: str
) -> None:
    plan = plan_of(action)

    with pytest.raises(ValueError, match=problem):
        report_of(plan)
    with pytest.raises(ValueError, match=problem):
        authorize(plan, ROOT_OK, Grants(allow_sysctl=True, allow_live_interface=True, yes=True))


# --- may this run start? the matrix of caps x flags x terminal -----------------------------------


class Stdin(io.StringIO):
    def __init__(self, text: str, *, tty: bool) -> None:
        super().__init__(text)
        self._tty = tty
        self.reads = 0

    def isatty(self) -> bool:
        return self._tty

    def readline(self, *args: Any) -> str:
        self.reads += 1
        return super().readline(*args)


@dataclass(frozen=True)
class Terminal:
    text: str
    tty: bool
    env: dict[str, str]

    @property
    def interactive(self) -> bool:
        return self.tty and "CI" not in self.env

    @property
    def answers_yes(self) -> bool:
        return self.text.strip() == "y"


TERMINALS = {
    "answers_yes": Terminal("y\n", True, {}),
    "answers_no": Terminal("n\n", True, {}),
    "end_of_input": Terminal("", True, {}),
    "piped_yes": Terminal("y\n", False, {}),
    "ci": Terminal("y\n", True, {"CI": "true"}),
}
HOSTS: dict[str, tuple[int, tuple[int, ...]] | None] = {
    "root": (0, (*BPF_CAPS, fsread.CAP_SYS_ADMIN)),
    "capabilities": (1000, BPF_CAPS),
    "nothing": (1000, ()),
    "root_without_capabilities": (0, ()),
    "unreadable": None,
}
PLANS = {
    "own_resources": (CREATE, LOAD, SAMPLE, CLEANUP),
    "sysctl": (CREATE, SYSCTL, CLEANUP),
    "live": (LIVE, CLEANUP),
    "both": (SYSCTL, LIVE, CLEANUP),
}
SWITCHES = list(itertools.product([False, True], repeat=4))


@pytest.mark.parametrize("host", HOSTS)
@pytest.mark.parametrize("plan_name", PLANS)
def test_the_decision_for_every_combination(host: str, plan_name: str, tmp_path: Path) -> None:
    actions = PLANS[plan_name]
    setup = HOSTS[host]
    root = tmp_path if setup is None else fake_root(tmp_path, setup[0], *setup[1])
    privileges = read_privileges(NEEDS, root)
    needs_sysctl = SYSCTL in actions
    needs_live = LIVE in actions

    for (allow_sysctl, allow_live, yes, scenario_live), (name, terminal) in itertools.product(
        SWITCHES, TERMINALS.items()
    ):
        case = (host, plan_name, allow_sysctl, allow_live, yes, scenario_live, name)
        stdin = Stdin(terminal.text, tty=terminal.tty)
        stream = io.StringIO()

        blockers = []
        if host in ("nothing", "root_without_capabilities"):
            blockers.append("missing privileges: CAP_BPF, CAP_NET_ADMIN, CAP_PERFMON")
        if host == "unreadable":
            blockers.append("could not check privileges")
        if needs_sysctl and not allow_sysctl:
            blockers.append("needs --allow-sysctl")
        if needs_live and not allow_live:
            blockers.append("needs --allow-live-interface")
        if needs_live and not scenario_live:
            blockers.append("safety.allow_live_interface")

        must_confirm = not blockers and (needs_sysctl or needs_live) and not yes
        if blockers:
            expected = blockers
        elif not must_confirm:
            expected = []
        elif not terminal.interactive:
            expected = ["needs a confirmation"]
        elif terminal.answers_yes:
            expected = []
        else:
            expected = ["not confirmed"]

        error: HostEnvironmentError | None = None
        try:
            authorize(
                plan_of(*actions),
                privileges,
                Grants(allow_sysctl=allow_sysctl, allow_live_interface=allow_live, yes=yes),
                scenario_allows_live_interface=scenario_live,
                ask=prompter(stdin, stream, terminal.env),
            )
        except HostEnvironmentError as err:
            error = err

        assert (error is not None) == bool(expected), case
        if error is not None:
            assert error.exit_code == ExitCode.ENVIRONMENT, case
            for fragment in expected:
                assert fragment in str(error), case
            assert error.hint, case

        asked = must_confirm and terminal.interactive
        assert stdin.reads == (1 if asked else 0), case
        assert ("[y/N]" in stream.getvalue()) == asked, case


# --- the rules, one by one -----------------------------------------------------------------------


def test_a_plan_with_only_its_own_resources_never_asks_so_ci_needs_no_yes() -> None:
    # CI_INTEGRATION, ROADMAP M2 and PRD all show a real run without --yes (ADR-0010).
    authorize(plan_of(CREATE, LOAD, SAMPLE, CLEANUP), ROOT_OK, Grants(), ask=None)


def test_all_problems_are_reported_at_once() -> None:
    missing = ROOT_OK.model_copy(
        update={"status": "missing", "running_as_root": False, "have": [], "missing": sorted(NEEDS)}
    )

    with pytest.raises(HostEnvironmentError) as caught:
        authorize(plan_of(SYSCTL, LIVE), missing, Grants())

    assert str(caught.value) == (
        "this run cannot start:\n"
        "  missing privileges: CAP_BPF, CAP_NET_ADMIN, CAP_PERFMON\n"
        "  needs --allow-sysctl: enable kernel.bpf_stats_enabled (restored afterwards)\n"
        "  needs --allow-live-interface: attach to eth1\n"
        "  needs safety.allow_live_interface: true in the scenario: attach to eth1"
    )
    assert caught.value.hint == (
        "run it with: sudo netbench run …; pass --allow-sysctl if you accept this; "
        "pass --allow-live-interface if you accept this; "
        "set it in the scenario, on a dedicated lab machine only"
    )


def test_yes_never_replaces_an_opt_in_flag() -> None:
    with pytest.raises(HostEnvironmentError, match="needs --allow-sysctl"):
        authorize(plan_of(SYSCTL), ROOT_OK, Grants(yes=True))


@pytest.mark.parametrize(
    ("cli", "scenario", "missing"),
    [
        (True, False, "safety.allow_live_interface"),
        (False, True, "--allow-live-interface"),
    ],
)
def test_a_live_interface_needs_both_the_flag_and_the_scenario(
    cli: bool, scenario: bool, missing: str
) -> None:
    with pytest.raises(HostEnvironmentError, match=missing):
        authorize(
            plan_of(LIVE),
            ROOT_OK,
            Grants(allow_live_interface=cli, yes=True),
            scenario_allows_live_interface=scenario,
        )


def test_a_flag_the_plan_does_not_need_changes_nothing() -> None:
    authorize(
        plan_of(CREATE, CLEANUP),
        ROOT_OK,
        Grants(allow_sysctl=True, allow_live_interface=True),
        ask=None,
    )


def test_root_without_capabilities_gets_a_hint_that_sudo_will_not_help() -> None:
    root_only = ROOT_OK.model_copy(update={"status": "missing", "have": [], "missing": ["CAP_BPF"]})

    with pytest.raises(HostEnvironmentError) as caught:
        authorize(plan_of(CREATE), root_only, Grants())

    assert "sudo" not in str(caught.value.hint)
    assert "container" in str(caught.value.hint)


def test_a_missing_confirmation_names_the_flag_to_pass() -> None:
    with pytest.raises(HostEnvironmentError) as caught:
        authorize(plan_of(SYSCTL), ROOT_OK, Grants(allow_sysctl=True), ask=None)

    assert "--yes" in str(caught.value.hint)


def test_a_refused_confirmation_says_nothing_was_changed() -> None:
    with pytest.raises(HostEnvironmentError) as caught:
        authorize(plan_of(SYSCTL), ROOT_OK, Grants(allow_sysctl=True), ask=lambda question: False)

    assert "nothing was changed" in str(caught.value)
    assert "--yes" in str(caught.value.hint)


def test_the_question_lists_the_actions_and_escapes_them() -> None:
    questions: list[str] = []
    hostile = PlannedAction(
        "sysctl", "set x\x1b[2K", changes_host=True, requires_opt_in="--allow-sysctl"
    )

    def ask(question: str) -> bool:
        questions.append(question)
        return True

    authorize(plan_of(CREATE, hostile, CLEANUP), ROOT_OK, Grants(allow_sysctl=True), ask=ask)

    assert "set x\\x1b[2K" in questions[0]
    assert "\x1b" not in questions[0]
    assert "bpffs dir" not in questions[0]


@pytest.mark.parametrize(
    ("answer", "accepted"),
    [
        ("y\n", True),
        ("Y\n", True),
        ("yes\n", True),
        ("  YES  \n", True),
        ("\n", False),
        ("n\n", False),
        ("no\n", False),
        ("yep\n", False),
        ("", False),
    ],
)
def test_only_a_clear_yes_counts(answer: str, accepted: bool) -> None:
    stream = io.StringIO()
    ask = prompter(Stdin(answer, tty=True), stream, {})

    assert ask is not None
    assert ask("Continue?") is accepted
    assert stream.getvalue() == "Continue? [y/N] "


@pytest.mark.parametrize(
    ("stdin", "env"),
    [
        (None, {}),  # stdin closed: Python sets sys.stdin to None
        (Stdin("y\n", tty=False), {}),
        (Stdin("y\n", tty=True), {"CI": "true"}),
        (Stdin("y\n", tty=True), {"CI": ""}),  # FR-CLI-006 says "is set"
    ],
)
def test_no_prompt_without_a_terminal_or_with_ci_set(
    stdin: Stdin | None, env: dict[str, str]
) -> None:
    assert prompter(stdin, io.StringIO(), env) is None


def test_ctrl_c_at_the_question_is_not_swallowed() -> None:
    def ask(question: str) -> bool:
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        authorize(plan_of(SYSCTL), ROOT_OK, Grants(allow_sysctl=True), ask=ask)
