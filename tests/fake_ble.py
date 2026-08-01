"""A deliberately stupid stand-in for the BLE radio.

The rule this file exists to enforce: **the fake may know framing, never semantics.**

It knows a write is bytes going to a characteristic, and it knows -- because ticket #2
proved it across 893 PDUs -- that every command draws exactly one notification sharing
its opcode byte. That is the entire extent of its protocol knowledge. It does not hold
device state, does not decode payloads, and does not know what any opcode means.

The reason for that discipline: tickets #5 and #6 have not finished decoding the
protocol. A fake that modelled the device would be a *second* implementation of a
format we only partly understand, and it would be wrong in the same direction as the
library. The suite would go green while the hub misbehaved on the bench. Anything the
fake would have to *understand* about a frame belongs in a decode test with pinned
capture bytes instead.

Cut point: we patch ``establish_connection`` in ``thermopro_tp25_ble.client``, which is
what ``bleak-retry-connector``'s own test suite does to itself. That keeps the public
constructor free of test-only seams and exercises the real connection path, including
the ``ble_device_callback`` closure.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any

from bleak.backends.device import BLEDevice

TEST_ADDRESS = "F5:CF:F9:DD:0D:C0"

#: Padding tail observed on every echo notification except 0x01. The fake reproduces the
#: shape of an echo, not its meaning -- only byte 0 is load-bearing.
_ECHO_TAIL = bytes.fromhex("0000917d0000f9190020480000200200")


def generate_ble_device(
    address: str = TEST_ADDRESS, name: str | None = "TP25"
) -> BLEDevice:
    """Build a BLEDevice. No shared helper for this exists in the ecosystem."""
    return BLEDevice(address, name, None)


class FakeBleakClient:
    """Records what the library did to the radio, and lets tests talk back."""

    def __init__(self, *, auto_echo: bool = True) -> None:
        self.is_connected = True
        self.auto_echo = auto_echo
        #: Every ``write_gatt_char`` call, in order, as (characteristic, payload).
        self.writes: list[tuple[str, bytes]] = []
        #: Ordered log of everything the library did, so tests can assert sequencing --
        #: e.g. that start_notify happened before the first handshake write.
        self.events: list[tuple[str, str]] = []
        self.notify_handlers: dict[str, Callable[[int, bytearray], None]] = {}
        self.stop_notify_calls: list[str] = []
        self.disconnect_calls = 0
        self.disconnected_callback: Callable[[Any], None] | None = None
        self.ble_device_callback: Callable[[], BLEDevice] | None = None

    # -- the surface the library drives -------------------------------------------------

    async def start_notify(
        self, char: Any, handler: Callable[[int, bytearray], None]
    ) -> None:
        self.notify_handlers[str(char)] = handler
        self.events.append(("start_notify", str(char)))

    async def stop_notify(self, char: Any) -> None:
        self.stop_notify_calls.append(str(char))
        self.notify_handlers.pop(str(char), None)
        self.events.append(("stop_notify", str(char)))

    async def write_gatt_char(
        self, char: Any, data: bytes, response: bool = False
    ) -> None:
        self.writes.append((str(char), bytes(data)))
        self.events.append(("write", bytes(data).hex()))
        if self.auto_echo:
            self.echo(bytes(data))

    async def disconnect(self) -> None:
        self.disconnect_calls += 1
        self.is_connected = False

    # -- the surface tests drive --------------------------------------------------------

    def fire_notification(self, payload: bytes | str) -> None:
        """Push a raw frame at whatever handler is subscribed.

        Delivery is deferred to the next event-loop tick rather than delivered inline,
        so this works whether the library registers its echo waiter before or after
        issuing the write.
        """
        raw = bytes.fromhex(payload) if isinstance(payload, str) else bytes(payload)
        loop = asyncio.get_running_loop()
        for handler in list(self.notify_handlers.values()):
            loop.call_soon(handler, 0, bytearray(raw))

    def echo(self, written: bytes) -> None:
        """Reply to ``written`` with a frame sharing its opcode byte.

        This is the *whole* of ``auto_echo``: copy byte 0, staple on a canned tail. The
        fake is not deciding what a valid response looks like -- it is reproducing the
        one rule the captures actually establish.
        """
        if written:
            self.fire_notification(written[:1] + _ECHO_TAIL)

    def simulate_drop(self) -> None:
        """An unexpected disconnection: the radio went away on its own."""
        self.is_connected = False
        if self.disconnected_callback is not None:
            self.disconnected_callback(self)


class FakeRadio:
    """Stands in for ``establish_connection`` and records every connection attempt."""

    def __init__(self, *, auto_echo: bool = True) -> None:
        self.auto_echo = auto_echo
        self.clients: list[FakeBleakClient] = []
        self.devices_seen: list[BLEDevice | None] = []
        self.connect_calls = 0
        #: Exceptions to raise on successive connect attempts; ``None`` means succeed.
        self.failures: list[BaseException | None] = []
        #: When set, connects block on it -- lets a test hold one connect open while a
        #: second arrives, which is how the "concurrent initialise" contract is proved.
        self.gate: asyncio.Event | None = None

    @property
    def client(self) -> FakeBleakClient:
        """The most recently handed-out client."""
        return self.clients[-1]

    async def establish_connection(
        self,
        client_class: Any = None,
        device: BLEDevice | None = None,
        name: str | None = None,
        disconnected_callback: Callable[[Any], None] | None = None,
        *,
        ble_device_callback: Callable[[], BLEDevice] | None = None,
        **kwargs: Any,
    ) -> FakeBleakClient:
        self.connect_calls += 1
        if self.gate is not None:
            await self.gate.wait()
        if self.failures:
            failure = self.failures.pop(0)
            if failure is not None:
                raise failure
        # Record which device this attempt would actually use -- the library is supposed
        # to resolve it through the callback, not capture it once at construction.
        if ble_device_callback is not None:
            self.devices_seen.append(ble_device_callback())
        else:
            self.devices_seen.append(device)

        client = FakeBleakClient(auto_echo=self.auto_echo)
        client.disconnected_callback = disconnected_callback
        client.ble_device_callback = ble_device_callback
        self.clients.append(client)
        return client
