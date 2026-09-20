# Covers: FR-CFG-008, FR-RES-003, FR-CLI-002
"""A hostile scenario or result file gets exit 2: no crash, no hang, no flood, no raw escapes.

Threats T6 and T7 in SECURITY_MODEL. These files can come from a pull request.
"""

import copy
import json
import os
import signal
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml

from netbench_ci import cli
from netbench_ci.adapters.bpf_test_run import BpfTestRunAdapter
from netbench_ci.exit_codes import ExitCode
from netbench_ci.issues import DocumentError, Issue, dedupe_sorted, printable, shown
from netbench_ci.results.io import parse_document
from netbench_ci.results.models import Result
from netbench_ci.scenario import ScenarioError, load_scenario

FIXTURES = Path(__file__).parents[1] / "fixtures"
SUCCESS = (FIXTURES / "results" / "result-v1-success.json").read_text(encoding="utf-8")
VALID_SCENARIO = (FIXTURES / "scenarios" / "valid" / "minimal.yaml").read_text(encoding="utf-8")
BACKENDS = {"bpf_test_run": BpfTestRunAdapter.info}
BIG = "1" + "0" * 400
HUGE = "1" + "0" * 5000
LONG_TEXT = "x" * 1_000_000
HEAD = "schema_version: 1\nname: x\nbackend: bpf_test_run\n"
METRIC: list[Any] = ["cases", 0, "metrics", 0]


@pytest.fixture(autouse=True)
def time_limit() -> Iterator[None]:
    def expired(signum: int, frame: object) -> None:
        raise TimeoutError("a hostile file must be refused quickly")

    previous = signal.signal(signal.SIGALRM, expired)
    signal.alarm(10)
    yield
    signal.alarm(0)
    signal.signal(signal.SIGALRM, previous)


def assert_clean(err: DocumentError) -> None:
    message = str(err)
    assert err.exit_code == ExitCode.INVALID_INPUT
    assert message.replace("\n", "").isprintable()
    assert len(message) < 100_000
    message.encode("utf-8")


# --- scenario files ------------------------------------------------------------------------------


def alias_bomb() -> str:
    lines = ["a0: &a0 [x, x, x, x, x, x, x, x, x]\n"]
    for level in range(1, 10):
        aliases = ", ".join([f"*a{level - 1}"] * 9)
        lines.append(f"a{level}: &a{level} [{aliases}]\n")
    return "".join(lines)


SCENARIOS = {
    "alias bomb under unknown keys": HEAD + alias_bomb(),
    "alias bomb in packets": HEAD + alias_bomb() + "packets: *a9\n",
    "alias bomb in name": alias_bomb() + "schema_version: 1\nname: *a9\nbackend: bpf_test_run\n",
    "recursive alias": HEAD + "packets: &p\n  - *p\n",
    "recursive alias at the top": "&t\nschema_version: 1\nself: *t\n",
    "merge key loop": HEAD + "run: &r\n  <<: *r\n",
    "nested 500 levels": "a: " + "[" * 500 + "]" * 500,
    "nested 500 block levels": "".join(" " * level + "a:\n" for level in range(500)),
    "schema version of 5000 digits": f"schema_version: {HUGE}\nname: x\nbackend: bpf_test_run\n",
    "threshold of 5000 digits": HEAD + f"thresholds:\n  default:\n    regression_pct: {HUGE}\n",
    "threshold of 400 digits": HEAD + f"thresholds:\n  default:\n    regression_pct: {BIG}\n",
    "cpu of 400 digits": HEAD + f"run:\n  cpu: {BIG}\n",
    "impossible date": "schema_version: 2026-13-45\nname: x\nbackend: bpf_test_run\n",
    "impossible date under an unknown key": HEAD + "when: 2026-02-31\n",
    "impossible time": HEAD + "when: 2026-01-01 25:61:61\n",
    "infinity": HEAD + "noise:\n  max_cv_pct: .inf\n",
    "python tag": HEAD + 'x: !!python/object/apply:os.system ["true"]\n',
    "object with a NUL byte": HEAD + 'program:\n  object: "a\\0b.o"\n',
    "object with a very long name": HEAD + "program:\n  object: " + "a" * 100_000 + ".o\n",
    "object with a lone surrogate": HEAD + 'program:\n  object: "\\uD800.o"\n',
    "object with an escape": HEAD + 'program:\n  object: "\\e[2Khidden.o"\n',
    "frame file with a NUL byte": (HEAD + 'packets:\n  - name: a\n    file: "a\\0b"\n'),
    "frame file with a very long name": (
        HEAD + "packets:\n  - name: a\n    file: " + "a" * 100_000 + "\n"
    ),
    "description with a lone surrogate": HEAD + 'description: "\\uD800"\n',
    "superscript key": HEAD + "²: 1\n",
    "key of 5000 digits": HEAD + "9" * 5000 + ": 1\n",
    "key with an escape": HEAD + '"\\e[2Khidden": 1\n',
    "key of 20000 characters": HEAD + "k" * 20_000 + ": 1\n",
    "value of 20000 characters": HEAD + "name2: " + "x" * 20_000 + "\n",
    "3000 unknown keys": HEAD + "".join(f"k{index}: 1\n" for index in range(3000)),
}


