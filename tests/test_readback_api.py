"""The public read-back and status API, settled by issue #18.

The fake radio is deliberately silent here: unlike a write, a read does not complete on
an echo of its opcode. The reply has to be a checksum-valid frame the client can decode.
Every test drives the client through its public methods and observes the state it
publishes.
"""

from __future__ import annotations

import asyncio

import pytest

from thermopro_tp25_ble import (
    ProbeConfig,
    ProbeMode,
    StatusInfo,
    TP25CommandError,
    TemperatureUnit,
    ThermoProTP25,
)
from thermopro_tp25_ble.protocol import (
    ProtocolError,
    encode_get_status,
    encode_read_alarm,
)

from .fixtures.frames import TEMPERATURE_FRAMES
from .fixtures.readback import GET_STATUS_REPLY, READ_ALARM_REPLIES, status_reply


async def _settle() -> None:
    for _ in range(3):
        await asyncio.sleep(0)


class TestReadProbeConfig:
    async def test_returns_the_stored_profile_and_updates_published_state(
        self, silent_radio, ble_device
    ) -> None:
        hub = ThermoProTP25(ble_device)
        seen: list[object] = []
        hub.register_callback(seen.append)
        await hub.initialise()

        silent_radio.client.fire_notification(TEMPERATURE_FRAMES[0].hex)
        await _settle()
        assert hub.state is not None
        assert hub.state.probes[1].config is None

        task = asyncio.create_task(hub.read_probe_config(2))
        await asyncio.sleep(0)
        assert silent_radio.client.writes[-1][1] == encode_read_alarm(2)

        silent_radio.client.fire_notification(READ_ALARM_REPLIES[2][0])
        config = await asyncio.wait_for(task, 0.5)

        assert config == ProbeConfig(
            mode=ProbeMode.MEAT, target=95.0, low=0.0
        )
        assert hub.state.probes[1].config == config
        assert seen and getattr(seen[-1], "probes")[1].config == config, (
            "published state did not carry the read-back profile"
        )

        # A later stream frame must keep the cached config.
        silent_radio.client.fire_notification(TEMPERATURE_FRAMES[2].hex)
        await _settle()
        assert hub.state.probes[1].config == config

    async def test_reading_before_the_stream_emits_no_placeholder_state(
        self, silent_radio, ble_device
    ) -> None:
        hub = ThermoProTP25(ble_device)
        seen: list[object] = []
        hub.register_callback(seen.append)
        await hub.initialise()

        task = asyncio.create_task(hub.read_probe_config(1))
        await asyncio.sleep(0)
        silent_radio.client.fire_notification(READ_ALARM_REPLIES[1][0])
        await asyncio.wait_for(task, 0.5)

        assert hub.state is None
        assert seen == []

        # The cached config still reaches the first real temperature frame.
        silent_radio.client.fire_notification(TEMPERATURE_FRAMES[0].hex)
        await _settle()
        assert hub.state is not None
        assert hub.state.probes[0].config == ProbeConfig(mode=ProbeMode.NONE)
        assert len(seen) == 1

    async def test_only_a_decoded_reply_satisfies_the_read(
        self, silent_radio, ble_device, monkeypatch
    ) -> None:
        monkeypatch.setattr("thermopro_tp25_ble.client.COMMAND_TIMEOUT", 0.5)
        hub = ThermoProTP25(ble_device)
        await hub.initialise()

        task = asyncio.create_task(hub.read_probe_config(3))
        await asyncio.sleep(0)
        # The stream keeps arriving while the read is outstanding, and an echo-shaped
        # frame has the right opcode but no decodable profile.
        silent_radio.client.fire_notification(TEMPERATURE_FRAMES[0].hex)
        silent_radio.client.echo(encode_read_alarm(3))
        await asyncio.sleep(0.01)
        assert not task.done(), "a non-reply notification satisfied the read"

        silent_radio.client.fire_notification(READ_ALARM_REPLIES[3][0])
        await asyncio.wait_for(task, 0.5)

    async def test_a_reply_for_another_probe_is_ignored(
        self, silent_radio, ble_device, monkeypatch
    ) -> None:
        monkeypatch.setattr("thermopro_tp25_ble.client.COMMAND_TIMEOUT", 0.5)
        hub = ThermoProTP25(ble_device)
        await hub.initialise()

        task = asyncio.create_task(hub.read_probe_config(2))
        await asyncio.sleep(0)
        silent_radio.client.fire_notification(READ_ALARM_REPLIES[1][0])
        await asyncio.sleep(0.01)
        assert not task.done(), "a different probe's profile satisfied the read"

        silent_radio.client.fire_notification(READ_ALARM_REPLIES[2][0])
        config = await asyncio.wait_for(task, 0.5)
        assert config == READ_ALARM_REPLIES[2][1]

    async def test_an_invalid_probe_index_is_refused(
        self, radio, ble_device
    ) -> None:
        hub = ThermoProTP25(ble_device)
        await hub.initialise()

        with pytest.raises(ProtocolError):
            await hub.read_probe_config(0)

    async def test_a_missing_reply_raises(
        self, silent_radio, ble_device, monkeypatch
    ) -> None:
        monkeypatch.setattr("thermopro_tp25_ble.client.COMMAND_TIMEOUT", 0.01)
        hub = ThermoProTP25(ble_device)
        await hub.initialise()

        with pytest.raises(TP25CommandError, match="0x24"):
            await hub.read_probe_config(4)


