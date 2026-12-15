"""BlueZ discovery filter wire types must match the Adapter1 API."""

import sys
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    if sys.platform != "linux":
        assert False, "This backend is only available on Linux"

from unittest.mock import AsyncMock

import pytest

if sys.platform != "linux":
    pytest.skip("skipping linux-only tests", allow_module_level=True)

from dbus_fast.constants import MessageType
from dbus_fast.message import Message

from bleak.backends.bluezdbus import defs
from bleak.backends.bluezdbus import scanner as scanner_module
from bleak.backends.bluezdbus.manager import BlueZManager
from bleak.backends.bluezdbus.scanner import BleakScannerBlueZDBus


@pytest.mark.parametrize("pathloss", [0, 50, 137])
async def test_start_with_pathloss_filter(
    monkeypatch: pytest.MonkeyPatch, pathloss: int
) -> None:
    """BlueZ's parse_pathloss rejects signed int16 even for positive values."""
    calls: list[str | None] = []

    async def call(message: Message) -> Message:
        calls.append(message.member)
        if message.member == "SetDiscoveryFilter" and message.body[0]:
            filters = message.body[0]
            # BlueZ src/adapter.c: parse_pathloss requires DBUS_TYPE_UINT16.
            if filters["Pathloss"].signature != "q":
                return Message(
                    message_type=MessageType.ERROR,
                    reply_serial=1,
                    error_name="org.bluez.Error.InvalidArguments",
                    signature="s",
                    body=["Invalid discovery filter"],
                )
            assert filters["Pathloss"].value == pathloss
            assert filters["RSSI"].signature == "n"
        return Message(message_type=MessageType.METHOD_RETURN, reply_serial=1)

    manager = BlueZManager()
    manager._properties["/org/bluez/hci0"] = {  # pyright: ignore[reportPrivateUsage]
        defs.ADAPTER_INTERFACE: {"Powered": True}
    }
    bus = AsyncMock()
    manager._bus = bus  # pyright: ignore[reportPrivateUsage]
    bus.call.side_effect = call
    monkeypatch.setattr(
        scanner_module, "get_global_bluez_manager", AsyncMock(return_value=manager)
    )
    scanner = BleakScannerBlueZDBus(
        None,
        None,
        "active",
        bluez={"adapter": "hci0", "filters": {"Pathloss": pathloss, "RSSI": -80}},
    )

    await scanner.start()
    await scanner.stop()

    assert calls == [
        "SetDiscoveryFilter",
        "StartDiscovery",
        "StopDiscovery",
        "SetDiscoveryFilter",
    ]
