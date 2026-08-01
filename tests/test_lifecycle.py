"""The connection lifecycle contract. RED until ticket #8 lands.

This file is the acceptance criteria for
`Rewrite the connection lifecycle to the HA contract
<https://github.com/kwood1992/thermopro-tp25-ble/issues/8>`_, agreed in ticket #4.
Every test here corresponds to a numbered row of that contract, and the bugs the user
actually reported are rows 3, 4, 5 and 7.

It fails at import today: ``initialise``, ``stop`` and ``TP25State`` do not exist yet.
That is the intended state -- the branch this lives on is not merged to ``main``.
"""

from __future__ import annotations

import asyncio

import pytest
from bleak import BleakError

from thermopro_tp25_ble import ThermoProTP25
from thermopro_tp25_ble.constants import CMD_CHAR_UUID, DATA_CHAR_UUID

from .fake_ble import generate_ble_device
from .fixtures.frames import TEMPERATURE_FRAMES


async def _settle() -> None:
    for _ in range(3):
        await asyncio.sleep(0)


# ROW 1 -- connect, subscribe, handshake ------------------------------------------------


class TestInitialise:
    async def test_connects_and_subscribes(self, radio, ble_device) -> None:
        hub = ThermoProTP25(ble_device)
        await hub.initialise()

        assert radio.connect_calls == 1
        assert DATA_CHAR_UUID in radio.client.notify_handlers

    async def test_handshake_goes_to_the_command_characteristic(
        self, radio, ble_device
    ) -> None:
        hub = ThermoProTP25(ble_device)
        await hub.initialise()

        assert radio.client.writes, "no handshake was sent"
        assert all(char == CMD_CHAR_UUID for char, _ in radio.client.writes)


# ROW 5 -- start_notify precedes the handshake ------------------------------------------


class TestSubscribeBeforeHandshake:
    async def test_notifications_are_live_before_the_first_command(
        self, radio, ble_device
    ) -> None:
        """Otherwise the handshake cannot be acknowledged.

        Ticket #3 requires every command to await its opcode echo, and echoes arrive as
        notifications. Writing the handshake before subscribing means the very first
        thing the library does on every connect is the one thing its own command
        contract cannot verify. The current implementation has this backwards.
        """
        hub = ThermoProTP25(ble_device)
        await hub.initialise()

        kinds = [kind for kind, _ in radio.client.events]
        assert "start_notify" in kinds, "never subscribed"
        assert "write" in kinds, "no handshake was sent"
        assert kinds.index("start_notify") < kinds.index("write"), (
            "the handshake was written before notifications were subscribed, so its "
            "echoes could not have been received"
        )


# ROWS 2, 13 -- failure and terminality --------------------------------------------------


class TestFirstConnectFailure:
    async def test_raises_and_starts_no_reconnect_loop(self, radio, ble_device) -> None:
        """HA turns this into ConfigEntryNotReady and retries with its own backoff.

        A mistyped address must not sit behind a config entry that claims to be set up.
        """
        radio.failures = [BleakError("nope")]
        hub = ThermoProTP25(ble_device)

        with pytest.raises(BleakError):
            await hub.initialise()

        before = radio.connect_calls
        await asyncio.sleep(0.05)
        assert radio.connect_calls == before, "a reconnect loop was started anyway"


class TestTerminality:
    async def test_initialise_after_stop_raises(self, radio, ble_device) -> None:
        """A hub is not restartable -- construct a new one.

        Undefined behaviour that happens to work is how that becomes load-bearing in the
        integration by accident.
        """
        from thermopro_tp25_ble import TP25Error

        hub = ThermoProTP25(ble_device)
        await hub.initialise()
        await hub.stop()

        with pytest.raises(TP25Error):
            await hub.initialise()


# ROW 3 -- the concurrency bug -----------------------------------------------------------


