"""Wire format for the TP25 hub.

Pure encoding and decoding -- no BLE, no I/O, no device state. The client layer owns
connections; this module owns bytes, so both the library and the test suite can reason
about frames without a radio.

The format is documented in `docs/protocol/probe-config.md`, decoded from the HCI
captures by
[ticket #5](https://github.com/kwood1992/thermopro-tp25-ble/issues/5). Every rule here
is asserted against all 64 captured `0x23` frames in `tests/test_probe_config.py`.

Framing, which is universal across every opcode in both directions::

    opcode | length | payload (length bytes) | checksum

`checksum` is the sum of every preceding byte, modulo 256. Commands written to the CMD
characteristic are exactly this frame and nothing else. Notifications are always padded
to 20 bytes, and **everything past the frame is residue** from the hub's shared
scratch buffer -- see `decode_frame`.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

__all__ = [
    "PROBE_CONFIG_OPCODE",
    "ProbeConfig",
    "ProbeMode",
    "checksum",
    "decode_bcd_tenths",
    "decode_frame",
    "decode_probe_config",
    "decode_probe_config_ack",
    "encode_bcd_tenths",
    "encode_frame",
    "encode_probe_config",
]

PROBE_CONFIG_OPCODE = 0x23

#: A threshold slot the hub treats as unset. Also what an empty probe port reads in the
#: temperature stream, so it means "no value here" throughout the protocol.
UNSET = b"\xff\xff"

#: Notifications are always this long, whatever the frame inside them is.
NOTIFICATION_LENGTH = 20


class ProtocolError(ValueError):
    """A frame does not match the format documented in `docs/protocol/`."""


# --------------------------------------------------------------------------------------
# Framing
# --------------------------------------------------------------------------------------


def checksum(data: bytes) -> int:
    """The trailing checksum byte for `data`: the sum of its bytes, modulo 256."""
    return sum(data) & 0xFF


def encode_frame(opcode: int, payload: bytes) -> bytes:
    """Wrap `payload` in the hub's frame: opcode, length, payload, checksum."""
    body = bytes([opcode, len(payload)]) + payload
    return body + bytes([checksum(body)])


def decode_frame(raw: bytes) -> tuple[int, bytes]:
    """Return `(opcode, payload)` for `raw`, verifying the checksum.

    Bytes past the frame are ignored, which is what makes this work on notifications.
    The hub answers a command out of the same 20-byte buffer it received the command
    into, overwriting only the head: a five-byte answer to a nine-byte command leaves
    bytes 5..8 of the command sitting in the notification, and older traffic sitting
    behind that. Those bytes carry no meaning and must never be parsed -- the length
    byte, not the notification's size, says where the message ends.
    """
    if len(raw) < 3:
        raise ProtocolError(
            f"frame too short to hold opcode, length and checksum: {raw.hex()}"
        )

    end = raw[1] + 2
    if end >= len(raw):
        raise ProtocolError(
            f"length byte 0x{raw[1]:02x} overruns {len(raw)}-byte frame: {raw.hex()}"
        )

    if raw[end] != checksum(raw[:end]):
        raise ProtocolError(
            f"checksum 0x{raw[end]:02x} does not match 0x{checksum(raw[:end]):02x}: {raw.hex()}"
        )

    return raw[0], raw[2:end]


# --------------------------------------------------------------------------------------
# Temperatures
# --------------------------------------------------------------------------------------


def decode_bcd_tenths(pair: bytes) -> float | None:
    """Decode a two-byte packed-decimal temperature in tenths of a degree.

    Returns `None` for any pair that is not valid BCD, which covers the `ffff` sentinel.
    The unit is whatever the hub is currently displaying -- this module does not
    normalise, and neither does the library.
    """
    if len(pair) != 2:
        raise ProtocolError(f"expected two bytes, got {len(pair)}")

    nibbles = ((pair[0] >> 4) & 0xF, pair[0] & 0xF, (pair[1] >> 4) & 0xF, pair[1] & 0xF)
    if any(nibble > 9 for nibble in nibbles):
        return None

    tenths = nibbles[0] * 1000 + nibbles[1] * 100 + nibbles[2] * 10 + nibbles[3]
    return tenths / 10


