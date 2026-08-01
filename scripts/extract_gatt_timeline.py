#!/usr/bin/env python3
"""Extract an annotated GATT timeline from Android HCI snoop captures.

Reads pcapng files (linktype 201, ``LINKTYPE_BLUETOOTH_HCI_H4_WITH_PHDR``),
reassembles HCI ACL fragments into L2CAP frames, decodes the ATT channel
(CID 0x0004), and emits one row per ATT PDU.

Attribute handles are resolved to characteristic UUIDs by watching the
capture's own GATT discovery traffic, so no handle map has to be hard-coded.

Packet comments recorded in Wireshark (pcapng ``opt_comment``) are carried
through as annotations -- they are the ground truth linking a payload to the
user action that produced it.

Stdlib only: no tshark, scapy or pyshark required.

Usage::

    python3 scripts/extract_gatt_timeline.py CAPTURE.pcapng [...] \\
        --csv docs/protocol/gatt-timeline.csv \\
        --markdown docs/protocol/gatt-timeline.md
"""

from __future__ import annotations

import argparse
import csv
import struct
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

# --------------------------------------------------------------------------
# pcapng
# --------------------------------------------------------------------------

BLOCK_SHB = 0x0A0D0D0A
BLOCK_IDB = 0x00000001
BLOCK_SPB = 0x00000003
BLOCK_EPB = 0x00000006

OPT_ENDOFOPT = 0
OPT_COMMENT = 1
OPT_IF_TSRESOL = 9

LINKTYPE_H4_WITH_PHDR = 201
LINKTYPE_H4 = 187


@dataclass
class CapturedPacket:
    """One link-layer frame lifted out of a pcapng Enhanced Packet Block."""

    number: int
    timestamp: float
    data: bytes
    comment: str | None


def _parse_options(blob: bytes, endian: str) -> dict[int, list[bytes]]:
    """Decode a pcapng option list into ``{code: [value, ...]}``."""
    options: dict[int, list[bytes]] = {}
    offset = 0
    while offset + 4 <= len(blob):
        code, length = struct.unpack_from(endian + "HH", blob, offset)
        if code == OPT_ENDOFOPT:
            break
        value = blob[offset + 4 : offset + 4 + length]
        options.setdefault(code, []).append(value)
        offset += 4 + length + (-length % 4)
    return options


def _tsresol_divisor(options: dict[int, list[bytes]]) -> float:
    """Timestamp ticks per second for an interface, per its if_tsresol option."""
    raw = options.get(OPT_IF_TSRESOL)
    if not raw:
        return 1e6  # pcapng default: microseconds
    value = raw[0][0]
    if value & 0x80:
        return float(2 ** (value & 0x7F))
    return float(10**value)


def read_pcapng(path: Path) -> tuple[int, list[CapturedPacket]]:
    """Yield the link type and every packet in ``path``, comments attached."""
    blob = path.read_bytes()
    endian = "<"
    interfaces: list[tuple[int, float]] = []  # (linktype, ticks per second)
    packets: list[CapturedPacket] = []
    offset = 0
    number = 0

    while offset + 12 <= len(blob):
        block_type, = struct.unpack_from(endian + "I", blob, offset)
        if block_type == BLOCK_SHB:
            # Byte-order magic tells us how to read this section onwards.
            magic, = struct.unpack_from("<I", blob, offset + 8)
            endian = "<" if magic == 0x1A2B3C4D else ">"
        block_length, = struct.unpack_from(endian + "I", blob, offset + 4)
        if block_length < 12 or offset + block_length > len(blob):
            raise ValueError(f"{path}: malformed block at offset {offset}")
        body = blob[offset + 8 : offset + block_length - 4]

        if block_type == BLOCK_IDB:
            linktype, = struct.unpack_from(endian + "H", body, 0)
            options = _parse_options(body[8:], endian)
            interfaces.append((linktype, _tsresol_divisor(options)))
        elif block_type == BLOCK_EPB:
            iface, ts_high, ts_low, captured, _original = struct.unpack_from(
                endian + "IIIII", body, 0
            )
            data = body[20 : 20 + captured]
            options = _parse_options(body[20 + captured + (-captured % 4) :], endian)
            comments = options.get(OPT_COMMENT)
            comment = (
                comments[0].decode("utf-8", "replace").strip() if comments else None
            )
            _, ticks_per_second = interfaces[iface]
            number += 1
            packets.append(
                CapturedPacket(
                    number=number,
                    timestamp=((ts_high << 32) | ts_low) / ticks_per_second,
                    data=data,
                    comment=comment,
                )
            )
        elif block_type == BLOCK_SPB:
            number += 1
            packets.append(
                CapturedPacket(number=number, timestamp=0.0, data=body[4:], comment=None)
            )

        offset += block_length

    if not interfaces:
        raise ValueError(f"{path}: no interface description block")
    return interfaces[0][0], packets


