"""Shared pytest configuration.

Tests marked ``privileged`` or ``lab`` touch the real kernel (BPF programs, bpffs, network
namespaces). ``addopts`` in ``pyproject.toml`` deselects them by default. This hook adds a second
gate: even when selected (``pytest -m privileged``), they are skipped unless the matching opt-in
variable is set to ``1`` and the process runs as root.
"""

import os

import pytest

OPT_IN_ENV = {
    "privileged": "NETBENCH_PRIVILEGED_TESTS",
    "lab": "NETBENCH_LAB_TESTS",
}


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--update-golden",
        action="store_true",
        help="rewrite golden files instead of comparing against them (review the diff)",
    )


@pytest.fixture
def update_golden(request: pytest.FixtureRequest) -> bool:
    """True when pytest runs with ``--update-golden``."""
    return bool(request.config.getoption("--update-golden"))


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    for item in items:
        for marker, env_var in OPT_IN_ENV.items():
            if item.get_closest_marker(marker) is None:
                continue
            if os.environ.get(env_var) != "1":
                reason = f"{marker} test: set {env_var}=1 to opt in"
            elif os.geteuid() != 0:
                reason = f"{marker} test: needs root"
            else:
                continue
            item.add_marker(pytest.mark.skip(reason=reason))
