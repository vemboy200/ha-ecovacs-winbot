"""Cleaning mode select for Ecovacs Winbot.

The same choice as the vacuum's fan speed, as a select, so the mode can be picked from
the device page or any dashboard card (most vacuum cards don't show fan speeds).
Start uses it, and picking one mid-clean switches right away.
"""

from __future__ import annotations

from homeassistant.components.select import SelectEntity, SelectEntityDescription
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import WinbotConfigEntry, WinbotCoordinator
from .entity import WinbotEntity
from .vacuum import MODES, async_select_mode, current_mode

PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    entry: WinbotConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the cleaning mode select."""
    async_add_entities([WinbotModeSelect(entry.runtime_data)])


class WinbotModeSelect(WinbotEntity, SelectEntity):
    """Cleaning mode: what Start uses, or the mode in use while cleaning."""

    def __init__(self, coordinator: WinbotCoordinator) -> None:
        """Initialize."""
        super().__init__(coordinator, SelectEntityDescription(key="mode", translation_key="mode"))
        self._attr_options = list(MODES)

    @property
    def available(self) -> bool:
        """Needs the robot on and HA allowed to connect, like the vacuum."""
        return super().available and not self.coordinator.paused

    @property
    def current_option(self) -> str:
        """Return the mode."""
        return current_mode(self.coordinator)

    async def async_select_option(self, option: str) -> None:
        """Pick the mode; switches immediately if already cleaning."""
        await async_select_mode(self.coordinator, option)
