#!/usr/bin/env python3
"""PROTOTYPE -- throwaway. Do not import this from the library.

# The question

Ticket #13: **do the read-back opcodes `0x24` and `0x26` work on the TP25, and what do
they return?**

The captures contain no ATT Read Request against any vendor characteristic, ever, and a
`0x23` acknowledgement carries the probe and mode only -- so nothing observed so far can
read configuration back out of the hub. That absence is the wall ticket #7
(source-of-truth policy) is up against. petrkr's TP902 spec, from APK decompilation,
documents two opcodes this hub's own app never sends:

    0x24  read alarm for channel
    0x26  get status  ->  data[0] units, data[1] beeper, data[2] battery

Neither appears in our captures, so their existence on *this* model is unverified.

# Why the script does more than fire two frames

A reply to `0x24` is uninterpretable unless we already know what the probe holds. So the
run has two phases:

    Phase A (read-only)  fire 0x26 and 0x24 for each probe against whatever the hub
                         currently holds, and record the replies.
    Phase B (mutating)   write a deliberately distinctive profile to one probe, then
                         re-fire 0x24 against it. If the reply moves, and moves *to the
                         value we wrote*, the read-back is real. If it is byte-identical
                         to phase A, it is not a read of stored configuration.

Phase B is the decisive half and it is opt-in, because the hub has no read-back path to
restore the previous profile from -- that is the very thing being tested.

# Structure

Section 1 is pure frame logic and a pure classifier, no I/O -- the part worth lifting
into `protocol.py` if the answer is yes. Section 2 is the throwaway BLE/TUI shell.
They are in one file on purpose: this runs on a Raspberry Pi that does not have the
repo checked out, and one file is one `scp`.

# Running it

    pip install bleak
    python3 probe_readback_opcodes.py --address F5:CF:F9:DD:0D:C0

Omit --address to scan. Every notification is appended to a .jsonl transcript in the
working directory; that transcript is the artifact, not the terminal output.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime

# --------------------------------------------------------------------------------------
# Section 1 -- pure frame logic. No I/O. Mirrors thermopro_tp25_ble/protocol.py.
# --------------------------------------------------------------------------------------

CMD_CHAR_UUID = "1086fff1-3343-4817-8bb2-b32206336ce8"
DATA_CHAR_UUID = "1086fff2-3343-4817-8bb2-b32206336ce8"

# NEVER write to 8ec90003-f315-4f60-9fb8-838830daea50 (Nordic buttonless DFU, service
# 0xfe59, handle 0x000d on this hub). Its enter-bootloader opcode is 0x01 -- the same
# first byte as our opening frame. Everything here resolves by UUID for that reason.
NORDIC_DFU_CHAR_UUID = "8ec90003-f315-4f60-9fb8-838830daea50"

# Naive: local civil time, matching protocol.CLOCK_EPOCH exactly. Do not "fix" the
# missing tzinfo -- the library's encode_clock rejects an aware datetime outright.
CLOCK_EPOCH = datetime(2020, 1, 1)

OPCODE_NAMES = {
    0x01: "opening",
    0x02: "backlight?",
    0x20: "display unit",
    0x21: "hub alarm enable",
    0x23: "probe config",
    0x24: "read alarm?",
    0x25: "temp snapshot?",
    0x26: "get status?",
    0x27: "silence alarm",
    0x28: "clock",
    0x30: "TEMPERATURE STREAM",
    0x41: "identity",
    0xE0: "ack/trigger?",
}


def checksum(data: bytes) -> int:
    """The trailing checksum byte: the sum of every preceding byte, modulo 256."""
    return sum(data) % 256


def encode_frame(opcode: int, payload: bytes = b"") -> bytes:
    """opcode | length | payload | checksum -- universal across all 59 captured writes."""
    body = bytes([opcode, len(payload)]) + payload
    return body + bytes([checksum(body)])


def frame_is_wellformed(raw: bytes) -> bool:
    """True if `raw` opens with a length-consistent, checksum-valid frame."""
    if len(raw) < 3:
        return False
    end = 2 + raw[1]
    if end >= len(raw):
        return False
    return raw[end] == checksum(raw[:end])


def frame_body(raw: bytes) -> tuple[int, bytes]:
    """Return `(opcode, payload)`, ignoring everything past the checksum as residue.

    The hub answers out of the buffer it received into, so a reply's tail is the
    request's own bytes over older traffic. Reading past the checksum reads ghosts.
    """
    return raw[0], bytes(raw[2 : 2 + raw[1]])


def encode_bcd_tenths(value: float | None) -> bytes:
    """Two bytes of BCD tenths, always Celsius on the wire. None -> the ffff sentinel."""
    if value is None:
        return b"\xff\xff"
    tenths = round(value * 10)
    return bytes.fromhex(f"{tenths:04d}")


def decode_bcd_tenths(pair: bytes) -> float | None:
    if pair == b"\xff\xff":
        return None
    try:
        return int(pair.hex()) / 10
    except ValueError:
        return None


def encode_opening() -> bytes:
    """Replayed verbatim. Validated by the hub but not a per-phone token: a stranger's
    phone wrote these same bytes to a different hub of a different model."""
    return bytes.fromhex("01098a7a13b73ed68b67c2a0")


def encode_read_identity() -> bytes:
    return encode_frame(0x41)


def encode_clock(when: datetime) -> bytes:
    """32-bit BIG-endian second count, epoch 2020-01-01, naive local civil time.

    petrkr's library encodes this little-endian, which decodes our captured frames to
    the year 2051. Do not copy it.
    """
    if when.tzinfo is not None:
        raise ValueError("the hub's clock is naive local civil time, not an instant")
    return encode_frame(0x28, round((when - CLOCK_EPOCH).total_seconds()).to_bytes(4, "big"))


def encode_probe_config_meat(probe: int, target_c: float) -> bytes:
    """23 | 06 | probe | 0a | target | 0000 | ck -- probe is 1-based."""
    payload = bytes([probe, 0x0A]) + encode_bcd_tenths(target_c) + b"\x00\x00"
    return encode_frame(0x23, payload)


# --- the frames under test ------------------------------------------------------------

def encode_get_status() -> bytes:
    """0x26, no payload. petrkr: data[0] units, data[1] beeper, data[2] battery."""
    return encode_frame(0x26)


def encode_read_alarm(probe: int) -> bytes:
    """0x24 with a channel byte. Probe numbering is assumed 1-based, as 0x23's is."""
    return encode_frame(0x24, bytes([probe]))