@pytest.fixture
def scenario_file(tmp_path: Path, request: pytest.FixtureRequest) -> Path:
    path = tmp_path / "scenario.yaml"
    path.write_text(SCENARIOS[request.param], encoding="utf-8")
    return path


@pytest.mark.parametrize("scenario_file", SCENARIOS, indirect=True)
def test_a_hostile_scenario_is_refused_with_clean_output(scenario_file: Path) -> None:
    with pytest.raises(ScenarioError) as caught:
        load_scenario(scenario_file, backends=BACKENDS)

    assert_clean(caught.value)


@pytest.mark.parametrize("scenario_file", SCENARIOS, indirect=True)
def test_validate_exits_2_on_a_hostile_scenario(
    scenario_file: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["validate", str(scenario_file)]) == ExitCode.INVALID_INPUT
    captured = capsys.readouterr()
    assert captured.err.startswith("error: ")
    assert "crash" not in captured.err


@pytest.mark.parametrize("scenario_file", SCENARIOS, indirect=True)
def test_validate_json_stays_one_document_on_a_hostile_scenario(
    scenario_file: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["validate", str(scenario_file), "--json"]) == ExitCode.INVALID_INPUT

    document = json.loads(capsys.readouterr().out)

    assert document["valid"] is False
    assert document["errors"]


def test_aliases_are_refused_with_a_reason(tmp_path: Path) -> None:
    path = tmp_path / "scenario.yaml"
    path.write_text(VALID_SCENARIO + "other: &value 1\nagain: *value\n", encoding="utf-8")

    with pytest.raises(ScenarioError, match=r"line \d+, column \d+: .*aliases"):
        load_scenario(path, backends=BACKENDS)


def test_an_unused_anchor_is_harmless(tmp_path: Path) -> None:
    (tmp_path / "xdp.bpf.o").write_bytes(b"\x7fELF")
    path = tmp_path / "scenario.yaml"
    path.write_text(VALID_SCENARIO.replace("\nname: ", "\nname: &name ", 1), encoding="utf-8")
    assert "&name" in path.read_text(encoding="utf-8")

    try:
        load_scenario(path, backends=BACKENDS)
    except ScenarioError as err:
        assert "aliases" not in str(err)


def test_too_deep_nesting_says_so(tmp_path: Path) -> None:
    path = tmp_path / "scenario.yaml"
    path.write_text(SCENARIOS["nested 500 levels"], encoding="utf-8")

    with pytest.raises(ScenarioError, match="nested too deeply"):
        load_scenario(path, backends=BACKENDS)


