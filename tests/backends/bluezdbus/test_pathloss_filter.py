"""BlueZ discovery filters against a real dbus-daemon with a fake BlueZ."""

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
from bleak.backends.bluezdbus.manager import BlueZManager

from .fake_bluez import StartDaemon


@pytest.mark.parametrize("pathloss", [0, 50, 137])
async def test_start_with_pathloss_filter(
    start_daemon: StartDaemon,
    global_instances: dict[asyncio.AbstractEventLoop, BlueZManager],
    pathloss: int,
) -> None:
    """BlueZ accepts the serialized filter and scanning can start and stop."""
    daemon = await start_daemon()
    scanner = BleakScanner(bluez={"filters": {"Pathloss": pathloss}})

    await scanner.start()
    await scanner.stop()

    assert daemon.adapter.calls == [
        "SetDiscoveryFilter",
        "StartDiscovery",
        "StopDiscovery",
        "SetDiscoveryFilter",
    ]
