"""Constants for the Ecovacs Winbot integration."""

from datetime import timedelta
from enum import StrEnum

DOMAIN = "ecovacs_winbot"

# While idle and on: backup getInfo (and reconnect if the connection dropped).
IDLE_CHECK_INTERVAL = timedelta(minutes=2)
# After this long without cleaning, a button press or a command (and not
# charging, when the robot stays on anyway), HA disconnects
# and stops checking, so the robot can switch itself off.
IDLE_RELEASE_AFTER = timedelta(minutes=15)
# While cleaning (connected): backup poll in case a push is missed.
ACTIVE_POLL_INTERVAL = timedelta(seconds=60)
# Seconds without an advertisement before HA considers the robot off.
FALLBACK_AVAILABILITY_SECONDS = 120
# Signal strength shows unknown once its advertisement is older than this. The robot stops
# advertising during a clean, so the last reading would otherwise stay up the whole clean.
RSSI_MAX_AGE_SECONDS = FALLBACK_AVAILABILITY_SECONDS

# What the robot reports as the cause of a state change (`trigger`). New ones are logged for reporting.
# bpc: the robot stopped mid-clean because its wiping pad is dirty (it says so out loud).
# The W1 Pro reports idle/alert after onError (see docs/protocol.md).
TRIGGERS = ["button", "app", "workComplete", "bpc", "alert"]

# A trigger of "app" arriving this soon after a command from Home Assistant is counted as Home
# Assistant's. The robot pushes its new state about 0.2 s after a clean command, and goes idle about
# 1.1 to 1.3 s after the last drive command (docs/protocol.md).
HA_TRIGGER_WINDOW_SECONDS = 5

EVENT_FINISHED = "finished"
EVENT_RETURNED = "returned"
EVENT_INTERRUPTED = "interrupted"
EVENT_ERROR = "error"
EVENT_STARTED = "started"
EVENT_OUT_OF_WATER = "out_of_water"
EVENT_PAD_DIRTY = "pad_dirty"
EVENT_BUMPED = "bumped"

# Remote control (the drive action). The robot stops by itself about a second after the last
# wheelMove (docs/protocol.md); a drive is capped rather than left running.
DEFAULT_SPEED = 2  # what the app sends
MAX_DRIVE_SECONDS = 10


class WinbotService(StrEnum):
    """Actions this integration registers."""

    DRIVE = "drive"


class WinbotServiceArgument(StrEnum):
    """Fields of this integration's actions."""

    ANGLE = "angle"
    SPEED = "speed"
    DURATION = "duration"