def encode_bcd_tenths(value: float | None) -> bytes:
    """Encode a temperature as two packed-decimal bytes; `None` becomes the sentinel."""
    if value is None:
        return UNSET

    tenths = round(value * 10)
    if not 0 <= tenths <= 9999:
        raise ProtocolError(f"{value} is outside the four-digit BCD range 0.0..999.9")

    digits = f"{tenths:04d}"
    return bytes(
        [
            int(digits[0]) << 4 | int(digits[1]),
            int(digits[2]) << 4 | int(digits[3]),
        ]
    )


# --------------------------------------------------------------------------------------
# 0x23 -- probe configuration
# --------------------------------------------------------------------------------------


class ProbeMode(Enum):
    """What kind of alarm a probe is configured for.

    Not a preset id: probe 1 was set to two different app presets ("Pulled Pork 95c"
    and "Beef Medium 66c") and both wrote `MEAT`, so the byte names the *kind* of
    profile, not which one.
    """

    NONE = 0x00
    MEAT = 0x0A
    AMBIENT = 0x82


@dataclass(frozen=True)
class ProbeConfig:
    """A whole probe profile -- the unit the hub accepts writes in.

    The frame carries exactly two threshold slots, so which field is live depends on
    the mode:

    | Mode | slot A | slot B |
    | --- | --- | --- |
    | `NONE` | unset | unset |
    | `MEAT` | `target` | `low` -- `0.0` in every captured frame |
    | `AMBIENT` | `high` | `low` |

    `pre_alarm` has **no slot at all**. Encoding a config that sets it raises, rather
    than dropping it silently and leaving the hub configured differently from what the
    caller asked for. Whether the pre-alarm can live in `MEAT`'s spare slot B is the
    open question in
    [ticket #9](https://github.com/kwood1992/thermopro-tp25-ble/issues/9).
    """

    mode: ProbeMode
    target: float | None = None
    low: float | None = None
    high: float | None = None
    pre_alarm: float | None = None


def _slots(config: ProbeConfig) -> tuple[float | None, float | None]:
    if config.mode is ProbeMode.NONE:
        return None, None
    if config.mode is ProbeMode.MEAT:
        # Every captured MEAT frame writes 0.0 into slot B, never the unset sentinel.
        return config.target, 0.0 if config.low is None else config.low
    return config.high, config.low


def encode_probe_config(index: int, config: ProbeConfig) -> bytes:
    """Encode the `0x23` write that sets probe `index` (1-based) to `config`."""
    if not 1 <= index <= 4:
        raise ProtocolError(f"probe index {index} is outside 1..4")

    if config.pre_alarm is not None:
        raise NotImplementedError(
            "the 0x23 frame has no pre-alarm slot; see "
            "https://github.com/kwood1992/thermopro-tp25-ble/issues/9"
        )

    slot_a, slot_b = _slots(config)
    payload = (
        bytes([index, config.mode.value])
        + encode_bcd_tenths(slot_a)
        + encode_bcd_tenths(slot_b)
    )
    return encode_frame(PROBE_CONFIG_OPCODE, payload)


def decode_probe_config(raw: bytes) -> tuple[int, ProbeConfig]:
    """Decode a `0x23` write back into `(index, config)`."""
    opcode, payload = decode_frame(raw)
    if opcode != PROBE_CONFIG_OPCODE:
        raise ProtocolError(f"opcode 0x{opcode:02x} is not probe configuration")
    if len(payload) != 6:
        raise ProtocolError(
            f"probe configuration takes a six-byte payload, got {len(payload)}"
        )

    index = payload[0]
    mode = ProbeMode(payload[1])
    slot_a = decode_bcd_tenths(payload[2:4])
    slot_b = decode_bcd_tenths(payload[4:6])

    if mode is ProbeMode.MEAT:
        return index, ProbeConfig(mode, target=slot_a, low=slot_b)
    if mode is ProbeMode.AMBIENT:
        return index, ProbeConfig(mode, high=slot_a, low=slot_b)
    return index, ProbeConfig(mode)


def decode_probe_config_ack(raw: bytes) -> tuple[int, ProbeMode]:
    """Decode the notification the hub sends back after a `0x23` write.

    The acknowledgement carries only the probe and the mode -- **not** the thresholds.
    It confirms the hub parsed the frame; it is not a read-back of what was stored.
    """
    opcode, payload = decode_frame(raw)
    if opcode != PROBE_CONFIG_OPCODE:
        raise ProtocolError(f"opcode 0x{opcode:02x} is not probe configuration")
    if len(payload) != 2:
        raise ProtocolError(
            f"probe-configuration acknowledgement takes a two-byte payload, got {len(payload)}"
        )

    return payload[0], ProbeMode(payload[1])
