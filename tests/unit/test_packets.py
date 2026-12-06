# Covers: FR-RUN-012
"""Packet templates: byte-exact against scapy vectors, checksums verified independently."""

import json
import struct
from pathlib import Path

import pytest

from netbench_ci.packets import (
    HEADER_LENGTH,
    MAX_FRAME,
    PacketError,
    build,
    default_size,
    defaults,
    internet_checksum,
    read_frame,
)

VECTORS = json.loads(
    (Path(__file__).parents[1] / "fixtures" / "packets" / "vectors.json").read_text()
)["vectors"]


def reference_checksum(data: bytes) -> int:
    """RFC 1071, written differently from the code under test (struct, end-around carry loop)."""
    if len(data) % 2:
        data += b"\0"
    total = 0
    for (word,) in struct.iter_unpack("!H", data):
        total += word
        while total > 0xFFFF:
            total = (total & 0xFFFF) + 1
    return ~total & 0xFFFF


def l4_pseudo_header(frame: bytes) -> tuple[bytes, bytes]:
    """(pseudo-header, L4 segment) of an Ethernet frame built by ``build``."""
    if frame[12:14] == b"\x08\x00":
        ip = frame[14:34]
        segment = frame[34 : 14 + int.from_bytes(ip[2:4], "big")]
        pseudo = ip[12:20] + bytes([0, ip[9]]) + len(segment).to_bytes(2, "big")
    else:
        ip = frame[14:54]
        segment = frame[54 : 54 + int.from_bytes(ip[4:6], "big")]
        pseudo = ip[8:40] + len(segment).to_bytes(4, "big") + bytes([0, 0, 0, ip[6]])
    return pseudo, segment


@pytest.mark.parametrize("vector", VECTORS, ids=lambda v: f"{v['template']}-{v['size']}")
def test_bytes_match_the_scapy_vectors(vector: dict[str, object]) -> None:
    frame = build(str(vector["template"]), int(str(vector["size"])), vector["fields"])  # type: ignore[arg-type]
    assert frame.hex() == vector["hex"]


@pytest.mark.parametrize("vector", VECTORS, ids=lambda v: f"{v['template']}-{v['size']}")
def test_checksums_are_valid_by_an_independent_implementation(vector: dict[str, object]) -> None:
    frame = bytes.fromhex(str(vector["hex"]))
    if frame[12:14] == b"\x08\x00":
        assert reference_checksum(frame[14:34]) == 0  # IPv4 header checksum
    pseudo, segment = l4_pseudo_header(frame)
    assert reference_checksum(pseudo + segment) == 0  # UDP/TCP checksum


def test_internet_checksum_rfc1071_example() -> None:
    # RFC 1071 section 3: words 0001 f203 f4f5 f6f7 sum to ddf2; the checksum is its complement.
    assert internet_checksum(bytes.fromhex("0001f203f4f5f6f7")) == 0x220D
    assert internet_checksum(b"\x01") == reference_checksum(b"\x01")


def test_udp_checksum_zero_is_sent_as_ffff() -> None:
    for port in range(65536):
        frame = build("ipv4_udp", 42, {"dst_port": port})
        pseudo, segment = l4_pseudo_header(frame)
        zeroed = segment[:6] + b"\0\0" + segment[8:]
        if reference_checksum(pseudo + zeroed) in (0, 0xFFFF):
            assert segment[6:8] == b"\xff\xff"
            return
    pytest.fail("no port gives a zero UDP checksum")  # pragma: no cover


def test_defaults_depend_on_the_ip_version() -> None:
    assert defaults("ipv4_udp")["src_ip"] == "10.0.0.1"
    assert defaults("ipv6_tcp")["dst_ip"] == "fd00::2"
    assert defaults("ipv6_tcp")["tcp_flags"] == "S"
    assert "tcp_flags" not in defaults("ipv4_udp")


