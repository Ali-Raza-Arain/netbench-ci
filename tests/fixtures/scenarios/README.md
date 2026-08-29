# Scenario fixtures

- `valid/`: scenarios that must load. `valid/micro-parse-drop.yaml` is the SCENARIO_SPEC § 1 example
  with the object path pointed at `objects/`.
- `invalid/`: each `<case>.yaml` has a golden `<case>.errors.txt` with the exact rendered errors.
  Regenerate with `pytest --update-golden` and review the diff.
- `objects/xdp_dummy.bpf.o` is **not** a real BPF program: only the ELF magic (`\x7fELF`) is
  checked at validation time. `objects/not_elf.o` fails that check.
- `packets/udp-64.bin` is a 64-byte IPv4/UDP frame (dst port 9) for `packets[].file`.