class TestConcurrentInitialise:
    async def test_concurrent_callers_share_one_connection(
        self, radio, ble_device
    ) -> None:
        """The duplicate-connection bug, pinned.

        The gate holds the first connect open so a second caller arrives while it is
        still in flight -- the exact race that produces two links to one hub.
        """
        radio.gate = asyncio.Event()
        hub = ThermoProTP25(ble_device)

        first = asyncio.create_task(hub.initialise())
        second = asyncio.create_task(hub.initialise())
        await asyncio.sleep(0)
        radio.gate.set()
        await asyncio.gather(first, second)

        assert radio.connect_calls == 1, (
            f"{radio.connect_calls} connections opened for one hub"
        )

    async def test_repeat_initialise_is_a_cheap_no_op(self, radio, ble_device) -> None:
        """Sequential re-entry is not an error -- HA can double-call on a racy setup."""
        hub = ThermoProTP25(ble_device)
        await hub.initialise()
        await hub.initialise()

        assert radio.connect_calls == 1


# ROW 4 -- reconnect on an unexpected drop -----------------------------------------------


class TestReconnect:
    async def test_drop_fires_disconnected_then_reconnects(
        self, radio, ble_device
    ) -> None:
        events: list[str] = []
        hub = ThermoProTP25(ble_device)
        hub.register_connected_callback(lambda: events.append("up"))
        hub.register_disconnected_callback(lambda: events.append("down"))
        await hub.initialise()

        radio.client.simulate_drop()
        await asyncio.sleep(0.05)

        assert events[:2] == ["up", "down"]
        assert "up" in events[2:], "reconnect never re-fired the connected callback"
        assert radio.connect_calls == 2

    async def test_reconnect_uses_the_freshest_device(self, radio, ble_device) -> None:
        """ROW 8 -- HA pushes new BLEDevices in; the reconnect must pick them up."""
        hub = ThermoProTP25(ble_device)
        await hub.initialise()

        fresher = generate_ble_device(name="TP25-fresh")
        hub.set_ble_device(fresher)
        assert radio.connect_calls == 1, "set_ble_device must not trigger a connect"

        radio.client.simulate_drop()
        await asyncio.sleep(0.05)

        assert radio.devices_seen[-1] is fresher


# ROWS 5, 6, 7 -- stop ------------------------------------------------------------------


class TestStop:
    async def test_cancels_an_in_flight_reconnect(self, radio, ble_device) -> None:
        hub = ThermoProTP25(ble_device)
        await hub.initialise()
        radio.failures = [BleakError("still down"), BleakError("still down")]

        radio.client.simulate_drop()
        await asyncio.sleep(0)
        await hub.stop()

        settled = radio.connect_calls
        await asyncio.sleep(0.1)
        assert radio.connect_calls == settled, "reconnect kept running after stop()"

    async def test_is_silent(self, radio, ble_device) -> None:
        """A deliberate stop does not fire the disconnected callback.

        Only HA's unload path calls ``stop()``, where entities are being torn down
        anyway; firing "disconnected" into a coordinator mid-unload invites callbacks
        into half-destroyed objects.
        """
        events: list[str] = []
        hub = ThermoProTP25(ble_device)
        hub.register_disconnected_callback(lambda: events.append("down"))
        await hub.initialise()

        await hub.stop()
        await asyncio.sleep(0.05)

        assert events == []

    async def test_stops_notifications_before_disconnecting(
        self, radio, ble_device
    ) -> None:
        hub = ThermoProTP25(ble_device)
        await hub.initialise()
        client = radio.client

        await hub.stop()

        assert DATA_CHAR_UUID in client.stop_notify_calls
        assert client.disconnect_calls == 1


# ROWS 9, 10 -- callbacks ----------------------------------------------------------------