def encode_temp_snapshot() -> bytes:
    """0x25, another opcode the TP25's app never sends. Not a config read-back."""
    return encode_frame(0x25)


def encode_silence_alarm() -> bytes:
    """0x27 -- the liveness control.

    A silent 0x24 only means "unsupported" if the hub is still answering *something*.
    0x27 is the ideal control: it is a captured, known-good opcode that always replies
    `27 00`, takes no payload, and does nothing at all unless an alarm is sounding.
    """
    return encode_frame(0x27)


# --- the classifier -------------------------------------------------------------------

@dataclass(frozen=True)
class Verdict:
    """What a single probe attempt established."""

    opcode: int
    sent: bytes
    replies: tuple[bytes, ...]
    stream_frames: int
    disconnected: bool

    @property
    def matching_replies(self) -> tuple[bytes, ...]:
        return tuple(r for r in self.replies if r and r[0] == self.opcode)

    @property
    def outcome(self) -> str:
        if self.disconnected:
            return "DISCONNECTED -- the hub dropped the link on this write"
        if not self.replies:
            return "SILENT -- no non-stream notification; opcode likely unsupported"
        if not self.matching_replies:
            return "FOREIGN REPLY -- something answered, but not with this opcode"
        reply = self.matching_replies[0]
        if not frame_is_wellformed(reply):
            return "MALFORMED -- reply is not a valid frame"
        _, payload = frame_body(reply)
        if len(payload) == 0:
            return "BARE ACK -- valid reply, empty payload, carries no data back"
        if reply[: len(self.sent)] == self.sent:
            return f"ECHO -- reply repeats the request ({len(payload)}B payload)"
        return f"DATA -- {len(payload)}B payload: {payload.hex()}"

    @property
    def carries_data(self) -> bool:
        return self.outcome.startswith("DATA")


