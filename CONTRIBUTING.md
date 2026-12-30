# Contributing to NetBench CI

Thanks for helping. This project measures performance, so correctness and honesty about
uncertainty matter more than features.

By taking part you agree to follow the [Code of Conduct](CODE_OF_CONDUCT.md).

## Where to write

| You have | Go to |
|---|---|
| A question, noisy numbers, or a verdict you do not understand | Discussions, Q&A |
| An early idea | Discussions, Ideas |
| Results or a setup worth showing | Discussions, Show and tell |
| A bug you can reproduce, or a concrete feature request | Issues (there is a form for each) |
| A vulnerability | A private report, see [SECURITY.md](SECURITY.md) |

In Discussions:

- Search first, and ask one question per discussion.
- Say how you measured: the command, the NetBench version, the kernel, the CPU, and whether it was a VM. A number
  without these cannot be compared with anything.
- Read result files before you share them. They describe your machine. Remove anything private.
- Do not compare numbers from two different machines as if they were one test. With another CPU model or kernel,
  `netbench compare` itself answers `inconclusive`.
- Mark the answer that helped. When a discussion turns out to be a bug, open an issue and link it.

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

**How a pull request is accepted.** The maintainer reviews it and adds an accepted change to `main` as
a commit of their own, with a `Co-authored-by` line that credits you by the name and address in your
commits. The pull request is then closed with a link to that commit. GitHub shows it as closed, not
merged, but your change is in. If you do not want your address there, use your GitHub `noreply`
address in your commits.

## Commit messages

A short summary in the imperative mood, with no type prefix (no `feat:`, `fix:` and the like). Add a body when
the reason for the change is not obvious from the summary.

```
Detect CAP_BPF and CAP_NET_ADMIN from CapEff
Treat a zero baseline median as inconclusive
Accept ADR-0003, the first backend
Add fixtures for high-CV samples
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
- Report a missing measurement as `0`, or any number the host did not give: a missing value gets a status and a
  reason.
- Remove or change anything a run did not create itself. Cleanup runs in reverse order, can run twice, also runs on
  errors and signals, and reports what it could not remove (exit 6).
- Change host networking, sysctls or CPU settings without the documented opt-in and restore.
- Commit secrets, tokens, host-specific paths, captured hostnames or private lab details.
- Claim support for a kernel, NIC or distribution that has not been tested.

## Architecture decisions

Significant changes (new backend, schema change, exit-code change, new dependency) need an ADR.
Copy [docs/adr/0000-template.md](docs/adr/0000-template.md).

## Reporting security issues

See [SECURITY.md](SECURITY.md). Do not open public issues for vulnerabilities.
