"""Tests for the Ecovacs Winbot config flow."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.components.bluetooth import inject_bluetooth_service_info

from custom_components.ecovacs_winbot.const import DOMAIN
from custom_components.ecovacs_winbot.winbot import WinbotConnectionError
from homeassistant.components.bluetooth import BluetoothServiceInfoBleak
from homeassistant.config_entries import SOURCE_BLUETOOTH, SOURCE_USER
from homeassistant.const import CONF_ADDRESS
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from .conftest import ADDRESS, TITLE, make_service_info

SERVICE_UUID = "0000fff0-0000-1000-8000-00805f9b34fb"
OTHER_ADDRESS = "11:22:33:44:55:66"
# The first two bytes are sent as the company id, little endian.
OWN_ADDRESS = {0x2211: bytes.fromhex("33445566")}
OWN_ADDRESS_REVERSED = {0x5566: bytes.fromhex("44332211")}
W3_OMNI = {3115: bytes.fromhex("57494e424f5445")}

pytestmark = pytest.mark.usefixtures("mock_setup_entry")


async def _inject(hass: HomeAssistant, *infos: BluetoothServiceInfoBleak) -> None:
    for info in infos:
        inject_bluetooth_service_info(hass, info)
    # Home Assistant starts discovery flows as background tasks.
    await hass.async_block_till_done(wait_background_tasks=True)


async def test_user_flow(
    hass: HomeAssistant, service_info: BluetoothServiceInfoBleak, mock_client: MagicMock
) -> None:
    """Pick a robot from the ones in range and get an entry."""
    await _inject(hass, service_info, make_service_info("11:22:33:44:55:66", "Speaker"))

    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    # Only Winbots are offered.
    assert list(result["data_schema"].schema[CONF_ADDRESS].container) == [ADDRESS]

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_ADDRESS: ADDRESS})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == TITLE
    assert result["data"] == {CONF_ADDRESS: ADDRESS}
    assert result["result"].unique_id == ADDRESS
    mock_client.get_info.assert_awaited_once()
    mock_client.disconnect.assert_awaited_once()


@pytest.mark.parametrize(
    ("side_effect", "error"),
    [
        (WinbotConnectionError("out of range"), "cannot_connect"),
        (RuntimeError("boom"), "unknown"),
    ],
)
async def test_user_flow_errors(
    hass: HomeAssistant,
    service_info: BluetoothServiceInfoBleak,
    mock_client: MagicMock,
    side_effect: Exception,
    error: str,
) -> None:
    """Show the error, close the connection, and recover once the robot answers."""
    await _inject(hass, service_info)
    mock_client.get_info.side_effect = side_effect

    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_ADDRESS: ADDRESS})
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {"base": error}
    mock_client.disconnect.assert_awaited_once()

    mock_client.get_info.side_effect = None
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_ADDRESS: ADDRESS})
    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.parametrize(
    ("chunks", "received"),
    [
        pytest.param([], "0 bytes, starting with: nothing", id="nothing"),
        pytest.param(
            [b"\xaa\x55\x01\x02\x03\x04", b"\x05"], "7 bytes, starting with: aa 55 01 02", id="unreadable"
        ),
    ],
)
async def test_user_flow_no_answer(
    hass: HomeAssistant,
    service_info: BluetoothServiceInfoBleak,
    caplog: pytest.LogCaptureFixture,
    chunks: list[bytes],
    received: str,
) -> None:
    """Log what a robot that connects but doesn't answer sent, without debug logging."""
    await _inject(hass, service_info)
    bleak_client = MagicMock(is_connected=True)
    bleak_client.disconnect = AsyncMock()
    bleak_client.start_notify = AsyncMock()

    async def write(*args: object, **kwargs: object) -> None:
        notify = bleak_client.start_notify.await_args.args[1]
        while chunks:
            notify(None, bytearray(chunks.pop(0)))

    bleak_client.write_gatt_char = write

    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    with (
        patch(
            "custom_components.ecovacs_winbot.winbot.client.establish_connection", return_value=bleak_client
        ),
        patch("custom_components.ecovacs_winbot.winbot.client.REQUEST_TIMEOUT", 0.01),
    ):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_ADDRESS: ADDRESS})
    assert result["errors"] == {"base": "cannot_connect"}
    warnings = [
        record.getMessage()
        for record in caplog.records
        if record.levelname == "WARNING" and record.name.startswith("custom_components.ecovacs_winbot")
    ]
    assert len(warnings) == 1
    assert received in warnings[0]