@pytest.mark.parametrize("key", ["schema version of 5000 digits", "impossible date"])
def test_an_unreadable_value_is_named_without_python_internals(tmp_path: Path, key: str) -> None:
    path = tmp_path / "scenario.yaml"
    path.write_text(SCENARIOS[key], encoding="utf-8")

    with pytest.raises(ScenarioError) as caught:
        load_scenario(path, backends=BACKENDS)

    assert "too many digits" in str(caught.value)
    assert "sys.set_int_max_str_digits" not in str(caught.value)


def test_a_path_that_cannot_exist_points_at_its_field(tmp_path: Path) -> None:
    path = tmp_path / "scenario.yaml"
    path.write_text(SCENARIOS["object with a NUL byte"], encoding="utf-8")

    with pytest.raises(ScenarioError) as caught:
        load_scenario(path, backends=BACKENDS)

    assert any(issue.path == "program.object" for issue in caught.value.issues)


@pytest.mark.parametrize("extra", [[], ["--json"]], ids=["text", "json"])
def test_a_file_name_that_is_not_utf8_does_not_crash_validate(
    tmp_path: Path, extra: list[str]
) -> None:
    (tmp_path / "xdp.bpf.o").write_bytes(b"\x7fELF")
    name = os.fsencode(tmp_path) + b"/odd\xff.yaml"
    Path(os.fsdecode(name)).write_text(HEAD + "program:\n  object: xdp.bpf.o\n", encoding="utf-8")

    # Fixed argv with our own interpreter; no shell.
    run = subprocess.run(  # noqa: S603
        [
            os.fsencode(sys.executable),
            b"-m",
            b"netbench_ci",
            b"validate",
            name,
            *map(os.fsencode, extra),
        ],
        capture_output=True,
        check=False,
    )

    assert run.returncode in (ExitCode.OK, ExitCode.INVALID_INPUT), run.stderr
    assert b"crash" not in run.stderr
    if extra:
        assert json.loads(run.stdout)["file"].endswith("odd\\udcff.yaml")


def test_a_scenario_file_with_a_very_long_name_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["validate", str(tmp_path / ("a" * 5000))]) == ExitCode.INVALID_INPUT


# --- result files --------------------------------------------------------------------------------


def with_value(field: list[Any], raw: str) -> bytes:
    """The success fixture with one value replaced by raw JSON text."""
    document = json.loads(SUCCESS)
    node = document
    for key in field[:-1]:
        node = node[key]
    node[field[-1]] = "@@sentinel@@"
    return json.dumps(document).replace('"@@sentinel@@"', raw).encode("utf-8")


RESULTS = {
    "metric value of 400 digits": with_value([*METRIC, "values", 0], BIG),
    "negative metric value of 400 digits": with_value([*METRIC, "values", 0], "-" + BIG),
    "warm-up value of 400 digits": with_value([*METRIC, "warmup_values", 0], BIG),
    "metric value of 5000 digits": with_value([*METRIC, "values", 0], HUGE),
    "summary number of 400 digits": with_value([*METRIC, "summary", "median"], BIG),
    "summary number of 5000 digits": with_value([*METRIC, "summary", "median"], HUGE),
    "sample count of 400 digits": with_value([*METRIC, "summary", "n"], BIG),
    "exit code of 400 digits": with_value(["run", "exit_code"], BIG),
    "1e999": with_value([*METRIC, "values", 0], "1e999"),
    "NaN": with_value([*METRIC, "values", 0], "NaN"),
    "schema version of 5000 digits": with_value(["schema_version"], '"' + "9" * 5000 + '.0"'),
    "schema version of a megabyte": with_value(["schema_version"], '"' + LONG_TEXT + '"'),
    "kind is a list": with_value(["kind"], "[1]"),
    "kind is a mapping": with_value(["kind"], "{}"),
    "kind of a megabyte": with_value(["kind"], '"' + LONG_TEXT + '"'),
    "kind with an escape": with_value(["kind"], '"\\u001b[2Khidden"'),
    "baseline holding a result whose kind is a list": json.dumps(
        {"kind": "netbench.baseline", "schema_version": "1.0", "result": {"kind": ["x"]}}
    ).encode("utf-8"),
    "lone surrogate": with_value(["tool", "version"], '"\\ud800"'),
    "lone surrogate in a key": SUCCESS.replace('"kind"', '"\\ud800": 1, "kind"', 1).encode(),
    "superscript key": SUCCESS.replace('"kind"', '"²": 1, "kind"', 1).encode("utf-8"),
    "key of 5000 digits": SUCCESS.replace('"kind"', '"' + "9" * 5000 + '": 1, "kind"', 1).encode(),
    "key with an escape": SUCCESS.replace('"kind"', '"\\u001b[2Khidden": 1, "kind"', 1).encode(),
    "key of a megabyte": SUCCESS.replace('"kind"', '"' + LONG_TEXT + '": 1, "kind"', 1).encode(),
    "nested 200000 levels": b"[" * 200_000 + b"]" * 200_000,
    "nested 200000 mappings": b'{"a":' * 200_000 + b"1" + b"}" * 200_000,
    "nested 100000 levels inside": with_value([*METRIC, "values"], "[" * 100_000 + "]" * 100_000),
    "not UTF-8": b'{"kind": "\xff"}',
    "empty": b"",
    "a number": b"1",
}


