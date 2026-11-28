# thermopro-tp25-ble

[![PyPI](https://img.shields.io/pypi/v/thermopro-tp25-ble.svg)](https://pypi.org/project/thermopro-tp25-ble/)
[![Tests](https://github.com/kwood1992/thermopro-tp25-ble/actions/workflows/test.yml/badge.svg)](https://github.com/kwood1992/thermopro-tp25-ble/actions/workflows/test.yml)
[![Changelog](https://img.shields.io/github/v/release/kwood1992/thermopro-tp25-ble?include_prereleases&label=changelog)](https://github.com/kwood1992/thermopro-tp25-ble/releases)
[![License](https://img.shields.io/badge/license-Apache%202.0-blue.svg)](https://github.com/kwood1992/thermopro-tp25-ble/blob/main/LICENSE)

Thermopro TP25 BLE Library

Shoutout to https://martys.blog/posts/thermopro-3-raw-data for useful information on decoding probe temperature readings!

## Known limitations

- The temperature stream's first byte is a **corroborated** 0–100 battery level: it
  agrees with the `0x26` status byte and moved 92 → 91 between captures. It has not been
  confirmed by a controlled discharge; see
  [#19](https://github.com/kwood1992/thermopro-tp25-ble/issues/19).
- The `AMBIENT` low-bound comparison is not fully characterised. Writes are Celsius, but
  the app appears to write one tenth below the entered value; see
  [#11](https://github.com/kwood1992/thermopro-tp25-ble/issues/11).
- A probe cannot store a target alarm and a pre-alarm together. `MEAT`'s spare slot is
  stored but inert, and `ProbeConfig.pre_alarm` raises rather than being silently
  dropped; see [#9](https://github.com/kwood1992/thermopro-tp25-ble/issues/9).

## Implemented

Probe modes and thresholds, whole-profile `0x23` writes, `0x24`/`0x26` read-back, hub
buzzer mute, alarm silencing, the `0x30` alarm flag, cosmetic C/F display setting,
self-healing connections and clock sync from local time on every connect are all in the
library. See [`docs/api.md`](docs/api.md) for the public contract and
[`docs/protocol/`](docs/protocol/) for the wire format.

The current release is `0.3.0a1`, a development pre-release. A stable release waits until
every open ticket on the
[map](https://github.com/kwood1992/thermopro-tp25-ble/issues/1) is implemented and
merged.

## Installation

Install this library using `pip`:
```bash
pip install thermopro-tp25-ble
```
## Usage

See [`docs/api.md`](docs/api.md) for construction, lifecycle, callbacks, commands and the
temperature-unit contract.

## Development

To contribute to this library, first checkout the code. Then create a new virtual environment:
```bash
cd thermopro-tp25-ble
python -m venv venv
source venv/bin/activate
```
Now install the dependencies and test dependencies:
```bash
python -m pip install -e '.[test]'
```
To run the tests:
```bash
python -m pytest
```
