"""Winbot model names, looked up by the robot's model id.

The robot reports a model id (`MID` in getInfo, and the middle part of its
advertised name `WINBOT_<mid>_<nnnn>`). It's Ecovacs's product class id: a random
code per product and sales region, so the same robot has several. The names below
come from Ecovacs's product catalog, as saved in the ecovacs-deebot.js project
(library/productIotMap.json, 2026-11-22). Only b7oysg has been seen on a real
robot by us so far; zbsb7p (Mini 2) was reported working by a user. New models
need a new line here.
"""

from __future__ import annotations

import re

MODEL_NAMES: dict[str, str] = {
    "uh38qp": "Glassbot W1 Pro",
    "2pj946": "Winbot 920",
    "yu7oqr": "Winbot 920",
    "zr4mqt": "Winbot Lite",
    "05uq5v": "Winbot Mini",
    "6q6ctd": "Winbot Mini",
    "crso4a": "Winbot Mini",
    "ng8bmy": "Winbot Mini",
    "p4ol9u": "Winbot Mini",
    "zbsb7p": "Winbot Mini 2",
    "988he2": "Winbot Neo",
    "ti6dec": "Winbot Neo Mini",
    "19xe25": "Winbot W1 Pro",
    "4xq430": "Winbot W1 Pro",
    "62uooe": "Winbot W1 Pro",
    "gcmyi7": "Winbot W1 Pro",
    "63y3bt": "Winbot W1s",
    "g83vm7": "Winbot W1s",
    "ru2qdd": "Winbot W1s",
    "xjkrto": "Winbot W1s",
    "yephu9": "Winbot W2",
    "81gpyd": "Winbot W2 Omni",
    "ind025": "Winbot W2 Omni",
    "83bpgj": "Winbot W2 Pro",
    "9x9pbo": "Winbot W2 Pro",
    "28ds68": "Winbot W2 Pro Omni",
    "2nps8i": "Winbot W2 Pro Omni",
    "b7oysg": "Winbot W2 Pro Omni",
    "y3z7xf": "Winbot W2 Pro Omni",
    "zqswe5": "Winbot W2 Pro Omni 7-11",
    "780627": "Winbot W2s",
    "v50csw": "Winbot W2s Omni",
    "99iw23": "Winbot W3 Omni",
}

# Models whose getBatteryInfo has no battery level (`value`), only isLow,
# isCharging and isEnergize. The Mini 2 runs on mains with only a backup battery,
# and its isEnergize follows the plug (issue #7).
NO_BATTERY_LEVEL: frozenset[str] = frozenset({"zbsb7p"})

# Models whose battery level is a percentage instead of 5 steps, and which never send
# isCharging. isEnergize follows the plug, and the level is always 0 while plugged in.
# Its statistics have no charge or fall count.
# Reported for 4xq430 (issue #30); the other ids are assumed to be the same robot.
WINBOT_W1_PRO: frozenset[str] = frozenset({"19xe25", "4xq430", "62uooe", "gcmyi7"})

# Models whose app adds `ts` (Unix time) and `seq` (a counter) to every clean command, and
# windowType "inner" to Spot. Without ts and seq, the Mini 2 switches to auto about 0.1 s after
# a mode change (issue #37). The W2 Pro Omni's app sends neither.
MINI_2_CLEAN: frozenset[str] = frozenset({"zbsb7p"})

# Models whose app has the Quick (auto) and Thorough (fine) modes (issue #37).
QUICK_AND_THOROUGH: frozenset[str] = frozenset({"zbsb7p"})

_ADVERTISED_NAME = re.compile(r"^WINBOT_([0-9a-z]+)_")


def model_name(model_id: str | None) -> str | None:
    """Return the model name for a model id, or None if it isn't known."""
    return MODEL_NAMES.get(model_id) if model_id else None


def reports_battery_level(model_id: str | None) -> bool:
    """Return False for models known not to report a battery level."""
    return model_id not in NO_BATTERY_LEVEL


def reports_battery_percent(model_id: str | None) -> bool:
    """Return True for models known to report the battery level as a percentage."""
    return model_id in WINBOT_W1_PRO


def reports_charging(model_id: str | None) -> bool:
    """Return False for models known not to send isCharging."""
    return model_id not in WINBOT_W1_PRO


def reports_charge_and_fall_counts(model_id: str | None) -> bool:
    """Return False for models known not to count charges and falls."""
    return model_id not in WINBOT_W1_PRO


def reports_plugged_in(model_id: str | None) -> bool:
    """Return True for models whose isEnergize is known to follow the plug (it stays 1 on the W2 Pro Omni)."""
    return model_id in NO_BATTERY_LEVEL or model_id in WINBOT_W1_PRO


def sends_clean_like_mini_2(model_id: str | None) -> bool:
    """Return True for models whose clean commands carry ts, seq, and windowType for Spot."""
    return model_id in MINI_2_CLEAN


def has_relative_joystick(model_id: str | None) -> bool:
    """Return True for models whose joystick uses move with a relative direction."""
    return model_id in WINBOT_W1_PRO


def has_quick_and_thorough(model_id: str | None) -> bool:
    """Return True for models with the Quick (auto) and Thorough (fine) modes."""
    return model_id in QUICK_AND_THOROUGH


def model_id_from_name(name: str | None) -> str | None:
    """Return the model id in an advertised name like WINBOT_<mid>_<nnnn>."""
    if name and (match := _ADVERTISED_NAME.match(name)):
        return match.group(1)
    return None