async def test_user_flow_no_devices(hass: HomeAssistant) -> None:
    """Abort when nothing that looks like a Winbot is in range."""
    await _inject(hass, make_service_info("11:22:33:44:55:66", "Speaker"))

    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "no_devices_found"


async def test_user_flow_skips_configured_robot(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, service_info: BluetoothServiceInfoBleak
) -> None:
    """A robot that is already set up is not offered again."""
    mock_config_entry.add_to_hass(hass)
    await _inject(hass, service_info)

    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "no_devices_found"


@pytest.mark.usefixtures("mock_ble_device")
async def test_bluetooth_flow(
    hass: HomeAssistant, service_info: BluetoothServiceInfoBleak, mock_client: MagicMock
) -> None:
    """Confirm a discovered robot and get an entry."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_BLUETOOTH}, data=service_info
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "bluetooth_confirm"

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == TITLE
    assert result["data"] == {CONF_ADDRESS: ADDRESS}
    assert result["result"].unique_id == ADDRESS


@pytest.mark.usefixtures("mock_ble_device")
async def test_bluetooth_flow_cannot_connect(
    hass: HomeAssistant, service_info: BluetoothServiceInfoBleak, mock_client: MagicMock
) -> None:
    """Show an error when the discovered robot doesn't answer, and recover."""
    mock_client.get_info = AsyncMock(side_effect=WinbotConnectionError("busy"))

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_BLUETOOTH}, data=service_info
    )
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "cannot_connect"}

    mock_client.get_info = AsyncMock()
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_bluetooth_flow_not_a_winbot(hass: HomeAssistant) -> None:
    """Abort when discovery matches something that isn't a Winbot."""
    info = make_service_info("11:22:33:44:55:66", "Speaker")
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_BLUETOOTH}, data=info
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "not_supported"


async def test_bluetooth_flow_already_configured(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, service_info: BluetoothServiceInfoBleak
) -> None:
    """Abort when the discovered robot is already set up."""
    mock_config_entry.add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_BLUETOOTH}, data=service_info
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_user_flow_robot_gone(hass: HomeAssistant, service_info: BluetoothServiceInfoBleak) -> None:
    """Show cannot_connect when the robot is no longer in range on submit."""
    await _inject(hass, service_info)
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    with patch(
        "custom_components.ecovacs_winbot.config_flow.async_ble_device_from_address", return_value=None
    ):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_ADDRESS: ADDRESS})
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "cannot_connect"}


@pytest.mark.parametrize(
    ("manufacturer_data", "service_uuids"),
    [
        pytest.param(OWN_ADDRESS, [SERVICE_UUID], id="own address"),
        pytest.param(OWN_ADDRESS_REVERSED, [SERVICE_UUID], id="own address reversed"),
        pytest.param(W3_OMNI, [], id="W3 Omni"),
    ],
)
async def test_unnamed_robot_is_discovered(
    hass: HomeAssistant, manufacturer_data: dict[int, bytes], service_uuids: list[str]
) -> None:
    """Discover a robot heard without its name, by its manufacturer data."""
    await _inject(
        hass,
        make_service_info(
            OTHER_ADDRESS,
            OTHER_ADDRESS,
            manufacturer_data=manufacturer_data,
            service_uuids=service_uuids,
        ),
    )

    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert [flow["step_id"] for flow in flows] == ["bluetooth_confirm"]

    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert list(result["data_schema"].schema[CONF_ADDRESS].container) == [OTHER_ADDRESS]


@pytest.mark.parametrize(
    ("name", "manufacturer_data", "service_uuids"),
    [
        pytest.param(OTHER_ADDRESS, {0x2211: b"\x01\x02\x03\x04"}, [SERVICE_UUID], id="other data"),
        pytest.param(OTHER_ADDRESS, {}, [SERVICE_UUID], id="no data"),
        pytest.param(OTHER_ADDRESS, OWN_ADDRESS, [], id="no service"),
        pytest.param(OTHER_ADDRESS, {3115: b"GD32"}, [], id="other GigaDevice device"),
        pytest.param("WINBASE_b7oysg_0000", OWN_ADDRESS, [SERVICE_UUID], id="station"),
    ],
)
async def test_other_devices_are_not_discovered(
    hass: HomeAssistant, name: str, manufacturer_data: dict[int, bytes], service_uuids: list[str]
) -> None:
    """Ignore other devices, including the Omni station and ones that share the service."""
    info = make_service_info(
        OTHER_ADDRESS, name, manufacturer_data=manufacturer_data, service_uuids=service_uuids
    )
    await _inject(hass, info)
    assert not hass.config_entries.flow.async_progress_by_handler(DOMAIN)

    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "no_devices_found"