def test_minimum_and_maximum_sizes() -> None:
    assert HEADER_LENGTH == {"ipv4_udp": 42, "ipv6_udp": 62, "ipv4_tcp": 54, "ipv6_tcp": 74}
    for template, minimum in HEADER_LENGTH.items():
        assert len(build(template, minimum)) == minimum
        assert len(build(template, MAX_FRAME)) == MAX_FRAME
        with pytest.raises(PacketError, match=rf"size: {minimum - 1} is smaller than"):
            build(template, minimum - 1)
        with pytest.raises(PacketError, match="size: 1515 is larger than 1514"):
            build(template, 1515)


@pytest.mark.parametrize(
    ("template", "fields", "field", "message"),
    [
        ("ipv4_udp", {"vlan": 5}, "fields.vlan", "unknown field"),
        ("ipv4_udp", {"src_ip": "fd00::9"}, "fields.src_ip", "not an IPv4 address"),
        ("ipv6_udp", {"dst_ip": "10.0.0.9"}, "fields.dst_ip", "not an IPv6 address"),
        ("ipv4_udp", {"dst_mac": "02:00:00:00:00"}, "fields.dst_mac", "not a MAC address"),
        ("ipv4_udp", {"dst_port": 70000}, "fields.dst_port", "0-65535"),
        ("ipv4_udp", {"src_port": "53"}, "fields.src_port", "0-65535"),
        ("ipv4_udp", {"ttl": 256}, "fields.ttl", "0-255"),
        ("ipv4_udp", {"payload_byte": -1}, "fields.payload_byte", "0-255"),
        ("ipv4_udp", {"tcp_flags": "S"}, "fields.tcp_flags", "TCP templates only"),
        ("ipv4_tcp", {"tcp_flags": "SX"}, "fields.tcp_flags", "letters from FSRPAUEC"),
        ("ipv4_tcp", {"ttl": True}, "fields.ttl", "0-255"),
    ],
)
def test_bad_fields_name_the_field(
    template: str, fields: dict[str, object], field: str, message: str
) -> None:
    with pytest.raises(PacketError, match=message) as exc:
        build(template, 64, fields)
    assert exc.value.field == field


def test_other_bad_inputs() -> None:
    with pytest.raises(PacketError, match="not one of"):
        defaults("ipv5_udp")
    with pytest.raises(PacketError, match="size: '64' is not a frame size"):
        build("ipv4_udp", "64")  # type: ignore[arg-type]
    with pytest.raises(PacketError, match="'not-an-ip' is not an IPv4 address"):
        build("ipv4_udp", 64, {"src_ip": "not-an-ip"})


def test_unknown_template() -> None:
    with pytest.raises(PacketError, match="not one of ipv4_udp, ipv6_udp, ipv4_tcp, ipv6_tcp"):
        build("ipv4-udp", 64)
    with pytest.raises(PacketError, match="not one of"):
        default_size("ipv4-udp")


@pytest.mark.parametrize(
    ("template", "size"),
    [("ipv4_udp", 64), ("ipv6_udp", 64), ("ipv4_tcp", 64), ("ipv6_tcp", 74)],
)
def test_default_size_is_64_or_the_headers_if_longer(template: str, size: int) -> None:
    # Owner decision 2026-12-04: max(64, template minimum), so every template works without size.
    assert default_size(template) == size == max(64, HEADER_LENGTH[template])
    assert len(build(template)) == size


def test_read_frame_accepts_14_to_1514_bytes(tmp_path: Path) -> None:
    for size in (14, 1514):
        path = tmp_path / f"frame-{size}.bin"
        path.write_bytes(bytes(size))
        assert read_frame(path) == bytes(size)
    for size in (13, 1515):
        path = tmp_path / f"bad-{size}.bin"
        path.write_bytes(bytes(size))
        with pytest.raises(PacketError, match=f"{size} bytes; a frame must be 14-1514"):
            read_frame(path)
    with pytest.raises(PacketError, match="cannot read"):
        read_frame(tmp_path / "missing.bin")
