"""Constants for the ThermoPro TP25 BLE integration."""

"""Handshake / start streaming commands."""
HANDSHAKE_COMMANDS = [
    bytes.fromhex("01098a7a13b73ed68b67c2a0"), # ???
    bytes.fromhex("410041"),                   # ???
    bytes.fromhex("28040b43f60373"),           # ???
    bytes.fromhex("20010c2d"),                 # Sets temp mode to Celsius
    bytes.fromhex("2306018218990588ea"),       # Setting profile on probe 1 - Ambient
    bytes.fromhex("2306020a074000007c"),       # Setting profile on probe 2 - Meat profile
    bytes.fromhex("23060300ffffffff28"),       # Setting profile on probe 3 - No Profile
    bytes.fromhex("23060400ffffffff29"),       # Setting profile on probe 4 - No Profile
]

CELSIUS = bytes.fromhex("20010c2d")
FAHRENHEIT = bytes.fromhex("20010f30")

DISABLE_DEVICE_ALARM = bytes.fromhex("21010f31")
ENABLE_DEVICE_ALARM = bytes.fromhex("21010c2e")

"""BLE Characteristics."""
CMD_CHAR_UUID = "1086fff1-3343-4817-8bb2-b32206336ce8"   # Command characteristic
DATA_CHAR_UUID = "1086fff2-3343-4817-8bb2-b32206336ce8"  # Data characteristic

NUM_PROBES = 4
