"""A small ELF object with function symbols: enough for ``bpfobject``, and no compiler needed."""

import struct
from collections.abc import Sequence


def elf_object(functions: Sequence[tuple[str, str]], *, order: str = "<") -> bytes:
    """An object with ``(function, section)`` symbols, little-endian unless ``order`` is ``>``."""
    sections = ["", *dict.fromkeys(section for _, section in functions), ".symtab", ".strtab"]
    strings = b"\0" + b"".join(
        name.encode() + b"\0" for name in [*sections[1:], *(name for name, _ in functions)]
    )

    def at(name: str) -> int:
        return strings.index(b"\0" + name.encode() + b"\0") + 1 if name else 0

    symbols = bytes(24) + b"".join(
        struct.pack(f"{order}IBBHQQ", at(name), 0x12, 0, sections.index(section), 0, 8)
        for name, section in functions
    )
    body = symbols + strings
    last = len(sections) - 1
    layout = {
        ".symtab": (2, 64, len(symbols), last),
        ".strtab": (3, 64 + len(symbols), len(strings), 0),
    }
    headers = b""
    for name in sections:
        kind, offset, size, link = layout.get(name, (1 if name else 0, 64, 0, 0))
        headers += struct.pack(
            f"{order}IIQQQQIIQQ", at(name), kind, 0, 0, offset, size, link, 0, 1, 24
        )
    ident = b"\x7fELF\x02" + (b"\x01" if order == "<" else b"\x02") + b"\x01" + bytes(9)
    header = ident + struct.pack(
        f"{order}HHIQQQIHHHHHH",
        1, 247, 1, 0, 0, 64 + len(body), 0, 64, 0, 0, 64, len(sections), last,
    )  # fmt: skip
    return header + body + headers
