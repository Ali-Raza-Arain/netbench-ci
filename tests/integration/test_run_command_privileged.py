# Covers: F-32, FR-RUN-010, FR-SAFE-004, FR-SAFE-005
"""``netbench run`` with the real ``bpf_test_run`` backend, as root started by sudo. Use a VM.

make -C bpf
sudo -E env NETBENCH_PRIVILEGED_TESTS=1 .venv/bin/pytest -m privileged tests/integration
"""

import json
import os
from pathlib import Path

import pytest

from netbench_ci import cli

BUILD = Path(__file__).parents[2] / "bpf" / "build"
BPFFS = Path("/sys/fs/bpf")
NOBODY = 65534

pytestmark = [
    pytest.mark.privileged,
    pytest.mark.skipif(not BUILD.is_dir(), reason="build the sample programs first: make -C bpf"),
]


def scenario(tmp_path: Path) -> Path:
    path = tmp_path / "scenario.yaml"
    path.write_text(
        f"""schema_version: 1
name: privileged-run-command
backend: bpf_test_run
program:
  object: {BUILD / "xdp_parse_drop.bpf.o"}
  name: xdp_parse_drop
packets:
  - name: v4-udp-9
    template: ipv4_udp
    fields: {{dst_port: 9}}
    expect_action: XDP_DROP
run:
  warmup_samples: 1
  samples: 3
  repeat: 100000
""",
        encoding="utf-8",
    )
    return path


def ours() -> list[str]:
    return sorted(entry.name for entry in BPFFS.iterdir() if entry.name.startswith("netbench-"))


def run_as_sudo_of_nobody(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, work: Path, output: Path
) -> int:
    monkeypatch.setenv("SUDO_UID", str(NOBODY))
    monkeypatch.setenv("SUDO_GID", str(NOBODY))
    monkeypatch.delenv("CI", raising=False)
    argv = ["run", str(scenario(tmp_path)), "--workdir", str(work), "--output", str(output)]
    return cli.main([*argv, "--json"])


def test_under_sudo_the_run_gives_what_it_wrote_back_to_the_user(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    home = tmp_path / "home"  # the sudo user's tree
    home.mkdir()
    os.chown(home, NOBODY, NOBODY)
    work, output = home / "work", home / "out" / "current.json"
    before = ours()

    code = run_as_sudo_of_nobody(tmp_path, monkeypatch, work, output)

    out, err = capsys.readouterr()
    assert code == 0, err
    assert json.loads(out)["run"]["status"] == "success"
    made = [work, *work.rglob("*"), output, output.parent]
    assert len(made) > 4
    assert {os.lstat(path).st_uid for path in made} == {NOBODY}, err
    assert {os.lstat(path).st_gid for path in made} == {NOBODY}
    assert os.lstat(tmp_path).st_uid == 0
    assert ours() == before


def test_under_sudo_nothing_outside_the_users_tree_changes_owner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # tmp_path is root's, like /etc or /tmp: what the run writes there stays root's.
    work, output = tmp_path / "work", tmp_path / "out" / "current.json"

    code = run_as_sudo_of_nobody(tmp_path, monkeypatch, work, output)

    err = capsys.readouterr().err
    assert code == 0, err
    assert {os.lstat(path).st_uid for path in [work, *work.rglob("*"), output]} == {0}
    assert "owned by root" not in err
