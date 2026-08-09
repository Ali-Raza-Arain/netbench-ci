# Covers: FR-CI-001
"""``ExitCode`` matches the CLI_SPEC table, and ``most_severe`` follows its precedence rule."""

import re
from pathlib import Path

import pytest

from netbench_ci.exit_codes import PRECEDENCE, ExitCode, most_severe

CLI_SPEC = Path(__file__).parents[2] / "docs" / "design" / "CLI_SPEC.md"
needs_spec = pytest.mark.skipif(not CLI_SPEC.exists(), reason="docs/ is not shipped in the sdist")


def spec_section() -> str:
    text = CLI_SPEC.read_text(encoding="utf-8")
    return text[text.index("## Exit codes") :]


@needs_spec
def test_codes_match_the_cli_spec_table() -> None:
    rows = re.findall(r"^\|\s*(\d+)\s*\|\s*`([A-Z_]+)`\s*\|", spec_section(), re.MULTILINE)
    assert {member.name: member.value for member in ExitCode} == {
        name: int(code) for code, name in rows
    }


@needs_spec
def test_precedence_matches_the_cli_spec() -> None:
    match = re.search(r"Precedence when several apply: ([\d >]+)\.", spec_section())
    assert match is not None
    assert [int(code) for code in match.group(1).split(">")] == list(PRECEDENCE)


def test_precedence_lists_every_code_once() -> None:
    assert sorted(PRECEDENCE) == sorted(ExitCode)


@pytest.mark.parametrize(
    ("codes", "expected"),
    [
        ([], ExitCode.OK),
        ([ExitCode.OK], ExitCode.OK),
        ([ExitCode.OK, ExitCode.INCONCLUSIVE], ExitCode.INCONCLUSIVE),
        ([ExitCode.INCONCLUSIVE, ExitCode.REGRESSION], ExitCode.REGRESSION),
        ([ExitCode.REGRESSION, ExitCode.INVALID_INPUT], ExitCode.INVALID_INPUT),
        ([ExitCode.BACKEND_FAILURE, ExitCode.ENVIRONMENT], ExitCode.BACKEND_FAILURE),
        ([ExitCode.BACKEND_FAILURE, ExitCode.INTERNAL_ERROR], ExitCode.INTERNAL_ERROR),
        ([ExitCode.INTERNAL_ERROR, ExitCode.CLEANUP_FAILED], ExitCode.CLEANUP_FAILED),
        ([ExitCode.CLEANUP_FAILED, ExitCode.INTERRUPTED], ExitCode.INTERRUPTED),
    ],
)
def test_most_severe_follows_precedence(codes: list[ExitCode], expected: ExitCode) -> None:
    assert most_severe(codes) is expected