# --------------------------------------------------------------------------
# HCI / L2CAP
# --------------------------------------------------------------------------

H4_ACL = 0x02

PB_CONTINUATION = 0x01
PB_START_FLUSHABLE = 0x02
CID_ATT = 0x0004


@dataclass
class _AclReassembly:
    """Partial L2CAP frame accumulating across HCI ACL fragments."""

    buffer: bytearray = field(default_factory=bytearray)
    expected: int = 0
    packet: CapturedPacket | None = None


def iter_att_pdus(packets: list[CapturedPacket], linktype: int):
    """Yield ``(packet, sent, connection_handle, att_pdu)`` for each ATT PDU.

    ``sent`` is True for host -> controller (i.e. phone -> device) traffic.
    HCI ACL fragments are reassembled per (connection handle, direction); a
    fragment that arrives without a start fragment is dropped, which happens
    when a capture begins mid-connection.
    """
    pending: dict[tuple[int, bool], _AclReassembly] = {}

    for packet in packets:
        data = packet.data
        if linktype == LINKTYPE_H4_WITH_PHDR:
            if len(data) < 5:
                continue
            direction, = struct.unpack_from(">I", data, 0)
            sent = direction == 0
            h4_type, payload = data[4], data[5:]
        elif linktype == LINKTYPE_H4:
            if len(data) < 1:
                continue
            sent = True  # no direction information available
            h4_type, payload = data[0], data[1:]
        else:
            raise ValueError(f"unsupported link type {linktype}")

        if h4_type != H4_ACL or len(payload) < 4:
            continue

        handle_and_flags, acl_length = struct.unpack_from("<HH", payload, 0)
        handle = handle_and_flags & 0x0FFF
        pb_flag = (handle_and_flags >> 12) & 0x03
        fragment = payload[4 : 4 + acl_length]
        key = (handle, sent)

        if pb_flag == PB_CONTINUATION:
            state = pending.get(key)
            if state is None:
                continue  # continuation without a start -- capture started late
            state.buffer += fragment
        else:
            if len(fragment) < 4:
                continue
            l2cap_length, = struct.unpack_from("<H", fragment, 0)
            state = _AclReassembly(
                buffer=bytearray(fragment), expected=l2cap_length + 4, packet=packet
            )
            pending[key] = state

        # The last fragment of a frame owns the timestamp and any comment.
        state.packet = packet
        if len(state.buffer) < state.expected:
            continue

        frame = bytes(state.buffer[: state.expected])
        del pending[key]
        cid, = struct.unpack_from("<H", frame, 2)
        if cid == CID_ATT and len(frame) > 4:
            yield state.packet, sent, handle, frame[4:]


# --------------------------------------------------------------------------
# ATT
# --------------------------------------------------------------------------

ATT_ERROR_RESPONSE = 0x01
ATT_EXCHANGE_MTU_REQUEST = 0x02
ATT_EXCHANGE_MTU_RESPONSE = 0x03
ATT_FIND_INFORMATION_REQUEST = 0x04
ATT_FIND_INFORMATION_RESPONSE = 0x05
ATT_READ_BY_TYPE_REQUEST = 0x08
ATT_READ_BY_TYPE_RESPONSE = 0x09
ATT_READ_REQUEST = 0x0A
ATT_READ_RESPONSE = 0x0B
ATT_READ_BY_GROUP_TYPE_REQUEST = 0x10
ATT_READ_BY_GROUP_TYPE_RESPONSE = 0x11
ATT_WRITE_REQUEST = 0x12
ATT_WRITE_RESPONSE = 0x13
ATT_HANDLE_VALUE_NOTIFICATION = 0x1B
ATT_HANDLE_VALUE_INDICATION = 0x1D
ATT_HANDLE_VALUE_CONFIRMATION = 0x1E
ATT_WRITE_COMMAND = 0x52

