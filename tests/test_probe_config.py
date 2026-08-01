"""The `0x23` probe-configuration family, decoded by ticket #5.

These are not sampled fixtures. Every test here runs against *every* matching frame in
`gatt-timeline.csv`, so a claim that survives is a claim about all 893 captured PDUs
rather than about the handful someone thought to paste in.

`test_target_temperature_is_confirmed_by_the_hubs_own_alarm` is the exception to the
warning in `tests/fixtures/frames.py` that we have no ground truth for the wire format.
For the target field we now do: the hub told us.
"""

from __future__ import annotations

import pytest

from thermopro_tp25_ble.protocol import (
    PROBE_CONFIG_OPCODE,
    ProbeConfig,
    ProbeMode,
    ProtocolError,
    decode_bcd_tenths,
    decode_frame,
    decode_probe_config,
    decode_probe_config_ack,
    encode_bcd_tenths,
    encode_frame,
    encode_probe_config,
)

TEMPERATURE_OPCODE = 0x30


def _frames(timeline, characteristic, opcode=None):
    for row in timeline:
        if row["characteristic"] != characteristic or not row["payload_hex"]:
            continue
        raw = bytes.fromhex(row["payload_hex"])
        if opcode is None or raw[0] == opcode:
            yield row, raw


def _describe(row) -> str:
    return f"{row['source']} packet {row['packet']}"


class TestFraming:
    """One rule covers every frame the hub and the app exchange, in both directions.

    `test_decode.py::TestChecksum` records this as *two* rules -- checksum in the last
    byte for writes, checksum at `[-3]` for temperature notifications. They are the
    same rule seen from two ends: byte 1 is the payload length, so the checksum sits at
    `payload_length + 2` and anything after it is padding. A `0x30` frame declares
    length `0x0f`, which puts its checksum at index 17 of a 20-byte notification --
    exactly `[-3]`.
    """

    def test_every_write_is_a_well_formed_frame(self, timeline) -> None:
        count = 0
        for row, raw in _frames(timeline, "CMD"):
            opcode, payload = decode_frame(raw)
            assert opcode == raw[0], _describe(row)
            assert encode_frame(opcode, payload) == raw, (
                f"{_describe(row)} is not exactly its own frame: {raw.hex()}"
            )
            count += 1
        assert count == 59, "the captures hold 59 writes; the timeline changed"

    def test_every_notification_carries_a_well_formed_frame(self, timeline) -> None:
        count = 0
        for row, raw in _frames(timeline, "DATA"):
            decode_frame(raw)  # raises if the length byte or checksum disagree
            assert len(raw) == 20, _describe(row)
            count += 1
        assert count == 639, "the captures hold 639 notifications; the timeline changed"

    def test_bytes_past_the_frame_are_residue_from_the_command_just_written(
        self, timeline
    ) -> None:
        """The hub answers out of the buffer it received into, so the tail is stale.

        This is why the `0000190020480000200200` tail on a `0x23` acknowledgement is
        not device state and must not be parsed: the bytes immediately behind the
        answer are the *request's* own bytes, still sitting where the radio left them.
        """
        checked = 0
        pending: dict[tuple[str, int], bytes] = {}
        for row in timeline:
            if not row["payload_hex"]:
                continue
            raw = bytes.fromhex(row["payload_hex"])
            if raw[0] != PROBE_CONFIG_OPCODE:
                continue

            key = (row["source"], raw[2])  # capture file, probe index
            if row["characteristic"] == "CMD":
                pending[key] = raw
                continue

            request = pending.get(key)
            assert request is not None, f"{_describe(row)} answers nothing"
            answer_end = raw[1] + 3
            assert raw[answer_end : len(request)] == request[answer_end:], (
                f"{_describe(row)} tail is not the request it answered"
            )
            checked += 1

        assert checked == 32, "every 0x23 notification should have been checked"


