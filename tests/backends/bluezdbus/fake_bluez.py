"""A private dbus-daemon with a fake BlueZ service for the BlueZ backend tests.

This module imports dbus_fast, so only import it on Linux.
"""

import sys
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    if sys.platform != "linux":
        assert False, "This backend is only available on Linux"

import asyncio
import contextlib
import tempfile
from collections.abc import Awaitable
from pathlib import Path
from typing import Annotated, Any, Literal, Protocol, assert_never

import pytest
from dbus_fast import DBusError
from dbus_fast.aio.message_bus import MessageBus
from dbus_fast.annotations import (
    DBusBool,
    DBusDict,
    DBusObjectPath,
    DBusSignature,
    DBusStr,
    DBusUInt16,
)
from dbus_fast.constants import BusType, PropertyAccess
from dbus_fast.service import ServiceInterface, dbus_property, method

from bleak.backends.bluezdbus import defs

from .conftest import (
    ADAPTER_PATH,
    CHARACTERISTIC_PATH,
    DEVICE_ADDRESS,
    DEVICE_PATH,
    SERVICE_PATH,
)

DBusStrArray = Annotated[list[str], DBusSignature("as")]


class FakeAdapter1(ServiceInterface):
    """A stand-in for the BlueZ org.bluez.Adapter1 interface.

    Records the discovery method calls it receives in :attr:`calls`. Each
    discovery method answers from its list in :attr:`errors` in order, where
    ``None`` means success, and succeeds once the list is used up.
    """

    def __init__(self) -> None:
        super().__init__(defs.ADAPTER_INTERFACE)
        self.calls: list[str] = []
        self.errors: dict[str, list[str | None]] = {
            "SetDiscoveryFilter": [],
            "StartDiscovery": [],
            "StopDiscovery": [],
        }

    def _answer(self, member: str) -> None:
        self.calls.append(member)
        errors = self.errors[member]
        if errors and (error := errors.pop(0)) is not None:
            raise DBusError(error, f"fake {member} error")

    @dbus_property(access=PropertyAccess.READ)
    def Powered(self) -> DBusBool:
        return True

    @dbus_property(access=PropertyAccess.READ)
    def Roles(self) -> DBusStrArray:
        return ["central", "peripheral"]

    @method()
    def SetDiscoveryFilter(self, filter: DBusDict) -> None:
        self._answer("SetDiscoveryFilter")

    @method()
    def StartDiscovery(self) -> None:
        self._answer("StartDiscovery")

    @method()
    def StopDiscovery(self) -> None:
        self._answer("StopDiscovery")


class FakeDevice1(ServiceInterface):
    """A stand-in for the BlueZ org.bluez.Device1 interface.

    :attr:`on_disconnect` picks how the Disconnect method behaves, following
    bluetoothd's src/device.c:

    - ``"disconnect"``: "Connected" changes to false, then the reply is sent
      (the order in BlueZ 5.88).
    - ``"reply"``: the reply is sent before "Connected" changes. BlueZ 5.72
      does this when the first bearer of a dual-mode device goes down. Here
      "Connected" never changes.
    - ``"no-reply"``: the call is not answered. bluetoothd does this when the
      kernel refuses the disconnect, and answers only once the link drops.
    """

    def __init__(self) -> None:
        super().__init__(defs.DEVICE_INTERFACE)
        self.connected = True
        self.on_disconnect: Literal["disconnect", "reply", "no-reply"] = "disconnect"
        self.calls: list[str] = []
        self._release_held = asyncio.Event()
        self._held: set[asyncio.Task[Any]] = set()

    @dbus_property(access=PropertyAccess.READ)
    def Connected(self) -> DBusBool:
        return self.connected

    def disconnect(self) -> None:
        """Signals the device disconnecting over the wire."""
        self.connected = False
        self.emit_properties_changed({"Connected": False})

    @method()
    def Connect(self) -> None:
        self.calls.append("Connect")
        self.connected = True
        self.emit_properties_changed({"Connected": True})

    @method()
    async def Disconnect(self) -> None:
        self.calls.append("Disconnect")

        match self.on_disconnect:
            case "disconnect":
                self.disconnect()
            case "reply":
                pass
            case "no-reply":
                task = asyncio.current_task()
                assert task is not None
                self._held.add(task)
                await self._release_held.wait()
            case _:
                assert_never(self.on_disconnect)

    async def release_held(self) -> None:
        """Answers held Disconnect calls so no task is left pending."""
        self._release_held.set()
        await asyncio.gather(*self._held)

    @dbus_property(access=PropertyAccess.READ)
    def ServicesResolved(self) -> DBusBool:
        return True

    @dbus_property(access=PropertyAccess.READ)
    def Adapter(self) -> DBusObjectPath:
        return ADAPTER_PATH

    @dbus_property(access=PropertyAccess.READ)
    def Address(self) -> DBusStr:
        return DEVICE_ADDRESS


