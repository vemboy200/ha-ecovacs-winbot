"""Winbot status model, filled from getInfo replies and on* pushes."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from enum import StrEnum
from typing import Any

from .products import reports_battery_percent

BATTERY_STEPS = 5


class CleanMode(StrEnum):
    """Values of `type` in a clean/start command (and of cleanState.router)."""

    DEPTH = "depth"
    BORDER = "border"
    AUTO = "auto"  # Quick in the Mini 2's app
    FINE = "fine"  # Thorough in the Mini 2's app
    SPOT = "spot"
    RETURN = "return"


class Activity(StrEnum):
    """Simplified activity derived from state + motionState + router."""

    IDLE = "idle"
    CLEANING = "cleaning"
    PAUSED = "paused"
    RETURNING = "returning"
    REMOTE_CONTROL = "remote_control"


@dataclass(frozen=True, slots=True)
class WinbotStatus:
    """Last known robot status. None means not reported yet."""

    battery_level: int | None = None  # raw: 0-5 steps, or a percentage (W1 Pro)
    charging: bool | None = None
    powered: bool | None = None  # isEnergize
    battery_low: bool | None = None
    attached: bool | None = None  # adsorption (suction on)
    state: str | None = None  # raw: idle / clean / move
    trigger: str | None = None  # raw: button / app / workComplete / bpc / alert
    router: str | None = None  # raw clean mode
    motion_state: str | None = None  # working / pause
    border: int | None = None
    duration: int | None = None
    direction: str | None = None
    error_codes: tuple[int, ...] = ()
    auto_spray: bool | None = None
    volume: int | None = None  # voice volume 0-63
    out_of_water: bool | None = None  # only known from onSprayInfo
    serial_number: str | None = None
    firmware: str | None = None  # SVER
    ota_version: str | None = None  # getOTAStatus ver; matches SVER on the W2 Pro Omni
    model_id: str | None = None  # MID
    # The whole getRobotInfo section, including VVER (voice pack) and BVER (probably the Bluetooth module).
    robot_info: dict[str, Any] = field(default_factory=dict)
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def joystick_ready(self) -> bool:
        """A joystick move can start from idle or continue a manual move."""
        return self.attached is True and self.state in ("idle", "move") and not any(self.error_codes)

    @property
    def activity(self) -> Activity | None:
        """Return the simplified activity, or None if unknown."""
        if self.state is None:
            return None
        if self.state == "move":
            return Activity.REMOTE_CONTROL
        if self.state == "clean":
            if self.router == CleanMode.RETURN:
                return Activity.RETURNING
            if self.motion_state == "pause":
                return Activity.PAUSED
            return Activity.CLEANING
        return Activity.IDLE

    @property
    def is_active(self) -> bool:
        """Return True while the robot is doing something worth staying connected for."""
        return self.state in ("clean", "move")

    @property
    def finished(self) -> bool:
        """Return True if the last clean ended on its own."""
        return self.state == "idle" and self.trigger == "workComplete"

    @property
    def pad_dirty(self) -> bool:
        """Return True if the robot stopped because its wiping pad is dirty."""
        return self.state == "idle" and self.trigger == "bpc"

    @property
    def battery_percent(self) -> int | None:
        """Battery percentage; approximate on models that only report 5 steps."""
        if self.battery_level is None:
            return None
        if self.battery_level > BATTERY_STEPS or reports_battery_percent(self.model_id):
            return self.battery_level
        return self.battery_level * 100 // BATTERY_STEPS

    @property
    def firmware_version(self) -> str | None:
        """Firmware version: SVER, or getOTAStatus's ver on models without SVER (Mini 2)."""
        return self.firmware or self.ota_version


def _bool(value: Any) -> bool | None:
    if value is None:
        return None
    return str(value) not in ("0", "False", "false", "")


