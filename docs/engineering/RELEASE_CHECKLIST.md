# Release Checklist

Status: Draft v1. Releases and repository visibility changes are decisions for the **owner**.
Agents prepare them, the human approves and executes.

## 1. Versioning

- SemVer. Pre-1.0: minor = features or breaking changes, patch = fixes.
- Single source of truth: `version` in `pyproject.toml`. The code reads it through
  `importlib.metadata`.
- Plan: `0.1.0` (done, name reservation) → `0.2.0` public beta (M0–M4) → `0.3.0` (M5–M6) → `1.0.0`.
- No uploads between 0.1.0 and 0.2.0.

## 2. Pre-release checks

- [ ] All milestone exit criteria met ([ROADMAP.md](../ROADMAP.md)).
- [ ] CI green on `main`: lint, types, tests (3.11–3.13), build, BPF build, privileged smoke.
- [ ] Method validation (A/A and sensitivity) run on the reference VM. Results added to
      COMPATIBILITY.md.
- [ ] README describes only implemented behavior. Run every README command on a fresh VM.
- [ ] `docs/FEATURES.md` statuses are accurate.
- [ ] CHANGELOG `[Unreleased]` moved to the new version with the date.
- [ ] `netbench schema result` output committed or attached if the schema changed.
- [ ] License metadata is `Apache-2.0 AND (GPL-2.0-only OR BSD-2-Clause)` in `pyproject.toml` (ADR-0008). `LICENSE`, `bpf/LICENSE` and
      `bpf/GPL-2.0-only.txt` are in the wheel. BPF sources have SPDX headers.
- [ ] No secrets, tokens, private hostnames, IPs or lab details in the repo or its history
      (`gitleaks detect` or `trufflehog git file://.`).
- [ ] `make wheel-check` passes: it builds the BPF objects, the sdist and the wheel, runs
      `twine check`, installs only the wheel in a fresh venv, checks the license metadata and
      files, and runs `netbench validate builtin:micro-xdp-pass` there. Inspect the wheel contents
      (`unzip -l dist/*.whl`): no tests, no `.netbench/`, built-in scenarios and prebuilt BPF
      objects under `netbench_ci/_builtin/` (ADR-0008, ADR-0009).

## 3. Publishing (0.2.0 onward)

Preferred: **Trusted Publishing** from GitHub Actions. No long-lived token.
1. On PyPI → project `netbench-ci` → *Publishing* → add a trusted publisher: owner
   `Ali-Raza-Arain`, repo `netbench-ci`, workflow `release.yml`, environment `pypi`.
2. Optional dry run on TestPyPI with a separate trusted publisher.
3. Bump the version, commit, then `git tag -a vX.Y.Z -m "vX.Y.Z"` on `main` and push the tag (owner only).
   `release.yml` refuses a tag that differs from the version in `pyproject.toml`.
4. `release.yml` runs lint, types and unit tests (3.11–3.13), builds, and publishes only if all passed, after the
   environment reviewer approves. Before the tag, check that `ci` is green on `main` too (`gh run list --branch main`):
   `ci` also builds the wheel and times it, and a tag does not wait for it.
5. Create a GitHub Release from the CHANGELOG section.

Fallback (manual, as done for 0.1.0): `python -m twine upload dist/*` with username `__token__`
and a **project-scoped** API token. Revoke the old account-wide token after the project exists.

## 4. Post-release

- [ ] In a fresh venv: `pip install netbench-ci==X.Y.Z && netbench --version && netbench doctor`.
- [ ] The PyPI page renders the README and the project links work. The links resolve publicly
      only after the repo is public.
- [ ] Announce only verified capabilities.

## 5. Making the repository public (done 2026-12-25; an open box is still to check)

- [x] History scanned for secrets (see above). If something was ever committed, rotate it.
      Rewriting history is not enough.
- [x] Only files meant for the public are in the history, and every commit carries the public author
      address.
- [x] Actions are off in the repository before the first push, so pushing the existing `v*` tags starts
      no `release.yml` run. Turn them on after the push.
- [x] Environment `pypi` exists with the owner as a required reviewer, and the PyPI trusted publisher
      still names `netbench-ci` / `release.yml` / `pypi`.
- [x] GitHub Releases for the earlier tags are created again, with their release notes.
- [x] Enable: private vulnerability reporting, Dependabot alerts, branch protection on `main`
      (no force-push, no deletion, admins included; no required checks, since changes reach `main` by
      direct push).
- [x] Self-hosted runners: none on the public repository, and workflows from forks need approval for
      every outside contributor.
- [x] Turn on Discussions (Settings → Features) and keep the categories Q&A, Ideas and Show and tell: the issue forms and
      CONTRIBUTING.md link to them. Private vulnerability reporting (above) is also the contact in CODE_OF_CONDUCT.md.
- [ ] Open "New issue" once and check that both forms and both links show and work.
- [x] Add topics and a description. (Issue forms and CODE_OF_CONDUCT.md: done in T6.4.)
- [x] The project links on the PyPI page open the public repository.
