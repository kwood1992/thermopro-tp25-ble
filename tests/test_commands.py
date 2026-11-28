"""The command families and the notification taxonomy, decoded by ticket #6.

Like `test_probe_config.py`, these run against *every* matching frame in
`gatt-timeline.csv` rather than a sample, so a claim that survives is a claim about the
whole capture.

One caveat colours every count here: **`capture2.pcapng` is a byte-identical prefix of
`capture3.pcapng`**, asserted below. The two files are one recording saved twice, so
figures are quoted from capture3 alone and the evidence behind this module is a single
session with one hub and one phone.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from itertools import pairwise

import pytest

from thermopro_tp25_ble.protocol import (
    CLOCK_EPOCH,
    OPENING_PAYLOAD,
    PROBE_COUNT,
    STREAM_INTERVAL,
    Ack,
    TemperatureUnit,
    Opcode,
    ProtocolError,
    TemperatureFrame,
    decode_clock,
    decode_display_unit,
    decode_frame,
    decode_notification,
    decode_temperature,
    encode_clock,
    encode_display_unit,
    encode_hub_alarm,
    encode_opening,
    encode_read_identity,
    encode_silence_alarm,
)

CAPTURE = "capture3.pcapng"


def _rows(timeline, characteristic, opcode=None):
    for row in timeline:
        if row["source"] != CAPTURE or row["characteristic"] != characteristic:
            continue
        if not row["payload_hex"]:
            continue
        raw = bytes.fromhex(row["payload_hex"])
        if opcode is None or raw[0] == opcode:
            yield row, raw


def _describe(row) -> str:
    return f"{row['source']} packet {row['packet']}"


class TestTheCapturesAreOneRecording:
    def test_capture2_is_a_prefix_of_capture3(self, timeline) -> None:
        """Not a protocol claim -- a claim about how much evidence we have.

        Every earlier ticket quotes doubled counts ("all 59 writes", "all 639
        notifications"). Half of each is the same bytes twice.
        """

        def pdus(source):
            return [
                (row["direction"], row["handle"], row["payload_hex"])
                for row in timeline
                if row["source"] == source
            ]

        two, three = pdus("capture2.pcapng"), pdus(CAPTURE)
        assert two, "capture2 vanished from the timeline"
        assert three[: len(two)] == two, (
            "capture2 is no longer a prefix of capture3 -- the counts in "
            "docs/protocol/commands.md were derived assuming it is"
        )


class TestTheTaxonomyIsClosed:
    """Ten opcodes, and every notification but one is an answer to a write.

    Eight appear in the captures. `READ_ALARM` and `GET_STATUS` never do -- the app does
    not send them -- so the capture-only test below excludes those two, which were
    confirmed live by ticket #13.
    """

    def test_only_these_eight_opcodes_exist(self, timeline) -> None:
        seen = {raw[0] for _, raw in _rows(timeline, "CMD")}
        seen |= {raw[0] for _, raw in _rows(timeline, "DATA")}
        live_only = {Opcode.READ_ALARM, Opcode.GET_STATUS}
        assert seen == {opcode.value for opcode in Opcode} - live_only
        assert not (seen & live_only), "the read-back opcodes are never sent by the app"

    def test_every_notification_except_the_stream_answers_a_write(
        self, timeline
    ) -> None:
        """The hub raises no events of its own.

        If this ever fails, the device has an unsolicited message we have never seen and
        the alarm-flag reading in `commands.md` needs revisiting.
        """
        writes = _tally(_rows(timeline, "CMD"))
        notifications = _tally(_rows(timeline, "DATA"))
        stream = notifications.pop(Opcode.TEMPERATURE, 0)

        assert notifications == writes
        assert Opcode.TEMPERATURE not in writes, "the stream is never requested"
        assert stream == 394

    def test_nothing_is_ever_read_from_the_hub(self, timeline) -> None:
        """No ATT Read Request touches a vendor characteristic, in either capture.

        Configuration is push-only, which is the constraint ticket #7 inherits.
        """
        reads = [
            row
            for row in timeline
            if "Read" in row["opcode_name"]
            and row["handle"] in {"0x0011", "0x0013", "0x0014"}
        ]
        assert reads == []


class TestTemperatureFrames:
    def test_every_temperature_frame_decodes(self, timeline) -> None:
        count = 0
        for row, raw in _rows(timeline, "DATA", Opcode.TEMPERATURE):
            frame = decode_temperature(raw)
            assert len(frame.probes) == PROBE_COUNT, _describe(row)
            count += 1
        assert count == 394

    def test_the_battery_percent_never_moves(self, timeline) -> None:
        """0x5c (92%) in all 394 frames -- the battery level, corroborated.

        It does not move within a capture, which is exactly how a battery behaves over
        35 minutes. Treated as battery since ticket #14: the value moved between
        captures (0x5b live) and the 0x26 status byte agrees. Not yet confirmed by a
        controlled discharge.
        """
        values = {
            decode_temperature(raw).battery_percent
            for _, raw in _rows(timeline, "DATA", Opcode.TEMPERATURE)
        }
        assert values == {0x5C}

    def test_the_last_two_slots_are_never_populated(self, timeline) -> None:
        """The frame has six slots and the hub has four ports."""
        for row, raw in _rows(timeline, "DATA", Opcode.TEMPERATURE):
            _, payload = decode_frame(raw)
            assert payload[11:15] == b"\xff\xff\xff\xff", _describe(row)

    def test_an_empty_port_is_none_and_zero_is_a_reading(self) -> None:
        frame = decode_temperature(
            bytes.fromhex("300f5c0c000292ffffffffffffffffffff310140")
        )
        assert frame.probes == (29.2, None, None, None)

        zero = bytearray(bytes.fromhex("300f5c0c000000ffffffffffffffffffff000140"))
        zero[17] = sum(zero[:17]) & 0xFF
        assert decode_temperature(bytes(zero)).probes[0] == pytest.approx(0.0)

    def test_a_probe_moving_ports_moves_slots(self, timeline) -> None:
        """t=2073.6s: the user pulled the probe out of port 1 and into port 2.

        This is what proves slot *n* is port *n* rather than "the n-th attached probe".
        """
        before, after = None, None
        for _, raw in _rows(timeline, "DATA", Opcode.TEMPERATURE):
            frame = decode_temperature(raw)
            if frame.probes[0] is not None:
                before = frame
            elif frame.probes[1] is not None:
                after = frame
                break

        assert before is not None and after is not None
        assert before.probes[1] is None, (
            "port 2 was empty while the probe was in port 1"
        )
        assert after.probes[0] is None, "port 1 emptied when the probe was pulled"
        assert after.probes[1] is not None

    def test_the_stream_runs_at_a_steady_interval(self, timeline) -> None:
        times = [
            float(row["elapsed_s"])
            for row, _ in _rows(timeline, "DATA", Opcode.TEMPERATURE)
        ]
        gaps = [b - a for a, b in pairwise(times)]
        within = [gap for gap in gaps if gap < 10]  # excludes the disconnected periods
        assert len(within) > 380
        assert max(within) <= STREAM_INTERVAL + 0.3


class TestTheWireIsAlwaysCelsius:
    """The single most consequential correction ticket #6 makes.

    Ticket #5 recorded temperatures as "BCD tenths in the hub's display unit", inferred
    from frames that were all captured in Celsius. The hub was switched to Fahrenheit at
    t=20.9s and back at t=31.5s, and the readings did not convert.
    """

    def test_the_display_unit_byte_tracks_the_unit_command(self, timeline) -> None:
        units = [
            (float(row["elapsed_s"]), decode_temperature(raw).unit)
            for row, raw in _rows(timeline, "DATA", Opcode.TEMPERATURE)
        ]
        fahrenheit = [t for t, unit in units if unit is TemperatureUnit.FAHRENHEIT]

        assert fahrenheit, "the capture contains a Fahrenheit window"
        assert all(20.9 < t < 32.6 for t in fahrenheit), (
            "the Fahrenheit frames must lie between the two 0x20 writes"
        )

    def test_readings_do_not_convert_when_the_display_does(self, timeline) -> None:
        """28.7C is 83.7F. Nothing resembling 83.7 is ever transmitted."""
        readings = [
            decode_temperature(raw)
            for row, raw in _rows(timeline, "DATA", Opcode.TEMPERATURE)
            if 15 < float(row["elapsed_s"]) < 40
        ]
        across = [frame.probes[0] for frame in readings if frame.probes[0] is not None]

        assert {frame.unit for frame in readings} == set(TemperatureUnit), (
            "this window must straddle both unit settings"
        )
        assert max(across) - min(across) < 1.0, (
            f"readings jumped across the unit change: {across}"
        )


class TestTheAlarmFlag:
    def test_every_alarm_episode_ends_with_the_user_silencing_it(
        self, timeline
    ) -> None:
        """The only alarm signal the device has -- there is no alarm notification.

        Two episodes, six frames: t=1972.1-1976.6 and t=2063.6-2065.1. The silence write
        lands inside the second episode rather than after it, which is what a user
        reaching for the button while the hub is still beeping looks like.
        """
        episodes = _alarm_episodes(timeline)
        silences = [
            float(row["elapsed_s"])
            for row, _ in _rows(timeline, "CMD", Opcode.SILENCE_ALARM)
        ]

        assert len(episodes) == 2
        assert sum(len(episode) for episode in episodes) == 6
        for episode in episodes:
            assert any(
                episode[0] <= silence <= episode[-1] + 2 for silence in silences
            ), f"the alarm from t={episode[0]} to t={episode[-1]} was never silenced"

    def test_the_flag_clears_within_a_stream_interval_of_silencing(
        self, timeline
    ) -> None:
        frames = [
            (float(row["elapsed_s"]), decode_temperature(raw).alarm_ringing)
            for row, raw in _rows(timeline, "DATA", Opcode.TEMPERATURE)
        ]
        for episode in _alarm_episodes(timeline):
            after = [
                ring
                for t, ring in frames
                if episode[-1] < t < episode[-1] + STREAM_INTERVAL + 0.5
            ]
            assert after, f"no frame followed the alarm ending at t={episode[-1]}"
            assert not any(after), f"still ringing after t={episode[-1]}"


class TestTheClock:
    def test_all_three_connections_agree_on_one_epoch(self, timeline) -> None:
        """The proof that 0x28 is a clock and not a token.

        Three writes, three connections, one epoch, to within a second -- and the wall
        clock is the capture's own timestamps, which the frames never see.
        """
        offsets = []
        for row, raw in _rows(timeline, "CMD", Opcode.CLOCK):
            wall = datetime.fromisoformat(row["time_utc"])
            offsets.append(wall - decode_clock(raw))

        assert len(offsets) == 3
        assert max(offsets) - min(offsets) < timedelta(seconds=1), offsets
        # UTC+2 local civil time, i.e. epoch 2020-01-01 in the phone's own timezone.
        assert offsets[0] - timedelta(hours=2) < timedelta(seconds=1)

    def test_the_replayed_handshake_constant_is_a_frozen_clock(self) -> None:
        """`constants.py` replays this on every connect. It is not a magic number.

        Explaining it is the point: a blind replay that sets the hub's clock to a fixed
        moment in the past is a thing ticket #8 can fix, where an unexplained constant
        is not.
        """
        frozen = decode_clock(bytes.fromhex("28040b43f60373"))
        assert frozen.year == 2025

    def test_a_clock_round_trips(self) -> None:
        when = datetime(2026, 8, 2, 11, 30, 15)  # noqa: DTZ001
        assert decode_clock(encode_clock(when)) == when

    def test_an_aware_datetime_is_refused(self) -> None:
        with pytest.raises(ProtocolError, match="naive local civil time"):
            encode_clock(datetime.now().astimezone())

    def test_the_epoch_is_the_floor(self) -> None:
        assert decode_clock(encode_clock(CLOCK_EPOCH)) == CLOCK_EPOCH
        with pytest.raises(ProtocolError, match="outside the hub's clock range"):
            encode_clock(CLOCK_EPOCH - timedelta(seconds=1))


class TestTheSettingsCommands:
    @pytest.mark.parametrize(
        ("unit", "expected"),
        [(TemperatureUnit.CELSIUS, "20010c2d"), (TemperatureUnit.FAHRENHEIT, "20010f30")],
    )
    def test_display_unit_matches_the_capture(self, unit, expected) -> None:
        assert encode_display_unit(unit).hex() == expected
        assert decode_display_unit(bytes.fromhex(expected)) is unit

    @pytest.mark.parametrize(
        ("enabled", "expected"), [(True, "21010c2e"), (False, "21010f31")]
    )
    def test_hub_alarm_matches_the_capture(self, enabled, expected) -> None:
        assert encode_hub_alarm(enabled).hex() == expected

    def test_silence_matches_the_capture(self) -> None:
        assert encode_silence_alarm().hex() == "270027"

    def test_the_opening_frames_match_the_capture(self) -> None:
        assert encode_opening().hex() == "01098a7a13b73ed68b67c2a0"
        assert encode_read_identity().hex() == "410041"

    def test_every_write_in_the_capture_is_one_we_can_produce(self, timeline) -> None:
        """No write in the capture is left unexplained -- the ticket's own bar.

        `0x23` is covered exhaustively by `test_probe_config.py`; everything else is
        reproduced byte for byte here, from a decode rather than a stored constant.
        """
        producible = {
            Opcode.OPENING: lambda raw: encode_opening(),
            Opcode.IDENTITY: lambda raw: encode_read_identity(),
            Opcode.CLOCK: lambda raw: encode_clock(decode_clock(raw)),
            Opcode.DISPLAY_UNIT: lambda raw: encode_display_unit(
                decode_display_unit(raw)
            ),
            Opcode.HUB_ALARM: lambda raw: encode_hub_alarm(
                decode_frame(raw)[1][0] == TemperatureUnit.CELSIUS.value
            ),
            Opcode.SILENCE_ALARM: lambda raw: encode_silence_alarm(),
        }
        count = 0
        for row, raw in _rows(timeline, "CMD"):
            if raw[0] == Opcode.PROBE_CONFIG:
                continue
            assert producible[Opcode(raw[0])](raw) == raw, _describe(row)
            count += 1
        assert count == 19


class TestDispatch:
    def test_the_stream_decodes_as_a_temperature_and_nothing_else_does(
        self, timeline
    ) -> None:
        """The fix for the bug this ticket was opened on.

        `decode_packet` sliced BCD out of offset 5 of every notification, so a `0x2302`
        acknowledgement became four garbage readings pushed to Home Assistant.
        """
        temperatures = acks = 0
        for row, raw in _rows(timeline, "DATA"):
            message = decode_notification(raw)
            if raw[0] == Opcode.TEMPERATURE:
                assert isinstance(message, TemperatureFrame), _describe(row)
                temperatures += 1
            else:
                assert isinstance(message, Ack), _describe(row)
                assert message.opcode == raw[0]
                acks += 1

        assert (temperatures, acks) == (394, 41)

    def test_an_acknowledgement_carries_no_residue(self, timeline) -> None:
        """The bytes that look like an echo of the command are the hub's stale buffer.

        A `0x20` reply's first residue byte is the request's own checksum, which is why
        `2000202d...` reads like a confirmation of the `0c` that was sent. The payload is
        empty.
        """
        for _, raw in _rows(timeline, "DATA", Opcode.DISPLAY_UNIT):
            assert decode_notification(raw) == Ack(Opcode.DISPLAY_UNIT, b"")

    def test_an_unknown_opcode_is_an_ack_not_a_temperature(self) -> None:
        """A firmware that grows a family must not invent readings."""
        frame = bytes([0x99, 0x01, 0x07])
        frame += bytes([sum(frame) & 0xFF])
        assert decode_notification(frame) == Ack(0x99, b"\x07")

    def test_a_corrupt_frame_is_refused_rather_than_guessed(self) -> None:
        with pytest.raises(ProtocolError, match="checksum"):
            decode_notification(
                bytes.fromhex("300f5c0c000292ffffffffffffffffffff000140")
            )


class TestAgainstAnIndependentCapture:
    """A second capture exists, by someone else, and our decoder reads it.

    `SupraSummus/thermopro-bbq/packets-details.txt` is a raw btsnoop dump taken on
    2025-03-22 from a different phone to a different hub (`d8:c5:e4:a7:c4:a6`) of a
    different model -- a two-probe TP902. The bytes below were read out of that file
    directly. It is the only evidence we have that is not our own hub.
    """

    FOREIGN_OPENING = "01098a7a13b73ed68b67c2a0"
    FOREIGN_TEMPERATURE = "300f5c0c00ffff0150ffff0690ffffffff860140"

    def test_the_opening_frame_is_not_ours_alone(self) -> None:
        """The whole reason no ticket exists for "is the handshake per-phone?".

        A stranger's phone, in another country, eight months earlier, wrote the same
        twelve bytes to a different device. That cannot be a per-phone or per-session
        token, so replaying our captured constant is safe for other users.
        """
        assert encode_opening().hex() == self.FOREIGN_OPENING

    def test_a_foreign_temperature_frame_decodes(self) -> None:
        frame = decode_temperature(bytes.fromhex(self.FOREIGN_TEMPERATURE))
        assert frame.unit is TemperatureUnit.CELSIUS
        assert frame.alarm_ringing is False
        assert frame.probes == (None, 15.0, None, 69.0)

    def test_a_different_hub_reports_the_same_battery_percent(self) -> None:
        """The independent capture also reads 0x5c here -- now treated as battery.

        Prior art (petrkr's TP902 spec, stahnma's TP25 spec) labels this byte a battery
        percentage, and the independent capture reads exactly 0x5c. Treated as battery,
        with the caveat that two hubs agreeing on 92% could be coincidence rather than
        confirmation. See ticket #14.
        """
        ours = decode_temperature(
            bytes.fromhex("300f5c0c000292ffffffffffffffffffff310140")
        )
        theirs = decode_temperature(bytes.fromhex(self.FOREIGN_TEMPERATURE))
        assert ours.battery_percent == theirs.battery_percent == 0x5C

    def test_the_opening_reply_differs_between_models(self) -> None:
        """petrkr reads the reply as device type + probe count. Not on this hub.

        The TP902 answers `0a 02` -- which, with two probes, is what makes "probe count"
        such a tempting reading, and would predict `0a 04` here. The TP25 answers a
        one-byte `0a` and no count at all. Recorded so nobody re-derives the prediction
        and then trusts it.
        """
        ours = decode_notification(
            bytes.fromhex("01010a0c13b73ed68b67c2a00020b73ed68b67c2")
        )
        theirs = decode_notification(bytes.fromhex("01020a020f"))

        assert ours == Ack(Opcode.OPENING, b"\x0a")
        assert theirs == Ack(Opcode.OPENING, b"\x0a\x02")


def _alarm_episodes(timeline) -> list[list[float]]:
    """Consecutive runs of frames with the alarm bit set, as elapsed times."""
    episodes: list[list[float]] = []
    for row, raw in _rows(timeline, "DATA", Opcode.TEMPERATURE):
        when = float(row["elapsed_s"])
        if not decode_temperature(raw).alarm_ringing:
            continue
        if episodes and when - episodes[-1][-1] <= STREAM_INTERVAL + 0.5:
            episodes[-1].append(when)
        else:
            episodes.append([when])
    return episodes


def _tally(rows):
    counts: dict[int, int] = {}
    for _, raw in rows:
        counts[raw[0]] = counts.get(raw[0], 0) + 1
    return counts


def test_the_opening_payload_is_not_derived_from_either_peer() -> None:
    """Half of why replaying the opening frame is safe; the other half is the TP902.

    The phone's adapter is a8:76:50:14:fa:8f and the hub advertises as
    f5:cf:f9:dd:0d:c0; neither appears in the payload, in either byte order, and the link
    is never paired or encrypted. Nothing about this device or this phone is baked into
    the constant -- which is what `test_the_opening_frame_is_not_ours_alone` then confirms
    from the other direction.
    """
    for address in ("a8765014fa8f", "f5cff9dd0dc0"):
        raw = bytes.fromhex(address)
        assert raw not in OPENING_PAYLOAD
        assert raw[::-1] not in OPENING_PAYLOAD
