"""The Ecovacs Winbot integration."""

from __future__ import annotations

import voluptuous as vol

from homeassistant.components.vacuum import DOMAIN as VACUUM_DOMAIN
from homeassistant.const import CONF_ADDRESS, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv, entity_registry as er, service
from homeassistant.helpers.typing import ConfigType

from .const import DEFAULT_SPEED, DOMAIN, MAX_DRIVE_SECONDS, WinbotService, WinbotServiceArgument
from .coordinator import WinbotConfigEntry, WinbotCoordinator
from .winbot.products import (
    reports_battery_level,
    reports_charge_and_fall_counts,
    reports_charging,
    reports_plugged_in,
)

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

DRIVE_DURATION = vol.All(vol.Coerce(float), vol.Range(min=0, max=MAX_DRIVE_SECONDS))
DRIVE_SCHEMA = cv.make_entity_service_schema(
    {
        vol.Required(WinbotServiceArgument.ANGLE): vol.All(vol.Coerce(int), vol.Range(min=0, max=360)),
        vol.Optional(WinbotServiceArgument.SPEED, default=DEFAULT_SPEED): vol.All(
            vol.Coerce(int), vol.Range(min=1, max=3)
        ),
        vol.Optional(WinbotServiceArgument.DURATION, default=1): DRIVE_DURATION,
    }
)
JOYSTICK_SCHEMA = cv.make_entity_service_schema(
    {
        vol.Required(WinbotServiceArgument.DIRECTION): vol.In(("forward", "backward", "left", "right")),
        vol.Optional(WinbotServiceArgument.DURATION, default=1): DRIVE_DURATION,
    }
)

# Entity keys from earlier versions: buttons that moved into the vacuum entity,
# binary sensors that duplicated the battery and charging entities, and the
# "Let the app connect" switch, replaced by the inverted "Bluetooth connection".
RETIRED_KEYS = {
    "start",
    "start_border",
    "start_spot",
    "start_timed",
    "pause",
    "resume",
    "stop",
    "return",
    "battery_low",
    "plugged_in",
    "app_mode",
}

PLATFORMS: list[Platform] = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.EVENT,
    Platform.NUMBER,
    Platform.SENSOR,
    Platform.SWITCH,
    Platform.VACUUM,
]


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register both remote control actions."""
    service.async_register_platform_entity_service(
        hass,
        DOMAIN,
        WinbotService.DRIVE,
        entity_domain=VACUUM_DOMAIN,
        schema=DRIVE_SCHEMA,
        func="async_drive",
    )
    service.async_register_platform_entity_service(
        hass,
        DOMAIN,
        WinbotService.JOYSTICK,
        entity_domain=VACUUM_DOMAIN,
        schema=JOYSTICK_SCHEMA,
        func="async_joystick",
    )
    return True


async def async_setup_entry(hass: HomeAssistant, entry: WinbotConfigEntry) -> bool:
    """Set up a Winbot from a config entry.

    No connection is needed here: the robot is often switched off, which just
    shows as "Off" until it starts advertising again.
    """
    coordinator = WinbotCoordinator(hass, entry, entry.data[CONF_ADDRESS])
    registry = er.async_get(hass)
    retired_keys = set(RETIRED_KEYS)
    # Some models still use Battery low or Plugged in, and lack Battery, Charging or some counters.
    if not reports_battery_level(coordinator.model_id):
        retired_keys.remove("battery_low")
        retired_keys.add("battery")
    if reports_plugged_in(coordinator.model_id):
        retired_keys.remove("plugged_in")
    if not reports_charging(coordinator.model_id):
        retired_keys.add("charging")
    if not reports_charge_and_fall_counts(coordinator.model_id):
        retired_keys.update(("charge_count", "fall_count"))
    retired = {f"{coordinator.address}_{key}" for key in retired_keys}
    for reg_entry in er.async_entries_for_config_entry(registry, entry.entry_id):
        if reg_entry.unique_id in retired:
            registry.async_remove(reg_entry.entity_id)
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    coordinator.async_start()
    entry.async_on_unload(coordinator.async_shutdown)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: WinbotConfigEntry) -> bool:
    """Unload a config entry."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
