# ADR-0006: CLI framework: argparse

- **Status:** Accepted (owner, 2026-10-30)
- **Date:** 2026-10-30
- **Related:** CLI_SPEC, NFR-MNT-004, NFR-PERF-004

## Context
v0.1.0 uses argparse. The CLI needs about 8 subcommands, `--json` output and stable exit codes.
The tool often runs as root, so every dependency counts.

## Options considered
1. **argparse (stdlib):** no dependency, already in use, adequate for subcommands. More
   boilerplate and plainer help output.
2. **Typer/Click:** nicer ergonomics and help. Adds dependencies, and exit-code handling has to
   be bent to our table.
3. **Rich for output:** prettier, but a large dependency for little gain in CI logs.

## Decision
argparse with subparsers. `main(argv) -> int` for testability. Plain-text rendering in `report/`
with optional ANSI colors.

## Consequences
A little more code in `cli.py`. Revisit if the command surface grows substantially after 1.0.
