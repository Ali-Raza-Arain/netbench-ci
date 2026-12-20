# Covers: FR-CFG-010, ADR-0009
"""Built-in scenarios (SCENARIO_SPEC § 6): the ``builtin:<name>`` resolver and the shipped files.

The resolver runs against a fixture ``_builtin`` tree laid out like the wheel: the repository's
``scenarios/`` and stand-in objects in ``bpf/build/`` (only the ELF magic is checked when loading).
"""

import json
import os
import re
import shutil
import sys
from collections.abc import Callable
from pathlib import Path

import pytest

import netbench_ci
from netbench_ci import cli, scenario
from netbench_ci.adapters.base import Direction
from netbench_ci.adapters.bpf_test_run import BpfTestRunAdapter
from netbench_ci.adapters.lab_veth import LabVethAdapter
from netbench_ci.errors import HostEnvironmentError
from netbench_ci.exit_codes import ExitCode
from netbench_ci.scenario import (
    BuiltinScenario,
    LoadedScenario,
    ScenarioError,
    builtin_names,
    builtin_root_for,
    is_builtin,
    load_scenario,
    packaged_builtin_root,
    resolve_builtin,
)

REPO = Path(__file__).parents[2]
MICRO = ["micro-xdp-drop", "micro-xdp-parse-drop", "micro-xdp-pass"]
LAB = ["lab-xdp-drop", "lab-xdp-parse-drop", "lab-xdp-parse-drop-max"]
NAMES = [*LAB, *MICRO]
LISTED = f"available: {', '.join(NAMES)}"
STAND_IN = REPO / "tests/fixtures/scenarios/objects/xdp_dummy.bpf.o"
BACKENDS = {"bpf_test_run": BpfTestRunAdapter.info, "lab_veth": LabVethAdapter.info}


def make_root(path: Path) -> Path:
    """A ``_builtin`` tree like the wheel's: the shipped scenarios and one object per program."""
    root = path / "_builtin"
    shutil.copytree(REPO / "scenarios", root / "scenarios")
    (root / "bpf/build").mkdir(parents=True)
    for source in (REPO / "bpf").glob("*.bpf.c"):
        shutil.copy(STAND_IN, root / "bpf/build" / source.name.replace(".bpf.c", ".bpf.o"))
    return root


@pytest.fixture
def root(tmp_path: Path) -> Path:
    return make_root(tmp_path)


def resolve(argument: str, root: Path | None, byteorder: str = "little") -> BuiltinScenario:
    return resolve_builtin(argument, root=root, byteorder=byteorder)


def load_builtin(name: str, root: Path) -> LoadedScenario:
    found = resolve(f"builtin:{name}", root)
    return load_scenario(
        found.path, backends=BACKENDS, source=f"builtin:{name}", builtin_root=found.root
    )


# --- the resolver -------------------------------------------------------------------------------


def test_a_valid_name_resolves_to_its_file(root: Path) -> None:
    found = resolve("builtin:micro-xdp-pass", root)

    assert found.path == root / "scenarios/micro-xdp-pass.yaml"
    assert found.root == root


def test_is_builtin() -> None:
    assert is_builtin("builtin:micro-xdp-pass")
    assert is_builtin("builtin:")
    assert not is_builtin("scenarios/micro-xdp-pass.yaml")
    assert not is_builtin("./builtin:micro-xdp-pass")


MALFORMED = [
    "../escape",
    "../scenarios/micro-xdp-pass",
    "/etc/passwd",
    "sub/dir",
    "",
    "UPPER",
    "under_score",
    "with space",
    "-leading-dash",
    "micro-xdp-pass.yaml",
    "micro-xdp-pass\n",
    "nul\x00byte",
    "ünïcode",
    "a" * 65,
]


