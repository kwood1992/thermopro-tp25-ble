"""Decode tests for the parts of the wire format that are settled.

Everything here passes against the library as it stands. The parts that require ticket
#8's rewrite live in ``test_decode_contract.py``.
"""

from __future__ import annotations

import pytest

from thermopro_tp25_ble.client import _decode_bcd, compute_checksum

from .fixtures.frames import (
    ALL_NOTIFICATIONS,
    COMMAND_FRAMES,
    TEMPERATURE_FRAMES,
)


class TestBCD:
    """``_decode_bcd`` is the one piece of decoding ticket #8 does not touch."""

    @pytest.mark.parametrize(
        ("pair", "expected"),
        [
            (b"\x02\x92", 292),
            (b"\x03\x32", 332),
            (b"\x00\x00", 0),
            (b"\x99\x99", 9999),
        ],
    )
    def test_decodes_packed_decimal(self, pair: bytes, expected: int) -> None:
        assert _decode_bcd(pair) == expected

    def test_absent_probe_is_not_a_number(self) -> None:
        """``ffff`` is the hub's "no probe attached" marker, not a reading."""
        assert _decode_bcd(b"\xff\xff") is None

    @pytest.mark.parametrize("pair", [b"\x0a\x00", b"\x00\x0f", b"\xa0\x00"])
    def test_rejects_non_decimal_nibbles(self, pair: bytes) -> None:
        assert _decode_bcd(pair) is None

    @pytest.mark.parametrize("pair", [b"", b"\x01", b"\x01\x02\x03"])
    def test_rejects_wrong_length(self, pair: bytes) -> None:
        assert _decode_bcd(pair) is None


class TestChecksum:
    """The checksum rule, verified against all 639 framed PDUs in the captures.

    Written as two rules, later found to be one: byte 1 is the payload length, so the
    checksum always sits at ``payload_length + 2``. See ``TestFraming`` in
    ``test_probe_config.py``. Both special cases are kept here because they are the
    forms the rest of the library actually uses.


    * Outbound commands carry the checksum in the **last** byte, over everything before
      it. True for all 59 writes across all seven opcodes.
    * ``0x30`` temperature notifications carry it at **[-3]**, over ``bytes[:-3]``,
      followed by a constant ``0140`` tail. True for all 580 of them.

    This is why ``decode_packet`` reads garbage for battery: ``data[-3]`` on a
    temperature frame is the checksum, so it varies with the payload and looks
    plausibly like a fluctuating reading. See ``test_decode_contract.py``.
    """

    @pytest.mark.parametrize(
        "frame", COMMAND_FRAMES, ids=lambda f: f.name if hasattr(f, "name") else ""
    )
    def test_commands_checksum_their_last_byte(self, frame) -> None:
        raw = frame.raw
        assert compute_checksum(raw[:-1]) == raw[-1:], (
            f"{frame.name} ({frame.provenance}) does not satisfy the write checksum rule"
        )

    @pytest.mark.parametrize(
        "frame", TEMPERATURE_FRAMES, ids=lambda f: f.name if hasattr(f, "name") else ""
    )
    def test_temperature_frames_checksum_at_minus_three(self, frame) -> None:
        raw = frame.raw
        assert compute_checksum(raw[:-3]) == raw[-3:-2], (
            f"{frame.name} ({frame.provenance}) does not satisfy the notification "
            "checksum rule"
        )

    def test_temperature_frames_end_with_constant_tail(self) -> None:
        for frame in TEMPERATURE_FRAMES:
            assert frame.raw[-2:] == b"\x01\x40", frame.provenance


class TestCaptureWideChecksumRules:
    """The same two rules, asserted across the entire capture rather than the goldens.

    A golden set of three frames can agree with a wrong rule by accident. 639 cannot.
    """

    def test_every_command_write_checksums(self, timeline) -> None:
        writes = [
            row for row in timeline if row["handle"] == "0x0011" and row["payload_hex"]
        ]
        assert len(writes) == 59, "capture contents changed; re-derive the rules"
        for row in writes:
            raw = bytes.fromhex(row["payload_hex"])
            assert compute_checksum(raw[:-1]) == raw[-1:], (
                f"{row['source']} packet {row['packet']}"
            )

    def test_every_temperature_notification_checksums(self, timeline) -> None:
        temps = [
            row
            for row in timeline
            if row["handle"] == "0x0013" and row["payload_hex"].startswith("30")
        ]
        assert len(temps) == 580, "capture contents changed; re-derive the rules"
        for row in temps:
            raw = bytes.fromhex(row["payload_hex"])
            assert compute_checksum(raw[:-3]) == raw[-3:-2], (
                f"{row['source']} packet {row['packet']}"
            )


class TestFixtureHygiene:
    """The fixtures claim provenance; check the claim is true."""

    @pytest.mark.parametrize(
        "frame",
        ALL_NOTIFICATIONS + COMMAND_FRAMES,
        ids=lambda f: f.name if hasattr(f, "name") else "",
    )
    def test_golden_frame_appears_in_the_capture(self, frame, timeline) -> None:
        match = [
            row
            for row in timeline
            if row["source"] == frame.source
            and row["packet"] == str(frame.packet)
            and row["payload_hex"] == frame.hex
        ]
        assert match, (
            f"{frame.name} claims to come from {frame.provenance}, but no such row "
            "exists in the timeline -- the fixture's provenance is wrong"
        )

    def test_fixtures_cover_every_opcode_the_hub_sends(self, timeline) -> None:
        """The classification tests are only as complete as this set.

        ``test_decode_contract.py`` asserts per-opcode that a frame is not mistaken for a
        temperature -- but only for the opcodes we have fixtures for. This is the test
        that makes that coverage honest: if a future capture introduces a ninth opcode,
        it fails here until someone adds a fixture and decides what the frame means.
        """
        in_capture = {
            row["payload_hex"][:2]
            for row in timeline
            if row["handle"] == "0x0013" and row["payload_hex"]
        }
        in_fixtures = {f"{frame.opcode:02x}" for frame in ALL_NOTIFICATIONS}

        assert in_capture - in_fixtures == set(), (
            "the hub sends notification opcodes that no fixture covers: "
            f"{sorted(in_capture - in_fixtures)}"
        )
