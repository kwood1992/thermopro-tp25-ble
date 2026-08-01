"""Shared fixtures.

``radio`` patches the one seam the whole lifecycle suite hangs off. Until ticket #8
lands, ``thermopro_tp25_ble.client`` has no ``establish_connection`` to patch and these
tests fail at patch time -- that is the intended red.
"""

from __future__ import annotations

import csv
from collections.abc import Iterator
from pathlib import Path
from unittest.mock import patch

import pytest

from .fake_ble import FakeRadio, generate_ble_device

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture
def ble_device():
    return generate_ble_device()


@pytest.fixture
def radio() -> Iterator[FakeRadio]:
    """A FakeRadio wired in place of ``establish_connection``, with echoes on."""
    fake = FakeRadio()
    with patch(
        "thermopro_tp25_ble.client.establish_connection",
        new=fake.establish_connection,
    ):
        yield fake


@pytest.fixture
def silent_radio() -> Iterator[FakeRadio]:
    """A FakeRadio that never echoes -- for tests about echo handling itself."""
    fake = FakeRadio(auto_echo=False)
    with patch(
        "thermopro_tp25_ble.client.establish_connection",
        new=fake.establish_connection,
    ):
        yield fake


@pytest.fixture(scope="session")
def timeline() -> list[dict[str, str]]:
    """Every ATT PDU from the two captures, as extracted by ticket #2.

    Copied into ``tests/fixtures/`` rather than read from ``docs/`` so the suite does
    not depend on a documentation path.
    """
    with (FIXTURES / "gatt-timeline.csv").open(newline="") as handle:
        return list(csv.DictReader(handle))
