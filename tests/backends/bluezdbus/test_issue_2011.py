"""Regression test for <https://github.com/hbldh/bleak/issues/2011>."""

import sys
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    if sys.platform != "linux":
        assert False, "This backend is only available on Linux"

import asyncio

import pytest

if sys.platform != "linux":
    pytest.skip("skipping linux-only tests", allow_module_level=True)

from bleak import BleakScanner
from bleak.backends.bluezdbus import defs
from bleak.backends.bluezdbus.manager import BlueZManager

from .fake_bluez import StartDaemon


async def test_stop_ignores_no_discovery_started(
    start_daemon: StartDaemon,
    global_instances: dict[asyncio.AbstractEventLoop, BlueZManager],
) -> None:
    """
    BlueZ answers StopDiscovery with Failed/"No discovery started" when
    discovery never became active. stop() must return normally instead of
    raising, since scanning is stopped as requested.
    """
    daemon = await start_daemon()
    daemon.adapter.errors["StopDiscovery"] = [
        (defs.BLUEZ_ERROR_FAILED, "No discovery started")
    ]

    scanner = BleakScanner()
    await scanner.start()
    await scanner.stop()

    assert daemon.adapter.calls == [
        "SetDiscoveryFilter",
        "StartDiscovery",
        "StopDiscovery",
    ]