def describe(raw: bytes) -> str:
    """One line for a notification: opcode, name, decoded payload, residue marked."""
    if not raw:
        return "<empty>"
    name = OPCODE_NAMES.get(raw[0], "unknown")
    if not frame_is_wellformed(raw):
        return f"0x{raw[0]:02x} {name:<20} MALFORMED  {raw.hex()}"
    opcode, payload = frame_body(raw)
    residue = raw[2 + raw[1] + 1 :]
    line = f"0x{opcode:02x} {name:<20} payload={payload.hex() or '-'}"
    if opcode == 0x30 and len(payload) >= 13:
        temps = [decode_bcd_tenths(payload[i : i + 2]) for i in range(3, 11, 2)]
        shown = ", ".join("--" if t is None else f"{t:.1f}" for t in temps)
        line += f"  [{payload[0]:02x}] unit={payload[1]:02x} alarm={payload[2]:02x} ({shown})"
    if residue:
        line += f"  ~residue={residue.hex()}"
    return line


# --------------------------------------------------------------------------------------
# Section 2 -- throwaway BLE + TUI shell. Nothing below is worth keeping.
# --------------------------------------------------------------------------------------

BOLD, DIM, RESET, RED, GREEN = "\x1b[1m", "\x1b[2m", "\x1b[0m", "\x1b[31m", "\x1b[32m"


@dataclass
class Session:
    transcript_path: str
    notifications: list[tuple[float, bytes]] = field(default_factory=list)
    verdicts: list[Verdict] = field(default_factory=list)
    connected: bool = False
    disconnect_seen: bool = False
    phase_b_probe: int | None = None
    phase_b_target: float | None = None
    note: str = ""

    def record(self, kind: str, **fields) -> None:
        with open(self.transcript_path, "a") as fh:
            fh.write(json.dumps({"t": time.time(), "kind": kind, **fields}) + "\n")


async def fire(client, session: Session, frame: bytes, label: str, wait: float = 3.0) -> Verdict:
    """Write one frame and collect everything that arrives in the next `wait` seconds."""
    mark = len(session.notifications)
    session.record("write", label=label, frame=frame.hex())
    session.disconnect_seen = False
    try:
        # ATT Write Request, with response -- 59/59 captured writes are ATT opcode 0x12.
        await client.write_gatt_char(CMD_CHAR_UUID, frame, response=True)
    except Exception as exc:  # a rejected write is itself a result
        session.record("write_error", label=label, error=repr(exc))
        session.note = f"{RED}write failed: {exc}{RESET}"
    await asyncio.sleep(wait)
    fresh = [raw for _, raw in session.notifications[mark:]]
    verdict = Verdict(
        opcode=frame[0],
        sent=frame,
        replies=tuple(r for r in fresh if r and r[0] != 0x30),
        stream_frames=sum(1 for r in fresh if r and r[0] == 0x30),
        disconnected=session.disconnect_seen or not client.is_connected,
    )
    session.verdicts.append(verdict)
    session.record("verdict", label=label, outcome=verdict.outcome,
                   replies=[r.hex() for r in verdict.replies])
    return verdict


def render(session: Session) -> None:
    print("\033[2J\033[H", end="")
    print(f"{BOLD}TP25 read-back probe -- ticket #13{RESET}   "
          f"{DIM}transcript: {session.transcript_path}{RESET}")
    state = f"{GREEN}connected{RESET}" if session.connected else f"{RED}disconnected{RESET}"
    print(f"link: {state}   stream frames seen: {len(session.notifications)}")
    if session.phase_b_probe:
        print(f"{BOLD}phase B written:{RESET} probe {session.phase_b_probe} "
              f"= MEAT target {session.phase_b_target} C")
    print()

    print(f"{BOLD}Last 6 notifications{RESET}")
    for ts, raw in session.notifications[-6:]:
        print(f"  {DIM}{ts:8.2f}{RESET} {describe(raw)}")
    if not session.notifications:
        print(f"  {DIM}(none yet){RESET}")
    print()

    print(f"{BOLD}Verdicts{RESET}")
    for v in session.verdicts:
        mark = f"{GREEN}*{RESET}" if v.carries_data else " "
        print(f" {mark} 0x{v.opcode:02x} {v.sent.hex():<14} {v.outcome}")
    if not session.verdicts:
        print(f"  {DIM}(nothing probed yet){RESET}")
    print()

    if session.note:
        print(session.note + "\n")

    print(f"{BOLD}[a]{RESET} {DIM}phase A: fire 0x26 and 0x24 for probes 1-4 (read-only){RESET}")
    print(f"{BOLD}[b]{RESET} {DIM}phase B: WRITE a distinctive profile, then re-read it{RESET}")
    print(f"{BOLD}[s]{RESET} {DIM}fire 0x25 temperature snapshot (another unsent opcode){RESET}")
    print(f"{BOLD}[c]{RESET} {DIM}fire 0x27 on its own -- the known-good liveness control{RESET}")
    print(f"{BOLD}[x]{RESET} {DIM}fire an arbitrary opcode you type{RESET}")
    print(f"{BOLD}[r]{RESET} {DIM}redraw{RESET}    {BOLD}[q]{RESET} {DIM}quit{RESET}")
    print()