class FakeGattService1(ServiceInterface):
    def __init__(self) -> None:
        super().__init__(defs.GATT_SERVICE_INTERFACE)

    @dbus_property(access=PropertyAccess.READ)
    def UUID(self) -> DBusStr:
        return "0000180f-0000-1000-8000-00805f9b34fb"

    @dbus_property(access=PropertyAccess.READ)
    def Device(self) -> DBusObjectPath:
        return DEVICE_PATH

    @dbus_property(access=PropertyAccess.READ)
    def Primary(self) -> DBusBool:
        return True


class FakeGattCharacteristic1(ServiceInterface):
    """A stand-in for org.bluez.GattCharacteristic1.

    Changing :attr:`mtu` emits nothing, as BlueZ does not on a reconnect.
    """

    def __init__(self) -> None:
        super().__init__(defs.GATT_CHARACTERISTIC_INTERFACE)
        self.mtu = 517

    @dbus_property(access=PropertyAccess.READ)
    def UUID(self) -> DBusStr:
        return "00002a19-0000-1000-8000-00805f9b34fb"

    @dbus_property(access=PropertyAccess.READ)
    def Service(self) -> DBusObjectPath:
        return SERVICE_PATH

    @dbus_property(access=PropertyAccess.READ)
    def Flags(self) -> DBusStrArray:
        return ["read", "write-without-response"]

    @dbus_property(access=PropertyAccess.READ)
    def MTU(self) -> DBusUInt16:
        return self.mtu


def bus_config(reply_timeout_ms: int | None) -> str:
    """A minimal bus configuration so the test does not depend on the
    system's session bus setup (e.g. launchd on macOS).

    ``reply_timeout_ms`` sets how long the daemon waits for a method reply
    before it answers the caller with NoReply.
    """
    limit = (
        ""
        if reply_timeout_ms is None
        else f'  <limit name="reply_timeout">{reply_timeout_ms}</limit>\n'
    )

    return f"""\
<!DOCTYPE busconfig PUBLIC "-//freedesktop//DTD D-Bus Bus Configuration 1.0//EN"
 "http://www.freedesktop.org/standards/dbus/1.0/busconfig.dtd">
<busconfig>
  <type>session</type>
  <listen>unix:tmpdir={tempfile.gettempdir()}</listen>
  <auth>EXTERNAL</auth>
  <policy context="default">
    <allow send_destination="*" eavesdrop="true"/>
    <allow eavesdrop="true"/>
    <allow own="*"/>
  </policy>
{limit}</busconfig>
"""


class RealDBusDaemon:
    """A private dbus-daemon standing in for the system bus.

    A fake org.bluez exporting an adapter and a connected device is
    served on the daemon by a second bus connection; dbus_fast answers
    GetManagedObjects for the exported objects itself.
    """

    def __init__(self, reply_timeout_ms: int | None = None) -> None:
        self.reply_timeout_ms = reply_timeout_ms
        self.process: asyncio.subprocess.Process | None = None
        self.bluez_bus: MessageBus | None = None
        self.adapter = FakeAdapter1()
        self.device = FakeDevice1()
        self.service = FakeGattService1()
        self.characteristic = FakeGattCharacteristic1()

    async def start(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        config_file = tmp_path / "bus.conf"
        config_file.write_text(bus_config(self.reply_timeout_ms))
        self.process = await asyncio.create_subprocess_exec(
            "dbus-daemon",
            f"--config-file={config_file}",
            "--nofork",
            "--print-address=1",
            stdout=asyncio.subprocess.PIPE,
        )
        try:
            assert self.process.stdout is not None
            async with asyncio.timeout(10):
                address = (await self.process.stdout.readline()).decode().strip()
            assert address

            # BlueZManager hardcodes BusType.SYSTEM, so the address
            # environment variable is the only seam that redirects it to
            # the private daemon without patching internals
            monkeypatch.setenv("DBUS_SYSTEM_BUS_ADDRESS", address)

            self.bluez_bus = MessageBus(bus_type=BusType.SYSTEM)
            await self.bluez_bus.connect()
            self.bluez_bus.export(ADAPTER_PATH, self.adapter)
            self.bluez_bus.export(DEVICE_PATH, self.device)
            self.bluez_bus.export(SERVICE_PATH, self.service)
            self.bluez_bus.export(CHARACTERISTIC_PATH, self.characteristic)
            await self.bluez_bus.request_name(defs.BLUEZ_SERVICE)
        except BaseException:
            await self.stop()
            raise

    def kill(self) -> None:
        """Kill the daemon, causing a real socket death for all clients."""
        if self.bluez_bus is not None:
            with contextlib.suppress(Exception):
                self.bluez_bus.disconnect()
            self.bluez_bus = None
        if self.process is not None and self.process.returncode is None:
            self.process.kill()

    async def stop(self) -> None:
        """Kill the daemon and reap it."""
        if self.bluez_bus is not None:
            await self.device.release_held()
        self.kill()
        if self.process is not None:
            await self.process.wait()
            self.process = None


class StartDaemon(Protocol):
    def __call__(
        self, *, reply_timeout_ms: int | None = None
    ) -> Awaitable[RealDBusDaemon]: ...
