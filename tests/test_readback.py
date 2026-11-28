"""The read-back opcodes `0x24` and `0x26`, confirmed live by ticket #13.

These two opcodes never appear in the captures -- the app does not send them -- so
unlike `test_probe_config.py` and `test_commands.py` there is no timeline to run against.
The fixtures here are the exact notifications the hub returned in the live session that
settled #13, pinned as regression detectors rather than evidence.
"""

from __future__ import annotations

import pytest

from thermopro_tp25_ble.protocol import (
    TemperatureUnit,
    Opcode,
    ProbeConfig,
    ProbeMode,
    ProtocolError,
    StatusInfo,
    decode_get_status,
    decode_probe_config,
    decode_read_alarm,
    encode_frame,
    encode_get_status,
    encode_probe_config,
    encode_read_alarm,
)

# The four 0x24 replies read back from the live device (2026-11-28), before any write:
# probe 1 NONE, probe 2 MEAT 95.0, probe 3 NONE, probe 4 NONE.
READ_ALARM_REPLIES = {
    1: ("24060100ffffffff27", ProbeConfig(mode=ProbeMode.NONE)),
    2: ("2406020a095000008f", ProbeConfig(mode=ProbeMode.MEAT, target=95.0, low=0.0)),
    3: ("24060300ffffffff29", ProbeConfig(mode=ProbeMode.NONE)),
    4: ("24060400ffffffff2a", ProbeConfig(mode=ProbeMode.NONE)),
}

# The 0x26 reply from the live device: unit Celsius, beeper enabled, battery 91,
# two unexplained trailing bytes.
GET_STATUS_REPLY = "26050c0c5b030fb0"


def _decode_read_alarm(hexstr: str) -> tuple[int, ProbeConfig]:
    return decode_read_alarm(bytes.fromhex(hexstr))


class TestReadAlarm:
    def test_decodes_each_captured_reply(self):
        for probe, (raw, expected) in READ_ALARM_REPLIES.items():
            index, config = _decode_read_alarm(raw)
            assert index == probe
            assert config == expected

    def test_meat_reply_carries_target_and_low(self):
        _, config = _decode_read_alarm(READ_ALARM_REPLIES[2][0])
        assert config == ProbeConfig(mode=ProbeMode.MEAT, target=95.0, low=0.0)

    def test_rejects_the_wrong_opcode(self):
        # A 0x23 write is not a 0x24 reply.
        with pytest.raises(ProtocolError):
            decode_read_alarm(bytes.fromhex("2306010a095000008d"))

    def test_rejects_a_short_payload(self):
        # 0x24 with a 2-byte payload (like a 0x23 ack) is not a full profile.
        with pytest.raises(ProtocolError):
            decode_read_alarm(bytes.fromhex("2402010a31"))


class TestReadAlarmEncoding:
    @pytest.mark.parametrize(
        ("probe", "expected"),
        [(1, "24010126"), (2, "24010227"), (3, "24010328"), (4, "24010429")],
    )
    def test_encode(self, probe, expected):
        assert encode_read_alarm(probe) == bytes.fromhex(expected)

    def test_rejects_out_of_range(self):
        for probe in (0, 5):
            with pytest.raises(ProtocolError):
                encode_read_alarm(probe)


class TestReadAlarmMatchesProbeConfig:
    """A 0x24 reply must decode to the same (probe, config) as the 0x23 write that
    produced it -- the two frames share the payload layout, and ticket #13 proved the
    read-back is a live read of stored config."""

    @pytest.mark.parametrize(
        "config",
        [
            ProbeConfig(mode=ProbeMode.NONE),
            ProbeConfig(mode=ProbeMode.MEAT, target=55.5),
            ProbeConfig(mode=ProbeMode.AMBIENT, high=180.0, low=29.9),
        ],
    )
    def test_round_trip(self, config):
        write = encode_probe_config(3, config)
        _, written = decode_probe_config(write)

        # Rebuild the same six-byte payload under a 0x24 header and checksum.
        reply = encode_frame(Opcode.READ_ALARM, write[2 : 2 + 6])
        index, read = decode_read_alarm(reply)

        assert index == 3
        assert read == written


class TestGetStatus:
    def test_decodes_the_captured_reply(self):
        status = decode_get_status(bytes.fromhex(GET_STATUS_REPLY))
        assert status == StatusInfo(
            unit=TemperatureUnit.CELSIUS,
            beeper_enabled=True,
            battery=0x5B,
            unknown=b"\x03\x0f",
        )

    def test_beeper_disabled_value(self):
        # 0x0f is the disabled value, same as 0x21 disable and TemperatureUnit.FAHRENHEIT.
        raw = bytes.fromhex("26050c0f5b030fb3")  # checksum = sum(26 05 0c 0f 5b 03 0f)
        status = decode_get_status(raw)
        assert status.beeper_enabled is False

    def test_encode(self):
        assert encode_get_status() == bytes.fromhex("260026")

    def test_rejects_the_wrong_opcode(self):
        with pytest.raises(ProtocolError):
            decode_get_status(bytes.fromhex("300f5c0c000300ffffffffffffffffffffa00140"))

    def test_rejects_a_wrong_payload_length(self):
        with pytest.raises(ProtocolError):
            decode_get_status(bytes.fromhex("26030c0c5b9c"))
