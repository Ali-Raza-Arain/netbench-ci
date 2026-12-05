# Security Policy

## Supported versions

NetBench CI is pre-1.0. Only the latest release gets security fixes.

| Version | Supported |
|---|---|
| latest 0.x | yes |
| older | no |

## Reporting a vulnerability

Do **not** open a public issue. Use GitHub's private vulnerability reporting on this repository
(**Security → Report a vulnerability**). Include:

- affected version and command,
- kernel version and distribution,
- steps to reproduce, and impact.

You should get an acknowledgement within 7 days.

## Scope notes

NetBench CI can load BPF programs, create network namespaces and run external tools, usually as
root. Read [docs/security/SECURITY_MODEL.md](docs/security/SECURITY_MODEL.md) before running it in
CI. In particular:

- **Never run benchmarks for untrusted pull requests on a persistent self-hosted runner.**
  A BPF object from a pull request runs in your kernel.
- Prefer disposable VMs for privileged runs.
- Treat `sudo netbench` as root. A sudoers rule that allows only `netbench` is not a security boundary: as root
  it writes where its options point and loads the BPF object it is given. That is by design, not a vulnerability.
- Result files may contain environment metadata. Review them before publishing.
