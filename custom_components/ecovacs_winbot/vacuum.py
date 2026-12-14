"""Vacuum entity for Ecovacs Winbot.

It really is a vacuum: suction is what holds it on the glass.

Cleaning modes are exposed as fan speeds (like Roborock does for its modes):
pick one, then Start uses it; picking one mid-clean switches right away.
The fan speed values are keys; their names are translated in strings.json.
The mode select (select.py) shows the same choice; it lives on the coordinator.

The drive action (remote control, like the app's joystick) targets this entity.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from homeassistant.components.vacuum import (
    StateVacuumEntity,
    StateVacuumEntityDescription,
    VacuumActivity,
    VacuumEntityFeature,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import DOMAIN
from .coordinator import WinbotConfigEntry, WinbotCoordinator
from .entity import WinbotEntity
from .winbot import Activity, CleanMode, WinbotError, WinbotStatus

PARALLEL_UPDATES = 1

ACTIVITY_MAP = {
    Activity.IDLE: VacuumActivity.IDLE,
    Activity.CLEANING: VacuumActivity.CLEANING,
    Activity.PAUSED: VacuumActivity.PAUSED,
    Activity.RETURNING: VacuumActivity.RETURNING,
    Activity.REMOTE_CONTROL: VacuumActivity.CLEANING,
}


@dataclass(frozen=True)
class Mode:
    """A cleaning mode as the app sends it."""

    mode: CleanMode
    border: bool
    duration: int = 0


# Values match what the app sent (docs/protocol.md). duration is in minutes;
# 5 and 10 were both confirmed on the robot.
MODES: dict[str, Mode] = {
    "deep": Mode(CleanMode.DEPTH, border=True),
    "edge": Mode(CleanMode.BORDER, border=False),
    "spot": Mode(CleanMode.SPOT, border=False),
    "5_minutes": Mode(CleanMode.DEPTH, border=True, duration=5),
    "10_minutes": Mode(CleanMode.DEPTH, border=True, duration=10),
}
# The mode for each cleaning mode the robot reports.
MODE_NAMES: dict[str, str] = {CleanMode.DEPTH: "deep", CleanMode.BORDER: "edge", CleanMode.SPOT: "spot"}
# Mode names from v0.2.2 and earlier, still accepted so existing automations keep working.
OLD_MODE_NAMES: dict[str, str] = {
    "Deep": "deep",
    "Edge": "edge",
    "Spot": "spot",
    "5 minutes": "5_minutes",
    "10 minutes": "10_minutes",
}


def _mode_from_status(status: WinbotStatus) -> str | None:
    """Name of the mode the robot reports, if it's one of ours."""
    if status.router == CleanMode.DEPTH and status.duration in (5, 10):
        return f"{status.duration}_minutes"
    return MODE_NAMES.get(status.router) if status.router else None


def current_mode(coordinator: WinbotCoordinator) -> str:
    """Mode in use while cleaning; otherwise the mode Start will use."""
    if coordinator.data.is_active and (current := _mode_from_status(coordinator.data)):
        return current
    return coordinator.selected_mode


async def async_run(coordinator: WinbotCoordinator, method: str, **kwargs: Any) -> None:
    """Run a vacuum command, turning robot errors into Home Assistant errors."""
    try:
        # Every vacuum command needs the robot on the glass. Picking a mode while
        # idle doesn't send anything, so it works any time.
        await coordinator.async_run_command(method, needs_glass=True, **kwargs)
    except WinbotError as err:
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="command_failed",
            translation_placeholders={"error": str(err)},
        ) from err


async def async_start_mode(coordinator: WinbotCoordinator, name: str) -> None:
    """Start (or switch to) the clean for this mode."""
    mode = MODES[name]
    await async_run(coordinator, "start", mode=mode.mode, border=mode.border, duration=mode.duration)


async def async_select_mode(coordinator: WinbotCoordinator, name: str) -> None:
    """Pick the cleaning mode; switches immediately if already cleaning."""
    name = OLD_MODE_NAMES.get(name, name)
    if name not in MODES:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="unknown_mode",
            translation_placeholders={"mode": name, "modes": ", ".join(MODES)},
        )
    coordinator.selected_mode = name
    if coordinator.data.activity in (Activity.CLEANING, Activity.PAUSED):
        await async_start_mode(coordinator, name)
    # Both the vacuum's fan speed and the mode select show the choice.
    coordinator.async_update_listeners()


async def async_setup_entry(
    hass: HomeAssistant,
    entry: WinbotConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the vacuum entity."""
    async_add_entities([WinbotVacuum(entry.runtime_data)])


class WinbotVacuum(WinbotEntity, StateVacuumEntity):
    """The Winbot as a vacuum: start, pause, stop, return, spot clean, cleaning mode."""

    _attr_name = None
    _attr_supported_features = (
        VacuumEntityFeature.STATE
        | VacuumEntityFeature.START
        | VacuumEntityFeature.PAUSE
        | VacuumEntityFeature.STOP
        | VacuumEntityFeature.RETURN_HOME
        | VacuumEntityFeature.CLEAN_SPOT
        | VacuumEntityFeature.FAN_SPEED
    )

    def __init__(self, coordinator: WinbotCoordinator) -> None:
        """Initialize."""
        super().__init__(coordinator, StateVacuumEntityDescription(key="vacuum", translation_key="vacuum"))
        self._attr_fan_speed_list = list(MODES)

    @property
    def available(self) -> bool:
        """Needs the robot on and HA allowed to connect."""
        return super().available and not self.coordinator.paused

    @property
    def activity(self) -> VacuumActivity | None:
        """Return what the robot is doing."""
        data = self.coordinator.data
        if any(data.error_codes):
            return VacuumActivity.ERROR
        return ACTIVITY_MAP.get(data.activity) if data.activity else None

    @property
    def fan_speed(self) -> str | None:
        """Mode in use while cleaning; otherwise the mode Start will use."""
        return current_mode(self.coordinator)

    async def _run(self, method: str, **kwargs: Any) -> None:
        await async_run(self.coordinator, method, **kwargs)

    async def _start(self, name: str) -> None:
        await async_start_mode(self.coordinator, name)

    async def async_start(self) -> None:
        """Start a clean in the selected mode, or resume if paused."""
        if self.coordinator.data.activity is Activity.PAUSED:
            await self._run("resume")
        else:
            await self._start(self.coordinator.selected_mode)

    async def async_pause(self) -> None:
        """Pause."""
        await self._run("pause")

    async def async_stop(self, **kwargs: Any) -> None:
        """Stop."""
        await self._run("stop")

    async def async_return_to_base(self, **kwargs: Any) -> None:
        """Return (the app's return button)."""
        await self._run("return_home")

    async def async_clean_spot(self, **kwargs: Any) -> None:
        """Spot clean."""
        await self._start("spot")

    async def async_drive(self, angle: int, speed: int, duration: float) -> None:
        """Drive toward angle at speed 1 to 3 for duration seconds (the drive action; its schema limits the values)."""
        await self._run("drive", angle=angle, speed=speed, duration=duration)

    async def async_set_fan_speed(self, fan_speed: str, **kwargs: Any) -> None:
        """Pick the cleaning mode; switches immediately if already cleaning."""
        await async_select_mode(self.coordinator, fan_speed)
