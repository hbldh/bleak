"""Tests for the parts of BleakScanner that all backends share."""

from typing import Any

import pytest

from bleak import BleakScanner
from bleak.backends.scanner import (
    AdvertisementData,
    AdvertisementDataCallback,
    BaseBleakScanner,
)


class HeartRateScanner(BaseBleakScanner):
    """A backend that receives one advertisement of a heart rate sensor."""

    def __init__(
        self,
        detection_callback: AdvertisementDataCallback | None,
        service_uuids: list[str] | None,
        scanning_mode: str,
        **kwargs: Any,
    ) -> None:
        super().__init__(detection_callback, service_uuids)

    async def start(self) -> None:
        self.seen_devices = {}

        adv = AdvertisementData(
            local_name="HRM",
            manufacturer_data={},
            service_data={},
            service_uuids=["0000180d-0000-1000-8000-00805f9b34fb"],
            tx_power=None,
            rssi=-60,
            platform_data=(),
        )

        if not self.is_allowed_uuid(adv.service_uuids):
            return

        address = "00:11:22:33:44:55"
        device = self.create_or_update_device(address, address, "HRM", None, adv)
        self.call_detection_callbacks(device, adv)

    async def stop(self) -> None:
        pass


@pytest.mark.parametrize(
    "service_uuid",
    ["180d", "180D", "0000180d", "0000180D-0000-1000-8000-00805F9B34FB"],
)
async def test_service_uuids_forms(service_uuid: str) -> None:
    """The filter matches the 16-bit, 32-bit and 128-bit form of a UUID."""
    async with BleakScanner(
        service_uuids=[service_uuid], backend=HeartRateScanner
    ) as scanner:
        assert [d.name for d in scanner.discovered_devices] == ["HRM"]


async def test_service_uuids_no_match() -> None:
    """The filter drops a device that does not advertise the service."""
    async with BleakScanner(
        service_uuids=["180f"], backend=HeartRateScanner
    ) as scanner:
        assert scanner.discovered_devices == []
