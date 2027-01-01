"""Vacuum entity for Ecovacs Winbot.

It really is a vacuum: suction is what holds it on the glass.

Cleaning modes are exposed as fan speeds (like Roborock does for its modes):
pick one, then Start uses it; picking one mid-clean switches right away.
The fan speed values are keys; their names are translated in strings.json.

The drive and joystick actions target this entity.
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
from .winbot.products import has_quick_and_thorough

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
# Only on models in products.QUICK_AND_THOROUGH (the Mini 2), as its app sent them (issue #37).
QUICK_AND_THOROUGH_MODES: dict[str, Mode] = {
    "quick": Mode(CleanMode.AUTO, border=False),
    "thorough": Mode(CleanMode.FINE, border=False),
}
DEFAULT_MODE = "deep"
# The mode for each cleaning mode the robot reports.
MODE_NAMES: dict[str, str] = {CleanMode.DEPTH: "deep", CleanMode.BORDER: "edge", CleanMode.SPOT: "spot"}
QUICK_AND_THOROUGH_NAMES: dict[str, str] = {CleanMode.AUTO: "quick", CleanMode.FINE: "thorough"}
# Mode names from v0.2.2 and earlier, still accepted so existing automations keep working.
OLD_MODE_NAMES: dict[str, str] = {
    "Deep": "deep",
    "Edge": "edge",
    "Spot": "spot",
    "5 minutes": "5_minutes",
    "10 minutes": "10_minutes",
}


def _modes(model_id: str | None) -> dict[str, Mode]:
    """The modes a model offers."""
    return MODES | QUICK_AND_THOROUGH_MODES if has_quick_and_thorough(model_id) else MODES


def _mode_from_status(status: WinbotStatus, model_id: str | None) -> str | None:
    """Name of the mode the robot reports, if it's one of ours."""
    if status.router == CleanMode.DEPTH and status.duration in (5, 10):
        return f"{status.duration}_minutes"
    if not status.router:
        return None
    if has_quick_and_thorough(model_id) and status.router in QUICK_AND_THOROUGH_NAMES:
        return QUICK_AND_THOROUGH_NAMES[status.router]
    return MODE_NAMES.get(status.router)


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
        self._selected = DEFAULT_MODE

    @property
    def fan_speed_list(self) -> list[str]:
        """The modes this model offers (the model id can arrive after setup)."""
        return list(_modes(self.coordinator.model_id))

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
        if self.coordinator.data.is_active and (
            current := _mode_from_status(self.coordinator.data, self.coordinator.model_id)
        ):
            return current
        return self._selected

    async def _run(self, method: str, **kwargs: Any) -> None:
        try:
            # Every vacuum command needs the robot on the glass. Picking a mode while
            # idle doesn't send anything, so it works any time.
            await self.coordinator.async_run_command(method, needs_glass=True, **kwargs)
        except WinbotError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="command_failed",
                translation_placeholders={"error": str(err)},
            ) from err

    async def _start(self, name: str) -> None:
        mode = _modes(self.coordinator.model_id)[name]
        await self._run("start", mode=mode.mode, border=mode.border, duration=mode.duration)

    async def async_start(self) -> None:
        """Start a clean in the selected mode, or resume if paused."""
        if self.coordinator.data.activity is Activity.PAUSED:
            await self._run("resume")
        else:
            await self._start(self._selected)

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

    async def async_joystick(self, direction: str, duration: float) -> None:
        """Move along the W1 Pro's heading or turn it in place."""
        await self._run("joystick", direction=direction, duration=duration)

    async def async_set_fan_speed(self, fan_speed: str, **kwargs: Any) -> None:
        """Pick the cleaning mode; switches immediately if already cleaning."""
        fan_speed = OLD_MODE_NAMES.get(fan_speed, fan_speed)
        if fan_speed not in self.fan_speed_list:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="unknown_mode",
                translation_placeholders={"mode": fan_speed, "modes": ", ".join(self.fan_speed_list)},
            )
        self._selected = fan_speed
        if self.coordinator.data.activity in (Activity.CLEANING, Activity.PAUSED):
            await self._start(fan_speed)
        else:
            self.async_write_ha_state()
