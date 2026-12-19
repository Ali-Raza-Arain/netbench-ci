"""Packet templates: Ethernet + IPv4/IPv6 + UDP/TCP frames built byte by byte (FR-RUN-012).

Pure Python, no dependencies. The layout is fixed so that the same scenario always produces the
same bytes (SCENARIO_SPEC § 2 ``packets[]``):

- Ethernet II without FCS. IPv4: IHL 5, TOS 0, ID 0, no flags, header checksum. IPv6: traffic
  class 0, flow label 0. ``ttl`` is the IPv4 TTL or the IPv6 hop limit.
- UDP: checksum over the pseudo-header (a computed 0 is sent as 0xFFFF, RFC 768).
- TCP: seq 0, ack 0, no options, window 65535, urgent 0, flags from ``tcp_flags``.
- Payload: ``size`` minus the headers, filled with ``payload_byte``.
- Default ``size``: 64, or the template's header length when that is larger (``default_size``).
"""

import ipaddress
import re
import struct
from collections.abc import Mapping
from pathlib import Path

TEMPLATES = ("ipv4_udp", "ipv6_udp", "ipv4_tcp", "ipv6_tcp")
HEADER_LENGTH = {"ipv4_udp": 42, "ipv6_udp": 62, "ipv4_tcp": 54, "ipv6_tcp": 74}
MIN_FRAME = 14
MAX_FRAME = 1514
MIN_DEFAULT_SIZE = 64
FIELDS = (
    "src_mac",
    "dst_mac",
    "src_ip",
    "dst_ip",
    "src_port",
    "dst_port",
    "ttl",
    "tcp_flags",
    "payload_byte",
)
TCP_FLAG_BITS = {
    "F": 0x01,
    "S": 0x02,
    "R": 0x04,
    "P": 0x08,
    "A": 0x10,
    "U": 0x20,
    "E": 0x40,
    "C": 0x80,
}

LAB_GEN_IP = "198.18.0.1"  # RFC 2544 benchmarking range: never routed, and alone in its namespace
LAB_DUT_IP = "198.18.0.2"
LAB_TTL = 32  # what pktgen sends; it has no setting for it

_MAC = re.compile(r"[0-9a-fA-F]{2}(:[0-9a-fA-F]{2}){5}")
_IP_DEFAULTS = {4: ("10.0.0.1", "10.0.0.2"), 6: ("fd00::1", "fd00::2")}


class PacketError(ValueError):
    """A packet cannot be built. ``field`` is the scenario-relative path, e.g. ``fields.ttl``."""

    def __init__(self, field: str, problem: str) -> None:
        """Store the field path and the problem."""
        super().__init__(f"{field}: {problem}")
        self.field = field
        self.problem = problem


def _version(template: str) -> int:
    return 6 if template.startswith("ipv6") else 4


def _is_tcp(template: str) -> bool:
    return template.endswith("_tcp")


def _check_template(template: str) -> None:
    if template not in TEMPLATES:
        raise PacketError("template", f"{template!r} is not one of {', '.join(TEMPLATES)}")


def defaults(template: str) -> dict[str, object]:
    """Default ``fields`` for a template (IP addresses depend on the IP version)."""
    _check_template(template)
    src_ip, dst_ip = _IP_DEFAULTS[_version(template)]
    values: dict[str, object] = {
        "src_mac": "02:00:00:00:00:01",
        "dst_mac": "02:00:00:00:00:02",
        "src_ip": src_ip,
        "dst_ip": dst_ip,
        "src_port": 12345,
        "dst_port": 9,
        "ttl": 64,
        "payload_byte": 0,
    }
    if _is_tcp(template):
        values["tcp_flags"] = "S"
    return values


def default_size(template: str) -> int:
    """The frame size used when a scenario gives none: 64, or the headers if they are longer.

    Raises:
        PacketError: the template is unknown.
    """
    _check_template(template)
    return max(MIN_DEFAULT_SIZE, HEADER_LENGTH[template])


def _is_int_in(value: object, low: int, high: int) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and low <= value <= high