class TestProbeConfigRoundTrip:
    """Decode then re-encode must reproduce the captured bytes exactly.

    This is ticket #5's acceptance criterion. If the model of the payload were wrong in
    any field, re-encoding would not land on the same bytes.
    """

    def test_every_captured_write_round_trips(self, timeline) -> None:
        count = 0
        for row, raw in _frames(timeline, "CMD", PROBE_CONFIG_OPCODE):
            index, config = decode_probe_config(raw)
            assert encode_probe_config(index, config) == raw, (
                f"{_describe(row)} does not survive a round trip: {raw.hex()}"
            )
            count += 1
        assert count == 32, "the captures hold 32 probe-configuration writes"

    def test_the_handshake_frame_from_constants_round_trips(self) -> None:
        """`constants.py` carries one profile write the CSV does not repeat verbatim."""
        raw = bytes.fromhex("2306020a074000007c")
        index, config = decode_probe_config(raw)
        assert (index, config.mode, config.target) == (2, ProbeMode.MEAT, 74.0)
        assert encode_probe_config(index, config) == raw

    @pytest.mark.parametrize(
        ("hex_frame", "index", "config"),
        [
            (
                "2306010a095000008d",
                1,
                ProbeConfig(ProbeMode.MEAT, target=95.0, low=0.0),
            ),
            (
                "2306010a065500008f",
                1,
                ProbeConfig(ProbeMode.MEAT, target=65.5, low=0.0),
            ),
            (
                "2306018217990299f7",
                1,
                ProbeConfig(ProbeMode.AMBIENT, high=179.9, low=29.9),
            ),
            (
                "23060300ffffffff28",
                3,
                ProbeConfig(ProbeMode.NONE),
            ),
        ],
        ids=["pulled pork 95c", "beef medium", "ambient band", "no profile"],
    )
    def test_named_frames_decode_to_the_documented_meaning(
        self, hex_frame: str, index: int, config: ProbeConfig
    ) -> None:
        assert decode_probe_config(bytes.fromhex(hex_frame)) == (index, config)

    def test_the_worked_example_in_the_docs_is_the_bytes_it_claims(self) -> None:
        """Pins the example in ``docs/protocol/probe-config.md`` against drift."""
        frame = encode_probe_config(1, ProbeConfig(ProbeMode.MEAT, target=63.0))
        assert frame.hex() == "2306010a063000006a"
        assert decode_probe_config(frame) == (
            1,
            ProbeConfig(ProbeMode.MEAT, target=63.0, low=0.0),
        )


class TestAcknowledgement:
    """The hub's answer confirms the probe and mode -- and nothing else."""

    def test_every_captured_acknowledgement_decodes(self, timeline) -> None:
        count = 0
        for row, raw in _frames(timeline, "DATA", PROBE_CONFIG_OPCODE):
            index, mode = decode_probe_config_ack(raw)
            assert 1 <= index <= 4, _describe(row)
            assert isinstance(mode, ProbeMode), _describe(row)
            count += 1
        assert count == 32

    def test_acknowledgement_does_not_read_back_the_thresholds(self) -> None:
        """Two different targets, one indistinguishable acknowledgement.

        So a write cannot be verified by inspecting its own answer -- which is what
        [ticket #7](https://github.com/kwood1992/thermopro-tp25-ble/issues/7) has to
        settle another way before Home Assistant can reconcile rather than overwrite.
        """
        pulled_pork = bytes.fromhex("2302010a305000008d0000190020480000200200")
        beef = bytes.fromhex("2302010a305500008f0000190020480000200200")

        assert decode_probe_config_ack(pulled_pork) == decode_probe_config_ack(beef)
        assert decode_probe_config_ack(beef) == (1, ProbeMode.MEAT)

    def test_an_acknowledgement_is_not_a_config_write(self) -> None:
        raw = bytes.fromhex("23020182a8990588ea00001a0020480000200200")
        with pytest.raises(ProtocolError, match="six-byte payload"):
            decode_probe_config(raw)


