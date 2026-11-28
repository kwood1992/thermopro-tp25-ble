"""Pinned read-back replies from the live 2026-11-28 session that settled #13.

These are regression detectors for the client-level read API, not independent evidence
for the protocol decoders. `tests/test_readback.py` owns the decoder contract; these
constants let client tests reuse the exact same bytes.
"""

from __future__ import annotations

from thermopro_tp25_ble.protocol import ProbeConfig, ProbeMode, TemperatureUnit

# Probe 1 NONE, probe 2 MEAT 95.0, probe 3 NONE, probe 4 NONE, before any write.
READ_ALARM_REPLIES = {
    1: ("24060100ffffffff27", ProbeConfig(mode=ProbeMode.NONE)),
    2: ("2406020a095000008f", ProbeConfig(mode=ProbeMode.MEAT, target=95.0, low=0.0)),
    3: ("24060300ffffffff29", ProbeConfig(mode=ProbeMode.NONE)),
    4: ("24060400ffffffff2a", ProbeConfig(mode=ProbeMode.NONE)),
}

# Unit Celsius, beeper enabled, battery 91, two unexplained trailing bytes.
GET_STATUS_REPLY = "26050c0c5b030fb0"


def status_reply(
    *, beeper_enabled: bool, unit: TemperatureUnit = TemperatureUnit.CELSIUS
) -> bytes:
    """Build a valid 0x26 reply with the beeper byte of interest."""
    payload = bytes(
        [
            unit.value,
            0x0C if beeper_enabled else 0x0F,
            0x5B,
            0x03,
            0x0F,
        ]
    )
    body = bytes([0x26, len(payload)]) + payload
    return body + bytes([sum(body) & 0xFF])