def validate(
    template: str, size: object = None, fields: Mapping[str, object] | None = None
) -> list[PacketError]:
    """Every problem with a template, size and fields, in a stable order (empty when valid).

    ``size`` None means ``default_size(template)``.
    """
    if template not in TEMPLATES:
        return [PacketError("template", f"{template!r} is not one of {', '.join(TEMPLATES)}")]
    errors = []
    minimum = HEADER_LENGTH[template]
    if size is None:
        size = default_size(template)
    if not _is_int_in(size, 0, 2**31):
        errors.append(PacketError("size", f"{size!r} is not a frame size in bytes"))
    elif isinstance(size, int) and size < minimum:
        errors.append(
            PacketError("size", f"{size} is smaller than the {template} headers ({minimum} bytes)")
        )
    elif isinstance(size, int) and size > MAX_FRAME:
        errors.append(PacketError("size", f"{size} is larger than {MAX_FRAME}, the v1 maximum"))
    version = _version(template)
    for name, value in sorted((fields or {}).items()):
        path = f"fields.{name}"
        if name not in FIELDS:
            errors.append(PacketError(path, f"unknown field; allowed: {', '.join(FIELDS)}"))
        elif name in ("src_mac", "dst_mac"):
            if not (isinstance(value, str) and _MAC.fullmatch(value)):
                errors.append(
                    PacketError(path, f"{value!r} is not a MAC address (aa:bb:cc:dd:ee:ff)")
                )
        elif name in ("src_ip", "dst_ip"):
            try:
                ok = isinstance(value, str) and ipaddress.ip_address(value).version == version
            except ValueError:
                ok = False
            if not ok:
                errors.append(
                    PacketError(
                        path, f"{value!r} is not an IPv{version} address (template {template})"
                    )
                )
        elif name in ("src_port", "dst_port"):
            if not _is_int_in(value, 0, 65535):
                errors.append(PacketError(path, f"{value!r} is not a port number (0-65535)"))
        elif name in ("ttl", "payload_byte"):
            if not _is_int_in(value, 0, 255):
                errors.append(PacketError(path, f"{value!r} is not a byte value (0-255)"))
        elif name == "tcp_flags":
            if not _is_tcp(template):
                errors.append(PacketError(path, "allowed for TCP templates only"))
            elif not (isinstance(value, str) and value and set(value) <= set(TCP_FLAG_BITS)):
                errors.append(
                    PacketError(path, f"{value!r} must be letters from FSRPAUEC, e.g. 'SA'")
                )
    return errors


def internet_checksum(data: bytes) -> int:
    """RFC 1071 one's-complement checksum of ``data`` (padded with a zero byte if odd)."""
    if len(data) % 2:
        data += b"\0"
    total: int = sum(word for (word,) in struct.iter_unpack("!H", data))
    while total >> 16:
        total = (total & 0xFFFF) + (total >> 16)
    return ~total & 0xFFFF


def build(
    template: str, size: int | None = None, fields: Mapping[str, object] | None = None
) -> bytes:
    """Build one Ethernet frame (no FCS) of exactly ``size`` bytes (None: ``default_size``).

    Raises:
        PacketError: the first problem ``validate`` finds.
    """
    errors = validate(template, size, fields)
    if errors:
        raise errors[0]
    if size is None:
        size = default_size(template)
    f = {**defaults(template), **(fields or {})}
    version, tcp = _version(template), _is_tcp(template)
    protocol = 6 if tcp else 17
    src = ipaddress.ip_address(str(f["src_ip"])).packed
    dst = ipaddress.ip_address(str(f["dst_ip"])).packed
    payload = bytes([int(str(f["payload_byte"]))]) * (size - HEADER_LENGTH[template])
    sport, dport, ttl = int(str(f["src_port"])), int(str(f["dst_port"])), int(str(f["ttl"]))

    if tcp:
        flags = sum(TCP_FLAG_BITS[letter] for letter in set(str(f["tcp_flags"])))
        segment = struct.pack("!HHIIBBHHH", sport, dport, 0, 0, 5 << 4, flags, 65535, 0, 0)
        checksum_offset = 16
    else:
        segment = struct.pack("!HHHH", sport, dport, 8 + len(payload), 0)
        checksum_offset = 6
    segment += payload

    if version == 4:
        pseudo = src + dst + struct.pack("!BBH", 0, protocol, len(segment))
    else:
        pseudo = src + dst + struct.pack("!I3xB", len(segment), protocol)
    checksum = internet_checksum(pseudo + segment)
    if not tcp and checksum == 0:
        checksum = 0xFFFF  # RFC 768: zero means "no checksum", so send all ones instead
    segment = (
        segment[:checksum_offset] + checksum.to_bytes(2, "big") + segment[checksum_offset + 2 :]
    )

    if version == 4:
        header = struct.pack(
            "!BBHHHBBH4s4s", 0x45, 0, 20 + len(segment), 0, 0, ttl, protocol, 0, src, dst
        )
        header = header[:10] + internet_checksum(header).to_bytes(2, "big") + header[12:]
        ethertype = 0x0800
    else:
        header = struct.pack("!IHBB16s16s", 6 << 28, len(segment), protocol, ttl, src, dst)
        ethertype = 0x86DD
    ethernet = (
        bytes.fromhex(str(f["dst_mac"]).replace(":", ""))
        + bytes.fromhex(str(f["src_mac"]).replace(":", ""))
        + ethertype.to_bytes(2, "big")
    )
    return ethernet + header + segment


def read_frame(path: Path) -> bytes:
    """Read a raw frame file (``packets[].file``): 14 to 1514 bytes.

    Raises:
        PacketError: the file cannot be read or has the wrong length.
    """
    try:
        data = path.read_bytes()
    except OSError as err:
        raise PacketError("file", f"cannot read {path}: {err.strerror or err}") from err
    if not MIN_FRAME <= len(data) <= MAX_FRAME:
        raise PacketError("file", f"{path} has {len(data)} bytes; a frame must be 14-1514")
    return data