def apply_section(status: WinbotStatus, name: str, data: dict[str, Any]) -> WinbotStatus:
    """Return a new status with one getX / onX section applied."""
    key = name.removeprefix("get").removeprefix("set").removeprefix("on")
    changes: dict[str, Any] = {}
    if key == "BatteryInfo":
        changes = {
            "battery_level": data.get("value"),
            "charging": _bool(data.get("isCharging")),
            "powered": _bool(data.get("isEnergize")),
            "battery_low": _bool(data.get("isLow")),
        }
        if (
            changes["battery_level"] == 0
            and changes["powered"]
            and (status.model_id is None or reports_battery_percent(status.model_id))
        ):
            # The W1 Pro always sends 0 while plugged in, so keep the last reading. Also
            # skipped until the model is known: a push can arrive before the first getInfo.
            changes["battery_level"] = None
    elif key == "Adsorption":
        changes = {"attached": _bool(data.get("adsorption"))}
    elif key == "CleanInfo":
        clean_state = data.get("cleanState") or {}
        changes = {
            "state": data.get("state"),
            "trigger": data.get("trigger"),
            "router": clean_state.get("router"),
            "motion_state": clean_state.get("motionState"),
            "border": clean_state.get("border"),
            "duration": clean_state.get("duration"),
            "direction": clean_state.get("direction"),
        }
        if data.get("state") == "clean" and status.state not in ("clean", None):
            # A new clean started. The robot only reports water when the tank
            # runs dry (it said nothing after a refill, a start or a spray), so
            # assume water until it says otherwise; last time it did ~20 s in.
            changes["out_of_water"] = False
    elif key == "Error":
        changes = {"error_codes": tuple(data.get("code") or ())}
    elif key == "SprayInfo":
        changes = {"auto_spray": _bool(data.get("auto"))}
        if "water" in data:
            # water 0 = out of water (confirmed by the robot's voice prompt).
            changes["out_of_water"] = not _bool(data["water"])
    elif key == "Voice":
        changes = {"volume": data.get("value")}
    elif key == "OTAStatus":
        changes = {"ota_version": data.get("ver")}
    elif key == "RobotInfo":
        changes = {
            "serial_number": data.get("SN"),
            "firmware": data.get("SVER"),
            "model_id": data.get("MID"),
            "robot_info": dict(data),
        }
    else:
        return replace(status, extra={**status.extra, key: data})
    return replace(status, **{k: v for k, v in changes.items() if v is not None})


def apply_info(status: WinbotStatus, data: dict[str, Any]) -> WinbotStatus:
    """Apply a full getInfo reply."""
    # The model first: what the battery level means depends on it.
    for name, section in sorted(data.items(), key=lambda item: item[0] != "getRobotInfo"):
        if isinstance(section, dict):
            status = apply_section(status, name, section)
    return status


# key_count positions (docs/protocol.md). 0, 3 and 5 aren't buttons on the W2 Pro Omni.
KEY_POWER = 1
KEY_MODE = 2
KEY_CABLE_REEL = 4


@dataclass(frozen=True, slots=True)
class WinbotStats:
    """Lifetime statistics from getBuryData.

    Only the plain counters and the mapped key_count positions are named. Most other
    fields are arrays whose positions aren't decoded yet (glass_count, clean_sum, ...),
    so they're kept in raw.
    """

    charge_count: int | None = None
    no_water_count: int | None = None
    fall_count: int | None = None
    # Lifetime button presses (key_count), mapped on a W2 Pro Omni (docs/protocol.md).
    # The start/pause button isn't counted.
    power_presses: int | None = None
    mode_presses: int | None = None
    cable_reel_presses: int | None = None
    raw: dict[str, Any] = field(default_factory=dict)


def parse_stats(data: dict[str, Any]) -> WinbotStats:
    """Parse a getBuryData reply."""

    def count(key: str) -> int | None:
        value = data.get(key)
        return value if isinstance(value, int) and not isinstance(value, bool) else None

    def key(position: int) -> int | None:
        keys = data.get("key_count")
        if isinstance(keys, list) and len(keys) > position:
            value = keys[position]
            return value if isinstance(value, int) and not isinstance(value, bool) else None
        return None

    return WinbotStats(
        charge_count=count("charge_count"),
        # The W1 Pro calls it NoWaterTimes (issue #30).
        no_water_count=count("NoWaterTimes" if "NoWaterTimes" in data else "no_water_count"),
        fall_count=count("fall_count"),
        power_presses=key(KEY_POWER),
        mode_presses=key(KEY_MODE),
        cable_reel_presses=key(KEY_CABLE_REEL),
        raw=dict(data),
    )
