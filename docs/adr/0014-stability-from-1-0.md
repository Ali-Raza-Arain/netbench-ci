# ADR-0014: What stays stable from 1.0

- **Status:** Accepted (owner, 2027-01-02)
- **Date:** 2027-01-02
- **Deciders:** owner
- **Related:** FR-CI-001, NFR-COMP-004, ADR-0004, ADR-0007, ADR-0012, RESULT_SCHEMA § 5, COMPATIBILITY § 4, T8.1

## Context
From 1.0, commands, flags, exit codes and result schema 1.x are stable within a major version. Three things were not said:

- **New values in a closed list.** A newer minor schema version loads with a warning and its unknown fields are dropped.
  That does not help with a new value: a 1.1 result with an unknown `cleanup.resources[].status` is refused (exit 2) by a
  reader of 1.0, because the reader cannot know what the value means.
- **Verdict rules.** 0.2.1 changed when a noisy metric gets a verdict (rule 4b). The same two files can then give another
  exit code after an upgrade, which can turn a pipeline red with no change in the code under test.
- **The rest of what users build on**: scenario files, hashes, warning codes, text output, Python modules.

## Options considered
1. New values: allow them in a minor version, and let old readers accept what they do not know. Every reader would need a
   meaning for an unknown status, and a wrong guess could hide a failure.
2. New values: a major change. Old readers never meet a value they do not know. Chosen.
3. Verdict rules: frozen until the next major version. The most predictable, but a known flaw in the method would have to stay.
4. Verdict rules: may change in a minor version, never in a patch. Chosen.
5. Text output: stable too. Every better wording of a report would then wait for a major version. Not chosen: scripts have
   `--json` and the exit code.

## Decision
From 1.0.0, within a major version:

1. **Stable:** commands, flags, exit codes and their precedence, result schema 1.x, scenario schema 1, both scenario hashes,
   warning codes and `doctor` check ids. New ones may be added in a minor version, except exit codes.
2. **A scenario that is valid stays valid and keeps its hashes.** So the defaults of existing fields do not change either, since
   they are part of the hashes.
3. **A new value in a closed list of the result schema is a major schema change.** A closed list is an `enum` in
   `netbench schema`. This holds already, since schema 1.0 is frozen.
4. **Verdict rules change only in a minor version**, with an ADR and a CHANGELOG entry that says which verdicts can differ.
   That covers the rules of BENCHMARK_METHODOLOGY § 4, the compatibility severities of § 5 and the bootstrap's settings.
5. **Not stable:** text and Markdown output, log lines, the layout of the run directories, and the Python modules. NetBench is
   a command-line tool: use `--json` and the exit code.

A fix for a crash, or for behavior that contradicts the specification, may go into a patch version.

## Consequences
- A pipeline that pins `~=1.2.0` (patches only) never sees a verdict rule change. One that follows minor versions can, and the
  CHANGELOG says so.
- A feature that needs a new status or kind must use a new optional field, or wait for schema 2.0.
- The golden files of `netbench schema` and of the scenario hashes show any change to the stable parts in review.