@pytest.mark.parametrize("name", RESULTS)
def test_a_hostile_result_is_refused_with_clean_output(name: str) -> None:
    with pytest.raises(DocumentError) as caught:
        parse_document(RESULTS[name], source="result.json")

    assert_clean(caught.value)


@pytest.mark.parametrize("field", [[*METRIC, "status"], [*METRIC, "values", 0], ["kind"]])
@pytest.mark.parametrize("depth", [10, 100, 500, 900, 2000, 5000])
def test_nesting_of_any_depth_inside_a_field_is_refused(depth: int, field: list[Any]) -> None:
    data = with_value(field, "[" * depth + "]" * depth)

    with pytest.raises(DocumentError) as caught:
        parse_document(data, source="result.json")

    assert_clean(caught.value)


def test_the_error_for_a_long_number_is_about_the_number() -> None:
    with pytest.raises(DocumentError, match="too many digits"):
        parse_document(RESULTS["metric value of 5000 digits"], source="result.json")
    with pytest.raises(DocumentError, match="too large"):
        parse_document(RESULTS["metric value of 400 digits"], source="result.json")


def test_a_big_number_that_fits_a_float_is_still_a_number() -> None:
    data = with_value([*METRIC, "warmup_values", 0], "1" + "0" * 300)

    model = parse_document(data, source="result.json")

    assert isinstance(model, Result)
    assert model.cases[0].metrics[0].warmup_values[0] == 1e300


# --- every field, every kind of bad value ---------------------------------------------------------

BAD_VALUES: list[Any] = [
    None,
    True,
    0,
    -1,
    1e300,
    10**400,
    "",
    "x" * 5000,
    "a\x00b",
    "\x1b[2K",
    "²",
    [],
    [[]],
    {},
    {"a": 1},
    [None],
    ["a", 1],
]


def paths_of(node: Any, prefix: tuple[Any, ...] = ()) -> Iterator[tuple[Any, ...]]:
    """Every value in a document, using only the first entry of each list."""
    if prefix:
        yield prefix
    if isinstance(node, dict):
        for key, value in node.items():
            yield from paths_of(value, (*prefix, key))
    elif isinstance(node, list) and node:
        yield from paths_of(node[0], (*prefix, 0))


def replaced(document: Any, path: tuple[Any, ...], value: Any) -> Any:
    changed = copy.deepcopy(document)
    node = changed
    for key in path[:-1]:
        node = node[key]
    node[path[-1]] = value
    return changed