class TestGetStatus:
    async def test_returns_status_and_publishes_beeper_state(
        self, silent_radio, ble_device
    ) -> None:
        hub = ThermoProTP25(ble_device)
        seen: list[object] = []
        hub.register_callback(seen.append)
        await hub.initialise()

        silent_radio.client.fire_notification(TEMPERATURE_FRAMES[0].hex)
        await _settle()
        assert hub.state is not None
        assert hub.state.alarm_enabled is None

        task = asyncio.create_task(hub.get_status())
        await asyncio.sleep(0)
        assert silent_radio.client.writes[-1][1] == encode_get_status()

        silent_radio.client.fire_notification(GET_STATUS_REPLY)
        status = await asyncio.wait_for(task, 0.5)

        assert status == StatusInfo(
            unit=TemperatureUnit.CELSIUS,
            beeper_enabled=True,
            battery=0x5B,
            unknown=b"\x03\x0f",
        )
        assert hub.state.alarm_enabled is True
        assert seen and getattr(seen[-1], "alarm_enabled") is True

    async def test_a_disabled_beeper_reads_back_as_false(
        self, silent_radio, ble_device
    ) -> None:
        hub = ThermoProTP25(ble_device)
        await hub.initialise()

        silent_radio.client.fire_notification(TEMPERATURE_FRAMES[0].hex)
        await _settle()

        task = asyncio.create_task(hub.get_status())
        await asyncio.sleep(0)
        silent_radio.client.fire_notification(status_reply(beeper_enabled=False))
        await asyncio.wait_for(task, 0.5)

        assert hub.state is not None
        assert hub.state.alarm_enabled is False

    async def test_reading_before_the_stream_emits_no_placeholder_state(
        self, silent_radio, ble_device
    ) -> None:
        hub = ThermoProTP25(ble_device)
        seen: list[object] = []
        hub.register_callback(seen.append)
        await hub.initialise()

        task = asyncio.create_task(hub.get_status())
        await asyncio.sleep(0)
        silent_radio.client.fire_notification(GET_STATUS_REPLY)
        await asyncio.wait_for(task, 0.5)

        assert hub.state is None
        assert seen == []

        silent_radio.client.fire_notification(TEMPERATURE_FRAMES[0].hex)
        await _settle()
        assert hub.state is not None
        assert hub.state.alarm_enabled is True

    async def test_a_missing_reply_raises(
        self, silent_radio, ble_device, monkeypatch
    ) -> None:
        monkeypatch.setattr("thermopro_tp25_ble.client.COMMAND_TIMEOUT", 0.01)
        hub = ThermoProTP25(ble_device)
        await hub.initialise()

        with pytest.raises(TP25CommandError, match="0x26"):
            await hub.get_status()


class TestReadBackAcrossReconnect:
    async def test_cached_config_and_beeper_state_reach_the_new_stream(
        self, silent_radio, ble_device
    ) -> None:
        hub = ThermoProTP25(ble_device)
        await hub.initialise()
        silent_radio.client.fire_notification(TEMPERATURE_FRAMES[0].hex)
        await _settle()

        config_task = asyncio.create_task(hub.read_probe_config(2))
        await asyncio.sleep(0)
        silent_radio.client.fire_notification(READ_ALARM_REPLIES[2][0])
        config = await asyncio.wait_for(config_task, 0.5)

        status_task = asyncio.create_task(hub.get_status())
        await asyncio.sleep(0)
        silent_radio.client.fire_notification(GET_STATUS_REPLY)
        await asyncio.wait_for(status_task, 0.5)

        silent_radio.client.simulate_drop()
        await asyncio.sleep(0.05)
        silent_radio.client.fire_notification(TEMPERATURE_FRAMES[2].hex)
        await _settle()

        assert hub.state is not None
        assert hub.state.probes[1].config == config
        assert hub.state.alarm_enabled is True
