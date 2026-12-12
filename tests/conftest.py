"""Shared fixtures for the Ecovacs Winbot tests."""

from __future__ import annotations

from collections.abc import Generator
import time
from unittest.mock import AsyncMock, MagicMock, PropertyMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.components.bluetooth import (
    generate_advertisement_data,
    generate_ble_device,
)

from custom_components.ecovacs_winbot.const import DOMAIN
from custom_components.ecovacs_winbot.winbot import WinbotStatus
from custom_components.ecovacs_winbot.winbot.models import parse_stats
from homeassistant.components.bluetooth import BluetoothServiceInfoBleak
from homeassistant.const import CONF_ADDRESS

ADDRESS = "AA:BB:CC:DD:0B:C4"
NAME = "WINBOT_TEST_0001"
TITLE = "Winbot 0BC4"
IDLE = WinbotStatus(state="idle")
# A getBuryData reply from the W2 Pro Omni (2026-11-22 capture).
BURY_DATA = {
    "glass_count": [24, 0, 20, 0, 0],
    "glass_scale": [2, 11, 2, 18, 0],
    "glass_area": 1600,
    "lowBattery": [0, 0, 0, 0, 0],
    "fall_Time": 0,
    "fall_count": 0,
    "clean_sum": [15, 0, 93, 0, 0, 0, 0, 41, 67],
    "key_count": [1, 11, 6, 0, 140, 0],
    "no_water_count": 6,
    "charge_count": 31,
    "battery_temp": [293, 306],
    "motor_die_count": 0,
}


def make_service_info(
    address: str, name: str, rssi: int = -60, heard: float | None = None
) -> BluetoothServiceInfoBleak:
    """Build a connectable advertisement as the Bluetooth integration reports it, heard now or at `heard`."""
    return BluetoothServiceInfoBleak(
        name=name,
        address=address,
        rssi=rssi,
        manufacturer_data={},
        service_data={},
        service_uuids=[],
        source="local",
        device=generate_ble_device(address, name),
        advertisement=generate_advertisement_data(local_name=name),
        connectable=True,
        time=time.monotonic() if heard is None else heard,
        tx_power=-127,
    )


@pytest.fixture(autouse=True, scope="session")
def mock_bluez_history() -> Generator[None]:
    """Report no BlueZ advertisement history.

    The shared fixtures pretend to be Linux, but dbus-fast leaves its unpacker unset
    on other systems, so reading BlueZ history crashes when the tests run on macOS.
    """
    with patch(
        "bluetooth_adapters.systems.linux.LinuxAdapters.history",
        new_callable=PropertyMock,
        return_value={},
    ):
        yield


@pytest.fixture(autouse=True)
def auto_enable_bluetooth(enable_bluetooth: None) -> None:
    """Run every test with the Bluetooth integration mocked and loaded."""


@pytest.fixture
def service_info() -> BluetoothServiceInfoBleak:
    """Return the robot's advertisement."""
    return make_service_info(ADDRESS, NAME)


@pytest.fixture
def mock_config_entry() -> MockConfigEntry:
    """Return a config entry for one robot."""
    return MockConfigEntry(domain=DOMAIN, title=TITLE, unique_id=ADDRESS, data={CONF_ADDRESS: ADDRESS})


@pytest.fixture
def mock_setup_entry() -> Generator[AsyncMock]:
    """Skip setting the entry up after the flow creates it."""
    with patch("custom_components.ecovacs_winbot.async_setup_entry", return_value=True) as mock:
        yield mock


@pytest.fixture
def mock_client() -> Generator[MagicMock]:
    """Mock the robot's Bluetooth client used by the config flow."""
    with patch("custom_components.ecovacs_winbot.config_flow.WinbotClient", autospec=True) as cls:
        yield cls.return_value


@pytest.fixture
def mock_ble_device(service_info: BluetoothServiceInfoBleak) -> Generator[None]:
    """Let the config flow find the robot without injecting its advertisement.

    Injecting it would start a discovery flow, and those wait until Home Assistant
    has started, which the test instance never does.
    """
    with patch(
        "custom_components.ecovacs_winbot.config_flow.async_ble_device_from_address",
        return_value=service_info.device,
    ):
        yield


@pytest.fixture
def mock_robot_class() -> Generator[MagicMock]:
    """Mock the coordinator's client class, to reach the callbacks it was given."""
    with patch("custom_components.ecovacs_winbot.coordinator.WinbotClient", autospec=True) as cls:
        yield cls


@pytest.fixture
def mock_robot(service_info: BluetoothServiceInfoBleak, mock_robot_class: MagicMock) -> Generator[MagicMock]:
    """Mock the coordinator's client: an idle robot, in range, that answers getInfo.

    Presence is patched rather than injected: with frozen time the Bluetooth
    stack's own availability tracking would decide the robot went away.
    """
    with (
        patch(
            "custom_components.ecovacs_winbot.coordinator.bluetooth.async_address_present",
            return_value=True,
        ),
        patch(
            "custom_components.ecovacs_winbot.coordinator.bluetooth.async_ble_device_from_address",
            return_value=service_info.device,
        ),
    ):
        client = mock_robot_class.return_value
        client.is_connected = True
        client.get_info.return_value = IDLE
        client.status = IDLE
        client.get_stats.return_value = parse_stats(BURY_DATA)
        yield client
