"""Golden frames harvested from the HCI captures.

READ THIS BEFORE TRUSTING A NUMBER IN THIS FILE.

These fixtures are **regression detectors, not correctness proofs**. We have no
independent ground truth for what the hub was actually displaying when these frames
were captured -- no app screenshots, no bench readings. The expected values below
encode our *current* reading of the wire format (BCD tenths of a degree). If that
reading is wrong, these fixtures will lock the error in and go green while the hub
misbehaves.

The mitigation is provenance: every fixture carries the capture file and packet
number it came from, so any expectation can be traced back to a row in
``gatt-timeline.csv`` and re-examined. When a fixture's expected value changes,
the commit message should say what new evidence justified it.

Ticket #5 has since put one plank under this: the *target temperature* encoding is
confirmed by the hub's own alarm, so BCD-tenths is no longer a guess for any
temperature field. See ``tests/test_probe_config.py`` and
``docs/protocol/probe-config.md``. Everything else in this file is still unwitnessed.

Frame layout. Every frame in both directions is::

    opcode | length | payload (length bytes) | checksum-of-everything-before

Notifications are then padded to 20 bytes with **residue** -- stale bytes from the
hub's shared scratch buffer, which is why an echo's tail contains fragments of the
command that provoked it. Byte 1 says where the message ends; the rest is not data.

    0x30 temperature   30 0f 5c 0c AL | P1 P1 P2 P2 P3 P3 P4 P4 | ff ff ff ff | CK | 01 40
    echo (all others)  OP LN | payload (LN bytes) | CK | residue ...

Probe temperatures are BCD, tenths of a degree, in the hub's current display unit.
``ffff`` means no probe is attached to that port. ``AL`` is the alarm flag -- it pulses
when a probe crosses its configured threshold (ticket #6 owns naming it properly).
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class GoldenFrame:
    """One captured frame and what we believe it decodes to."""

    name: str
    hex: str
    source: str
    packet: int
    #: Expected per-probe temperature, probe 1 first. ``None`` means no probe attached.
    temperatures: tuple[float | None, ...] = ()
    note: str = ""

    @property
    def raw(self) -> bytes:
        return bytes.fromhex(self.hex)

    @property
    def opcode(self) -> int:
        return self.raw[0]

    @property
    def provenance(self) -> str:
        return f"{self.source} packet {self.packet}"


# --------------------------------------------------------------------------------------
# 0x30 -- temperature stream. The only unsolicited frame the hub sends.
# --------------------------------------------------------------------------------------

TEMPERATURE_FRAMES: tuple[GoldenFrame, ...] = (
    GoldenFrame(
        name="one probe attached",
        hex="300f5c0c000292ffffffffffffffffffff310140",
        source="capture2.pcapng",
        packet=1090,
        temperatures=(29.2, None, None, None),
        note="Probe 1 reading 29.2; ports 2-4 empty.",
    ),
    GoldenFrame(
        name="no probes attached",
        hex="300f5c0c00ffffffffffffffffffffffff9b0140",
        source="capture3.pcapng",
        packet=7217,
        temperatures=(None, None, None, None),
        note="All four ports empty -- the hub still streams at the same cadence.",
    ),
    GoldenFrame(
        name="probe 2 only",
        hex="300f5c0c00ffff0332ffffffffffffffffd20140",
        source="capture3.pcapng",
        packet=7222,
        temperatures=(None, 33.2, None, None),
        note="Proves probe ordering is positional -- an empty port 1 does not shift "
        "probe 2's reading down.",
    ),
)


# --------------------------------------------------------------------------------------
# Echo notifications -- one per command written, sharing the command's opcode byte.
# We do not yet know how to decode their payloads; tickets #5 and #6 own that. What we
# assert today is only that they are NOT temperature frames.
# --------------------------------------------------------------------------------------

ECHO_FRAMES: tuple[GoldenFrame, ...] = (
    GoldenFrame(
        name="0x01 handshake echo",
        hex="01010a0c13b73ed68b67c2a00020b73ed68b67c2",
        source="capture2.pcapng",
        packet=1076,
        note="Only echo whose tail is not 0200 -- shape not understood.",
    ),
    GoldenFrame(
        name="0x41 handshake echo",
        hex="410226117a00917d0000cf190020480000200200",
        source="capture2.pcapng",
        packet=1080,
    ),
    GoldenFrame(
        name="0x28 handshake echo",
        hex="28040b4c0a4cd97d0000e2190020480000200200",
        source="capture2.pcapng",
        packet=1084,
    ),
    GoldenFrame(
        name="0x20 display-unit echo",
        hex="2000202d0000917d0000f9190020480000200200",
        source="capture2.pcapng",
        packet=1088,
        note="Echo of 20010c2d (set Celsius).",
    ),
    GoldenFrame(
        name="0x23 probe-config echo",
        hex="23020182a8990588ea00001a0020480000200200",
        source="capture2.pcapng",
        packet=1093,
        note="Echo of 2306018218990588ea (probe 1 -> ambient).",
    ),
    GoldenFrame(
        name="0x21 alarm-enable echo",
        hex="210021310000917d00000e1a0020480000200200",
        source="capture2.pcapng",
        packet=1249,
        note="Echo of 21010f31 (disable device alarm).",
    ),
    GoldenFrame(
        name="0x27 alarm-trigger echo",
        hex="270027000000917d0000181a0020480000200200",
        source="capture3.pcapng",
        packet=7057,
        note="0x27 has no name in constants.py. Annotated in the timeline as a "
        "possible alarm callback for probe 1. Owned by ticket #6.",
    ),
)


# --------------------------------------------------------------------------------------
# Outbound commands, for the write-side checksum rule.
# --------------------------------------------------------------------------------------

COMMAND_FRAMES: tuple[GoldenFrame, ...] = (
    GoldenFrame("set Celsius", "20010c2d", "capture2.pcapng", 1085),
    GoldenFrame("set Fahrenheit", "20010f30", "capture2.pcapng", 1144),
    GoldenFrame("disable device alarm", "21010f31", "capture2.pcapng", 1245),
    GoldenFrame("probe 3 -> no profile", "23060300ffffffff28", "capture2.pcapng", 1098),
    GoldenFrame("probe 1 -> ambient", "2306018218990588ea", "capture2.pcapng", 1091),
)


ALL_NOTIFICATIONS: tuple[GoldenFrame, ...] = TEMPERATURE_FRAMES + ECHO_FRAMES