async def phase_a(client, session: Session) -> None:
    session.note = f"{DIM}phase A: read-only probes...{RESET}"
    render(session)
    await fire(client, session, encode_get_status(), "0x26 get status")
    for probe in (1, 2, 3, 4):
        await fire(client, session, encode_read_alarm(probe), f"0x24 read alarm probe {probe}")
        render(session)

    # The control. Without it, silence is ambiguous between "opcode unsupported" and
    # "the link stopped answering three frames ago".
    control = await fire(client, session, encode_silence_alarm(), "0x27 CONTROL (known-good)")

    tested = [v for v in session.verdicts if v.opcode in (0x24, 0x26)]
    answered = [v for v in tested if v.replies]
    if not control.replies:
        session.note = (
            f"{RED}The 0x27 control got no reply either -- the link, not the opcodes, "
            f"is the problem. Phase A proves nothing. Reconnect and rerun.{RESET}"
        )
    elif not answered:
        session.note = (
            f"{GREEN}Clean negative:{RESET} 0x27 answered and every 0x24/0x26 was "
            f"SILENT. The TP25 does not implement these opcodes -- there is no "
            f"read-back path, and #7's answer is push-only. Phase B is unnecessary."
        )
    else:
        session.note = (
            f"{GREEN}{len(answered)} of {len(tested)} read-back probes answered.{RESET} "
            f"Run phase B [b] to find out whether the answer tracks stored config."
        )


async def phase_b(client, session: Session, probe: int, target_c: float) -> None:
    """Write a value nothing would hold by accident, then read it back."""
    session.phase_b_probe, session.phase_b_target = probe, target_c
    session.note = f"{DIM}phase B: writing probe {probe} = MEAT {target_c} C...{RESET}"
    render(session)
    await fire(client, session, encode_probe_config_meat(probe, target_c),
               f"0x23 write probe {probe} MEAT {target_c}C")
    before = [v for v in session.verdicts if v.opcode == 0x24 and v.sent[2] == probe]
    after = await fire(client, session, encode_read_alarm(probe),
                       f"0x24 re-read probe {probe} after write")
    wanted = encode_bcd_tenths(target_c).hex()
    prior = before[0] if before else None

    if after.carries_data and wanted in "".join(r.hex() for r in after.matching_replies):
        session.note = (
            f"{GREEN}DECISIVE YES: the 0x24 reply contains {wanted} -- the value we "
            f"just wrote. This is a real read-back path.{RESET}"
        )
    elif not after.replies and (prior is None or not prior.replies):
        session.note = (
            f"{GREEN}DECISIVE NO:{RESET} 0x24 was silent before the write and silent "
            f"after it. The opcode is not implemented; there is no read-back path."
        )
    elif prior and prior.replies and prior.replies == after.replies:
        session.note = (
            f"{RED}0x24 answers, but byte-identically before and after the config "
            f"changed. It is not reading stored configuration.{RESET}"
        )
    else:
        session.note = (
            f"The reply moved but does not contain {wanted}. Not decidable from the "
            f"terminal -- the transcript has every byte; decode it off-device."
        )


