"""Constants for the ThermoPro TP25 BLE integration."""

"""Handshake / start streaming commands.

Every frame here is now decoded -- see `docs/protocol/commands.md` -- and two of them
are wrong. Ticket #8 replaces this list with calls into `protocol.py`; the annotations
exist so that rewrite knows what it is deleting.
"""
HANDSHAKE_COMMANDS = [
    # Opens the session. Required, opaque, and safe to replay verbatim: `protocol.encode_opening`.
    bytes.fromhex("01098a7a13b73ed68b67c2a0"),
    # Reads the firmware version. The answer, `26 11`, is never used: `protocol.encode_read_identity`.
    bytes.fromhex("410041"),
    # WRONG. A clock sync, frozen at 2025-12-26 -- this sets the hub's clock to a fixed
    # moment in the past on every connect. Use `protocol.encode_clock(datetime.now())`.
    bytes.fromhex("28040b43f60373"),
    # WRONG for a different reason: forcing a display unit on connect overrides whatever
    # the user set on the hub. Ticket #3 made the unit HA-owned; a test in
    # `test_lifecycle.py` already asserts the handshake does not send this.
    bytes.fromhex("20010c2d"),
    # WRONG, all four: these stamp the capturing user's own probe profiles over whatever
    # the device holds, on every reconnect. Configuration is the caller's, via
    # `protocol.encode_probe_config`.
    bytes.fromhex("2306018218990588ea"),       # probe 1 - Ambient 189.9/58.8 C
    bytes.fromhex("2306020a074000007c"),       # probe 2 - Meat, target 74.0 C
    bytes.fromhex("23060300ffffffff28"),       # probe 3 - no profile
    bytes.fromhex("23060400ffffffff29"),       # probe 4 - no profile
]

CELSIUS = bytes.fromhex("20010c2d")
FAHRENHEIT = bytes.fromhex("20010f30")

DISABLE_DEVICE_ALARM = bytes.fromhex("21010f31")
ENABLE_DEVICE_ALARM = bytes.fromhex("21010c2e")

"""BLE Characteristics.

Always resolve these by UUID, never by handle number. The hub also exposes Nordic's
buttonless DFU characteristic (`8ec90003-f315-4f60-9fb8-838830daea50`, service 0xfe59)
two handles below CMD, on an unbonded link, and the opcode that reboots it into its
bootloader is 0x01 -- which is also the first byte of our own handshake.
"""
CMD_CHAR_UUID = "1086fff1-3343-4817-8bb2-b32206336ce8"   # Command characteristic
DATA_CHAR_UUID = "1086fff2-3343-4817-8bb2-b32206336ce8"  # Data characteristic

NUM_PROBES = 4
