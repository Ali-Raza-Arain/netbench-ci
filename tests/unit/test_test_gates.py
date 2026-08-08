# Covers: NFR-MNT-005 (test tooling), TESTING_STRATEGY § 7 (privileged/lab opt-in)
"""The ``privileged`` and ``lab`` markers are registered, deselected by default and root-gated."""

from pathlib import Path

import pytest

pytest_plugins = ["pytester"]

ROOT_CONFTEST = Path(__file__).parents[1] / "conftest.py"
MARKER_ENV = [("privileged", "NETBENCH_PRIVILEGED_TESTS"), ("lab", "NETBENCH_LAB_TESTS")]


def test_markers_are_registered(pytestconfig: pytest.Config) -> None:
    registered = {line.split(":", 1)[0] for line in pytestconfig.getini("markers")}
    assert {"privileged", "lab"} <= registered


def test_privileged_and_lab_are_deselected_by_default(pytestconfig: pytest.Config) -> None:
    assert "not privileged and not lab" in " ".join(pytestconfig.getini("addopts"))


@pytest.fixture
def gated(pytester: pytest.Pytester) -> pytest.Pytester:
    """A throwaway project using the real root conftest and one test per marker."""
    pytester.makeconftest(ROOT_CONFTEST.read_text(encoding="utf-8"))
    pytester.makeini("[pytest]\nmarkers =\n    privileged: x\n    lab: x\n")
    pytester.makepyfile(
        """
        import pytest

        @pytest.mark.privileged
        def test_privileged():
            pass

        @pytest.mark.lab
        def test_lab():
            pass

        def test_plain():
            pass
        """
    )
    return pytester


@pytest.mark.parametrize(("marker", "env_var"), MARKER_ENV)
def test_skipped_without_opt_in(
    gated: pytest.Pytester, monkeypatch: pytest.MonkeyPatch, marker: str, env_var: str
) -> None:
    monkeypatch.delenv(env_var, raising=False)
    monkeypatch.setattr("os.geteuid", lambda: 0)

    result = gated.runpytest("-rs", "-m", marker)

    result.assert_outcomes(skipped=1)
    result.stdout.fnmatch_lines([f"*set {env_var}=1 to opt in*"])


@pytest.mark.parametrize(("marker", "env_var"), MARKER_ENV)
def test_skipped_when_opted_in_but_not_root(
    gated: pytest.Pytester, monkeypatch: pytest.MonkeyPatch, marker: str, env_var: str
) -> None:
    monkeypatch.setenv(env_var, "1")
    monkeypatch.setattr("os.geteuid", lambda: 1000)

    result = gated.runpytest("-rs", "-m", marker)

    result.assert_outcomes(skipped=1)
    result.stdout.fnmatch_lines(["*needs root*"])


@pytest.mark.parametrize(("marker", "env_var"), MARKER_ENV)
def test_runs_when_opted_in_as_root(
    gated: pytest.Pytester, monkeypatch: pytest.MonkeyPatch, marker: str, env_var: str
) -> None:
    monkeypatch.setenv(env_var, "1")
    monkeypatch.setattr("os.geteuid", lambda: 0)

    result = gated.runpytest("-m", marker)

    result.assert_outcomes(passed=1)


def test_unmarked_tests_are_not_gated(
    gated: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    for _, env_var in MARKER_ENV:
        monkeypatch.delenv(env_var, raising=False)

    result = gated.runpytest("-m", "not privileged and not lab")

    result.assert_outcomes(passed=1)
