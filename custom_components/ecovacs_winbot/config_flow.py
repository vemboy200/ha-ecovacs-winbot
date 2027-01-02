"""Config flow for Ecovacs Winbot."""

from __future__ import annotations

import logging
from typing import Any

import probatio

from homeassistant.components.bluetooth import (
    BluetoothServiceInfoBleak,
    async_ble_device_from_address,
    async_discovered_service_info,
)
from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_ADDRESS

from .const import DOMAIN
from .winbot import WinbotClient, WinbotError, WinbotTimeoutError
from .winbot.products import model_id_from_name

_LOGGER = logging.getLogger(__name__)

WINBOT_SERVICE_UUID = "0000fff0-0000-1000-8000-00805f9b34fb"
# The W3 Omni advertises "WINBOTE" under GigaDevice's company id (issue #47).
W3_COMPANY_ID = 3115
W3_DATA_START = b"WINBOT"


def _advertises_own_address(info: BluetoothServiceInfoBleak) -> bool:
    """Return True if the manufacturer data is the device's own address.

    Winbots have no real company id: the id's two bytes and the data together are the
    address, in normal order on the W2 Pro Omni and reversed on the W1 Pro (issue #30).
    """
    address = info.address.replace(":", "").lower()
    for company_id, data in info.manufacturer_data.items():
        advertised = company_id.to_bytes(2, "little") + data
        if address in (advertised.hex(), advertised[::-1].hex()):
            return True
    return False


def _is_winbot(info: BluetoothServiceInfoBleak) -> bool:
    name = info.name or ""
    if name.startswith("WINBOT_"):
        return True
    if name.startswith("WINBASE_"):  # the Omni station, which advertises the same service
        return False
    if info.manufacturer_data.get(W3_COMPANY_ID, b"").startswith(W3_DATA_START):
        return True
    return WINBOT_SERVICE_UUID in info.service_uuids and _advertises_own_address(info)


def _title(info: BluetoothServiceInfoBleak) -> str:
    return f"Winbot {info.address.replace(':', '')[-4:]}"


async def _async_test_connection(flow: ConfigFlow, address: str) -> str | None:
    """Connect to the robot and read its status. Return an error key, or None if it worked."""
    if (ble_device := async_ble_device_from_address(flow.hass, address, connectable=True)) is None:
        return "cannot_connect"
    client = WinbotClient(ble_device)
    try:
        await client.get_info()
    except WinbotTimeoutError:
        # Debug logging can't be turned on from the integration page before setup works (issue #47).
        _LOGGER.warning(
            "Connected to the Winbot (model id %s), but it didn't answer the status request. "
            "It sent %d bytes, starting with: %s. If this keeps happening, please report it",
            model_id_from_name(ble_device.name) or "unknown",
            client.received_bytes,
            client.first_bytes.hex(" ") or "nothing",
        )
        return "cannot_connect"
    except WinbotError:
        return "cannot_connect"
    except Exception:
        _LOGGER.exception("Unexpected error while connecting to %s", address)
        return "unknown"
    finally:
        await client.disconnect()
    return None


class WinbotConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Ecovacs Winbot."""

    VERSION = 1

    def __init__(self) -> None:
        """Initialize the flow."""
        self._discovery: BluetoothServiceInfoBleak | None = None
        self._discovered: dict[str, BluetoothServiceInfoBleak] = {}

    async def async_step_bluetooth(self, discovery_info: BluetoothServiceInfoBleak) -> ConfigFlowResult:
        """Handle a robot found by Bluetooth discovery."""
        await self.async_set_unique_id(discovery_info.address)
        self._abort_if_unique_id_configured()
        if not _is_winbot(discovery_info):
            return self.async_abort(reason="not_supported")
        self._discovery = discovery_info
        self.context["title_placeholders"] = {"name": _title(discovery_info)}
        return await self.async_step_bluetooth_confirm()

    async def async_step_bluetooth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Confirm a discovered robot."""
        assert self._discovery is not None
        errors: dict[str, str] = {}
        if user_input is not None:
            if not (error := await _async_test_connection(self, self._discovery.address)):
                return self.async_create_entry(
                    title=_title(self._discovery), data={CONF_ADDRESS: self._discovery.address}
                )
            errors["base"] = error
        self._set_confirm_only()
        return self.async_show_form(
            step_id="bluetooth_confirm",
            description_placeholders={"name": _title(self._discovery)},
            errors=errors,
        )

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Pick a robot from the ones Home Assistant can currently hear."""
        errors: dict[str, str] = {}
        if user_input is not None:
            address = user_input[CONF_ADDRESS]
            await self.async_set_unique_id(address, raise_on_progress=False)
            self._abort_if_unique_id_configured()
            if not (error := await _async_test_connection(self, address)):
                return self.async_create_entry(
                    title=_title(self._discovered[address]), data={CONF_ADDRESS: address}
                )
            errors["base"] = error

        current = self._async_current_ids(include_ignore=False)
        for info in async_discovered_service_info(self.hass, connectable=True):
            if info.address not in current and _is_winbot(info):
                self._discovered[info.address] = info
        if not self._discovered:
            return self.async_abort(reason="no_devices_found")
        return self.async_show_form(
            step_id="user",
            data_schema=probatio.Schema(
                {
                    probatio.Required(CONF_ADDRESS): probatio.In(
                        {addr: f"{_title(info)} ({addr})" for addr, info in self._discovered.items()}
                    )
                }
            ),
            errors=errors,
        )
