"""Which ELF section a BPF program is in: older tools know programs only by their section.

On Ubuntu 22.04, bpftool 5.15 pins a program under its section's name and iproute2 5.15 attaches one
by section only. A scenario names the function, so something has to join the two. This reads the
symbol table of a 64-bit object, and nothing else.
"""

import struct
from pathlib import Path

_SYMTAB = 2
_FUNCTION = 2


def only_program_section(path: Path, program: str) -> str | None:
    """The section that holds ``program`` and no other function, or None.

    None also covers a file that cannot be read or understood: the loader says better what is wrong
    with it. A shared section is None because its name would not say which program is meant.
    """
    try:
        functions = _functions(path.read_bytes())
    except (OSError, struct.error, LookupError, ValueError, OverflowError):
        return None
    sections = [section for name, section in functions if name == program]
    if len(sections) != 1 or [section for _, section in functions].count(sections[0]) != 1:
        return None
    return sections[0]


def _functions(data: bytes) -> list[tuple[str, str]]:
    """``(name, section)`` of every function symbol."""
    if data[:5] != b"\x7fELF\x02" or data[5] not in (1, 2):
        raise ValueError("not a 64-bit ELF object")
    order = "<" if data[5] == 1 else ">"
    (table,) = struct.unpack_from(f"{order}Q", data, 40)
    entry_size, count, names_index = struct.unpack_from(f"{order}3H", data, 58)
    # Per section: name, type, offset, size, link.
    headers = [
        struct.unpack_from(f"{order}II16xQQI", data, table + index * entry_size)
        for index in range(count)
    ]
    found = []
    for _, kind, offset, size, link in headers:
        if kind != _SYMTAB:
            continue
        for at in range(offset, offset + size, 24):
            name, info, section = struct.unpack_from(f"{order}IBxH", data, at)
            if info & 0xF == _FUNCTION and section < count:
                section_name = _text(data, headers[names_index][2] + headers[section][0])
                found.append((_text(data, headers[link][2] + name), section_name))
    return found


def _text(data: bytes, start: int) -> str:
    return data[start : data.index(b"\0", start)].decode("utf-8")
