# Coding Standards

Status: Draft v1. Applies to everything under `src/` and `tests/`.

## 1. Language and layout

- Python ≥ 3.11. Use modern syntax: `X | None`, `match` where it helps, `typing.Self`,
  `StrEnum`/`IntEnum`.
- `src/` layout, package `netbench_ci`. Build backend: hatchling.
- One responsibility per module (see [ARCHITECTURE § 4](../architecture/ARCHITECTURE.md#4-components)).
- Respect the layering rules in [ARCHITECTURE § 6](../architecture/ARCHITECTURE.md#6-dependency-rules-layering).

## 2. Tooling (added in T0.2)

Target `pyproject.toml` additions:

```toml
[project]
dependencies = [
  "pydantic>=2.6,<3",
  "PyYAML>=6.0,<7",
]

[project.optional-dependencies]
dev = [
  "pytest>=8",
  "pytest-cov>=5",
  "jsonschema>=4",
  "ruff>=0.6",
  "mypy>=1.10",
  "types-PyYAML",
  "build",
  "twine",
]

[tool.hatch.build.targets.sdist]
include = ["/src", "/tests", "/bpf", "/README.md", "/LICENSE", "/CHANGELOG.md"]

[tool.ruff]
line-length = 100
target-version = "py311"
extend-exclude = ["*.md"]

[tool.ruff.lint]
select = ["E", "W", "F", "I", "B", "UP", "S", "SIM", "RUF", "PTH", "D", "N", "C4", "T20"]
ignore = ["D203", "D213"]

[tool.ruff.lint.pydocstyle]
convention = "google"

[tool.ruff.lint.per-file-ignores]
"tests/**" = ["S101", "D", "T20"]
"src/netbench_ci/cli.py" = ["T20"]
"src/netbench_ci/report/**" = ["T20"]

[tool.mypy]
python_version = "3.11"
strict = true
plugins = ["pydantic.mypy"]

[tool.pytest.ini_options]
testpaths = ["tests"]
pythonpath = ["tests"]  # lets tests import tests/helpers as `helpers`
addopts = "-ra --strict-markers -m 'not privileged and not lab'"
markers = [
  "privileged: needs root/CAP_BPF and bpffs; opt-in via NETBENCH_PRIVILEGED_TESTS=1",
  "lab: needs root, netns/veth and xdp-tools; opt-in via NETBENCH_LAB_TESTS=1",
]
```

Rules: `ruff format` is the formatter. Ruff's `S` rules catch `shell=True` (S602, S604),
`os.system` (S605) and `assert` in source (S101). Do not blanket-ignore them; justify any
`# noqa` inline.

`convention = "google"` makes the `D` rules match the Google docstring style required below
(without it, rules such as D413 contradict Google style).

Why the two extra settings: ruff ≥ 0.17 also formats Python blocks inside Markdown, but the
snippets in `docs/` are illustrative and these standards cover `src/` and `tests/` only, so
Markdown is excluded. The sdist uses an explicit include list because hatchling only honors
`.gitignore`, so untracked local files (agent config, editor files) would otherwise be packed.

## 3. Patterns

### Subprocesses
Only `netbench_ci.procs` imports `subprocess`. Everything else uses a `ProcessRunner`.
```python
result = ctx.procs.run(["bpftool", "-j", "version"], timeout=10)
```
- Arguments are a `Sequence[str]`. Strings are rejected (`TypeError`).
- A timeout is required. Start a new session (`start_new_session=True`) so the whole process
  group can be killed on timeout.
- Pass a minimal environment (`PATH`, `LANG=C.UTF-8`, `LC_ALL=C.UTF-8`) so tool output is stable
  and parseable.
- Log argv, return code and duration at debug level. Never log the environment.
- stdin is `/dev/null`, so a tool can never wait for input.
- A non-zero exit or a timeout is not an exception: the result says `returncode` (or `None`
  plus `timed_out=True`, after the process group was killed) and the caller decides. A program
  that is missing or not executable raises `HostEnvironmentError` (exit 3).
- If waiting is interrupted (Ctrl-C), the process group is killed before the exception
  propagates, so no child outlives NetBench.
- `make lint` greps `src/` for the literal text `shell=True` and `os.system(`, comments
  included. Say "shell string" in prose. A test also fails if any module other than `procs`
  imports `subprocess`, or if any module uses `os.system`, `os.popen`, `os.spawn*`, `os.exec*`
  or `os.fork*`.

### Reading /proc and /sys
```python
def read_jit_enable(root: Path = Path("/")) -> int | Unavailable: ...
```
- Every reader takes `root`. Tests pass `tests/fixtures/fs/<case>`.
- Missing file or permission denied returns `Unavailable(reason)`. It never raises and never guesses.

### Models
- Pydantic v2 for anything serialized or loaded from disk (scenario, result, baseline,
  comparison, doctor report). `ConfigDict(extra="forbid", frozen=True)` for documents we write.
- Dataclasses (`frozen=True`, `slots=True`) for internal values.
- Never pass raw `dict` across module boundaries when a model exists.

### Errors
- Raise subclasses of `NetbenchError` (they carry `hint` and `exit_code`). Only `cli.main` catches
  and maps them.
- Messages say what failed, why and what to do next:
  `bpffs is not mounted at /sys/fs/bpf — mount it with: sudo mount -t bpf bpf /sys/fs/bpf`.
- Don't swallow exceptions. When adding context, use `raise … from err`.

### Resources and side effects
- Register a resource with the tracker before creating it (FR-SAFE-004).
- Cleanup callables are idempotent and never raise (they return an outcome).
- Write files atomically: temp file in the same directory, then `os.replace`.
- When running under sudo (`SUDO_UID`/`SUDO_GID` set), `chown` created output files and dirs in
  the workdir back to that user (F-32).

### Time and randomness
- Measurements come from the backend. NetBench never times the datapath with `time.time()`.
- Timestamps: `datetime.now(UTC)`. Durations: `time.perf_counter()`.
- RNG: a local `random.Random(seed)` instance, never the global RNG.
- Inject clock, UUID factory and RNG into the runner and comparator for tests.

### Output
- Library code never prints. Use `logging.getLogger(__name__)`.
- Only `cli.py` and `report/` write to stdout.
- With `--json`, write exactly one document to stdout and nothing else.

### Style
- Type everything (mypy strict). Avoid `Any`. When you can't, add a comment explaining why.
- Docstrings (Google style) on public modules, classes and functions. Say *why* where it is not
  obvious.
- Names: modules `snake_case`, classes `PascalCase`, constants `UPPER_CASE`, metric names
  `snake_case` with no units in the name except where the catalog defines them.
- Keep functions small and pure where possible. Side effects belong in adapters, runner and io.
- No global mutable state. No module-level work at import time other than constants.
- Lazy-import heavy modules in `cli.py` so `--version` stays fast (NFR-PERF-004).

## Dependencies

Runtime dependencies are a liability for a tool that runs as root. Dev-only tools in the `[dev]`
extras (for example `jsonschema`, which checks our documents against `netbench schema` in tests, and
`markdown-it-py`, which reads our Markdown reports as a renderer would, and `hatchling`, so tests can
import the wheel build hook `hatch_build.py`) never ship to users. Policy:

| Dependency | Status | Justification |
|---|---|---|
| `pydantic>=2` | Approved (MVP) | Strict validation, all-errors reporting, JSON Schema export |
| `PyYAML>=6` | Approved (MVP) | Scenario files. Always `yaml.safe_load` |
| `scipy`, `numpy`, `pandas` | Rejected | Statistics needs are covered by stdlib |
| `scapy` | Rejected | Packet templates are simple. Pure-Python builder in `packets.py` |
| `pyroute2` | Deferred (M5 ADR) | Possible for netns/veth. Default plan is the `ip` CLI |
| `rich`, `typer`, `click` | Rejected for MVP | argparse and plain text are enough (ADR-0006) |

To add a dependency: open an ADR or PR section covering need, alternatives, maintenance status,
license compatibility with Apache-2.0, and wheel availability. Then update this table.

## 4. Git and pull requests

- Commit messages: a short imperative summary with no type prefix (CONTRIBUTING § Commit messages). One task
  per pull request. Reference the task and requirement IDs.
- No generated files committed (`bpf/build/`, `dist/`, `.netbench/`).
- Keep `CHANGELOG.md` → `[Unreleased]` current.
