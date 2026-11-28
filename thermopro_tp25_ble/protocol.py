"""Wire format for the TP25 hub.

Pure encoding and decoding -- no BLE, no I/O, no device state. The client layer owns
connections; this module owns bytes, so both the library and the test suite can reason
about frames without a radio.

The format is documented in `docs/protocol/probe-config.md`, decoded from the HCI
captures by
[ticket #5](https://github.com/kwood1992/thermopro-tp25-ble/issues/5). Every rule here
is asserted against all 64 captured `0x23` frames in `tests/test_probe_config.py`.

The rest of the command families and the full notification taxonomy are in
`docs/protocol/commands.md`, decoded by
[ticket #6](https://github.com/kwood1992/thermopro-tp25-ble/issues/6) and asserted in
`tests/test_commands.py`.

**Every temperature on the wire is Celsius**, in both directions, whatever the hub's
screen is set to -- see `TemperatureUnit`.

Framing, which is universal across every opcode in both directions::

    opcode | length | payload (length bytes) | checksum

`checksum` is the sum of every preceding byte, modulo 256. Commands written to the CMD
characteristic are exactly this frame and nothing else. Notifications are always padded
to 20 bytes, and **everything past the frame is residue** from the hub's shared
scratch buffer -- see `decode_frame`.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import Enum, IntEnum

__all__ = [
    "CLOCK_EPOCH",
    "PROBE_CONFIG_OPCODE",
    "Ack",
    "TemperatureUnit",
    "Opcode",
    "ProbeConfig",
    "ProbeMode",
    "StatusInfo",
    "TemperatureFrame",
    "checksum",
    "decode_bcd_tenths",
    "decode_clock",
    "decode_display_unit",
    "decode_frame",
    "decode_get_status",
    "decode_notification",
    "decode_probe_config",
    "decode_probe_config_ack",
    "decode_read_alarm",
    "decode_temperature",
    "encode_bcd_tenths",
    "encode_clock",
    "encode_display_unit",
    "encode_frame",
    "encode_get_status",
    "encode_hub_alarm",
    "encode_opening",
    "encode_probe_config",
    "encode_read_alarm",
    "encode_read_identity",
    "encode_silence_alarm",
]

PROBE_CONFIG_OPCODE = 0x23


class Opcode(IntEnum):
    """Every opcode the hub speaks.

    Eight appear in the captures as writes to CMD, and every captured notification
    except `TEMPERATURE` is the hub answering the write that preceded it -- the
    per-opcode counts match exactly in both directions across the whole capture. The
    hub raises no events of its own.

    `READ_ALARM` and `GET_STATUS` never appear in the captures: the app does not send
    them. They were confirmed live against the hub and are the read-back path the
    captures lacked -- see `docs/protocol/commands.md`.

    `OPENING` and `IDENTITY` are named for their position and their effect, not their
    meaning, which is unknown; see `docs/protocol/commands.md`.
    """

    OPENING = 0x01
    DISPLAY_UNIT = 0x20
    HUB_ALARM = 0x21
    PROBE_CONFIG = 0x23
    READ_ALARM = 0x24
    GET_STATUS = 0x26
    SILENCE_ALARM = 0x27
    CLOCK = 0x28
    TEMPERATURE = 0x30
    IDENTITY = 0x41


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

    The unit is **Celsius**. Ticket #5 recorded it as "the hub's display unit", inferred
    from frames that happened to be captured in Celsius; ticket #6 switched the hub to
    Fahrenheit mid-stream and the transmitted numbers did not move. `TemperatureUnit`
    describes the screen, not the wire.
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

    Thresholds are Celsius. Confirmed live: writing a target while the hub displayed
    Fahrenheit changed neither the stored value nor when the alarm fired, so the wire is
    Celsius in *both* directions -- the display unit is presentation only, exactly as
    for the temperature stream (see `TemperatureUnit`).

    `pre_alarm` has **no slot at all**. Encoding a config that sets it raises, rather
    than dropping it silently and leaving the hub configured differently from what the
    caller asked for. Confirmed live: `MEAT`'s spare slot B is stored but ignored by the
    alarm logic in both directions, so it cannot carry a pre-alarm -- the feature needs
    the two-stage scheme or `AMBIENT`'s high/low band instead.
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


def _decode_probe_profile(payload: bytes) -> tuple[int, ProbeConfig]:
    """Decode a six-byte `probe | mode | slotA | slotB` payload into `(index, config)`.

    Shared by `decode_probe_config` (a `0x23` write) and `decode_read_alarm` (a `0x24`
    reply), which carry the same payload layout.
    """
    index = payload[0]
    mode = ProbeMode(payload[1])
    slot_a = decode_bcd_tenths(payload[2:4])
    slot_b = decode_bcd_tenths(payload[4:6])

    if mode is ProbeMode.MEAT:
        return index, ProbeConfig(mode, target=slot_a, low=slot_b)
    if mode is ProbeMode.AMBIENT:
        return index, ProbeConfig(mode, high=slot_a, low=slot_b)
    return index, ProbeConfig(mode)


def decode_probe_config(raw: bytes) -> tuple[int, ProbeConfig]:
    """Decode a `0x23` write back into `(index, config)`."""
    opcode, payload = decode_frame(raw)
    if opcode != PROBE_CONFIG_OPCODE:
        raise ProtocolError(f"opcode 0x{opcode:02x} is not probe configuration")
    if len(payload) != 6:
        raise ProtocolError(
            f"probe configuration takes a six-byte payload, got {len(payload)}"
        )

    return _decode_probe_profile(payload)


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


# --------------------------------------------------------------------------------------
# 0x24 and 0x26 -- the read-back opcodes the app never sends
# --------------------------------------------------------------------------------------


@dataclass(frozen=True)
class StatusInfo:
    """The hub's status, read by the `0x26` get-status opcode.

    Confirmed live: the reply payload is `unit | beeper | battery | b0 | b1`, five
    bytes. `unknown` holds the two trailing bytes (`b0`, `b1`), not yet explained.
    `battery` agrees with the temperature stream's battery byte (see
    `TemperatureFrame`), and `beeper_enabled` is the same `0x0c`/`0x0f` pair that `0x21`
    writes (see `encode_hub_alarm`).
    """

    unit: TemperatureUnit
    beeper_enabled: bool
    battery: int
    unknown: bytes


def encode_read_alarm(probe: int) -> bytes:
    """Encode the `0x24` read-alarm request for probe `probe` (1-based)."""
    if not 1 <= probe <= PROBE_COUNT:
        raise ProtocolError(f"probe index {probe} is outside 1..{PROBE_COUNT}")
    return encode_frame(Opcode.READ_ALARM, bytes([probe]))


def decode_read_alarm(raw: bytes) -> tuple[int, ProbeConfig]:
    """Decode a `0x24` reply into `(probe, config)`.

    The reply payload has the same `probe | mode | slotA | slotB` layout as a `0x23`
    write, so it decodes through the shared profile reader.
    """
    opcode, payload = decode_frame(raw)
    if opcode != Opcode.READ_ALARM:
        raise ProtocolError(f"opcode 0x{opcode:02x} is not a read-alarm reply")
    if len(payload) != 6:
        raise ProtocolError(
            f"a read-alarm reply takes a six-byte payload, got {len(payload)}"
        )

    return _decode_probe_profile(payload)


def encode_get_status() -> bytes:
    """Encode the `0x26` get-status request. Takes no payload."""
    return encode_frame(Opcode.GET_STATUS, b"")


def decode_get_status(raw: bytes) -> StatusInfo:
    """Decode a `0x26` get-status reply into a `StatusInfo`."""
    opcode, payload = decode_frame(raw)
    if opcode != Opcode.GET_STATUS:
        raise ProtocolError(f"opcode 0x{opcode:02x} is not a get-status reply")
    if len(payload) != 5:
        raise ProtocolError(
            f"a get-status reply takes a five-byte payload, got {len(payload)}"
        )

    unit = TemperatureUnit(payload[0])
    beeper_enabled = payload[1] == TemperatureUnit.CELSIUS.value
    return StatusInfo(
        unit=unit,
        beeper_enabled=beeper_enabled,
        battery=payload[2],
        unknown=bytes(payload[3:5]),
    )


# --------------------------------------------------------------------------------------
# 0x30 -- the temperature stream
# --------------------------------------------------------------------------------------

#: How many probe ports the hub reports. The frame carries six two-byte slots; the last
#: two are `ffff` in all 394 captured frames and this hub has four ports.
PROBE_COUNT = 4

#: Seconds between temperature notifications: 383 of 393 captured gaps are exactly this.
STREAM_INTERVAL = 1.5


class TemperatureUnit(Enum):
    """What the hub shows on its **screen**.

    This does not affect the wire. Switching the hub to Fahrenheit mid-capture flipped
    this byte and left the transmitted readings untouched -- 28.7 stayed 28.7 rather
    than becoming 83.7 -- so every temperature in this protocol is Celsius and the unit
    is presentation only.

    The two values are shared with `encode_hub_alarm`, where they mean enabled and
    disabled instead. Why a two-state setting is `0x0c`/`0x0f` is not known; no third
    value exists anywhere in the captures.
    """

    CELSIUS = 0x0C
    FAHRENHEIT = 0x0F


@dataclass(frozen=True)
class TemperatureFrame:
    """One `0x30` notification: the hub's whole visible state, every 1.5 seconds.

    `probes` is Celsius, in port order, `None` for an empty port -- probe *n* is
    `probes[n - 1]`, matching `0x23`'s 1-based numbering. The slot index is the port
    index: unplugging a probe from port 1 and plugging it into port 2 moved the reading
    from slot 1 to slot 2 in the captures.

    `alarm_ringing` is the *only* way an alarm reaches us. The hub sends no alarm event;
    it raises this bit in the stream and clears it when the alarm stops or `0x27`
    silences it. Both captured alarms were probe 1, so whether the byte is a boolean or
    a per-probe bitmask is unresolved -- read as "something is sounding".

    `battery_percent` is the hub's battery level, 0-100. It read `0x5c` (92) in every
    captured frame and `0x5b` (91) live -- corroborated by the `0x26` status byte
    agreeing with it, and by the value having moved between captures. It is treated as
    battery, with the caveat that no controlled test (bench supply or cell swap) has
    confirmed it yet;
    [ticket #14](https://github.com/kwood1992/thermopro-tp25-ble/issues/14) tracks it.
    """

    probes: tuple[float | None, ...]
    unit: TemperatureUnit
    alarm_ringing: bool
    battery_percent: int


def decode_temperature(raw: bytes) -> TemperatureFrame:
    """Decode a `0x30` temperature notification."""
    opcode, payload = decode_frame(raw)
    if opcode != Opcode.TEMPERATURE:
        raise ProtocolError(f"opcode 0x{opcode:02x} is not a temperature frame")
    if len(payload) != 15:
        raise ProtocolError(
            f"a temperature frame takes a fifteen-byte payload, got {len(payload)}"
        )

    # Slots 5 and 6 (payload[11:15]) are deliberately dropped: unset in every captured
    # frame, on a hub with four ports.
    probes = tuple(
        decode_bcd_tenths(payload[3 + 2 * slot : 5 + 2 * slot])
        for slot in range(PROBE_COUNT)
    )
    return TemperatureFrame(
        probes=probes,
        unit=TemperatureUnit(payload[1]),
        alarm_ringing=bool(payload[2]),
        battery_percent=payload[0],
    )


# --------------------------------------------------------------------------------------
# The settings commands
# --------------------------------------------------------------------------------------


def encode_display_unit(unit: TemperatureUnit) -> bytes:
    """Encode the `0x20` write that sets what the hub's screen shows.

    Cosmetic: it does not change the unit of anything transmitted.
    """
    return encode_frame(Opcode.DISPLAY_UNIT, bytes([unit.value]))


def decode_display_unit(raw: bytes) -> TemperatureUnit:
    """Decode a `0x20` write back into the unit it sets."""
    opcode, payload = decode_frame(raw)
    if opcode != Opcode.DISPLAY_UNIT:
        raise ProtocolError(f"opcode 0x{opcode:02x} is not a display-unit command")
    if len(payload) != 1:
        raise ProtocolError(
            f"display unit takes a one-byte payload, got {len(payload)}"
        )
    return TemperatureUnit(payload[0])


def encode_hub_alarm(enabled: bool) -> bytes:
    """Encode the `0x21` write, reusing `TemperatureUnit`'s two byte values.

    This controls the hub's **buzzer**, not the app's push notifications. Confirmed
    live: with `0x21 = 0x0f` (disabled) the `0x30` alarm flag still rises when a
    threshold is crossed, but the hub stays silent. The `0x26` status byte for the
    beeper tracks this exact value. So disabling it mutes the beeper while alarm
    detection continues -- the Home Assistant entity this maps to is a *hub-alarm mute*.
    """
    value = TemperatureUnit.CELSIUS.value if enabled else TemperatureUnit.FAHRENHEIT.value
    return encode_frame(Opcode.HUB_ALARM, bytes([value]))


def encode_silence_alarm() -> bytes:
    """Encode the `0x27` write that silences an alarm that is currently sounding.

    Takes no payload. The hub clears `TemperatureFrame.alarm_ringing` about one stream
    interval later.
    """
    return encode_frame(Opcode.SILENCE_ALARM, b"")


# --------------------------------------------------------------------------------------
# 0x28 -- the clock
# --------------------------------------------------------------------------------------

#: The hub counts seconds from here. Three connections, three writes, one epoch, agreeing
#: to within 0.6s -- and the deltas between them match the elapsed capture time.
CLOCK_EPOCH = datetime(2020, 1, 1)  # noqa: DTZ001 -- naive: this is local civil time


def encode_clock(when: datetime) -> bytes:
    """Encode the `0x28` write that sets the hub's clock.

    `when` is naive local civil time. The capture cannot separate "epoch 2020-01-01
    local, phone in UTC+2" from "epoch 2020-01-01 02:00 UTC, phone in UTC"; local is the
    reading a device with a screen would want, and nothing in this library depends on
    which is right.
    """
    if when.tzinfo is not None:
        raise ProtocolError("the hub's clock is naive local civil time, not an instant")

    seconds = round((when - CLOCK_EPOCH).total_seconds())
    if not 0 <= seconds <= 0xFFFFFFFF:
        raise ProtocolError(f"{when} is outside the hub's clock range")

    return encode_frame(Opcode.CLOCK, seconds.to_bytes(4, "big"))


def decode_clock(raw: bytes) -> datetime:
    """Decode a `0x28` frame back into the wall-clock time it carries."""
    opcode, payload = decode_frame(raw)
    if opcode != Opcode.CLOCK:
        raise ProtocolError(f"opcode 0x{opcode:02x} is not a clock command")
    if len(payload) != 4:
        raise ProtocolError(f"the clock takes a four-byte payload, got {len(payload)}")

    return CLOCK_EPOCH + timedelta(seconds=int.from_bytes(payload, "big"))


# --------------------------------------------------------------------------------------
# 0x01 and 0x41 -- the two frames we replay
# --------------------------------------------------------------------------------------

#: The payload of the first frame the app writes after enabling notifications. Opaque,
#: and safe to replay: an independent 2025 capture of a different hub, by a different
#: person, writes these same bytes, so they are not a per-phone or per-session token.
#: A decompilation of the vendor app describes them as generated from random values
#: through lookup tables -- obfuscation the device inverts, not a credential.
#:
#: Replay it exactly. The hub validates the payload, not merely its length: altering a
#: byte and correcting the checksum stops the temperature stream from starting.
OPENING_PAYLOAD = bytes.fromhex("8a7a13b73ed68b67c2")


def encode_opening() -> bytes:
    """Encode the `0x01` frame that opens a session. The hub answers `01 01 0a`.

    Required. Without it the hub streams nothing and drops the connection after 15-20
    seconds.
    """
    return encode_frame(Opcode.OPENING, OPENING_PAYLOAD)


def encode_read_identity() -> bytes:
    """Encode the `0x41` read. The hub answers `26 11`, constant, meaning unknown.

    Sent because the app sends it and we do not know that it is optional. Nothing reads
    the answer.
    """
    return encode_frame(Opcode.IDENTITY, b"")


# --------------------------------------------------------------------------------------
# Dispatch
# --------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Ack:
    """A notification answering a command, rather than the temperature stream.

    Every notification the hub sends other than `0x30` is one of these: the counts match
    the writes exactly, opcode for opcode. `payload` is the frame's declared payload and
    nothing else -- for `0x20`, `0x21` and `0x27` that is empty, and the bytes that look
    like an echo of what you wrote are residue from the hub's shared buffer.
    """

    opcode: int
    payload: bytes


def decode_notification(raw: bytes) -> TemperatureFrame | Ack:
    """Classify one notification. The entry point for everything arriving on DATA.

    Dispatching on the opcode is the whole fix for decoding a command's acknowledgement
    as a temperature: a `0x23` reply is an `Ack`, never a reading. Unknown opcodes come
    back as an `Ack` too, so a firmware that grows a family logs an unexpected opcode
    instead of inventing a temperature.
    """
    opcode, payload = decode_frame(raw)
    if opcode == Opcode.TEMPERATURE:
        return decode_temperature(raw)
    return Ack(opcode=opcode, payload=payload)
