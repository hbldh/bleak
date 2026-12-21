"""Host-side tests of python-for-android pairing with a synchronous receiver."""

import asyncio
import importlib.util
import sys
from collections.abc import Callable
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any, cast
from unittest.mock import Mock

import pytest

from bleak.backends import p4android
from bleak.backends.client import BaseBleakClient
from bleak.exc import BleakError


@pytest.fixture
def pairing(
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[BaseBleakClient, Mock, Mock, Mock]:
    # Import the real backend without requiring Android or a running Java VM.
    # Load it under a private name so the stubs cannot cache a fake real backend.
    receiver = Mock()
    receiver.stop.return_value = None  # android.broadcast.stop() is synchronous.
    receiver_factory = Mock(return_value=receiver)

    broadcast = ModuleType("android.broadcast")
    monkeypatch.setattr(broadcast, "BroadcastReceiver", receiver_factory, raising=False)

    def java_method(
        signature: str,
    ) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
        return lambda method: method

    jnius = ModuleType("jnius")
    monkeypatch.setattr(jnius, "java_method", java_method, raising=False)
    defs = ModuleType("bleak.backends.p4android.defs")
    monkeypatch.setattr(
        defs,
        "BluetoothDevice",
        SimpleNamespace(
            BOND_NONE=10,
            BOND_BONDING=11,
            BOND_BONDED=12,
            EXTRA_BOND_STATE="android.bluetooth.device.extra.BOND_STATE",
            ACTION_BOND_STATE_CHANGED="android.bluetooth.device.action.BOND_STATE_CHANGED",
        ),
        raising=False,
    )
    utils = ModuleType("bleak.backends.p4android.utils")
    monkeypatch.setattr(utils, "AsyncJavaCallbacks", object, raising=False)
    for module in (broadcast, jnius, defs, utils):
        monkeypatch.setitem(sys.modules, module.__name__, module)
    # Also isolate imports if another test has already loaded these submodules.
    monkeypatch.setattr(p4android, "defs", defs, raising=False)
    monkeypatch.setattr(p4android, "utils", utils, raising=False)

    path = Path(__file__).resolve().parents[3] / "bleak/backends/p4android/client.py"
    spec = importlib.util.spec_from_file_location("_bleak_p4android_pair_test", path)
    assert spec is not None and spec.loader is not None
    backend = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(backend)
    client = cast(
        BaseBleakClient,
        backend.BleakClientP4Android(
            "00:11:22:33:44:55",
            services=None,
            disconnected_callback=None,
            timeout=10,
        ),
    )
    device = Mock()
    monkeypatch.setattr(client, "_BleakClientP4Android__device", device, raising=False)
    return client, device, receiver, receiver_factory


async def test_pair_already_bonded(
    pairing: tuple[BaseBleakClient, Mock, Mock, Mock],
) -> None:
    client, device, receiver, _ = pairing
    device.getBondState.return_value = 12
    await client.pair()
    device.createBond.assert_not_called()
    receiver.start.assert_called_once_with()
    receiver.stop.assert_called_once_with()


async def test_pair_cannot_start(
    pairing: tuple[BaseBleakClient, Mock, Mock, Mock],
) -> None:
    client, device, receiver, _ = pairing
    device.getBondState.return_value = 10
    device.createBond.return_value = False
    with pytest.raises(BleakError, match="Could not initiate bonding"):
        await client.pair()
    device.createBond.assert_called_once_with()
    receiver.stop.assert_called_once_with()


@pytest.mark.parametrize("initial_state", [10, 11])
@pytest.mark.parametrize("final_state", [12, 10, -1])
async def test_pair_bond_state_changed(
    pairing: tuple[BaseBleakClient, Mock, Mock, Mock],
    initial_state: int,
    final_state: int,
) -> None:
    client, device, receiver, receiver_factory = pairing
    device.getBondState.return_value = initial_state
    device.createBond.return_value = True
    task = asyncio.create_task(client.pair())
    await asyncio.sleep(0)
    assert not task.done()
    callback = receiver_factory.call_args.args[0]
    intent = Mock()
    intent.getIntExtra.return_value = final_state
    callback(None, intent)
    if final_state == 12:
        await task
    else:
        message = (
            "could not be paired" if final_state == 10 else "Unexpected bond state"
        )
        with pytest.raises(BleakError, match=message):
            await task
    assert device.createBond.call_count == (1 if initial_state == 10 else 0)
    receiver.stop.assert_called_once_with()


async def test_pair_cancelled(
    pairing: tuple[BaseBleakClient, Mock, Mock, Mock],
) -> None:
    client, device, receiver, _ = pairing
    device.getBondState.return_value = 11
    task = asyncio.create_task(client.pair())
    await asyncio.sleep(0)
    assert not task.done()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    receiver.stop.assert_called_once_with()
