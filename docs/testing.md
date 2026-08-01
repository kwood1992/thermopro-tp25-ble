# Testing

The strategy agreed in
[Settle the test strategy without hardware in CI](https://github.com/kwood1992/thermopro-tp25-ble/issues/4).

CI has no TP25 attached and never will. This document says what that buys us and, more
importantly, what it does not — so a green tick on `test.yml` is never mistaken for
"this works against hardware".

## Running

```bash
uv sync --extra test
uv run pytest
```

Hardware-marked tests are deselected by default (`addopts = ["-m", "not hardware"]`).

## Layout

| File | What it covers |
| --- | --- |
| `tests/fake_ble.py` | The stand-in for the radio: `FakeBleakClient` and `FakeRadio` |
| `tests/fixtures/frames.py` | Golden frames from the captures, each with provenance |
| `tests/fixtures/gatt-timeline.csv` | The full capture timeline, copied from `docs/protocol/` |
| `tests/test_decode.py` | Wire-format facts that are settled today |
| `tests/test_probe_config.py` | The `0x23` family and the universal frame layout (#5) |
| `tests/test_decode_contract.py` | Decode behaviour ticket #8 must deliver |
| `tests/test_lifecycle.py` | The connection lifecycle contract — acceptance criteria for #8 |

## How the BLE layer is faked

Tests patch `establish_connection` in `thermopro_tp25_ble.client` and hand back a
`FakeBleakClient`. This is what `bleak-retry-connector`'s own suite does to itself; no
shared test double exists anywhere in this ecosystem, and the reference library
`ld2410-ble` has no lifecycle tests to copy.

Cutting at that seam keeps the public constructor free of test-only parameters and
exercises the real connection path, including the `ble_device_callback` closure that
lets Home Assistant push fresh `BLEDevice`s in.

**The fake may know framing, never semantics.** It knows a write is bytes going to a
characteristic, and it knows every command draws one notification sharing its opcode
byte — the single rule the captures actually establish. It holds no device state and
decodes nothing. A fake that modelled the device would be a second implementation of a
format tickets #5 and #6 have not finished decoding, and it would be wrong in the same
direction as the library: the suite would go green while the hub misbehaved.

## What CI cannot cover

**Battery encoding.** Unknown, and no route to knowing it without a bench PSU to vary
the voltage. `decode_packet` used to return `data[-3]`, which the checksum analysis
shows is the temperature frame's *checksum byte* — it varies with the payload, which is
exactly why it looked like a plausible fluctuating reading. The library reports `None`,
and `test_battery_is_none_until_someone_decodes_it` pins that. That test fails the day
someone decodes battery for real, which is the right moment to be interrupted.

**Alarm coexistence.** Whether a probe can hold a target alarm and a pre-alarm at the
same time is a property of the firmware. Tracked by
[#9](https://github.com/kwood1992/thermopro-tp25-ble/issues/9).

**Radio behaviour.** Real timing, real disconnections, real interference, whether the
hub tolerates our handshake ordering. The fake answers instantly and never lies about
being connected.

**Whether our reading of the wire format is correct at all.** The golden fixtures are
regression detectors, not correctness proofs — see the header comment in
`tests/fixtures/frames.py`. There is no independent ground truth for what the hub was
displaying when the captures were taken.

With one exception, added by
[Decode the probe-configuration command family](https://github.com/kwood1992/thermopro-tp25-ble/issues/5):
the **target temperature** encoding is proved rather than assumed. The app wrote a
target our decoder reads as 33.0, and the hub raised its alarm on precisely the frame
that first read 33.0 — the device itself witnessing that the bytes mean what we say
they mean. `test_target_temperature_is_confirmed_by_the_hubs_own_alarm` pins it. That
argument extends to every BCD temperature in the protocol, since they share an encoding.

## Hardware tests

Genuine device checks carry `@pytest.mark.hardware` and never run in CI:

```bash
uv run pytest -m hardware
```

Expect these to bit-rot — code CI never executes always does. Keep them few, and treat
them as documentation that happens to be executable.
