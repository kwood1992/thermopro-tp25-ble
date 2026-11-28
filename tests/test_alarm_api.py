"""Public alarm state and silence command, settled by issues #16 and #17.

These tests observe only the client's public surface: the state it hands to callbacks
and the bytes it writes to the command characteristic. The fake radio knows nothing
about alarm semantics.
"""

from __future__ import annotations

import asyncio

import pytest

from thermopro_tp25_ble import TP25CommandError, ThermoProTP25
from thermopro_tp25_ble.protocol import encode_silence_alarm

from .fixtures.frames import TEMPERATURE_FRAMES


async def _settle() -> None:
    for _ in range(3):
        await asyncio.sleep(0)


def _temperature_frame(*, alarm: bool) -> bytes:
    """A captured temperature frame with only its alarm bit changed."""
    raw = bytearray(TEMPERATURE_FRAMES[0].raw)
    raw[4] = int(alarm)
    raw[17] = sum(raw[:17]) & 0xFF
    return bytes(raw)


class TestAlarmRingingState:
    async def test_state_follows_the_stream_alarm_flag(self, radio, ble_device) -> None:
        hub = ThermoProTP25(ble_device)
        await hub.initialise()

        assert hub.state is None, "no state exists before the first stream frame"

        radio.client.fire_notification(_temperature_frame(alarm=False))
        await _settle()
        assert hub.state is not None
        assert hub.state.alarm_ringing is False

        radio.client.fire_notification(_temperature_frame(alarm=True))
        await _settle()
        assert hub.state.alarm_ringing is True

        radio.client.fire_notification(_temperature_frame(alarm=False))
        await _settle()
        assert hub.state.alarm_ringing is False

    async def test_the_flag_is_refreshed_after_reconnect(
        self, radio, ble_device
    ) -> None:
        hub = ThermoProTP25(ble_device)
        await hub.initialise()

        radio.client.fire_notification(_temperature_frame(alarm=True))
        await _settle()
        assert hub.state is not None and hub.state.alarm_ringing is True

        radio.client.simulate_drop()
        await asyncio.sleep(0.05)
        radio.client.fire_notification(_temperature_frame(alarm=False))
        await _settle()

        assert hub.state.alarm_ringing is False


class TestSilenceAlarmCommand:
    async def test_writes_the_silence_frame(self, radio, ble_device) -> None:
        hub = ThermoProTP25(ble_device)
        await hub.initialise()

        await hub.silence_alarm()

        assert encode_silence_alarm() in [payload for _, payload in radio.client.writes]

    async def test_missing_echo_raises(
        self, silent_radio, ble_device, monkeypatch
    ) -> None:
        monkeypatch.setattr("thermopro_tp25_ble.client.COMMAND_TIMEOUT", 0.01)
        hub = ThermoProTP25(ble_device)
        await hub.initialise()

        with pytest.raises(TP25CommandError, match="0x27"):
            await hub.silence_alarm()

    async def test_a_stream_frame_does_not_satisfy_the_echo(
        self, silent_radio, ble_device, monkeypatch
    ) -> None:
        """The 0x30 stream keeps arriving while a silence write is outstanding."""
        monkeypatch.setattr("thermopro_tp25_ble.client.COMMAND_TIMEOUT", 0.5)
        hub = ThermoProTP25(ble_device)
        await hub.initialise()

        task = asyncio.create_task(hub.silence_alarm())
        await asyncio.sleep(0)
        silent_radio.client.fire_notification(TEMPERATURE_FRAMES[0].hex)
        await asyncio.sleep(0.01)
        assert not task.done(), "a temperature frame was accepted as a 0x27 echo"

        silent_radio.client.echo(encode_silence_alarm())
        await asyncio.wait_for(task, 0.5)