@pytest.fixture
def looked_at(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Every path passed to ``os.stat``, ``os.lstat``, ``os.listdir`` or ``os.scandir``."""
    seen: list[str] = []

    def spy(original: Callable[..., object]) -> Callable[..., object]:
        def wrapper(path: object = ".", *args: object, **kwargs: object) -> object:
            seen.append(str(path))
            return original(path, *args, **kwargs)

        return wrapper

    for name in ("stat", "lstat", "listdir", "scandir"):
        monkeypatch.setattr(os, name, spy(getattr(os, name)))
    return seen


@pytest.mark.parametrize("name", MALFORMED, ids=repr)
def test_a_malformed_name_is_refused_before_it_reaches_the_filesystem(
    root: Path, name: str, looked_at: list[str]
) -> None:
    listing = {str(root / "scenarios"), *(str(p) for p in (root / "scenarios").iterdir())}
    looked_at.clear()

    with pytest.raises(ScenarioError) as caught:
        resolve(f"builtin:{name}", root)

    # Only the listing (for the hint) was read; no path was built from the name.
    assert str(root / "scenarios") in looked_at  # the spy works
    assert set(looked_at) <= listing
    assert caught.value.exit_code == ExitCode.INVALID_INPUT
    (issue,) = caught.value.issues
    assert issue.path == ""
    assert issue.problem.endswith("is not a valid built-in scenario name")
    assert issue.hint is not None
    assert issue.hint.startswith("names use lowercase letters, digits and '-'")
    assert issue.hint.endswith(LISTED)


def test_a_malformed_name_never_shows_raw_control_characters(root: Path) -> None:
    with pytest.raises(ScenarioError) as caught:
        resolve("builtin:x\x1b[31m\nforged", root)

    assert "\x1b" not in caught.value.message
    assert "\n  forged" not in caught.value.message


def test_an_unknown_name_lists_the_available_ones(root: Path) -> None:
    with pytest.raises(ScenarioError) as caught:
        resolve("builtin:micro-xdp-nope", root)

    assert caught.value.exit_code == ExitCode.INVALID_INPUT
    (issue,) = caught.value.issues
    assert issue.problem == "there is no built-in scenario named 'micro-xdp-nope'"
    assert issue.hint == LISTED


def test_the_listing_holds_only_yaml_files_with_valid_names(root: Path) -> None:
    scenarios = root / "scenarios"
    (scenarios / "README.md").write_text("not a scenario")
    (scenarios / "Bad_Name.yaml").write_text("")
    (scenarios / ".hidden.yaml").write_text("")
    (scenarios / "a-directory.yaml").mkdir()

    assert builtin_names(root) == NAMES
    with pytest.raises(ScenarioError, match="no built-in scenario named 'a-directory'"):
        resolve("builtin:a-directory", root)


def test_an_empty_scenarios_directory_lists_none(tmp_path: Path) -> None:
    (tmp_path / "scenarios").mkdir()

    with pytest.raises(ScenarioError) as caught:
        resolve("builtin:micro-xdp-pass", tmp_path)

    assert caught.value.issues[0].hint == "available: none"


@pytest.mark.parametrize("layout", ["missing", "empty", "a-file"])
def test_a_missing_data_directory_is_an_environment_error(tmp_path: Path, layout: str) -> None:
    root = tmp_path / "_builtin"
    if layout == "empty":
        root.mkdir()
    elif layout == "a-file":
        root.write_text("")

    with pytest.raises(HostEnvironmentError) as caught:
        resolve("builtin:micro-xdp-pass", root)

    assert caught.value.exit_code == ExitCode.ENVIRONMENT
    assert caught.value.message.startswith("built-in scenarios are not installed")
    assert caught.value.hint == (
        "in a source checkout, run make -C bpf and use scenarios/micro-xdp-pass.yaml"
    )


def test_without_a_packaged_directory_it_is_an_environment_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(scenario, "packaged_builtin_root", lambda: None)

    with pytest.raises(HostEnvironmentError, match="not installed"):
        resolve_builtin("builtin:micro-xdp-pass")


def test_a_malformed_name_is_an_input_error_even_without_the_data(tmp_path: Path) -> None:
    with pytest.raises(ScenarioError) as caught:
        resolve("builtin:../x", tmp_path / "missing")

    assert caught.value.issues[0].hint == (
        "names use lowercase letters, digits and '-', starting with a letter or digit, at most 64"
    )


def test_by_default_it_looks_in_the_package(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    package = Path(netbench_ci.__file__).parent
    assert packaged_builtin_root() == builtin_root_for(package)

    monkeypatch.setattr(scenario, "packaged_builtin_root", lambda: root)

    assert resolve_builtin("builtin:micro-xdp-pass").root == root


def checkout(tmp_path: Path, *, pyproject: bool = True, scenarios: bool = True) -> Path:
    package = tmp_path / "src" / "netbench_ci"
    package.mkdir(parents=True)
    if pyproject:
        (tmp_path / "pyproject.toml").write_text("")
    if scenarios:
        (tmp_path / "scenarios").mkdir()
    return package


def test_a_wheel_install_uses_its_builtin_directory(tmp_path: Path) -> None:
    package = checkout(tmp_path)
    (package / "_builtin").mkdir()

    assert builtin_root_for(package) == package / "_builtin"


def test_a_source_checkout_uses_its_own_root(tmp_path: Path) -> None:
    # An editable install runs from src/ and has no _builtin (T4.7).
    assert builtin_root_for(checkout(tmp_path)) == tmp_path


@pytest.mark.parametrize("missing", ["pyproject", "scenarios"])
def test_something_that_is_not_a_checkout_keeps_the_missing_builtin_directory(
    tmp_path: Path, missing: str
) -> None:
    package = checkout(tmp_path, **{missing: False})

    assert builtin_root_for(package) == package / "_builtin"


def test_a_package_outside_src_is_never_taken_for_a_checkout(tmp_path: Path) -> None:
    package = tmp_path / "lib" / "netbench_ci"
    package.mkdir(parents=True)
    (tmp_path / "pyproject.toml").write_text("")
    (tmp_path / "scenarios").mkdir()

    assert builtin_root_for(package) == package / "_builtin"


def test_this_checkout_resolves_its_own_builtin_scenarios() -> None:
    found = resolve_builtin("builtin:micro-xdp-pass")

    assert found.root == Path(netbench_ci.__file__).parents[2]
    assert found.path == found.root / "scenarios" / "micro-xdp-pass.yaml"


@pytest.mark.parametrize("name", ["micro-xdp-pass", "micro-xdp-nope"])
def test_a_big_endian_host_is_an_environment_error(root: Path, name: str) -> None:
    with pytest.raises(HostEnvironmentError) as caught:
        resolve(f"builtin:{name}", root, byteorder="big")

    assert caught.value.exit_code == ExitCode.ENVIRONMENT
    assert "little-endian" in caught.value.message
    assert caught.value.hint == (
        f"build the samples from source (make -C bpf) and use scenarios/{name}.yaml"
    )


def test_the_byte_order_defaults_to_the_hosts(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "byteorder", "big")

    with pytest.raises(HostEnvironmentError, match="little-endian"):
        resolve_builtin("builtin:micro-xdp-pass", root=root)


# --- the shipped scenarios ----------------------------------------------------------------------


def test_the_shipped_scenarios_are_the_planned_ones(root: Path) -> None:
    assert sorted(p.stem for p in (REPO / "scenarios").iterdir()) == NAMES
    assert builtin_names(root) == NAMES


@pytest.mark.parametrize("name", NAMES)
def test_a_shipped_scenario_is_valid_and_portable(root: Path, name: str) -> None:
    loaded = load_builtin(name, root)
    n = loaded.normalized

    assert n.name == name
    assert loaded.source == f"builtin:{name}"
    assert loaded.builtin_root == root
    assert loaded.warnings == ()
    assert n.run.cpu is None  # it may not exist on every host: users pin with --cpu
    assert n.program is not None
    assert n.program.object == f"../bpf/build/{n.program.name}.bpf.o"
    assert loaded.object_path == (root / "bpf/build" / f"{n.program.name}.bpf.o").resolve()


DROP_PORT = int(
    re.search(  # type: ignore[union-attr]
        r"#define DROP_UDP_PORT (\d+)", (REPO / "bpf/xdp_parse.h").read_text()
    ).group(1)
)


def expected_action(program: str, template: str, fields: dict[str, object]) -> str:
    """What the sample program returns for a packet (bpf/*.bpf.c)."""
    if program == "xdp_pass":
        return "XDP_PASS"
    if program == "xdp_drop":
        return "XDP_DROP"
    assert program == "xdp_parse_drop"
    is_udp = template.endswith("_udp")
    return "XDP_DROP" if is_udp and fields["dst_port"] == DROP_PORT else "XDP_PASS"


@pytest.mark.parametrize("name", MICRO)
def test_every_packet_expects_what_the_program_does(root: Path, name: str) -> None:
    # A wrong expect_action is exit 4 at run time; the VM run (T2.10) proves the real objects.
    loaded = load_builtin(name, root)
    n = loaded.normalized
    assert n.program is not None
    source = (REPO / "bpf" / f"{n.program.name}.bpf.c").read_text()
    assert f"int {n.program.name}(struct xdp_md *ctx)" in source

    for packet in n.packets:
        assert packet.template is not None
        assert packet.expect_action == expected_action(
            n.program.name, packet.template, packet.fields
        )


def test_parse_drop_has_a_packet_for_each_decision(root: Path) -> None:
    actions = {
        p.expect_action for p in load_builtin("micro-xdp-parse-drop", root).normalized.packets
    }

    assert actions == {"XDP_DROP", "XDP_PASS"}


@pytest.mark.parametrize(
    ("name", "rate", "gating"),
    [
        ("lab-xdp-drop", 200_000, {"dut_napi_ns_per_packet"}),
        ("lab-xdp-parse-drop", 200_000, {"dut_napi_ns_per_packet", "prog_run_ns_per_packet"}),
        ("lab-xdp-parse-drop-max", None, {"dut_rx_pps"}),
    ],
)
def test_a_lab_scenario_gates_on_what_its_rate_can_show(
    root: Path, name: str, rate: int | None, gating: set[str]
) -> None:
    loaded = load_builtin(name, root)
    n = loaded.normalized
    assert n.lab is not None
    assert n.traffic is not None

    assert n.backend == "lab_veth"
    assert (n.lab.generator_cpus, n.lab.dut_cpus) == ([1], [2])  # CPU 0 is left to the system
    assert n.traffic.rate_pps == rate
    assert n.traffic.packet.fields["dst_port"] == DROP_PORT  # so that every program drops it
    directions = {m.name: m.direction for m in LabVethAdapter().metrics_for(loaded)}
    assert set(n.metrics) == gating
    assert Direction.INFORMATIONAL not in {directions[metric] for metric in gating}


# --- through the command line -------------------------------------------------------------------


@pytest.fixture
def packaged(root: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(scenario, "packaged_builtin_root", lambda: root)
    return root


def test_validate_takes_a_builtin_name(packaged: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["validate", "builtin:micro-xdp-parse-drop"]) == 0

    out, err = capsys.readouterr()
    lines = out.splitlines()
    assert lines[0] == "builtin:micro-xdp-parse-drop: valid"
    assert "  program:   xdp_parse_drop (xdp) in ../bpf/build/xdp_parse_drop.bpf.o" in lines
    assert err == ""


def test_validate_json_never_shows_the_install_path(
    packaged: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["validate", "builtin:micro-xdp-pass", "--json"]) == 0

    out = capsys.readouterr().out
    report = json.loads(out)
    assert report["file"] == "builtin:micro-xdp-pass"
    assert report["valid"] is True
    assert str(packaged.parent) not in out


def test_validate_json_reports_a_malformed_name(
    packaged: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["validate", "builtin:../x", "--json"]) == 2

    report = json.loads(capsys.readouterr().out)
    assert report["valid"] is False
    assert report["file"] == "builtin:../x"
    assert report["errors"][0]["problem"] == "'../x' is not a valid built-in scenario name"
    assert report["errors"][0]["hint"].endswith(LISTED)


def test_validate_lists_the_names_for_an_unknown_one(
    packaged: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["validate", "builtin:micro-xdp"]) == 2

    err = capsys.readouterr().err
    assert "error: builtin:micro-xdp: 1 error" in err
    assert "there is no built-in scenario named 'micro-xdp'" in err
    assert f"hint: {LISTED}" in err


@pytest.mark.parametrize("command", ["validate", "run"])
def test_without_packaged_data_the_hint_names_the_source_file(
    command: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(scenario, "packaged_builtin_root", lambda: None)
    argv = [command, "builtin:micro-xdp-pass", *(["--dry-run"] if command == "run" else [])]

    assert cli.main(argv) == 3

    out, err = capsys.readouterr()
    assert out == ""
    assert "error: built-in scenarios are not installed" in err
    assert (
        "hint: in a source checkout, run make -C bpf and use scenarios/micro-xdp-pass.yaml" in err
    )


def test_a_big_endian_host_cannot_use_them(
    packaged: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(sys, "byteorder", "big")

    assert cli.main(["validate", "builtin:micro-xdp-pass"]) == 3

    assert "little-endian" in capsys.readouterr().err
