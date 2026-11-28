"""BLE hub for the ThermoPro TP25 thermometer.

The connection lifecycle follows Home Assistant's contract for a persistent-connection
BLE device (see ``docs/api.md``): the library owns connect and reconnect, and the
integration injects fresh ``BLEDevice`` objects via ``set_ble_device()``. The reference
implementation is ``ld2410-ble``.

Framing and decoding live in :mod:`thermopro_tp25_ble.protocol`; this module owns the
connection, the callback surface and the command echo discipline.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime
from typing import cast

from bleak import BleakError
from bleak.backends.device import BLEDevice
from bleak_retry_connector import BleakClientWithServiceCache, establish_connection

from .constants import CMD_CHAR_UUID, DATA_CHAR_UUID
from .protocol import (
    Opcode,
    ProbeConfig,
    ProtocolError,
    StatusInfo,
    TemperatureFrame,
    TemperatureUnit,
    decode_get_status,
    decode_read_alarm,
    decode_temperature,
    encode_clock,
    encode_display_unit,
    encode_get_status,
    encode_hub_alarm,
    encode_opening,
    encode_probe_config,
    encode_read_alarm,
    encode_read_identity,
    encode_silence_alarm,
)

_LOGGER = logging.getLogger(__name__)

#: How long a command waits for its opcode echo before raising ``TP25CommandError``.
COMMAND_TIMEOUT = 5.0


class TP25Error(Exception):
    """Base class for TP25 library errors."""


class TP25CommandError(TP25Error):
    """A command was written but its opcode echo never arrived."""


@dataclass(frozen=True)
class ProbeState:
    """One probe's worth of device state.

    Probes are 1-based to match the wire format and the hub's own labelling:
    ``state.probes[i].index == i + 1``.
    """

    index: int
    temperature: float | None  # always Celsius
    config: ProbeConfig | None  # None until read_probe_config() has read it back


@dataclass(frozen=True)
class TP25State:
    """The whole device at a moment, handed out as one immutable object."""

    probes: tuple[ProbeState, ...]
    battery: int | None
    unit: TemperatureUnit | None
    alarm_enabled: bool | None
    alarm_ringing: bool | None


# --------------------------------------------------------------------------------------
# Legacy decode primitives.
#
# Superseded by ``protocol.checksum`` (returns int) and ``protocol.decode_bcd_tenths``
# (returns float). Kept because ``tests/test_decode.py`` asserts the capture-wide
# checksum rule against all 639 framed PDUs through these exact signatures.
# --------------------------------------------------------------------------------------


def _decode_bcd(pair: bytes) -> int | None:
    """Decode a two-byte packed-decimal value to its raw integer (tenths)."""
    if len(pair) != 2:
        return None

    nibbles = (
        (pair[0] >> 4) & 0xF,
        pair[0] & 0xF,
        (pair[1] >> 4) & 0xF,
        pair[1] & 0xF,
    )

    if any(n > 9 for n in nibbles):
        return None

    return nibbles[0] * 1000 + nibbles[1] * 100 + nibbles[2] * 10 + nibbles[3]


def compute_checksum(data: bytes) -> bytes:
    """The trailing checksum byte: the sum of ``data``, modulo 256, as a byte string."""
    return bytes([sum(data) & 0xFF])


class ThermoProTP25:
    """Async BLE client for the ThermoPro TP25."""

    def __init__(self, ble_device: BLEDevice, reconnect_interval: float = 5.0) -> None:
        self._ble_device = ble_device
        self._reconnect_interval = reconnect_interval
        self._connect_lock = asyncio.Lock()
        self._read_lock = asyncio.Lock()
        self._client: BleakClientWithServiceCache | None = None
        self._state: TP25State | None = None
        self._probe_configs: dict[int, ProbeConfig] = {}
        self._status: StatusInfo | None = None
        self._expected_disconnect = False
        self._ever_connected = False
        self._stopped = False
        self._reconnect_task: asyncio.Task | None = None
        # Captured for the disconnected callback, which bleak may invoke from a context
        # without a running loop.
        self._loop = asyncio.get_running_loop()
        self._callbacks: set[Callable[[TP25State], None]] = set()
        self._connected_callbacks: set[Callable[[], None]] = set()
        self._disconnected_callbacks: set[Callable[[], None]] = set()
        #: Command echo waiters, keyed by opcode.
        self._echo_events: dict[int, asyncio.Event] = {}
        #: Decoded-reply waiters for 0x24/0x26, keyed by opcode. Unlike an echo, a reply
        #: must have the right payload before it satisfies a read.
        self._reply_waiters: dict[
            int, tuple[asyncio.Future[object], Callable[[bytes], object]]
        ] = {}

    # -- properties ---------------------------------------------------------

    @property
    def address(self) -> str:
        """The hub's MAC address. Stable for the object's lifetime."""
        return self._ble_device.address

    @property
    def name(self) -> str | None:
        """The hub's advertised name, or ``None`` when unavailable."""
        return self._ble_device.name

    @property
    def is_connected(self) -> bool:
        """Whether a link is up right now."""
        return self._client is not None and self._client.is_connected

    @property
    def state(self) -> TP25State | None:
        """The last known state; ``None`` until the first notification."""
        return self._state

    # -- lifecycle ----------------------------------------------------------

    async def initialise(self) -> None:
        """Connect, handshake and subscribe; self-heal from here on.

        Raises (``BleakError`` / ``TimeoutError``) if the *first* connect fails, and
        starts no reconnect loop -- Home Assistant turns that into ``ConfigEntryNotReady``
        and retries with its own backoff.
        """
        if self._stopped:
            raise TP25Error("this hub has been stopped; construct a new instance")
        async with self._connect_lock:
            if self.is_connected:
                return  # repeat initialise is a cheap no-op
            await self._connect()

    async def _connect(self) -> None:
        """Connect, subscribe, and handshake. The connect lock is held by the caller."""
        client = await establish_connection(
            BleakClientWithServiceCache,
            self._ble_device,
            self.address,
            disconnected_callback=self._on_disconnect,
            use_services_cache=True,
            ble_device_callback=lambda: self._ble_device,
        )
        self._client = client
        self._expected_disconnect = False

        # Subscribe before the handshake, so the handshake's own echoes can be received.
        await client.start_notify(DATA_CHAR_UUID, self._on_notify)

        # Handshake: open the session, read identity, sync the clock. Deliberately does
        # NOT set a display unit or push probe configuration -- the library is stateless
        # about configuration; Home Assistant re-pushes its source of truth from the
        # connected callback.
        for frame in (
            encode_opening(),
            encode_read_identity(),
            encode_clock(datetime.now()),
        ):
            await client.write_gatt_char(CMD_CHAR_UUID, frame, response=False)

        self._ever_connected = True
        for callback in list(self._connected_callbacks):
            callback()

    def _on_disconnect(self, _client) -> None:
        """An unexpected drop: fire the disconnected callback and reconnect.

        Drops before the first successful connect are ignored: ``establish_connection``
        is still establishing the link (and retrying on its own), so there is no
        connection to report as lost yet.
        """
        if self._expected_disconnect or not self._ever_connected:
            return
        self._client = None
        for callback in list(self._disconnected_callbacks):
            callback()
        if not self._stopped and (
            self._reconnect_task is None or self._reconnect_task.done()
        ):
            self._reconnect_task = self._loop.create_task(self._reconnect())

    async def _reconnect(self) -> None:
        """Reconnect with backoff. First attempt is immediate; failures back off."""
        while not self._stopped:
            async with self._connect_lock:
                if self.is_connected:
                    return
                try:
                    await self._connect()
                except (BleakError, TimeoutError):
                    pass
                else:
                    return
            await asyncio.sleep(self._reconnect_interval)

    async def stop(self) -> None:
        """Stop permanently. Cancels reconnect, disconnects, and goes silent."""
        self._stopped = True
        if self._reconnect_task is not None:
            self._reconnect_task.cancel()
            self._reconnect_task = None
        self._expected_disconnect = True
        client = self._client
        self._client = None
        if client is not None and client.is_connected:
            await client.stop_notify(DATA_CHAR_UUID)
            await client.disconnect()

    def set_ble_device(self, ble_device: BLEDevice) -> None:
        """Swap in a fresher device reference. Never triggers a connect on its own."""
        self._ble_device = ble_device

    # -- callbacks ----------------------------------------------------------

    def register_callback(
        self, callback: Callable[[TP25State], None]
    ) -> Callable[[], None]:
        """Register a data callback; returns an unsubscribe closure."""
        self._callbacks.add(callback)

        def unsub() -> None:
            self._callbacks.discard(callback)

        return unsub

    def register_connected_callback(
        self, callback: Callable[[], None]
    ) -> Callable[[], None]:
        """Register a callback fired after every successful connect and handshake."""
        self._connected_callbacks.add(callback)

        def unsub() -> None:
            self._connected_callbacks.discard(callback)

        return unsub

    def register_disconnected_callback(
        self, callback: Callable[[], None]
    ) -> Callable[[], None]:
        """Register a callback fired on an unexpected disconnect."""
        self._disconnected_callbacks.add(callback)

        def unsub() -> None:
            self._disconnected_callbacks.discard(callback)

        return unsub

    # -- notifications ------------------------------------------------------

    def _on_notify(self, _handle: int, data: bytearray) -> None:
        raw = bytes(data)
        if not raw:
            return

        # Reads need a decoded reply, not just an echo of the opcode: the hub answers
        # 0x24/0x26 with real payloads and an echo-shaped frame can share the opcode.
        waiter = self._reply_waiters.get(raw[0])
        if waiter is not None:
            future, decoder = waiter
            if not future.done():
                try:
                    value = decoder(raw)
                except (ProtocolError, ValueError):
                    pass
                else:
                    future.set_result(value)

        # A command's echo is identified by its opcode byte alone -- it carries no
        # payload worth decoding, and the fake radio's echoes are deliberately not
        # checksum-valid. Satisfy any waiter before the checksum-validated decode below.
        event = self._echo_events.get(raw[0])
        if event is not None:
            event.set()

        if raw[0] == Opcode.TEMPERATURE:
            try:
                frame = decode_temperature(raw)
            except ProtocolError:
                return
            self._publish_state(self._build_state(frame))

    def _publish_state(self, state: TP25State) -> None:
        """Store and hand out one immutable state to every subscriber."""
        self._state = state
        for callback in list(self._callbacks):
            callback(state)

    def _build_state(self, frame: TemperatureFrame) -> TP25State:
        probes = tuple(
            ProbeState(
                index=idx,
                temperature=temp,
                config=self._probe_configs.get(idx),
            )
            for idx, temp in enumerate(frame.probes, start=1)
        )
        return TP25State(
            probes=probes,
            battery=frame.battery_percent,
            unit=frame.unit,
            # The stream carries no hub-alarm-mute bit; get_status() populates this.
            alarm_enabled=(
                self._status.beeper_enabled if self._status is not None else None
            ),
            # The stream carries no per-probe attribution; this means "something is
            # sounding" and is None only before the first frame.
            alarm_ringing=frame.alarm_ringing,
        )

    # -- commands -----------------------------------------------------------

    async def _write_and_await_echo(self, frame: bytes) -> None:
        """Write a command and wait for its opcode echo, else raise."""
        client = self._client
        if client is None or not client.is_connected:
            raise TP25CommandError("not connected")
        opcode = frame[0]
        event = asyncio.Event()
        self._echo_events[opcode] = event
        try:
            await client.write_gatt_char(CMD_CHAR_UUID, frame, response=False)
            try:
                await asyncio.wait_for(event.wait(), COMMAND_TIMEOUT)
            except TimeoutError:
                raise TP25CommandError(
                    f"no echo for opcode 0x{opcode:02x}"
                ) from None
        finally:
            self._echo_events.pop(opcode, None)

    async def _write_and_await_reply(
        self, frame: bytes, decoder: Callable[[bytes], object]
    ) -> object:
        """Write a read command and wait for a frame ``decoder`` can understand."""
        client = self._client
        if client is None or not client.is_connected:
            raise TP25CommandError("not connected")
        opcode = frame[0]
        future: asyncio.Future[object] = asyncio.get_running_loop().create_future()
        self._reply_waiters[opcode] = (future, decoder)
        try:
            await client.write_gatt_char(CMD_CHAR_UUID, frame, response=False)
            try:
                return await asyncio.wait_for(future, COMMAND_TIMEOUT)
            except TimeoutError:
                raise TP25CommandError(
                    f"no reply for opcode 0x{opcode:02x}"
                ) from None
        finally:
            self._reply_waiters.pop(opcode, None)

    async def read_probe_config(self, index: int) -> ProbeConfig:
        """Read probe ``index`` (1-based) and cache the hub's stored profile."""
        # Encode first: an invalid index is a protocol error, not a command timeout.
        frame = encode_read_alarm(index)

        def accept(raw: bytes) -> object:
            reply_index, config = decode_read_alarm(raw)
            if reply_index != index:
                raise ProtocolError(
                    f"reply for probe {reply_index} is not a reply for probe {index}"
                )
            return config

        async with self._read_lock:
            config = cast(
                ProbeConfig, await self._write_and_await_reply(frame, accept)
            )
            self._probe_configs[index] = config
            if self._state is not None:
                probes = tuple(
                    replace(probe, config=self._probe_configs.get(probe.index))
                    for probe in self._state.probes
                )
                self._publish_state(replace(self._state, probes=probes))
            return config

    async def get_status(self) -> StatusInfo:
        """Read the hub's unit, beeper, battery and unresolved status bytes."""
        frame = encode_get_status()
        async with self._read_lock:
            status = cast(
                StatusInfo,
                await self._write_and_await_reply(frame, decode_get_status),
            )
            self._status = status
            if self._state is not None:
                self._publish_state(
                    replace(self._state, alarm_enabled=status.beeper_enabled)
                )
            return status

    async def set_probe_config(self, index: int, config: ProbeConfig) -> None:
        """Set probe ``index`` (1-based) to a whole profile, awaiting its echo."""
        await self._write_and_await_echo(encode_probe_config(index, config))

    async def set_display_unit(self, unit: TemperatureUnit) -> None:
        """Set what the hub's screen shows (cosmetic; does not affect readings)."""
        await self._write_and_await_echo(encode_display_unit(unit))

    async def set_alarm_enabled(self, enabled: bool) -> None:
        """Mute or unmute the hub's buzzer without disabling alarm detection."""
        await self._write_and_await_echo(encode_hub_alarm(enabled))

    async def silence_alarm(self) -> None:
        """Silence an alarm that is currently sounding, awaiting its echo."""
        await self._write_and_await_echo(encode_silence_alarm())