ATT_OPCODE_NAMES = {
    ATT_ERROR_RESPONSE: "Error Response",
    ATT_EXCHANGE_MTU_REQUEST: "Exchange MTU Request",
    ATT_EXCHANGE_MTU_RESPONSE: "Exchange MTU Response",
    ATT_FIND_INFORMATION_REQUEST: "Find Information Request",
    ATT_FIND_INFORMATION_RESPONSE: "Find Information Response",
    0x06: "Find By Type Value Request",
    0x07: "Find By Type Value Response",
    ATT_READ_BY_TYPE_REQUEST: "Read By Type Request",
    ATT_READ_BY_TYPE_RESPONSE: "Read By Type Response",
    ATT_READ_REQUEST: "Read Request",
    ATT_READ_RESPONSE: "Read Response",
    0x0C: "Read Blob Request",
    0x0D: "Read Blob Response",
    0x0E: "Read Multiple Request",
    0x0F: "Read Multiple Response",
    ATT_READ_BY_GROUP_TYPE_REQUEST: "Read By Group Type Request",
    ATT_READ_BY_GROUP_TYPE_RESPONSE: "Read By Group Type Response",
    ATT_WRITE_REQUEST: "Write Request",
    ATT_WRITE_RESPONSE: "Write Response",
    0x16: "Prepare Write Request",
    0x17: "Prepare Write Response",
    0x18: "Execute Write Request",
    0x19: "Execute Write Response",
    ATT_HANDLE_VALUE_NOTIFICATION: "Handle Value Notification",
    ATT_HANDLE_VALUE_INDICATION: "Handle Value Indication",
    ATT_HANDLE_VALUE_CONFIRMATION: "Handle Value Confirmation",
    ATT_WRITE_COMMAND: "Write Command",
    0xD2: "Signed Write Command",
}

# The characteristic declaration and the CCCD, both 16-bit SIG UUIDs.
UUID_CHARACTERISTIC_DECLARATION = 0x2803
UUID_CCCD = 0x2902

BASE_UUID_SUFFIX = "-0000-1000-8000-00805f9b34fb"


def format_uuid(raw: bytes) -> str:
    """Render a little-endian ATT UUID as canonical text."""
    if len(raw) == 2:
        return f"0000{struct.unpack('<H', raw)[0]:04x}" + BASE_UUID_SUFFIX
    if len(raw) == 16:
        hexed = raw[::-1].hex()
        return "-".join(
            (hexed[0:8], hexed[8:12], hexed[12:16], hexed[16:20], hexed[20:32])
        )
    return raw.hex()


def short_uuid(uuid: str) -> str:
    """Strip the Bluetooth base UUID down to its 16-bit short form."""
    if uuid.endswith(BASE_UUID_SUFFIX):
        return "0x" + uuid[:8].lstrip("0").rjust(4, "0")
    return uuid


@dataclass
class AttPdu:
    """One decoded ATT protocol data unit."""

    packet_number: int
    timestamp: float
    source: str
    direction: str
    opcode: int
    opcode_name: str
    handle: int | None
    payload: bytes
    comment: str | None
    detail: str = ""
    pair: str = ""


class HandleMap:
    """Attribute handle -> UUID, learned from the capture's own discovery."""

    def __init__(self) -> None:
        self._uuids: dict[int, str] = {}
        self._names: dict[int, str] = {}
        self._pending_read_by_type: int | None = None
        self._pending_find_info = False

    def uuid_for(self, handle: int | None) -> str:
        if handle is None:
            return ""
        return self._uuids.get(handle, "")

    def label(self, handle: int | None) -> str:
        if handle is None:
            return ""
        return self._names.get(handle, "")

    def observe(self, opcode: int, payload: bytes) -> None:
        """Learn handles from discovery requests and responses."""
        if opcode == ATT_READ_BY_TYPE_REQUEST and len(payload) >= 6:
            uuid = payload[4:]
            self._pending_read_by_type = (
                struct.unpack("<H", uuid)[0] if len(uuid) == 2 else None
            )
        elif opcode == ATT_READ_BY_TYPE_RESPONSE and payload:
            if self._pending_read_by_type == UUID_CHARACTERISTIC_DECLARATION:
                self._learn_characteristics(payload)
        elif opcode == ATT_FIND_INFORMATION_REQUEST:
            self._pending_find_info = True
        elif opcode == ATT_FIND_INFORMATION_RESPONSE and payload:
            self._learn_find_information(payload)
            self._pending_find_info = False

    def _learn_characteristics(self, payload: bytes) -> None:
        """Parse a Read By Type Response carrying characteristic declarations."""
        length, body = payload[0], payload[1:]
        if length < 5:
            return
        for offset in range(0, len(body) - length + 1, length):
            entry = body[offset : offset + length]
            value_handle, = struct.unpack_from("<H", entry, 3)
            uuid = format_uuid(entry[5:])
            self._uuids[value_handle] = uuid
            self._names[value_handle] = short_uuid(uuid)

    def _learn_find_information(self, payload: bytes) -> None:
        """Parse a Find Information Response, which lists descriptors."""
        fmt, body = payload[0], payload[1:]
        stride = 4 if fmt == 0x01 else 18
        if stride > len(body) + 1:
            return
        for offset in range(0, len(body) - stride + 1, stride):
            handle, = struct.unpack_from("<H", body, offset)
            uuid = format_uuid(body[offset + 2 : offset + stride])
            self._uuids.setdefault(handle, uuid)
            self._names.setdefault(handle, short_uuid(uuid))

    def annotate(self, friendly: dict[str, str]) -> None:
        """Attach human names (e.g. 'CMD') to handles by characteristic UUID."""
        for handle, uuid in self._uuids.items():
            for prefix, name in friendly.items():
                if uuid.startswith(prefix):
                    self._names[handle] = name


