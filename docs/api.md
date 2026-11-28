# Public API surface

The agreed contract for `thermopro_tp25_ble`, settled in
[Settle the library's public API surface](https://github.com/kwood1992/thermopro-tp25-ble/issues/3).

**This is the implemented contract.** The lifecycle rewrite landed in
[Rewrite the connection lifecycle to the HA contract](https://github.com/kwood1992/thermopro-tp25-ble/issues/8),
on the `client/ha-contract` branch.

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
current = hub.state.probes[0].config
await hub.set_probe_config(1, replace(current, target=63.0))
```

This keeps the question of *what the current config actually is* visible at the call
site rather than buried inside a merge. The device retains its config and `0x24` reads
it back, so a trustworthy current config is obtainable
[Find out whether the device retains config or the app re-pushes it](https://github.com/kwood1992/thermopro-tp25-ble/issues/7)
— the library just does not read it as part of the streaming path yet.

Per-field convenience setters (`set_probe_target(...)`) remain a purely additive
change once that ticket settles.

### `ProbeState`

```python
@dataclass(frozen=True)
class ProbeState:
    index: int                   # 1..4
    temperature: float | None    # always Celsius -- see Temperature units
    config: ProbeConfig | None   # None while unknown
```

Probes are **1-based**, matching the wire format (`2306` **`01`**`...`) and the hub's own
"Probe 1" labelling. The library converts to and from list positions internally;
`state.probes[i].index == i + 1`.

`config` is `None` until the library has a config it can vouch for.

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

`unit` and `alarm_enabled` are on the state, not just settable, because a user can
change both with the buttons on the hub. Consumers must be able to follow the device
rather than fight it.

`alarm_ringing` comes from the `0x30` stream and means *something is sounding*. It is
`None` before the first frame and otherwise follows the stream's alarm bit. The hub has
no alarm event and the bit is not attributed to a probe; you cannot infer which probe
crossed a threshold from it. Silencing the alarm clears the bit about one stream
interval later.

`battery` is the hub's battery level, 0–100, read from the temperature stream's first
byte (`battery_percent`). Corroborated by the `0x26` status byte and by the value moving
between captures, but not yet confirmed by a controlled discharge — see ticket #14.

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
including reconnects. It exists because the library is **stateless about device
configuration**: it does not remember settings and does not replay them.

That is the hook for re-pushing anything the consumer considers its own source of
truth — starting with the display unit, and later probe configs:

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
```

Every command **awaits its echo**. Writes go out as write-without-response, so the echo
notification is the only acknowledgement the device offers — and it is reliable: the
capture analysis in
[Extract an annotated GATT timeline from the captures](https://github.com/kwood1992/thermopro-tp25-ble/issues/2)
found every command drawing exactly one echo sharing its opcode byte.

A command that draws no echo within the timeout raises `TP25CommandError`. Without
this, a dropped write is indistinguishable from a successful one — which matters most
on reconnect, where a silently failed re-push would leave the hub misconfigured with
nothing to show for it.

Payload encoding for `set_probe_config` is decoded and implemented in
`thermopro_tp25_ble/protocol.py` — see
[`docs/protocol/probe-config.md`](protocol/probe-config.md). Two caveats land on this
contract:

* **`pre_alarm` cannot be encoded.** The frame has exactly two threshold slots and
  `AMBIENT` spends both; `MEAT`'s spare slot is stored but inert (confirmed live in
  [ticket #9](https://github.com/kwood1992/thermopro-tp25-ble/issues/9)), so
  `encode_probe_config` raises `NotImplementedError` rather than writing a frame that
  quietly ignores it. A pre-alarm needs the two-stage scheme or `AMBIENT`'s band.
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

Consequently the handshake must not hard-code a unit. The current
`HANDSHAKE_COMMANDS` entry `20010c2d` (force Celsius) would stomp the user's setting on
every reconnect and has to go.

Consumers report readings in Celsius — in Home Assistant, `native_unit_of_measurement`
is `UnitOfTemperature.CELSIUS`, fixed, and HA's own unit system handles display
conversion. It does **not** need to be a property tracking `state.unit`, which is what
this document previously said. The hub's display unit becomes a `select` entity in its
own right rather than a modifier on every temperature.

---

## Consumer checklist

What `thermopro-tp25-hacs` must change against this contract:

1. `connection.remove_callback(coordinator.unsub)` → `coordinator.unsub()`. This raises
   `AttributeError` on unload today.
2. Construct from a device: `bluetooth.async_ble_device_from_address(hass, address,
   connectable=True)`, with `close_stale_connections_by_address()` at setup. The bare
   `bluetooth.async_get_scanner(hass)` call goes.
3. `connect()` / `disconnect()` → `initialise()` / `stop()`.
4. Add `bluetooth.async_register_callback` pushing `set_ble_device()`.
5. Coordinator becomes a push-only `DataUpdateCoordinator[TP25State]`. `_async_update_data`
   and the `dict` payload are deleted — they are the source of the current bug where
   `probes` holds `ProbeInfo` objects from polling and `ProbeReading` objects from push.
   `connected` becomes a coordinator attribute driven by the callbacks; the connected
   callback re-pushes the display unit.
6. `sensor.py` builds entities from `range(1, NUM_PROBES + 1)` rather than from
   coordinator data; `available` reads `coordinator.connected`;
   `native_unit_of_measurement` tracks `state.unit`.
7. **Breaking:** unique_ids move from `{address}_probe_0..3` to `{address}_probe_1..4`,
   orphaning existing entities. Needs `async_migrate_entry` or a deliberate pre-1.0
   break.
8. Bump the pin; both repos ship a coordinated `0.2.0`.

The library gains a `bleak-retry-connector` dependency to satisfy the connection rules.

`ProbeInfo` and `BatteryInfo` are **removed**. They held a back-reference to the hub and
served only as entity identity, which the consumer now composes itself from `address`
and the probe index.
