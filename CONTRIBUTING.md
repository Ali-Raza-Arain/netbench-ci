# Contributing to NetBench CI

Thanks for helping. This project measures performance, so correctness and honesty about
uncertainty matter more than features.

## Development setup

```bash
git clone https://github.com/Ali-Raza-Arain/netbench-ci
cd netbench-ci
python3 -m venv .venv && source .venv/bin/activate
python -m pip install -U pip
python -m pip install -e '.[dev]'
```

To build sample XDP programs and run privileged tests, set up a lab first. See
[docs/engineering/LAB_SETUP.md](docs/engineering/LAB_SETUP.md). Use a disposable VM for anything
that needs root.

## Workflow

1. Pick a task from [docs/planning/TASKS.md](docs/planning/TASKS.md), or open an issue first
   for anything not listed.
2. Create a branch: `feat/<task-id>-short-name` or `fix/<short-name>`.
3. Keep each change small: one task per pull request.
4. Write tests first for parsers, statistics and verdict logic.
5. Run the checks:
   ```bash
   ruff format . && ruff check . && mypy src && pytest
   ```
6. Update the docs in the same pull request: the spec, `docs/FEATURES.md` status,
   the `docs/planning/TASKS.md` checkbox and `CHANGELOG.md` (Unreleased).
7. Open the pull request using the template checklist.

## Commit messages

Use [Conventional Commits](https://www.conventionalcommits.org/):

```
feat(doctor): detect CAP_BPF and CAP_NET_ADMIN from CapEff
fix(compare): treat zero baseline median as inconclusive
docs(adr): accept ADR-0003 first backend
test(stats): add fixtures for high-CV samples
```

## Tests

| Marker | Needs | Runs in hosted CI |
|---|---|---|
| (none) unit | nothing special | yes |
| `privileged` | root, bpftool, bpffs | only as a functional smoke job, never for performance gating |
| `lab` | root, netns/veth, xdp-tools | no (self-hosted or local VM only) |

Privileged tests are skipped unless `NETBENCH_PRIVILEGED_TESTS=1` is set and the process is root.

## Things a pull request must never do

- Use `shell=True` or build command strings from user input.
- Report a missing measurement as `0`.
- Change host networking, sysctls or CPU settings without the documented opt-in and restore.
- Commit secrets, tokens, host-specific paths, captured hostnames or private lab details.
- Claim support for a kernel, NIC or distribution that has not been tested.

## Architecture decisions

Significant changes (new backend, schema change, exit-code change, new dependency) need an ADR.
Copy [docs/adr/0000-template.md](docs/adr/0000-template.md).

## Reporting security issues

See [SECURITY.md](SECURITY.md). Do not open public issues for vulnerabilities.
