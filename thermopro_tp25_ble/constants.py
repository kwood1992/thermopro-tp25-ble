"""Constants for the ThermoPro TP25 BLE integration."""

#: The command characteristic. Always resolve characteristics by UUID, never by handle
#: number: the hub also exposes Nordic's buttonless DFU characteristic
#: (``8ec90003-f315-4f60-9fb8-838830daea50``, service ``0xfe59``) two handles below CMD,
#: on an unbonded link, and the opcode that reboots it into its bootloader is ``0x01`` --
#: the same first byte as the opening frame. See ``docs/protocol/commands.md``.
CMD_CHAR_UUID = "1086fff1-3343-4817-8bb2-b32206336ce8"   # Command characteristic
DATA_CHAR_UUID = "1086fff2-3343-4817-8bb2-b32206336ce8"  # Data characteristic

#: How many probe ports the hub has. Consumers create their entities statically.
NUM_PROBES = 4
