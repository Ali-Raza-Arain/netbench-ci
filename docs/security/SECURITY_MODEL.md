# Security Model

Status: Draft v1. NetBench often runs as root and loads code into the kernel. This document
defines what we protect, from whom, and how.

## 1. Assets

1. **Host integrity:** the kernel, network configuration, sysctls, other BPF programs and namespaces.
2. **CI runner integrity:** self-hosted runners and their credentials.
3. **Result integrity:** results and baselines must not be silently wrong.
4. **Confidentiality:** tokens, environment variables, internal hostnames and IPs must not leak
   into result files.

## 2. Trust boundaries

```
[scenario YAML] ──untrusted input──► [netbench (root)] ──► [bpftool/ip/xdp-tools] ──► [kernel]
[BPF object .o] ──code that runs in the kernel──────────────────────────────────────► [kernel]
[result/baseline JSON] ──untrusted input──► [compare/report]
```

- Scenario files and result files are **untrusted data**. They might come from a pull request.
- A BPF object is **code**. The verifier limits it but does not make it trustworthy.
  Kernel/verifier bugs exist.

## 3. Threats and controls

| # | Threat | Control | Ref |
|---|---|---|---|
| T1 | Command injection through scenario fields (names, paths) into a shell | No shell anywhere. Argument lists only. Strict name regexes. Paths validated | NFR-SEC-005, FR-CFG-004 |
| T2 | Scenario tricks NetBench into touching host interfaces | Lab topology is created and owned by NetBench. Live interfaces need scenario flag **and** CLI flag | FR-SAFE-002 |
| T3 | Cleanup deletes resources NetBench did not create | Tracker removes only registered resources. Run-scoped prefix. Stale cleanup needs `--yes` | FR-SAFE-004, NFR-SEC-006 |
| T4 | Malicious BPF object from a pull request exploits the kernel on a persistent runner | Policy: never benchmark untrusted pull requests on persistent self-hosted runners. Use ephemeral VMs. Documented in CI guide and SECURITY.md | NFR-SEC-003 |
| T5 | Secrets leak into results (env vars, argv tokens, labels) | Never record env. Redact token-like argv values. Refuse labels that look like a credential. Hostname opt-in. Canary test | FR-ENV-003, FR-RUN-011, NFR-SEC-004 |
| T6 | Malicious YAML (huge file, alias bombs, custom tags, deep nesting, impossible values) | Safe loader only. 1 MiB limit. Aliases refused. Everything else that cannot be read is exit 2. PyYAML is slow, so a file at the limit can still take about 90 s to refuse (measured worst case, one laptop) | FR-CFG-008 |
| T7 | Malicious result JSON crashes or misleads compare | Strict Pydantic validation. Limits: 64 MiB, nesting 64, 16 cases, 32 metrics per case, 1000 values per metric. Reject unknown major, very long numbers and lone surrogates | FR-RES-003, FR-RES-005 |
| T15 | A hostile value in an error message floods the terminal or sends it escape codes | `DocumentError` escapes and shortens every text, and lists at most 100 issues | CLI_SPEC § 3.2 |
| T16 | A result from a pull request puts an image (a tracking pixel), a link, HTML or a forged heading into a CI job summary | Every value from a file is escaped and shortened before it gets into a report. A test attacks every string of each document in turn and reads the output with a real Markdown parser | CLI_SPEC § 3.6 |
| T17 | A result puts a formula into a CSV, which runs when it is opened in a spreadsheet, or a long name multiplies per sample into gigabytes | A text cell that could be a formula gets a leading `'`. Numbers are written by type. Cells are escaped and cut at 300 characters | CLI_SPEC § 3.6 |
| T8 | Symlink or TOCTOU attacks on temp and output paths when running as root | `tempfile.mkdtemp` (0700). Open output files with `O_NOFOLLOW` where practical. Atomic `os.replace` within the same dir. Refuse a workdir owned by another non-root user | NFR-SEC-007 |
| T9 | Root-owned files left in the user's tree | `chown` to `SUDO_UID`/`SUDO_GID` of what the run made (and the log file and `--output` of other commands), only below a directory that user owned before the run. Through file descriptors without following links; never a file with other hard links; a directory replaced mid-run is left alone (CLI_SPEC § 3.3). One exception: the exit-70 crash log, given back with `fchown` on the descriptor `mkstemp` returned (CLI_SPEC § Exit codes) | F-32 |
| T10 | Global sysctl left changed after a crash | Changes are opt-in. Original value recorded. Restored in cleanup. A run killed with SIGKILL leaves it on, with its marker in `/run/netbench`: `cleanup --stale --yes` then turns it off (CLI_SPEC § 3.9) | FR-SAFE-003 |
| T11 | `bpftool` auto-mounting bpffs (host change). Real: given a pin path outside bpffs, it mounts bpffs there, and exits 0 | Preflight requires bpffs already mounted at `/sys/fs/bpf`. Pin dir always under it | ADAPTER_SPEC § 3 |
| T12 | Supply chain: compromised dependency running as root | Minimal deps (pydantic, PyYAML). Pinned dev deps. Dependabot. Trusted publishing | NFR-MNT-004 |
| T13 | Misleading results (false pass) used to merge a slow change | Noise gating, CI-interval rule, compatibility checks, `inconclusive` exit 5 by default | METHODOLOGY |
| T14 | A hostile scenario value forges or hides a plan line (newline, terminal escape, bidi override) | Plan text and the confirmation question escape every non-printable character. An `exec` action must show its exact command | FR-SAFE-001, ADR-0010 |

## 4. Privilege guidance for users

- Run `doctor`, `validate`, `compare`, `report` and `schema` **without** root.
- Run only `run`, `ab` and `cleanup --stale --yes` with root. Prefer `sudo` per command over a root shell.
- **Treat `sudo netbench` as root** (owner, 2026-12-04). A sudoers rule that allows only `netbench` is not a
  security boundary: as root, NetBench writes wherever `--output`, `--workdir` and `--log-file` point, and
  `run` and `ab` load into the kernel whatever BPF object they are given. Whoever may run `sudo netbench` can act
  as root, so give that right only to someone you would give root. The same holds for the Python environment it
  runs from: a virtualenv that another user can write to is code that runs as root.
- Capabilities instead of root (advanced): CAP_BPF + CAP_NET_ADMIN + CAP_PERFMON, as captured. A non-root user also needs write
  access to bpffs, mode 700 by default, and no such setup has been tested. Document any before claiming it.

## 5. Security review checklist (per pull request touching runner, adapters, procs, safety)

- [ ] No new subprocess path outside `procs`. No string commands.
- [ ] Every new resource is registered before it is created, with an idempotent cleanup that reports
      `already_gone` if it never appeared, and a manual hint.
- [ ] Any host-changing action appears in `plan()` and is gated by the right opt-in.
- [ ] New result fields hold no secrets or identifying data by default.
- [ ] Inputs from files are validated before use.
