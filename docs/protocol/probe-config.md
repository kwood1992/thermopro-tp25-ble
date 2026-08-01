# The `0x23` probe-configuration family

Decoded in
[Decode the probe-configuration command family](https://github.com/kwood1992/thermopro-tp25-ble/issues/5)
from the two HCI captures, via [`gatt-timeline.csv`](gatt-timeline.csv).

Everything on this page is enforced by `tests/test_probe_config.py`, which runs against
*every* matching frame in the timeline rather than a sample. The implementation is
`thermopro_tp25_ble/protocol.py`.

---

## Framing, first

Not specific to `0x23`, but nothing below parses without it. **Every** frame the hub
and the app exchange, in both directions, has the same shape:

```
opcode | length | payload (length bytes) | checksum
```

`checksum` is the sum of all preceding bytes modulo 256. Verified against all 59 writes
and all 639 notifications in the captures — every opcode, both captures, no exceptions.

`docs/testing.md` records this as *two* rules — "commands checksum their last byte",
"temperature frames checksum at `[-3]`". They are one rule seen from two ends. A `0x30`
temperature frame declares `length = 0x0f`, which puts its checksum at index 17 of a
20-byte notification, which is `[-3]`. **Byte 1, not the length of the buffer, says
where the message ends.**

### Notifications are padded with residue, and the residue is not data

Commands are exactly their frame. Notifications are always 20 bytes, and the bytes past
the frame are **stale memory** — the hub answers a command out of the same buffer it
received the command into, overwriting only the head.

That is not a guess. A `0x23` write is 9 bytes and its answer is 5, and the four bytes
in between are byte-for-byte the request that was just sent:

```
write     23 06 01 0a | 09 50 00 00 | 8d
answer    23 02 01 0a | 30                 <- 5-byte frame, its own checksum
          .. .. .. .. | 50 00 00 8d |      <- bytes 5..8 of the write, untouched
                                    | 00 00 19 00 20 48 00 00 20 02 00
                                                                    ^ older traffic still
```

The same rule explains every other opcode. A 3-byte write (`410041`) leaves the buffer's
bytes 3..19 intact, so its answer shows a `91 7d` at offsets 6–7 that a 7-byte write
(`28040b4c0a4cd9`) partly overwrites. Frame length predicts exactly which bytes survive.

So the `0000190020480000200200` tail that `decode_packet`'s docstring calls
"Junk (discard)??" **is** junk, and the answer to that question is: never parse it. It
drifts over time (`...19...` → `...1a...`) purely because it is a stale copy of
device-internal state that nothing in the protocol promises to keep.

---

## The write

```
23 | 06 | probe | mode | slot A (2 bytes) | slot B (2 bytes) | checksum
```

| Byte | Meaning |
| --- | --- |
| 0 | `0x23` — probe configuration |
| 1 | `0x06` — payload length, always, for this command |
| 2 | Probe, **1-based** (`0x01`–`0x04`) |
| 3 | Mode (below) |
| 4–5 | Threshold slot A, BCD tenths of a degree |
| 6–7 | Threshold slot B, BCD tenths of a degree |
| 8 | Checksum |

### The mode byte

| Value | Name | Meaning |
| --- | --- | --- |
| `0x00` | `NONE` | No profile. Both slots are `ffff`. |
| `0x0a` | `MEAT` | Alarm at a target temperature. |
| `0x82` | `AMBIENT` | Alarm outside a high/low band. |

**This is not a preset id.** Probe 1 was set to two different app presets — "Pulled Pork
95c" and "Beef Medium 66c" — and both wrote `0x0a`. The byte names the *kind* of
profile, which is why the library can offer a target temperature without decoding
ThermoPro's preset catalogue (ruled out of scope on the map).

### The threshold slots

Both slots are two-byte **packed BCD in tenths of a degree**, in whatever unit the hub
is currently displaying — the same encoding the `0x30` temperature stream uses. `ffff`
is the "unset" sentinel, exactly as it is for an empty probe port.

| Mode | Slot A | Slot B |
| --- | --- | --- |
| `NONE` | `ffff` | `ffff` |
| `MEAT` | Target temperature | `0000` in every captured frame |
| `AMBIENT` | High bound | Low bound |

Every captured frame:

| Frame | Probe | Mode | Slot A | Slot B | App action |
| --- | --- | --- | --- | --- | --- |
| `2306010a095000008d` | 1 | `MEAT` | 95.0 | 0.0 | "Pulled Pork 95c" |
| `2306010a065500008f` | 1 | `MEAT` | 65.5 | 0.0 | "Beef Medium 66c" |
| `2306010a0330000067` | 1 | `MEAT` | 33.0 | 0.0 | bench alarm test |
| `2306020a095000008e` | 2 | `MEAT` | 95.0 | 0.0 | "Pulled Pork 95c" |
| `2306020a0330000068` | 2 | `MEAT` | 33.0 | 0.0 | bench alarm test |
| `2306020a074000007c` | 2 | `MEAT` | 74.0 | 0.0 | handshake, from `constants.py` |
| `2306018218990588ea` | 1 | `AMBIENT` | 189.9 | 58.8 | handshake default |
| `2306028218990588eb` | 2 | `AMBIENT` | 189.9 | 58.8 | handshake default |
| `2306018217990299f7` | 1 | `AMBIENT` | 179.9 | 29.9 | "Set Ambient High 180c / Low 29c" |
| `23060N00ffffffff..` | N | `NONE` | — | — | "No Profile" |

"Beef Medium 66c" decoding to 65.5 is not an error: 65.5 °C is 150 °F exactly, and 95.0
°C is 203 °F — the app is converting US presets, and the user's note rounded.

---

## Ground truth: the hub confirms the target encoding

`tests/fixtures/frames.py` warns that the golden fixtures are regression detectors, not
correctness proofs, because there is no independent ground truth for the wire format.
**For the target field there now is.** The device is the witness.

In capture3 the app writes `2306010a0330000067` — 33.0 by this decoding — at t=2011.5.
Probe 1 then warms:

| t (s) | Probe 1 | Alarm flag |
| --- | --- | --- |
| 2059.1 | 29.8 | 0 |
| 2062.1 | 31.1 | 0 |
| **2063.6** | **33.0** | **1** |
| 2065.1 | 34.0 | 1 |
| 2066.6 | 34.0 | 0 |

The hub raises its alarm on precisely the frame that first reads 33.0, having stayed
quiet at 31.1. No other reading of `03 30 00 00` puts the alarm there. So: BCD, tenths,
display unit, and the `MEAT` alarm fires at **≥ target**.

(The alarm flag is byte 4 of the `0x30` frame. Naming it properly belongs to
[Decode the device-level commands and notification types](https://github.com/kwood1992/thermopro-tp25-ble/issues/6);
it is used here only as a witness.)

---

## The acknowledgement

Every `0x23` write draws exactly one notification carrying a 5-byte frame:

```
23 | 02 | probe | mode | checksum
```

**It carries the probe and the mode, and nothing else.** The thresholds are not read
back. Two writes that differ only in target produce byte-identical acknowledgements:

```
2306010a095000008d  (95.0)   ->  23 02 01 0a 30  ...
2306010a065500008f  (65.5)   ->  23 02 01 0a 30  ...
```

So the acknowledgement proves the hub *parsed* the frame; it cannot confirm what the
hub *stored*. That matters for
[Find out whether the device retains config or the app re-pushes it](https://github.com/kwood1992/thermopro-tp25-ble/issues/7):
verifying a write needs a route other than its own answer.

---

## Encoding a new command

```python
from thermopro_tp25_ble.protocol import ProbeConfig, ProbeMode, encode_probe_config

encode_probe_config(1, ProbeConfig(ProbeMode.MEAT, target=63.0))
# b'#\x06\x01\n\x060\x00\x00j'   -> 2306010a063000006a
```

---

## What this does not settle

**The pre-alarm has no slot.** The frame carries exactly two thresholds and both are
spoken for in `AMBIENT` mode. `ProbeConfig.pre_alarm` therefore cannot be encoded, and
`encode_probe_config` raises rather than dropping it silently — a config the caller
asked for that the hub never receives is the worst possible failure for the headline
feature. The only spare capacity in the frame is `MEAT`'s slot B, which is `0000` in
every capture. Whether the hub treats a non-zero value there as a low bound (and so as a
pre-alarm) is a one-write hardware experiment, and it is the crux of
[Find out whether a probe can hold a target alarm and a pre-alarm at once](https://github.com/kwood1992/thermopro-tp25-ble/issues/9).

**The `AMBIENT` low bound is off by 0.3.** The app wrote a 29.9 low bound and the hub
alarmed while falling through 30.2 — then went quiet again at 30.1 and settled at 30.0
without ever reaching 29.9. The slot is unambiguously BCD tenths like every other
temperature in the protocol, but the comparison the hub applies to it is not simply
"≤ low". One observation is not enough to characterise it, and `AMBIENT` is not on the
path to the headline feature, so this is recorded rather than resolved.

**Whether the mode byte has structure.** `0x00`, `0x0a` and `0x82` are the only values
observed. Bit 7 distinguishing ambient from meat is a plausible reading with a sample
size of three; treat the values as an enumeration, not a bitfield.