class TestCallbacks:
    async def test_unsubscribe_closure_actually_unsubscribes(
        self, radio, ble_device
    ) -> None:
        seen: list[object] = []
        hub = ThermoProTP25(ble_device)
        unsub = hub.register_callback(seen.append)
        await hub.initialise()

        radio.client.fire_notification(TEMPERATURE_FRAMES[0].hex)
        await _settle()
        assert len(seen) == 1

        unsub()
        radio.client.fire_notification(TEMPERATURE_FRAMES[0].hex)
        await _settle()
        assert len(seen) == 1, "callback fired after unsubscribe"

    async def test_data_callback_never_fires_with_a_placeholder(
        self, radio, ble_device
    ) -> None:
        """Connection status is reported by *which* callback fires, never by a field.

        No consumer should have to special-case a state that is secretly a disconnect
        notice.
        """
        seen: list[object] = []
        hub = ThermoProTP25(ble_device)
        hub.register_callback(seen.append)
        await hub.initialise()

        radio.client.simulate_drop()
        await asyncio.sleep(0.05)

        assert all(state is not None for state in seen)
        assert all(any(p.temperature is not None for p in s.probes) for s in seen), (
            "the data callback fired with a payload carrying no readings"
        )


# ROWS 11, 12 -- command echoes -----------------------------------------------------------


class TestCommandEcho:
    async def test_command_waits_for_its_echo(self, radio, ble_device) -> None:
        from thermopro_tp25_ble import TemperatureUnit

        hub = ThermoProTP25(ble_device)
        await hub.initialise()
        await hub.set_display_unit(TemperatureUnit.FAHRENHEIT)

        assert any(payload[:1] == b"\x20" for _, payload in radio.client.writes)

    async def test_missing_echo_raises(self, silent_radio, ble_device) -> None:
        from thermopro_tp25_ble import TemperatureUnit, TP25CommandError

        hub = ThermoProTP25(ble_device)
        await hub.initialise()

        with pytest.raises(TP25CommandError):
            await hub.set_display_unit(TemperatureUnit.FAHRENHEIT)

    async def test_a_different_opcode_does_not_satisfy_the_wait(
        self, silent_radio, ble_device
    ) -> None:
        """Without this, row 11 is decorative.

        The hub streams a 0x30 temperature frame roughly every second. A command that
        waits for *any* notification would therefore appear to succeed almost instantly,
        every time, and a dropped write would be indistinguishable from a delivered one.
        """
        from thermopro_tp25_ble import TemperatureUnit, TP25CommandError

        hub = ThermoProTP25(ble_device)
        await hub.initialise()

        async def _stream_temperatures() -> None:
            for _ in range(5):
                await asyncio.sleep(0.01)
                silent_radio.client.fire_notification(TEMPERATURE_FRAMES[0].hex)

        streamer = asyncio.create_task(_stream_temperatures())
        with pytest.raises(TP25CommandError):
            await hub.set_display_unit(TemperatureUnit.FAHRENHEIT)
        streamer.cancel()


# ROW 5 (handshake content) -- asserted by property, not by bytes -------------------------


class TestHandshakeContent:
    """Property assertions, not an exact byte sequence.

    Tickets #5 and #6 are open and will legitimately revise the handshake, so a
    golden-bytes test is a guaranteed false alarm that trains us to edit it without
    thinking. These assert the *policy* ticket #3 established, which survives whatever
    those tickets discover.
    """

    async def test_handshake_does_not_force_a_display_unit(
        self, radio, ble_device
    ) -> None:
        """The regression this suite most needs to prevent.

        ``HANDSHAKE_COMMANDS`` currently contains ``20010c2d`` -- force Celsius. That
        stomps the user's choice on every single reconnect, and HA is the owner of that
        setting.
        """
        hub = ThermoProTP25(ble_device)
        await hub.initialise()

        assert not any(payload[:1] == b"\x20" for _, payload in radio.client.writes), (
            "the handshake sets the display unit"
        )

    async def test_handshake_does_not_push_probe_configuration(
        self, radio, ble_device
    ) -> None:
        """The four 2306... frames in HANDSHAKE_COMMANDS are the *app's* config.

        A library that is stateless about configuration has no business replaying them.
        """
        hub = ThermoProTP25(ble_device)
        await hub.initialise()

        assert not any(payload[:1] == b"\x23" for _, payload in radio.client.writes), (
            "the handshake writes probe configuration"
        )
