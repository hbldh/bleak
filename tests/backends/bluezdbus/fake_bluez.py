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
import enum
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
)
from dbus_fast.constants import BusType, PropertyAccess
from dbus_fast.service import ServiceInterface, dbus_property, method

from bleak.backends.bluezdbus import defs

from .conftest import ADAPTER_PATH, DEVICE_ADDRESS, DEVICE_PATH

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


class OnConnect(enum.Enum):
    """How :meth:`FakeDevice1.Connect` behaves, following bluetoothd's
    src/device.c ``dev_connect``."""

    CONNECT = enum.auto()
    """"Connected" changes to true, then the reply is sent."""

    IN_PROGRESS = enum.auto()
    """``org.bluez.Error.InProgress``: another D-Bus client's Connect of the
    same device is pending (BlueZ >= 5.81)."""

    ALREADY = enum.auto()
    """``org.bluez.Error.Failed`` "Operation already in progress": the same,
    before BlueZ 5.81 (``device_connect_le`` returns ``-EALREADY``)."""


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

    :attr:`on_connect` picks how the Connect method behaves, see
    :class:`OnConnect`.
    """

    def __init__(self) -> None:
        super().__init__(defs.DEVICE_INTERFACE)
        self.connected = True
        self.on_disconnect: Literal["disconnect", "reply", "no-reply"] = "disconnect"
        self.on_connect = OnConnect.CONNECT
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

        match self.on_connect:
            case OnConnect.CONNECT:
                self.connected = True
                self.emit_properties_changed({"Connected": True})
            case OnConnect.IN_PROGRESS:
                raise DBusError(defs.BLUEZ_ERROR_IN_PROGRESS, "In Progress")
            case OnConnect.ALREADY:
                raise DBusError(
                    defs.BLUEZ_ERROR_FAILED, "Operation already in progress"
                )
            case _:
                assert_never(self.on_connect)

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