def decode_att(pdu: bytes) -> tuple[int, int | None, bytes, str]:
    """Split an ATT PDU into ``(opcode, handle, value, detail)``."""
    opcode = pdu[0]
    body = pdu[1:]

    if opcode in (
        ATT_WRITE_REQUEST,
        ATT_WRITE_COMMAND,
        ATT_HANDLE_VALUE_NOTIFICATION,
        ATT_HANDLE_VALUE_INDICATION,
    ):
        if len(body) < 2:
            return opcode, None, body, "truncated"
        handle, = struct.unpack_from("<H", body, 0)
        return opcode, handle, body[2:], ""
    if opcode in (ATT_READ_REQUEST, 0x0C):
        handle, = struct.unpack_from("<H", body, 0)
        return opcode, handle, b"", ""
    if opcode == ATT_ERROR_RESPONSE and len(body) >= 4:
        request, handle, error = body[0], *struct.unpack_from("<HB", body, 1)
        name = ATT_OPCODE_NAMES.get(request, f"0x{request:02x}")
        return opcode, handle, b"", f"{name} failed, error 0x{error:02x}"
    if opcode in (ATT_EXCHANGE_MTU_REQUEST, ATT_EXCHANGE_MTU_RESPONSE):
        mtu, = struct.unpack_from("<H", body, 0)
        return opcode, None, b"", f"MTU {mtu}"
    if opcode in (ATT_READ_BY_TYPE_REQUEST, ATT_READ_BY_GROUP_TYPE_REQUEST):
        start, end = struct.unpack_from("<HH", body, 0)
        uuid = short_uuid(format_uuid(body[4:]))
        return opcode, None, b"", f"{uuid} in 0x{start:04x}..0x{end:04x}"
    if opcode == ATT_FIND_INFORMATION_REQUEST:
        start, end = struct.unpack_from("<HH", body, 0)
        return opcode, None, b"", f"0x{start:04x}..0x{end:04x}"
    if opcode in (ATT_READ_BY_TYPE_RESPONSE, ATT_READ_BY_GROUP_TYPE_RESPONSE) and body:
        return opcode, None, body, describe_attribute_list(opcode, body)
    if opcode == ATT_FIND_INFORMATION_RESPONSE and body:
        return opcode, None, body, describe_find_information(body)
    return opcode, None, body, ""


def describe_attribute_list(opcode: int, body: bytes) -> str:
    """Summarise a Read By (Group) Type Response as ``handle=value`` pairs."""
    length, entries = body[0], body[1:]
    if length < 3:
        return ""
    parts: list[str] = []
    for offset in range(0, len(entries) - length + 1, length):
        entry = entries[offset : offset + length]
        handle, = struct.unpack_from("<H", entry, 0)
        if opcode == ATT_READ_BY_GROUP_TYPE_RESPONSE:
            end, = struct.unpack_from("<H", entry, 2)
            parts.append(f"0x{handle:04x}..0x{end:04x} {short_uuid(format_uuid(entry[4:]))}")
        elif length in (7, 21) and struct.unpack_from("<H", entry, 3)[0] == handle + 1:
            # Characteristic declaration: properties, value handle, UUID. The
            # value handle always immediately follows the declaration, which is
            # what tells these apart from a plain attribute-value response.
            value_handle, = struct.unpack_from("<H", entry, 3)
            uuid = short_uuid(format_uuid(entry[5:]))
            parts.append(f"0x{handle:04x} char 0x{value_handle:04x} {uuid} [{describe_properties(entry[2])}]")
        else:
            parts.append(f"0x{handle:04x}={entry[2:].hex()}")
    return "; ".join(parts)


