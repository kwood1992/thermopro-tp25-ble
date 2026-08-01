"""Decode behaviour that ticket #8 has to deliver. RED until it lands.

These assert through the public API settled in ticket #3 -- ``hub.state`` after a
notification -- rather than against a private decode function, because the notification
taxonomy is still open (tickets #5 and #6). Asserting the public contract lets #8 and #6
choose the internal shape without rewriting this file.
"""

from __future__ import annotations

import asyncio

import pytest

from thermopro_tp25_ble import ThermoProTP25

from .fixtures.frames import ECHO_FRAMES, TEMPERATURE_FRAMES


async def _connected_hub(radio, ble_device) -> ThermoProTP25:
    hub = ThermoProTP25(ble_device)
    await hub.initialise()
    return hub


class TestTemperatureDecoding:
    @pytest.mark.parametrize(
        "frame", TEMPERATURE_FRAMES, ids=lambda f: f.name if hasattr(f, "name") else ""
    )
    async def test_golden_temperature_frames(self, radio, ble_device, frame) -> None:
        hub = await _connected_hub(radio, ble_device)
        radio.client.fire_notification(frame.hex)
        await _settle()

        actual = tuple(probe.temperature for probe in hub.state.probes)
        assert actual == frame.temperatures, f"regression against {frame.provenance}"

    async def test_temperature_keeps_its_decimal(self, radio, ble_device) -> None:
        """0x0292 is 29.2 degrees, not 29.

        The current implementation does ``round(raw / 10)``, discarding a digit the
        device took the trouble to send. ``ProbeState.temperature`` is typed ``float``
        precisely so this does not have to be lost.
        """
        hub = await _connected_hub(radio, ble_device)
        radio.client.fire_notification("300f5c0c000292ffffffffffffffffffff310140")
        await _settle()

        assert hub.state.probes[0].temperature == pytest.approx(29.2)

    async def test_zero_degrees_is_a_reading_not_an_absence(
        self, radio, ble_device
    ) -> None:
        """Latent bug: ``round(raw / 10) if raw else None`` maps 0.0C to "no probe".

        A probe in an ice bath reads 0000, which the current guard treats as falsy and
        reports as an empty port. Not observed in the captures -- found by reading.
        """
        hub = await _connected_hub(radio, ble_device)
        # Probe 1 at 0.0, ports 2-4 empty. Checksum recomputed for the edited payload.
        frame = bytes.fromhex("300f5c0c000000ffffffffffffffffffff000140")
        frame = frame[:17] + bytes([sum(frame[:17]) & 0xFF]) + frame[18:]
        radio.client.fire_notification(frame)
        await _settle()

        assert hub.state.probes[0].temperature == pytest.approx(0.0)
        assert hub.state.probes[1].temperature is None

    async def test_probes_are_one_based(self, radio, ble_device) -> None:
        hub = await _connected_hub(radio, ble_device)
        radio.client.fire_notification(TEMPERATURE_FRAMES[0].hex)
        await _settle()

        assert [probe.index for probe in hub.state.probes] == [1, 2, 3, 4]


class TestBatteryIsUndecoded:
    async def test_battery_is_none_until_someone_decodes_it(
        self, radio, ble_device
    ) -> None:
        """We do not know the battery encoding. Reporting ``None`` beats reporting a lie.

        ``decode_packet`` currently returns ``data[-3]``, which the checksum analysis in
        ``test_decode.py`` shows is the temperature frame's **checksum byte** -- a value
        that varies with the payload and therefore looks like a fluctuating battery
        reading while being nothing of the sort. That line is deleted, not improved.

        This test fails the day battery is genuinely decoded, which is the correct moment
        to be interrupted.
        """
        hub = await _connected_hub(radio, ble_device)
        for frame in TEMPERATURE_FRAMES:
            radio.client.fire_notification(frame.hex)
            await _settle()
            assert hub.state.battery is None


class TestFrameClassification:
    """The decoder must classify frames, not assume every notification is a temperature.

    This is the coverage test driven off the capture: every distinct notification opcode
    the hub actually sent must be handled deliberately. It fails today because
    ``decode_packet`` reads BCD out of offset 5 regardless of opcode -- its own docstring
    shows a 0x2302 profile response being decoded as garbage temperatures.

    The assertion is deliberately taxonomy-agnostic: it says a non-temperature frame must
    not be *accepted* as a temperature frame, without dictating what the decoder returns
    instead. Ticket #6 owns the taxonomy.
    """

    @pytest.mark.parametrize(
        "frame", ECHO_FRAMES, ids=lambda f: f.name if hasattr(f, "name") else ""
    )
    async def test_echo_frames_do_not_produce_temperatures(
        self, radio, ble_device, frame
    ) -> None:
        hub = await _connected_hub(radio, ble_device)
        radio.client.fire_notification(TEMPERATURE_FRAMES[0].hex)
        await _settle()
        before = tuple(probe.temperature for probe in hub.state.probes)

        radio.client.fire_notification(frame.hex)
        await _settle()
        after = tuple(probe.temperature for probe in hub.state.probes)

        assert after == before, (
            f"{frame.name} ({frame.provenance}) is not a temperature frame, but "
            "decoding it changed the reported temperatures"
        )


async def _settle() -> None:
    """Let deferred notification delivery run."""
    for _ in range(3):
        await asyncio.sleep(0)
