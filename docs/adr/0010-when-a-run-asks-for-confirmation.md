# ADR-0010: When a run asks for confirmation, and how a plan is written

- **Status:** Proposed
- **Date:** 2026-11-02
- **Deciders:** agent, waiting for the owner
- **Related:** ADR-0005, FR-SAFE-001..003, FR-SAFE-007, FR-CLI-006, CLI_SPEC § 3.3, T2.5

## Context
CLI_SPEC says `--yes` skips "interactive confirmation for planned actions" and FR-CLI-006 says a
missing confirmation is an error. Neither says which plans need one, and the run steps in CLI_SPEC
§ 3.3 have no confirmation step. Three documents show a real run without `--yes`, one of them in CI
(CI_INTEGRATION, ROADMAP M2 exit criteria, PRD). If every host-changing plan asked, those commands
would fail with exit 3. The JSON form of a plan was also unspecified.

## Options considered
1. Ask on every plan that changes the host: the strictest reading of "planned actions", but every real
   run stops on a laptop and needs `--yes` in CI, including for run-owned resources that are removed
   again. People learn to pass `--yes` always, so it stops meaning anything.
2. Never ask, flags only: simple, but contradicts FR-CLI-006 and CLI_SPEC, which define a confirmation.
3. Ask only when an action changes state the run does not own: keeps the documented commands working
   and keeps the question rare enough to be read. Chosen.

## Decision
1. **A plan needs confirmation only if an action has `requires_opt_in`**, that is, it changes state
   the run does not own: a sysctl, a pre-existing interface. A plan that only creates, uses and
   removes its own resources does not ask: the user already consented by granting the privileges,
   the plan is printed first, and cleanup removes what was created.
2. **The opt-in flag comes first and `--yes` never replaces it.** Missing flags are refused before
   anything is asked. With the flags present, the run asks on a terminal, or needs `--yes` elsewhere.
3. **Everything that blocks a run is exit 3:** missing privilege, missing opt-in, missing or refused
   confirmation. All problems are reported at once. An unreadable `CapEff` also blocks: not knowing
   is not permission.
4. **`CapEff` decides, not the user ID.** Root without the capabilities (a restricted container)
   is refused, as `doctor` does.
5. **A plan is a versioned document, `netbench.plan`**, printed by `run --dry-run --json` and
   described by `netbench schema plan`. The text form is rendered from the same document.
6. **The text form shows the exact command** whenever an action has one, and escapes control
   characters, so a hostile scenario cannot forge or hide a plan line.
7. **A plan that breaks these rules is a bug in the adapter** and stops the run (exit 70), for
   example a sysctl action without `--allow-sysctl`, or an `exec` without its command.
8. **`--dry-run` needs no privileges.** SCENARIO_SPEC § 6 shows it without `sudo`, but the backend
   probe in CLI_SPEC § 3.3 step 2 includes the capability check and would have stopped it with exit
   3. Missing privileges are now reported at step 5, after the dry run has stopped.

## Consequences
- `sudo netbench run scenario.yaml` works the same on a laptop and in CI, without `--yes`.
- A plan does not stop to ask before loading a BPF program into a run-owned directory. The protection
  there is the printed plan, `--dry-run` and cleanup. Choosing the other way needs a new ADR and
  `--yes` in every CI example.
- `PlannedAction.changes_host` is informational: it marks system changes in the JSON and is not what
  triggers a question.