class TestGroundTruth:
    """The hub's alarm confirms the target encoding independently of our reading."""

    def test_target_temperature_is_confirmed_by_the_hubs_own_alarm(
        self, timeline
    ) -> None:
        """`03 30 00 00` means 33.0 degrees, and the hub agrees.

        In capture3 the app sets probe 1 to `2306010a0330000067`. Our decoder reads
        that as a 33.0 target. Probe 1 then warms through 29.8, 31.1, 33.0 -- and the
        hub raises its alarm flag on precisely the frame that first reads 33.0, having
        stayed quiet at 31.1. No other reading of those four bytes puts the alarm
        there.

        (The alarm flag is byte 4 of the temperature frame. Naming it properly belongs
        to [ticket #6](https://github.com/kwood1992/thermopro-tp25-ble/issues/6); this
        test only needs it to change.)
        """
        write_at = None
        readings: list[tuple[float, float | None, int]] = []

        for row in timeline:
            if row["source"] != "capture3.pcapng" or not row["payload_hex"]:
                continue
            raw = bytes.fromhex(row["payload_hex"])
            elapsed = float(row["elapsed_s"])

            if row["characteristic"] == "CMD" and raw[0] == PROBE_CONFIG_OPCODE:
                index, config = decode_probe_config(raw)
                if (
                    index == 1
                    and config.mode is ProbeMode.MEAT
                    and config.target == 33.0
                ):
                    write_at = elapsed
            elif row["characteristic"] == "DATA" and raw[0] == TEMPERATURE_OPCODE:
                readings.append((elapsed, decode_bcd_tenths(raw[5:7]), raw[4]))

        assert write_at is not None, "capture3 should contain the 33.0 target write"

        after = [r for r in readings if r[0] > write_at]
        first_alarm = next(r for r in after if r[2])
        before_alarm = [r for r in after if r[0] < first_alarm[0]]

        assert first_alarm[1] == 33.0, (
            f"the alarm fired at {first_alarm[1]}, not at the 33.0 we decoded"
        )
        assert all(r[1] is not None and r[1] < 33.0 for r in before_alarm), (
            "the hub should have stayed quiet until the target was reached"
        )
        assert max(r[1] for r in before_alarm) == 31.1


class TestEncoderRefusals:
    """What the encoder will not quietly do."""

    def test_a_pre_alarm_has_nowhere_to_go(self) -> None:
        """Better to raise than to write a frame that ignores what the caller asked."""
        config = ProbeConfig(ProbeMode.MEAT, target=95.0, pre_alarm=10.0)
        with pytest.raises(NotImplementedError, match="no pre-alarm slot"):
            encode_probe_config(1, config)

    @pytest.mark.parametrize("index", [0, 5, -1])
    def test_probes_are_one_based_and_there_are_four(self, index: int) -> None:
        with pytest.raises(ProtocolError, match="outside 1..4"):
            encode_probe_config(index, ProbeConfig(ProbeMode.NONE))

    def test_a_temperature_past_four_digits_is_refused(self) -> None:
        with pytest.raises(ProtocolError, match="BCD range"):
            encode_bcd_tenths(1000.0)

    def test_a_corrupt_checksum_is_not_decoded(self) -> None:
        raw = bytearray.fromhex("2306010a095000008d")
        raw[-1] ^= 0xFF
        with pytest.raises(ProtocolError, match="checksum"):
            decode_probe_config(bytes(raw))

    def test_a_length_byte_that_overruns_is_not_decoded(self) -> None:
        with pytest.raises(ProtocolError, match="overruns"):
            decode_frame(bytes.fromhex("23ff0100"))


class TestBCD:
    """The sentinel and the encoding, from both directions."""

    @pytest.mark.parametrize(
        ("pair", "expected"),
        [
            ("0950", 95.0),
            ("0655", 65.5),
            ("0330", 33.0),
            ("1799", 179.9),
            ("0000", 0.0),
        ],
    )
    def test_decodes_tenths_of_a_degree(self, pair: str, expected: float) -> None:
        assert decode_bcd_tenths(bytes.fromhex(pair)) == expected

    def test_the_unset_sentinel_is_not_a_temperature(self) -> None:
        assert decode_bcd_tenths(b"\xff\xff") is None
        assert encode_bcd_tenths(None) == b"\xff\xff"

    @pytest.mark.parametrize("value", [0.0, 33.0, 65.5, 95.0, 179.9, 999.9])
    def test_round_trips(self, value: float) -> None:
        assert decode_bcd_tenths(encode_bcd_tenths(value)) == value