def describe_find_information(body: bytes) -> str:
    """Summarise a Find Information Response as ``handle uuid`` pairs."""
    fmt, entries = body[0], body[1:]
    stride = 4 if fmt == 0x01 else 18
    parts: list[str] = []
    for offset in range(0, len(entries) - stride + 1, stride):
        handle, = struct.unpack_from("<H", entries, offset)
        uuid = short_uuid(format_uuid(entries[offset + 2 : offset + stride]))
        parts.append(f"0x{handle:04x} {uuid}")
    return "; ".join(parts)


CHARACTERISTIC_PROPERTY_NAMES = [
    (0x01, "broadcast"),
    (0x02, "read"),
    (0x04, "write-no-response"),
    (0x08, "write"),
    (0x10, "notify"),
    (0x20, "indicate"),
    (0x40, "signed-write"),
    (0x80, "extended"),
]


def describe_properties(bits: int) -> str:
    names = [name for mask, name in CHARACTERISTIC_PROPERTY_NAMES if bits & mask]
    return ",".join(names) if names else f"0x{bits:02x}"


FRIENDLY_CHARACTERISTICS = {
    "1086fff1": "CMD",
    "1086fff2": "DATA",
}


def build_timeline(paths: list[Path]) -> list[AttPdu]:
    """Decode every ATT PDU across ``paths`` into a single ordered timeline."""
    rows: list[AttPdu] = []
    for path in paths:
        linktype, packets = read_pcapng(path)
        handles = HandleMap()
        source_rows: list[AttPdu] = []
        for packet, sent, _conn, pdu in iter_att_pdus(packets, linktype):
            opcode, handle, value, detail = decode_att(pdu)
            handles.observe(opcode, pdu[1:])
            source_rows.append(
                AttPdu(
                    packet_number=packet.number,
                    timestamp=packet.timestamp,
                    source=path.name,
                    direction="phone->hub" if sent else "hub->phone",
                    opcode=opcode,
                    opcode_name=ATT_OPCODE_NAMES.get(opcode, f"Unknown 0x{opcode:02x}"),
                    handle=handle,
                    payload=value,
                    comment=packet.comment,
                    detail=detail,
                )
            )
        handles.annotate(FRIENDLY_CHARACTERISTICS)
        for row in source_rows:
            row.uuid = handles.uuid_for(row.handle)  # type: ignore[attr-defined]
            row.char = handles.label(row.handle)  # type: ignore[attr-defined]
        correlate(source_rows)
        rows.extend(source_rows)
    return rows


def correlate(rows: list[AttPdu]) -> None:
    """Pair each command write with the notifications that answer it.

    The hub answers a write on the command characteristic with one or more
    notifications on the data characteristic. A notification is treated as a
    response when it shares the leading opcode byte with the outstanding
    write; the first such notification closes the pair.
    """
    pair_index = 0
    outstanding: AttPdu | None = None
    for row in rows:
        is_write = row.opcode in (ATT_WRITE_REQUEST, ATT_WRITE_COMMAND)
        is_notify = row.opcode in (
            ATT_HANDLE_VALUE_NOTIFICATION,
            ATT_HANDLE_VALUE_INDICATION,
        )
        if is_write and getattr(row, "char", "") == "CMD" and row.payload:
            pair_index += 1
            row.pair = f"W{pair_index}"
            outstanding = row
        elif is_notify and outstanding is not None and row.payload:
            if row.payload[0] == outstanding.payload[0]:
                row.pair = f"{outstanding.pair} reply"
                outstanding = None


# --------------------------------------------------------------------------
# output
# --------------------------------------------------------------------------

CSV_COLUMNS = [
    "source",
    "packet",
    "time_utc",
    "elapsed_s",
    "direction",
    "handle",
    "characteristic",
    "uuid",
    "opcode",
    "opcode_name",
    "payload_hex",
    "pair",
    "detail",
    "annotation",
]