async def run(address: str | None, probe: int, target_c: float) -> None:
    try:
        from bleak import BleakClient, BleakScanner
    except ImportError:
        sys.exit("bleak is not installed:  pip install bleak")

    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    session = Session(transcript_path=f"tp25-readback-{stamp}.jsonl")
    session.record("start", address=address, probe=probe, target_c=target_c)

    if address is None:
        print("scanning for a TP25...")
        found = await BleakScanner.discover(timeout=10.0)
        for dev in found:
            if dev.name and "TP25" in dev.name.upper():
                address = dev.address
                print(f"found {dev.name} at {address}")
                break
        else:
            sys.exit("no TP25 found -- pass --address explicitly "
                     f"(saw: {', '.join(d.name or '?' for d in found)})")

    def on_disconnect(_client) -> None:
        session.connected = False
        session.disconnect_seen = True
        session.record("disconnected")

    started = time.monotonic()

    def on_notify(_char, data: bytearray) -> None:
        raw = bytes(data)
        session.notifications.append((time.monotonic() - started, raw))
        session.record("notify", raw=raw.hex())

    async with BleakClient(address, disconnected_callback=on_disconnect, timeout=20.0) as client:
        session.connected = True

        # Sanity: the DFU characteristic really is here, and we really are not using it.
        services = client.services
        uuids = {c.uuid.lower() for s in services for c in s.characteristics}
        session.record("services", uuids=sorted(uuids))
        if NORDIC_DFU_CHAR_UUID in uuids:
            session.record("note", text="Nordic DFU characteristic present; never written")

        # Notifications first -- the handshake's own replies are lost otherwise.
        await client.start_notify(DATA_CHAR_UUID, on_notify)

        # Minimal handshake. Deliberately NOT sending 0x20 (display unit) or the four
        # 0x23 probe profiles: those would stamp settings over the user's hub, which is
        # the mistake ticket #7 exists to stop. The clock is sent correct, not frozen.
        for frame, label in (
            (encode_opening(), "0x01 opening"),
            (encode_read_identity(), "0x41 identity"),
            (encode_clock(datetime.now()), "0x28 clock (now)"),  # noqa: DTZ005 -- naive by design
        ):
            await fire(client, session, frame, label, wait=1.0)
        session.verdicts.clear()  # handshake frames are known; keep the board for #13
        session.note = "handshake done, stream should be running. Press [a] to start."

        loop = asyncio.get_running_loop()
        while True:
            render(session)
            key = (await loop.run_in_executor(None, input, "> ")).strip().lower()
            if key == "q":
                break
            elif key == "a":
                await phase_a(client, session)
            elif key == "b":
                confirm = await loop.run_in_executor(
                    None, input,
                    f"This OVERWRITES probe {probe}'s profile with MEAT {target_c}C. "
                    f"The hub has no read-back to restore from -- that is what we are "
                    f"testing. Type 'yes' to continue: ")
                if confirm.strip().lower() == "yes":
                    await phase_b(client, session, probe, target_c)
                else:
                    session.note = "phase B skipped."
            elif key == "s":
                await fire(client, session, encode_temp_snapshot(), "0x25 snapshot")
            elif key == "c":
                await fire(client, session, encode_silence_alarm(), "0x27 CONTROL (known-good)")
            elif key == "x":
                spec = await loop.run_in_executor(
                    None, input, "opcode hex, then payload hex (e.g. '02 01'): ")
                parts = spec.split()
                if parts:
                    op = int(parts[0], 16)
                    payload = bytes.fromhex("".join(parts[1:]))
                    await fire(client, session, encode_frame(op, payload), f"0x{op:02x} manual")
            elif key == "r":
                continue
            if not client.is_connected:
                session.note = f"{RED}link dropped -- reconnect and rerun{RESET}"
                render(session)
                break

        session.record("end")

    print(f"\ntranscript written to {session.transcript_path}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--address", help="hub BLE address; omit to scan for a TP25")
    parser.add_argument("--probe", type=int, default=1,
                        help="which probe phase B overwrites (1-based, default 1)")
    parser.add_argument("--target", type=float, default=55.5,
                        help="phase B target in Celsius; pick something distinctive")
    args = parser.parse_args()
    asyncio.run(run(args.address, args.probe, args.target))


if __name__ == "__main__":
    main()
