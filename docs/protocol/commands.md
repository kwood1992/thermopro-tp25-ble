# The command families and the notification taxonomy

Decoded in
[Decode the device-level commands and notification types](https://github.com/kwood1992/thermopro-tp25-ble/issues/6)
from the two HCI captures, via [`gatt-timeline.csv`](gatt-timeline.csv). Framing and the
`0x23` probe-configuration family are documented separately in
[`probe-config.md`](probe-config.md) and are assumed here.

Everything on this page is enforced by `tests/test_commands.py`, which runs against
*every* matching frame in the timeline rather than a sample. The implementation is
`thermopro_tp25_ble/protocol.py`.

---

## How much evidence there actually is

**`capture2.pcapng` is a byte-identical prefix of `capture3.pcapng`** — the first 274
PDUs of capture3 are capture2, row for row, direction for direction, payload for
payload. They are not two independent observations; they are one recording, saved twice.

Every count on this page is therefore quoted from **capture3 only**: 41 writes and 435
notifications, of which 394 are the temperature stream. Claims that looked doubly
confirmed in earlier tickets rest on a single session with **one hub and one phone**.

### There is a second capture, and it is not ours

`SupraSummus/thermopro-bbq/packets-details.txt` is a raw btsnoop dump taken on
2025-03-22 from a Samsung phone to `d8:c5:e4:a7:c4:a6`, a two-probe **TP902**. Different
person, different phone, different hub, different model, ten months earlier. Fetched and
checked directly rather than taken on trust, it contains:

```
Frame 1032   01098a7a13b73ed68b67c2a0             identical to our opening frame
Frame 1036   410041                               identical to our identity read
Frame 1040   280409d3373b7a                       a clock, same shape as ours
Frame 1061   300f5c0c00ffff0150ffff0690ffffffff860140
```

Our decoder reads that temperature frame without modification, which is the strongest
check available on this page: same framing, same unit byte, same alarm byte, same
`ffff` sentinel, same `0140` tail — on hardware nobody here has touched. It is pinned in
`tests/test_commands.py::TestAgainstAnIndependentCapture`.

Two of this page's conclusions turn on that frame, in opposite directions: it is why the
opening frame needs no ticket, and why the battery does.

### And there is published prior art

This device family has been reverse-engineered before, and the frame format, checksum
and most of the opcode table are public. The useful sources:

| Source | What it is | Weight |
| --- | --- | --- |
| [petrkr/thermopro-tp902 `PROTOCOL.md`](https://github.com/petrkr/thermopro-tp902/blob/1deac03743e1fd4e4bbd36013be084317560cd36/PROTOCOL.md) | Opcode table from APK decompilation *and* observation | Highest — but a sibling model |
| [Marty's blog, parts 3–5](https://martys.blog/posts/thermopro) | The only source on the **TP25 itself** | High |
| [stahnma/therm-pro](https://github.com/stahnma/therm-pro/blob/1e72e8fa78fd0375ad7ac0114aab7f3389c22e81/docs/protocol.md) | TP25 ESP32 firmware, shipping | Working code |

They independently confirm what tickets #2, #5 and #6 derived from the captures:
`CMD LEN DATA[LEN] CHECKSUM`, checksum = sum mod 256, `1086fff1` write / `1086fff2`
notify, BCD temperatures, and — from Marty, on the TP25 specifically — that the
temperature frame carries **six** probe slots on a four-probe device.

Prior art is used here to *name* things and to *raise* questions, never to settle one
against our own captures. Where the two disagree, the captures win: petrkr's library
encodes the clock little-endian, which decodes our frames to the year 2051.

---

## The whole taxonomy, in one table

Ten opcodes. Eight are commands the phone writes to CMD in the captures, and **every
captured notification except `0x30` is the hub answering the write that preceded it** —
the counts match exactly, opcode for opcode, in both directions. There are no
server-initiated events on this device other than the temperature stream.

Two further opcodes, `0x24` and `0x26`, never appear in the captures — the app does not
send them — but were confirmed live against the hub (2026-11-28) and are the read-back
path the captures lacked. They are documented in "The read-back opcodes" below.

| Opcode | Write | Reply | Meaning |
| --- | --- | --- | --- |
| `0x01` | `01 09 8a7a13b73ed68b67c2` | `01 01 0a` | Opening frame. Opaque — see below |
| `0x41` | `41 00` | `41 02 26 11` | Reads two constant bytes out of the hub |
| `0x28` | `28 04 <clock>` | echoes the write verbatim | **Sets the hub's clock** |
| `0x20` | `20 01 <unit>` | `20 00` | Display unit, C or F |
| `0x21` | `21 01 <0c\|0f>` | `21 00` | Hub **buzzer** mute (see below) |
| `0x23` | `23 06 <probe> <mode> <A> <B>` | `23 02 <probe> <mode>` | Probe configuration |
| `0x24` | `24 01 <probe>` | `24 06 <probe> <mode> <A> <B>` | Read a probe's stored profile (live-only) |
| `0x26` | `26 00` | `26 05 <unit> <beeper> <battery> <b0> <b1>` | Get status (live-only) |
| `0x27` | `27 00` | `27 00` | Silences a *sounding* alarm |
| `0x30` | — never written | `30 0f …` every 1.5 s | The temperature stream |

Replies for `0x20`, `0x21` and `0x27` carry **no payload at all**: the frame is three
bytes, opcode + `00` + checksum. Everything after that in the 20-byte notification is
buffer residue, and for `0x20` the first residue byte is the *request's own checksum* —
which is exactly why `2000202d…` looks like it is echoing the `0c`/`2d` you sent. It is
not. See "the notification tail is residue" in [`probe-config.md`](probe-config.md).

---

## `0x30` — the temperature stream

394 frames in capture3, unsolicited, on a **1.5 s cadence** (383 of 393 inter-frame gaps
are exactly 1.50 s; none exceeds 1.75 s within a connection).

```
30 | 0f | 5c | UU | AA | P1 | P2 | P3 | P4 | ?? | ?? | CK | 01 40
 0    1    2    3    4   5-6  7-8 9-10 11-12 13-14 15-16  17   18-19
```

| Byte | Value | Meaning |
| --- | --- | --- |
| 2 | `5c` in all 394 frames | **Unexplained.** The battery candidate — see below |
| 3 | `0c` / `0f` | Display unit, the same enum `0x20` writes |
| 4 | `00` / `01` | **The hub's alarm is sounding** |
| 5–12 | BCD tenths, `ffff` = empty port | Probes 1–4, in port order |
| 13–16 | `ffff` in all 394 frames | Two further slots, never populated |
| 17 | checksum | `length + 2`, which on this frame is also `[-3]` |
| 18–19 | `01 40` in all 394 frames | Outside the frame. Not parsed |

### Probe slots are port slots

At t=2073.6 s the user moved the probe from port 1 to port 2. Slot 1 went to `ffff` and
slot 2 began reading 33.2 °C two frames later. The slot index *is* the port index, and it
matches `0x23`'s 1-based probe number, so probe *n* is slot *n* with no lookup.

`ffff` means **no probe in that port** — the same sentinel `0x23` writes for an unset
threshold. It is not a temperature of any kind, and 0.0 °C is a real reading that
encodes as `0000`.

### Byte 3 is the display unit — and the readings ignore it

The hub was switched to Fahrenheit at t=20.9 s and back to Celsius at t=31.5 s. Byte 3
tracks that exactly: `0f` for the 7 frames inside the window, `0c` either side.

The readings do **not**:

```
t=20.3  0c  28.7      <- Celsius
t=23.3  0f  28.7      <- display switched to Fahrenheit ... and the number did not move
t=26.3  0f  28.6
t=30.8  0f  28.4
t=33.8  0c  28.4      <- switched back; the drift is continuous across both boundaries
```

28.7 °C is 83.7 °F. Nothing resembling 83.7 is ever transmitted. **The temperature
stream is always Celsius**; byte 3 describes the hub's screen, not the wire.

This corrects [ticket #5](https://github.com/kwood1992/thermopro-tp25-ble/issues/5),
which recorded the encoding as "BCD tenths in the hub's display unit" — inferred from
frames that were all captured while the hub happened to be in Celsius. It is now
*proved* for the stream, and for `0x23` writes too: writing a target while the hub
displayed Fahrenheit changed neither the stored value nor the alarm behaviour (settled
live, 2026-11-28). The wire is Celsius in both directions.

A `0x23` write does have independent Celsius ground truth of its own, though: at
t=1919.7 s the user annotated "Set Ambient High 180c / Low 29c" and the frame carried
`1799` / `0299`. Celsius, on the nose — and the tenths are off by exactly one digit in
both bounds, which is a fact
[the ambient band ticket](https://github.com/kwood1992/thermopro-tp25-ble/issues/11)
should have: the *app* may be writing `entered − 0.1`, which would explain an alarm that
fires early without the hub doing anything wrong.

### Byte 4 is how an alarm reaches us

There is no alarm event notification. The hub raises byte 4 to `01` in the stream and
that is the only signal:

```
t=1970.6  00  30.5      probe cooling toward the configured bound
t=1972.1  01  30.2      <- alarm starts sounding
t=1976.7   W  270027    <- user hits silence in the app
t=1978.1  00  30.1      <- flag clears, 1.4 s later
```

Same pattern at t=2063.6 when probe 1 crossed its 33.0 °C target. Six frames out of 394
carry the flag.

Only `0x01` was ever observed, and both alarms were probe 1, so **whether byte 4 is a
boolean or a per-probe bitmask is unresolved**. Treating it as a boolean is safe: bit 0
set means *something* is sounding. Attributing the alarm to a probe means comparing
readings against the thresholds we wrote, which is HA's job anyway.

### Byte 2 and the battery

`0x5c` — 92 decimal — in every frame of every connection, unchanged across 35 minutes.
It is the only byte in the frame that is neither explained nor visibly constant *for a
reason*, and the evidence about it points both ways.

**Prior art says battery.** petrkr's TP902 spec lists `0x30`'s `data[0]` as battery, and
stahnma's TP25 spec says "byte 2 = battery percentage (0–100)". 92 is in range, and a
gauge that does not move in 35 minutes is what a battery does.

**The independent capture says constant.** The TP902 frame above reads `0x5c` at byte 2
as well. Two hubs, two models, two countries, ten months apart, both at *precisely* 92%.
A battery gauge does not do that. A constant does — and the third-party specs, which
overlap heavily in wording, may have copied one another rather than each observing a
device at a second charge level.

So it is not decoded. `TemperatureFrame.unknown_byte` exposes the raw value under a name
that promises nothing, `state.battery` stays `None`, and ticket #4's test pinning it
there stands.

Two live observations now weigh against "constant" (2026-11-28): the byte reads `0x5b`
(91) rather than the captured `0x5c` (92), so it has moved; and the `0x26` get-status
reply carries a battery byte that also reads `0x5b`. That corroborates the battery label
but does not prove it — the byte could still be some other slowly-drifting register.
[Settle whether the temperature frame's constant byte is the battery](https://github.com/kwood1992/thermopro-tp25-ble/issues/14)
stays open and is being tracked over time rather than settled by a single experiment:
the vendor app shows no exact percentage, and there is no bench supply or cell swap
available to force the byte to move.

---

## `0x28` — the clock, and the bug it exposes

The payload is a **32-bit big-endian second count with an epoch of 2020-01-01**, in
local civil time. Three writes, three connections:

| t (s) | Payload | Value | Wall clock at capture | Implied epoch |
| --- | --- | --- | --- | --- |
| 1.55 | `0b4c0a4c` | 189 532 748 | 2026-01-02 17:59:08 UTC | 2020-01-01 02:00:00 |
| 1689.14 | `0b4c10e3` | 189 534 435 | 2026-01-02 18:27:15 UTC | 2020-01-01 02:00:00 |
| 1835.59 | `0b4c1176` | 189 534 582 | 2026-01-02 18:29:42 UTC | 2020-01-01 02:00:00 |

Three independent connections agreeing on the same epoch to within 0.6 s is the proof;
the deltas between the counters (1687 s, 147 s) match the elapsed capture time
(1687.6 s, 146.4 s) to the same tolerance.

Prior art agrees on the epoch and was derived independently — petrkr documents `0x28` as
"time sync (epoch seconds since 2020-01-01)" with `EPOCH_2020 = 1577836800`, from APK
decompilation. It also gets the byte order wrong: that library encodes
`to_bytes(4, "little")`, which decodes our three payloads to 2051, 2022 and 2060. Big
endian, as here, puts all three on the right day. **Do not copy that line.**

The two-hour offset cannot be split from this capture alone: either the epoch is
2020-01-01 00:00 and the phone sent **local** time from a UTC+2 zone, or the epoch is
2020-01-01 02:00 UTC and it sent UTC. Local civil time is the reading a consumer device
with a screen would want, and is what `encode_clock` implements. Nothing in this library
depends on the answer.

**This makes `constants.py` wrong today.** `HANDSHAKE_COMMANDS` replays a frozen
`28040b43f60373`, which is the clock reading 2025-12-26 — every connection sets the hub's
clock to a fixed moment in the past. Not a temperature bug, so nothing visible fails, but
it is a blind replay that is now explained and should become `encode_clock(datetime.now())`
when [ticket #8](https://github.com/kwood1992/thermopro-tp25-ble/issues/8) rewrites the
lifecycle.

---

## `0x20` and `0x21`, and the `0c`/`0f` pair

```
20 01 0c   Celsius            21 01 0c   hub alarm enabled
20 01 0f   Fahrenheit         21 01 0f   hub alarm disabled
```

The same two byte values carry a different meaning in each command, and only these two
values were ever observed for either. Why a two-state setting is `0x0c`/`0x0f` rather
than `0`/`1` is unknown, and no third value exists anywhere in the captures to
triangulate from. **Accepted unknown**: it costs nothing, because these are the only two
values we ever need to write.

`0x21` mutes the **hub's buzzer**, not the app's push notifications — settled live
(2026-11-28). Writing `0x21 = 0x0f` (disable) left the `0x30` alarm flag rising when a
threshold was crossed, but the hub stayed silent; with `0x21 = 0x0c` (enable) it beeped.
The `0x26` status byte for the beeper tracks this exact value. So disabling it silences
the beeper while alarm detection continues — the Home Assistant entity is a *hub-alarm
mute*, not an alarm-off switch.

---

## `0x01` and `0x41` — the two frames we replay

`0x01` is the first thing written after notifications are enabled. Its 9-byte payload
`8a 7a 13 b7 3e d6 8b 67 c2` is **byte-identical across all three connections**, and the
hub always answers `01 01 0a`.

The question that mattered was whether replaying it is safe for anyone but the person
who captured it — if those bytes were a per-phone or per-install token, the library would
work beautifully for one user and fail for everyone else.

**It is safe.** The same twelve bytes are written by a stranger's phone, to a different
hub, of a different model, eight months earlier, in the independent capture above. A
value identical across two phones and two devices is not a per-phone token. Three further
projects ship it as a constant, and stahnma's ESP32 firmware hardcodes a *different*
captured constant (`01 09 70 32 e2 c1 79 9d b4 d1 c7 b1`, from Marty's TP25) and works —
so the hub accepts more than one value.

What it is not, from our own capture:

- **Not a link-layer credential.** There is no SMP traffic anywhere in the capture. The
  connection is never paired, bonded or encrypted.
- **Not the phone's address** (`a8:76:50:14:fa:8f`) or **the hub's** (`f5:cf:f9:dd:0d:c0`).
- **Not derived from anything else on the wire.** The byte string appears in exactly
  three places: the three writes.

petrkr's APK decompilation calls it an "auth handshake (randomized payload)" and
describes the app generating it from three random 32-bit values through six nibble lookup
tables. Obfuscation, not a secret — the device evidently inverts and accepts any
well-formed value. It is still **validated**: Marty reports that altering a payload byte,
checksum corrected, stops the stream from starting. So replay the captured constant
exactly; do not "clean it up".

`0x41` takes no payload and returns `26 11`. petrkr and Marty both read `0x41` as a
firmware-version read, which fits. The TP902 answers three bytes (`26 11 02`) where the
TP25 answers two, so the trailing byte is model-dependent and we do not know what any of
it means. Harmless: we send it because the app does, and ignore the answer.

The reply to `0x01` diverges the same way. The TP902 answers `0a 02`, and petrkr reads
that response as device type plus probe count — which on a two-probe device is a tempting
fit, and predicts `0a 04` here. **The TP25 answers a one-byte `0a` with no count at
all.** Recorded so that nobody re-derives the prediction later and trusts it; a test pins
both.

## Do not write to handle `0x000d`

Not a command family, but it belongs on this page, because it is a footgun with our
opcode's name on it.

The hub exposes a second vendor characteristic,
`8ec90003-f315-4f60-9fb8-838830daea50` at handle `0x000d`, inside service `0xfe59`. The
Bluetooth SIG assigns `0xfe59` to **Nordic Semiconductor**, and Nordic's own iOS and
Android DFU libraries identify `8ec90003` as **Buttonless DFU without bond sharing**. The
opcode that characteristic takes to reboot the device into its bootloader is
`OP_CODE_ENTER_BOOTLOADER = 0x01`.

Our opening frame also begins `0x01`. This connection is never bonded, and Nordic's own
source comments note that without bonding "anyone could connect to the device and switch
it to bootloader mode". A single write addressed to `0x000d` instead of `0x0011` would
take the hub out of being a thermometer.

The captures never touch it: all 41 writes go to `0x0011` and one CCCD write to `0x0014`.
**Resolve characteristics by the `1086fff1`/`1086fff2` UUIDs, never by handle number.**
`constants.py` already does; ticket #8 must keep it that way.

## The read-back opcodes `0x24` and `0x26`

petrkr's TP902 table lists opcodes absent from our captures entirely: `0x24` read alarm
for a channel, `0x26` get status, `0x02` backlight, `0x25` temperature snapshot, `0xe0`
ack/trigger. No capture shows any of them, because the TP25's app never sends them.

`0x24` and `0x26` were tested live (2026-11-28) and **both work**, which settles
[Probe the read-back opcodes the TP25 app never sends](https://github.com/kwood1992/thermopro-tp25-ble/issues/13)
and unblocks the config-retention question
[Find out whether the device retains config or the app re-pushes it](https://github.com/kwood1992/thermopro-tp25-ble/issues/7):
there is a read-back path after all.

### `0x24` — read a probe's stored profile

Request `24 01 <probe>` (probe is 1-based). The reply is the full profile in the **same
six-byte layout as a `0x23` write**:

```
24 | 06 | probe | mode | slotA | slotB | CK
```

`decode_read_alarm` decodes it through the shared `0x23` profile reader. It is a live
read of *stored* configuration, not an echo: it returns values the app wrote (probe 2
read back `MEAT 95.0 / 0.0`, the user's own setting), and a write/read/restore round-trip
on a spare probe showed the reply tracking the write. This is how Home Assistant can
reconcile instead of blindly pushing.

### `0x26` — get status

Request `26 00`. The reply is five payload bytes:

```
26 | 05 | unit | beeper | battery | b0 | b1 | CK
```

| Byte | Meaning |
| --- | --- |
| unit | Display unit, the same `0c`/`0f` pair `0x20` writes |
| beeper | Hub-buzzer mute, the same `0c`/`0f` pair `0x21` writes (`0x0c` = enabled) |
| battery | `0x5b` (91) — agrees with the temperature stream's byte 2 (see above) |
| b0, b1 | Not explained. Kept raw as `StatusInfo.unknown` |

The remaining `0x02`, `0x25` and `0xe0` have not been tested.

---

## The connection sequence

Identical across all three connections in capture3:

```
1.  write CCCD 0x0014 = 0100        enable notifications on DATA
2.  01 09 8a7a13b73ed68b67c2        -> 01 01 0a
3.  41 00                           -> 41 02 2611
4.  28 04 <clock now>               -> echoed verbatim
5.  20 01 0c                        -> 20 00          (the app forces Celsius)
6.  23 06 … x4                      -> 23 02 …        (all four probes re-pushed)
7.  30 0f …                          the stream, every 1.5 s
```

Notifications are enabled **before** the handshake, which they must be — steps 2–6 are
each answered by a notification, and enabling later would lose the answers.

Step 6 is the app re-pushing every probe profile on every connect, which is direct
evidence for
[the config-retention ticket](https://github.com/kwood1992/thermopro-tp25-ble/issues/7).
The captures alone could not settle whether the hub remembers — they never read it back —
but the question is now answered live: the hub *does* retain config across a disconnect,
and `0x24` reads it back (see "The read-back opcodes" above). So the app's re-push is
belt-and-suspenders, not necessity.

Our capture cannot tell whether steps 2–4 are *required*: the first temperature frame
arrives 1.42 s, 1.55 s and 2.11 s after the CCCD write, against a 1.5 s cadence, which
fits both "the stream free-runs once notifications are on" and "it starts after the
handshake".

Prior art settles it. Without the handshake the device "stays idle, does not refresh
temperatures, and automatically disconnects after 15–20 seconds"; with it, the stream
runs indefinitely with no polling. Steps 2 and 5–6 are ours to keep. Step 4, the clock,
is optional — two shipping implementations never send it — but sending a *correct* one
costs nothing, which is more than can be said for the frozen one we send today.

---

## Open questions

Two remain:

| Question | Why it matters | Ticket |
| --- | --- | --- |
| Is byte 2 the battery or a constant? | The byte moved 92 → 91 and `0x26` agrees it is 91 | [Settle whether the temperature frame's constant byte is the battery](https://github.com/kwood1992/thermopro-tp25-ble/issues/14) |
| At what temperature does an ambient band actually alarm? | The one captured low-bound alarm fired 0.3° early | [Characterise the ambient band alarm against its written bounds](https://github.com/kwood1992/thermopro-tp25-ble/issues/11) |

Deliberately **not** ticketed:

- **Whether the opening frame is replayable.** Answered: it is. See above.
- `0x41`'s `26 11`, and `0x01`'s reply payload `0a`. Model-dependent, and nothing we want
  depends on either.
- Why the two-state settings are `0x0c`/`0x0f`. These are the only two values we ever
  need to write.
- Temperature slots 5 and 6, `ffff` in every frame on a four-port hub — and Marty found
  the same six slots on a TP25. Worth one note: in the TP902 capture the populated slots
  are 2 and 4 on a **two**-probe device, which does not fit "slot *n* is port *n*". Our
  own port-swap evidence is direct and physical, so it governs the TP25; do not
  generalise the slot map to other models.
- The `01 40` tail, outside the frame on every temperature notification. Marty calls it a
  constant suffix, petrkr calls post-checksum bytes padding, and the length byte says it
  is not ours to read.