def _row_fields(row: AttPdu, epoch: float) -> dict[str, str]:
    handle = f"0x{row.handle:04x}" if row.handle is not None else ""
    stamp = datetime.fromtimestamp(row.timestamp, timezone.utc)
    return {
        "source": row.source,
        "packet": str(row.packet_number),
        "time_utc": stamp.strftime("%Y-%m-%d %H:%M:%S.%f")[:-3],
        "elapsed_s": f"{row.timestamp - epoch:.3f}",
        "direction": row.direction,
        "handle": handle,
        "characteristic": getattr(row, "char", ""),
        "uuid": getattr(row, "uuid", ""),
        "opcode": f"0x{row.opcode:02x}",
        "opcode_name": row.opcode_name,
        "payload_hex": row.payload.hex(),
        "pair": row.pair,
        "detail": row.detail,
        "annotation": row.comment or "",
    }


def write_csv(rows: list[AttPdu], path: Path, epochs: dict[str, float]) -> None:
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=CSV_COLUMNS)
        writer.writeheader()
        for row in rows:
            writer.writerow(_row_fields(row, epochs[row.source]))


MARKDOWN_COLUMNS = [
    ("elapsed_s", "t (s)"),
    ("packet", "Pkt"),
    ("direction", "Direction"),
    ("characteristic", "Char"),
    ("handle", "Handle"),
    ("opcode_name", "Opcode"),
    ("payload_hex", "Payload (hex)"),
    ("pair", "Pair"),
    ("detail", "Detail"),
]


def write_markdown(
    rows: list[AttPdu], path: Path, epochs: dict[str, float], sources: list[Path]
) -> None:
    lines: list[str] = [
        "# GATT timeline",
        "",
        "Every ATT PDU exchanged with the TP25 hub, extracted from the Android HCI",
        "snoop captures. Generated by `scripts/extract_gatt_timeline.py` -- edit the",
        "script, not this file.",
        "",
        "Rows quoted in **bold** carry a Wireshark packet comment: the user recorded",
        "what they were doing in the app at that moment, so those payloads have known",
        "ground truth. `Pair` links a command write (`W<n>`) to the notification that",
        "answers it.",
        "",
        "Machine-readable form: [`gatt-timeline.csv`](gatt-timeline.csv).",
        "",
    ]

    for source in sources:
        source_rows = [row for row in rows if row.source == source.name]
        if not source_rows:
            continue
        epoch = epochs[source.name]
        annotated = sum(1 for row in source_rows if row.comment)
        lines += [
            f"## `{source.name}`",
            "",
            f"{len(source_rows)} ATT PDUs, {annotated} annotated. "
            f"Clock starts at {datetime.fromtimestamp(epoch, timezone.utc):%Y-%m-%d %H:%M:%S} UTC.",
            "",
            "| " + " | ".join(title for _, title in MARKDOWN_COLUMNS) + " |",
            "| " + " | ".join("---" for _ in MARKDOWN_COLUMNS) + " |",
        ]
        for row in source_rows:
            fields = _row_fields(row, epoch)
            cells = [fields[key] for key, _ in MARKDOWN_COLUMNS]
            if row.comment:
                cells = [f"**{cell}**" if cell else cell for cell in cells]
            lines.append("| " + " | ".join(cells) + " |")
            if row.comment:
                note = row.comment.replace("|", "\\|")
                lines.append(
                    f"| | | | | | | | | **&#128204; {note}** |"
                )
        lines.append("")

    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("captures", nargs="+", type=Path)
    parser.add_argument("--csv", type=Path)
    parser.add_argument("--markdown", type=Path)
    args = parser.parse_args(argv)

    rows = build_timeline(args.captures)
    if not rows:
        print("no ATT traffic found", file=sys.stderr)
        return 1

    epochs = {}
    for row in rows:
        epochs.setdefault(row.source, row.timestamp)

    if args.csv:
        write_csv(rows, args.csv, epochs)
        print(f"wrote {args.csv} ({len(rows)} rows)")
    if args.markdown:
        write_markdown(rows, args.markdown, epochs, args.captures)
        print(f"wrote {args.markdown}")
    if not args.csv and not args.markdown:
        for row in rows:
            fields = _row_fields(row, epochs[row.source])
            print(
                f"{fields['elapsed_s']:>10} {fields['direction']:<10} "
                f"{fields['characteristic']:<5} {fields['opcode_name']:<26} "
                f"{fields['payload_hex']}"
                + (f"   <- {row.comment}" if row.comment else "")
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
