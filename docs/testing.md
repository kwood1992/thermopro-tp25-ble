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
| `tests/test_decode_contract.py` | Decoder contract for the settled wire format |
| `tests/test_commands.py` | Device-level commands, captured frames and an independent hub capture |
| `tests/test_lifecycle.py` | The shipped connection lifecycle contract (#8) |
| `tests/test_readback.py` | Decoding the live-only `0x24`/`0x26` replies |
| `tests/test_readback_api.py` | Client read-back, caching and published state |
| `tests/test_alarm_api.py` | The `0x30` alarm flag and the `0x27` silence command |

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

**Battery confirmation.** The first byte of `0x30` is the **corroborated** 0–100 battery
level: it agrees with the `0x26` status byte, moved 92 → 91 between captures, and a
second independent hub reports the same value. It is not a controlled-discharge proof;
[#19](https://github.com/kwood1992/thermopro-tp25-ble/issues/19) tracks that bench test.
`decode_packet` used to return `data[-3]`, which the checksum analysis shows is the
temperature frame's *checksum byte* — it varies with the payload, which is exactly why
it looked like a plausible fluctuating reading.

**Pre-alarm coexistence.** Settled by
[#9](https://github.com/kwood1992/thermopro-tp25-ble/issues/9): a `MEAT` profile's spare
slot is stored but inert, so a target and a pre-alarm cannot coexist in one profile.
`ProbeConfig.pre_alarm` raises rather than writing a frame that silently drops it. The
replacement scheme is deferred to a probe-3 hardware test tracked in HACS #53.

**Radio behaviour.** Real timing, real disconnections, real interference, whether the
hub tolerates our handshake ordering. The fake answers instantly and never lies about
being connected.

**Whether our reading of the wire format is correct at all.** The golden fixtures are
regression detectors, not correctness proofs — see the header comment in
`tests/fixtures/frames.py`. A second, independent capture of another hub was checked
directly and decodes with the same rules, which retires the per-phone-token risk but is
still not a controlled experiment.

The **target temperature** encoding has device ground truth, added by
[Decode the probe-configuration command family](https://github.com/kwood1992/thermopro-tp25-ble/issues/5):
the app wrote a target our decoder reads as 33.0, and the hub raised its alarm on
precisely the frame that first read 33.0. That argument extends to every BCD temperature
in the protocol, since they share an encoding.

## Hardware tests

There are currently no `@pytest.mark.hardware` tests in the repository; the marker is
reserved for genuine device checks and is deselected in CI. Live `0x24`/`0x26` probing,
the ambient-band experiment and the controlled battery discharge are tracked on the
[map](https://github.com/kwood1992/thermopro-tp25-ble/issues/1) and recorded there when
performed. If executable hardware tests are added, keep them few and expect them to
bit-rot — code CI never executes always does.
