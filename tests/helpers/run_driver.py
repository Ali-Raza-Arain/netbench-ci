"""``netbench`` in a real process, with a slow fake backend. Used by ``test_run_cli_process.py``.

Each sample touches ``measuring`` in the working directory, then sleeps ``NB_SAMPLE_SECONDS``. Setup
registers one resource, whose cleanup sleeps ``NB_CLEANUP_SECONDS`` and then touches ``cleaned``.
"""

import os
import sys
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).parents[1]))

from helpers.fake_adapter import FakeAdapter
from netbench_ci import cli
from netbench_ci.adapters import registry
from netbench_ci.resources import Resource


class Slow(FakeAdapter):
    def setup(self, scenario: object, ctx: Any) -> None:
        def clean() -> str:
            time.sleep(float(os.environ.get("NB_CLEANUP_SECONDS", "0")))
            Path("cleaned").touch()
            return "removed"

        pin = f"/sys/fs/bpf/netbench-{ctx.run_id[:8]}"
        ctx.tracker.register(Resource("bpffs_pin_dir", pin, clean, f"sudo rm -rf {pin}"))
        super().setup(scenario, ctx)

    def run_sample(self, scenario: object, ctx: Any, index: int, phase: str, case: str) -> Any:
        Path("measuring").touch()
        time.sleep(float(os.environ.get("NB_SAMPLE_SECONDS", "0")))
        return super().run_sample(scenario, ctx, index, phase, case)


registry._REGISTRY["fake"] = Slow
sys.exit(cli.main(sys.argv[1:]))
