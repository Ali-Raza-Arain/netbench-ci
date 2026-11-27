"""A ``runner.Host`` that touches nothing of the machine: fixed clock, run id, CPUs and files."""

import os
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from helpers.fake_runner import FakeRunner
from netbench_ci.environment import Sources, Uname
from netbench_ci.runner import Host

FS = Path(__file__).parents[1] / "fixtures" / "fs"
RUN_ID = "1a2b3c4d-5e6f-4a7b-8c9d-0e1f2a3b4c5d"


def clock() -> Callable[[], datetime]:
    """A clock that starts at 2026-11-02 10:00 UTC and moves one second per reading."""
    moments = iter(
        datetime(2026, 11, 2, 10, 0, tzinfo=UTC) + timedelta(seconds=s) for s in range(9999)
    )
    return lambda: next(moments)


def fake_host(**changes: Any) -> Host:
    """The host of the runner tests. Any field can be replaced."""
    sources = Sources(
        root=FS / "ubuntu2404-root",
        procs=FakeRunner(),
        which=lambda name: None,
        uname=lambda: Uname("Linux", "6.8.0-45-generic", "#45", "x86_64"),
        cpu_count=lambda: 4,
        affinity=lambda: {1},
        loadavg=lambda: (0.1, 0.1, 0.1),
        hostname=lambda: "bench-01",
        python_version=lambda: "3.12.3",
        python_implementation=lambda: "CPython",
    )
    defaults: dict[str, Any] = {
        "procs": FakeRunner(),
        "sources": sources,
        "root": FS / "ubuntu2404-root",
        "clock": clock(),
        "new_run_id": lambda: RUN_ID,
        "get_affinity": lambda: {0, 1, 2, 3},
        "set_affinity": lambda cpus: None,
        "cwd": Path.cwd,
        "euid": os.geteuid,
        "environ": {},
    }
    return Host(**{**defaults, **changes})
