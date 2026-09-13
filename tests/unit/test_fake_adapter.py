# Covers: FR-EXT-001 (the test double honors the same contract)
"""FakeAdapter: scripted values, injectable failures and interrupts, recorded calls."""

from pathlib import Path

import pytest
from helpers.fake_adapter import FakeAdapter
from helpers.fake_runner import FakeRunner

from netbench_ci.adapters.base import Adapter, RunContext
from netbench_ci.errors import BackendError
from netbench_ci.resources import ResourceTracker


def make_ctx(tmp_path: Path) -> RunContext:
    return RunContext(
        run_id="run-1",
        run_dir=tmp_path / "run-1",
        tracker=ResourceTracker("run-1"),
        procs=FakeRunner(),
    )


def test_is_a_complete_adapter() -> None:
    adapter = FakeAdapter()
    assert isinstance(adapter, Adapter)
    assert adapter.info.name == "fake"
    assert [c.status for c in adapter.probe(Path("/"), FakeRunner())] == ["ok"]


def test_plan_lists_actions_without_side_effects(tmp_path: Path) -> None:
    plan = FakeAdapter().plan(object(), "run-1")
    assert [a.kind for a in plan.actions] == ["create", "exec", "cleanup"]
    assert not any(tmp_path.iterdir())


def test_scripted_values_per_sample(tmp_path: Path) -> None:
    adapter = FakeAdapter(values=[10.0, 11.0, 12.0])
    ctx = make_ctx(tmp_path)
    adapter.setup(object(), ctx)

    outcomes = [adapter.run_sample(object(), ctx, i, "measure", "udp-64") for i in range(3)]

    assert [o.values[0].value for o in outcomes] == [10.0, 11.0, 12.0]
    assert all(o.ok for o in outcomes)
    assert outcomes[0].stdout_path.read_text() == "fake sample 0\n"
    assert adapter.calls == ["setup", "sample:0", "sample:1", "sample:2"]


def test_sample_failure_is_returned_not_raised(tmp_path: Path) -> None:
    adapter = FakeAdapter(fail_in="sample:1")
    ctx = make_ctx(tmp_path)
    adapter.setup(object(), ctx)

    outcome = adapter.run_sample(object(), ctx, 1, "measure", "udp-64")

    assert outcome.ok is False
    assert outcome.error == "injected failure in sample 1"
    assert outcome.values[0].status == "error"
    assert outcome.values[0].value is None


def test_setup_failure_raises_backend_error(tmp_path: Path) -> None:
    with pytest.raises(BackendError, match="injected failure in setup"):
        FakeAdapter(fail_in="setup").setup(object(), make_ctx(tmp_path))


def test_interrupt_can_be_injected(tmp_path: Path) -> None:
    adapter = FakeAdapter(interrupt_at="sample:2")
    ctx = make_ctx(tmp_path)
    adapter.setup(object(), ctx)
    adapter.run_sample(object(), ctx, 1, "measure", "udp-64")

    with pytest.raises(KeyboardInterrupt):
        adapter.run_sample(object(), ctx, 2, "measure", "udp-64")


def test_teardown_is_recorded_and_can_fail(tmp_path: Path) -> None:
    adapter = FakeAdapter()
    adapter.teardown(make_ctx(tmp_path))
    assert adapter.calls == ["teardown"]

    with pytest.raises(BackendError):
        FakeAdapter(fail_in="teardown").teardown(make_ctx(tmp_path))
