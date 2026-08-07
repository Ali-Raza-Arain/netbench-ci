## What and why

<!-- One or two sentences. Link the task: e.g. "Implements T2.5". -->

Task: T
Requirements covered: FR-

## How it was tested

- [ ] `pytest` (unprivileged) passes
- [ ] `ruff check`, `ruff format --check`, `mypy src` clean
- [ ] Privileged/lab test run (say where: VM, kernel, distro), or "not applicable"

## Definition of Done

- [ ] Acceptance criteria met
- [ ] Tests reference requirement IDs
- [ ] Spec/docs updated if behavior changed
- [ ] `docs/FEATURES.md` status, `docs/planning/TASKS.md` checkbox, `CHANGELOG.md` updated
- [ ] No `shell=True`, no secrets, no host-specific paths
- [ ] No missing metric reported as `0`
- [ ] Any host-changing action is in the `--dry-run` plan and needs an opt-in