def values_for(position: int, count: int) -> list[Any]:
    """A few bad values per field, rotating so each one meets many fields.

    Trying every value on every field takes about a minute, too slow for each test run. That full
    cross product passed on Python 3.11 to 3.13 (checked by hand).
    """
    return [BAD_VALUES[(position + offset) % len(BAD_VALUES)] for offset in range(count)]


SCENARIO_PATH = FIXTURES / "scenarios" / "valid" / "micro-parse-drop.yaml"
SCENARIO_DOCUMENT = yaml.safe_load(SCENARIO_PATH.read_text(encoding="utf-8"))
RESULT_DOCUMENT = json.loads(SUCCESS)


def test_no_bad_value_in_any_scenario_field_can_crash_the_loader(tmp_path: Path) -> None:
    path = tmp_path / "scenario.yaml"
    tried = 0
    for position, field in enumerate(paths_of(SCENARIO_DOCUMENT)):
        for value in values_for(position, 3):
            document = replaced(SCENARIO_DOCUMENT, field, value)
            path.write_text(yaml.safe_dump(document), encoding="utf-8")
            try:
                load_scenario(path, backends=BACKENDS)
            except ScenarioError as err:
                assert_clean(err)
            tried += 1

    assert tried > 50


def test_no_bad_value_in_any_result_field_can_crash_the_loader() -> None:
    tried = 0
    for position, field in enumerate(paths_of(RESULT_DOCUMENT)):
        for value in values_for(position, 1):
            data = json.dumps(replaced(RESULT_DOCUMENT, field, value)).encode("utf-8")
            try:
                parse_document(data, source="result.json")
            except DocumentError as err:
                assert_clean(err)
            tried += 1

    assert tried > 100


# --- the messages themselves ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("plain text", "plain text"),
        ("naïve … é", "naïve … é"),
        ("a\nb", "a\\nb"),
        ("a\rb", "a\\rb"),
        ("\x1b[2K", "\\x1b[2K"),
        ("\u202e", "\\u202e"),
        ("\ud800", "\\ud800"),
    ],
)
def test_printable_escapes_only_what_could_forge_or_hide_output(text: str, expected: str) -> None:
    assert printable(text) == expected


def test_every_issue_is_cleaned_and_capped() -> None:
    error = DocumentError(
        "file", [Issue("path\x1b" + "p" * 5000, "problem\n" + "q" * 5000, "hint\x07" + "h" * 5000)]
    )

    issue = error.issues[0]
    for text in (issue.path, issue.problem, str(issue.hint)):
        assert text.isprintable()
        assert len(text) < 600
        assert text.endswith("…")


def test_the_message_lists_100_issues_and_keeps_them_all() -> None:
    issues = [Issue(f"key{index}", "unknown key") for index in range(250)]

    error = DocumentError("file", issues)

    lines = str(error).splitlines()
    assert lines[0] == "file: 250 errors"
    assert lines[100] == "  key99: unknown key"
    assert lines[101] == "  ... and 150 more"
    assert len(lines) == 102
    assert len(error.issues) == 250


def test_exactly_100_issues_need_no_summary_line() -> None:
    error = DocumentError("file", [Issue(f"key{index}", "x") for index in range(100)])

    assert "more" not in str(error)


class Unshowable:
    def __repr__(self) -> str:
        raise RecursionError


@pytest.mark.parametrize("value", [Unshowable(), 10**5000], ids=["recursion", "huge integer"])
def test_a_value_that_cannot_be_shown_does_not_crash_the_message(value: object) -> None:
    assert "too large" in shown(value)


@pytest.mark.parametrize("path", ["²", "x²y", "٣", "9" * 5000, "a1b22", ""])
def test_sorting_issues_copes_with_any_key(path: str) -> None:
    issues = [Issue(path, "x"), Issue("a10", "x"), Issue("a9", "x"), Issue("run", "x")]

    ordered = [issue.path for issue in dedupe_sorted(issues)]

    assert ordered.index("a9") < ordered.index("a10")
    assert set(ordered) == {path, "a10", "a9", "run"}
