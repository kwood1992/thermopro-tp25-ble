# Public API surface

The agreed contract for `thermopro_tp25_ble`, settled in
[Settle the library's public API surface](https://github.com/kwood1992/thermopro-tp25-ble/issues/3).

**This is the implemented contract.** The lifecycle rewrite shipped in
[Rewrite the connection lifecycle to the HA contract](https://github.com/kwood1992/thermopro-tp25-ble/issues/8),
and the read-back API in
[#18](https://github.com/kwood1992/thermopro-tp25-ble/issues/18). The current package
version is `0.3.0a1`, a development pre-release.

The reference pair throughout is [`ld2410-ble`](https://github.com/930913/ld2410-ble)
and Home Assistant's `ld2410_ble` integration: the library owns the connection and
reconnects itself; Home Assistant injects fresh `BLEDevice`s.

---

## Types

### `NUM_PROBES`

`4`. The hub's probe count is fixed, so consumers create their entities statically
rather than discovering probes from state.

### `ProbeMode`

```python
class ProbeMode(Enum):
    AMBIENT   # wire 0x82
    MEAT      # wire 0x0a
    NONE      # wire 0x00
```

Wire values confirmed against all 32 captured `0x23` writes — see
[`docs/protocol/probe-config.md`](protocol/probe-config.md). The byte is the *kind* of
profile, not a preset id: two different app presets both wrote `0x0a`.

### `TemperatureUnit`

```python
class TemperatureUnit(Enum):
    CELSIUS
    FAHRENHEIT
```

The hub's own display unit — what its screen shows. It does **not** describe the
readings, which are always Celsius. See [Temperature units](#temperature-units).

### `ProbeConfig`

```python
@dataclass(frozen=True)
class ProbeConfig:
    mode: ProbeMode
    target: float | None
    low: float | None
    high: float | None
    pre_alarm: float | None
```

The unit of *writing*. The device accepts probe configuration as a single whole-probe
frame — every observed write is one frame carrying mode and thresholds together
(`2306018218990588ea` = probe 1, ambient, thresholds). There is no evidence of a write
that changes one field in isolation, so the library does not pretend one exists.

Changing a single setting is therefore read-modify-write by the caller:

```python
current = await hub.read_probe_config(1)
await hub.set_probe_config(1, replace(current, target=63.0))
```

This keeps the question of *what the current config actually is* visible at the call
site rather than buried inside a merge. The device retains its config and `0x24` reads
it back — settled by
[Find out whether the device retains config or the app re-pushes it](https://github.com/kwood1992/thermopro-tp25-ble/issues/7)
and exposed by `read_probe_config()` in
[Add 0x24/0x26 read-back and status client API](https://github.com/kwood1992/thermopro-tp25-ble/issues/18).
The read does not happen as part of the streaming path; the caller decides when to
reconcile.

Per-field convenience setters (`set_probe_target(...)`) remain a purely additive
change.

### `StatusInfo`

```python
@dataclass(frozen=True)
class StatusInfo:
    unit: TemperatureUnit
    beeper_enabled: bool
    battery: int
    unknown: bytes
```

The typed reply from `get_status()` (`0x26`), exported at package level. `beeper_enabled`
is the hub's buzzer setting — the same value `set_alarm_enabled()` writes — and is
copied to `TP25State.alarm_enabled`. `unit` is the display unit; `battery` agrees with
the stream but the state keeps using the fresher stream value. The two `unknown` bytes
are returned verbatim and have no documented meaning yet.

### `ProbeState`

```python
@dataclass(frozen=True)
class ProbeState:
    index: int                   # 1..4
    temperature: float | None    # always Celsius -- see Temperature units
    config: ProbeConfig | None   # None until read_probe_config() has read it back
```

Probes are **1-based**, matching the wire format (`2306` **`01`**`...`) and the hub's own
"Probe 1" labelling. The library converts to and from list positions internally;
`state.probes[i].index == i + 1`.

`config` is `None` until `read_probe_config()` has read that probe's stored profile back
from the hub. Once cached, it survives reconnects and is included in later published
states.

### `TP25State`

```python
@dataclass(frozen=True)
class TP25State:
    probes: tuple[ProbeState, ...]
    battery: int | None
    unit: TemperatureUnit | None
    alarm_enabled: bool | None
    alarm_ringing: bool | None
```

The whole device at a moment, handed out as one immutable object.

`TP25State` deliberately carries **no `connected` field** — see
[Connection status](#connection-status).

`unit` follows the `0x30` stream. `alarm_enabled` is populated by `get_status()` from the
`0x26` beeper byte, not by the stream; it is `None` until that read has happened. Both
are on the state, not just settable, because a user can change them with the buttons on
the hub. Consumers must be able to follow the device rather than fight it.

`alarm_ringing` comes from the `0x30` stream and means *something is sounding*. It is
`None` before the first frame and otherwise follows the stream's alarm bit. The hub has
no alarm event and the bit is not attributed to a probe; you cannot infer which probe
crossed a threshold from it. Silencing the alarm clears the bit about one stream
interval later.

`battery` is the hub's battery level, 0–100, read from the temperature stream's first
byte (`battery_percent`). Corroborated by the `0x26` status byte and by the value moving
between captures, but not yet confirmed by a controlled discharge — see
[#19](https://github.com/kwood1992/thermopro-tp25-ble/issues/19).

### Exceptions

```python
class TP25Error(Exception): ...
class TP25CommandError(TP25Error): ...
```

`TP25CommandError` covers the command layer: an echo that never arrives, a probe index
out of range, a value the device will not accept.

Connection failures are **not** wrapped — they surface as `bleak`'s own `BleakError`
and `TimeoutError`. That is what Home Assistant integrations conventionally catch, and
what `bleak-retry-connector` already raises with useful detail; wrapping would only put
a layer between the log line and the cause.

---

## `ThermoProTP25`

### Construction

```python
def __init__(self, ble_device: BLEDevice, reconnect_interval: float = 5.0) -> None
```

A `BLEDevice` is **required**. The library never scans — Home Assistant forbids a second
scanner, and `bleak-retry-connector`'s `establish_connection` wants a device anyway.

Standalone scripts do their own lookup first:

```python
device = await BleakScanner.find_device_by_address("F5:CF:F9:DD:0D:C0")
hub = ThermoProTP25(device)
await hub.initialise()
```

### Properties

| Property | Type | Meaning |
| --- | --- | --- |
| `address` | `str` | The hub's MAC. Stable for the object's lifetime. |
| `name` | `str \| None` | From the `BLEDevice`; `None` when unavailable (bleak ≥ 1.0 no longer falls back to the address). |
| `is_connected` | `bool` | Whether a link is up right now. |
| `state` | `TP25State \| None` | Last known state; `None` until the first notification. |

There is no `rssi` property. `BLEDevice` carries no RSSI in bleak 2.x, and the TP25 is
GATT-only — its advertisements carry no readings — so the library ignores advertisement
data entirely.

### Lifecycle

```python
async def initialise() -> None
async def stop() -> None
def set_ble_device(ble_device: BLEDevice) -> None
```

`initialise()` starts **managing** the connection: connect, handshake, subscribe to
notifications, and thereafter reconnect on its own whenever the link drops.

If the *first* connect fails, `initialise()` raises (`BleakError` / `TimeoutError`) and
no reconnect loop is started. Home Assistant turns that into `ConfigEntryNotReady` and
retries with its own backoff — so a mistyped address does not sit behind a config entry
that claims to be set up. The self-healing loop only exists after one connection has
succeeded.

`stop()` is **terminal**. It cancels any in-flight reconnect, disconnects, and
guarantees no further reconnect attempts and no further callbacks. A hub is not
restartable: `stop()` then `initialise()` is not a supported sequence — construct a new
hub.

`set_ble_device()` swaps in a fresher device reference, which Home Assistant pushes from
its bluetooth callback. It never triggers a connect on its own.

```python
try:
    await hub.initialise()
except (BleakError, TimeoutError) as ex:
    raise ConfigEntryNotReady(f"Could not connect to {address}") from ex
```

### Callbacks

```python
def register_connected_callback(cb: Callable[[], None]) -> Callable[[], None]
def register_callback(cb: Callable[[TP25State], None]) -> Callable[[], None]
def register_disconnected_callback(cb: Callable[[], None]) -> Callable[[], None]
```

All three return an **unsubscribe closure**. There is no `remove_callback`.

#### Connection status

Connection status is reported by *which* callback fires, never by a field inside the
data. The data callback fires only with real data — it is never invoked with a null or
placeholder payload — so no consumer has to special-case a state that is secretly a
disconnect notice.

A consumer tracks liveness as the reference coordinator does: any update means
connected.

```python
hub.register_callback(self._handle_update)          # -> self.connected = True
hub.register_disconnected_callback(self._handle_gone)  # -> self.connected = False
```

#### The connected callback

`register_connected_callback` fires after every successful connect and handshake,
including reconnects. It exists because the library does not **own or re-push** device
configuration: it caches what it has read for published state, but settings such as the
display unit and probe profiles belong to the consumer.

That is the hook for re-pushing anything the consumer considers its own source of
truth, such as the display unit and probe configs:

```python
def _on_connect(self) -> None:
    self.hass.async_create_task(
        self.hub.set_display_unit(self.entry.options["unit"])
    )
```

### Commands

```python
async def set_probe_config(index: int, config: ProbeConfig) -> None   # index 1..4
async def set_display_unit(unit: TemperatureUnit) -> None
async def set_alarm_enabled(enabled: bool) -> None
async def silence_alarm() -> None

async def read_probe_config(index: int) -> ProbeConfig    # index 1..4
async def get_status() -> StatusInfo
```

Every write **awaits its echo**. Writes go out as write-without-response, so the echo
notification is the only acknowledgement the device offers — and it is reliable: the
capture analysis in
[Extract an annotated GATT timeline from the captures](https://github.com/kwood1992/thermopro-tp25-ble/issues/2)
found every command drawing exactly one echo sharing its opcode byte.

A write that draws no echo within the timeout raises `TP25CommandError`. Without this,
a dropped write is indistinguishable from a successful one — which matters most on
reconnect, where a silently failed re-push would leave the hub misconfigured with
nothing to show for it.

The two reads are different. `0x24` and `0x26` answer with real payloads, so they wait
for a frame the protocol decoder accepts rather than for any notification with the
matching opcode. An echo-shaped frame with the right opcode is ignored. Both methods
return the typed value **and** cache it: probe profiles become `ProbeState.config`, and
the status beeper becomes `TP25State.alarm_enabled`. If a temperature frame has already
produced a state, the cached value is published through the normal state callback;
before the first frame no placeholder state is emitted. A missing or undecodable reply
raises `TP25CommandError`. Reads are serialised so a caller can safely issue several
concurrently.

Payload encoding for `set_probe_config` is decoded and implemented in
`thermopro_tp25_ble/protocol.py` — see
[`docs/protocol/probe-config.md`](protocol/probe-config.md). Two caveats land on this
contract:

* **`pre_alarm` cannot be encoded.** The frame has exactly two threshold slots and
  `AMBIENT` spends both; `MEAT`'s spare slot is stored but inert (confirmed live in
  [ticket #9](https://github.com/kwood1992/thermopro-tp25-ble/issues/9)), so
  `encode_probe_config` raises `NotImplementedError` rather than writing a frame that
  quietly ignores it. A pre-alarm needs a two-stage rewrite or `AMBIENT`'s band; that
  choice is deferred to the probe-3 hardware test in HACS #53.
* **The echo confirms the probe and mode only** — not the thresholds. Awaiting it
  proves the hub parsed the write, which is what this contract claims; it does not prove
  what the hub stored.

`set_display_unit`, `set_alarm_enabled` and `silence_alarm` have known opcodes, encoded
by `thermopro_tp25_ble.protocol` (`encode_display_unit`, `encode_hub_alarm`,
`encode_silence_alarm`). `set_alarm_enabled` mutes the hub's buzzer; `silence_alarm`
clears an alarm that is already sounding. They are not the same operation.

---

## Temperature units

> **Corrected by [ticket #6](https://github.com/kwood1992/thermopro-tp25-ble/issues/6).**
> This section originally said `ProbeState.temperature` is expressed in
> `TP25State.unit`. It is not. The hub was switched to Fahrenheit mid-capture and the
> transmitted readings did not convert — see
> [`protocol/commands.md`](protocol/commands.md). Everything below is the corrected
> contract; the *ownership* half of the original decision is unchanged.

**`ProbeState.temperature` is always Celsius.** So is every threshold written with
`set_probe_config` — proved live in
[ticket #15](https://github.com/kwood1992/thermopro-tp25-ble/issues/15), which found the
wire Celsius in both directions regardless of the display unit. The library still does
not normalise, because there is nothing to normalise.

`TP25State.unit` is the hub's **display** setting: what its screen shows, and nothing
more. It is worth exposing because it is user-visible device state, not because it
describes the data.

Home Assistant, not the library, owns the desired display unit:

- HA stores the user's choice and pushes it via `set_display_unit()` from the connected
  callback, on every connect.
- A user pressing the button on the hub changes it; that arrives on the notification
  stream, `TP25State.unit` follows it, and HA persists the change rather than reverting
  it on the next reconnect.

Consequently the handshake does not hard-code a unit: it syncs the clock from local time
and leaves the display unit alone. The old `HANDSHAKE_COMMANDS` entry `20010c2d` (force
Celsius) would have stomped the user's setting on every reconnect.

Consumers report readings in Celsius — in Home Assistant, `native_unit_of_measurement`
is `UnitOfTemperature.CELSIUS`, fixed, and HA's unit system converts temperature sensor
states for display. It does **not** need to be a property tracking `state.unit`, which is
what this document previously said. The hub's display unit becomes a `select` entity in
its own right rather than a modifier on every temperature.

---

## Consumer integration

`thermopro-tp25-hacs` implements this contract as follows:

1. It constructs the hub from `bluetooth.async_ble_device_from_address(hass, address,
   connectable=True)`, closes stale connections at setup, and refreshes the `BLEDevice`
   from HA's Bluetooth callback.
2. It uses `initialise()` / `stop()` and unsubscribes all three callbacks on unload.
3. The coordinator is push-only over `TP25State`; connection state comes from the
   connected/disconnected callbacks, with `None` meaning "never connected".
4. Entities are built statically from `range(1, NUM_PROBES + 1)` with 1-based unique IDs.
   The break from the old 0-based IDs was deliberate; no `async_migrate_entry` was added.
5. Sensor primitives are fixed to Celsius. HA converts temperature sensor states to the
   user's configured unit system; the TP25 display unit is a separate cosmetic select.
6. On connect the integration reads all four `0x24` profiles and `0x26` status. With an
   empty options store the hub is authoritative; once options are saved HA re-pushes its
   desired settings and reads them back to confirm.
7. It pins `thermopro-tp25-ble==0.3.0a1` while the map's remaining work lands. A stable
   release waits until every ticket on the map is complete.

`ProbeInfo` and `BatteryInfo` are gone: the consumer composes entity identity from
`address` and the probe index.
