"""Tests for the Winbot entities."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
import logging
from unittest.mock import MagicMock, patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    mock_restore_cache,
    snapshot_platform,
)
from pytest_homeassistant.components.bluetooth import inject_bluetooth_service_info
from syrupy.assertion import SnapshotAssertion
import voluptuous as vol

from custom_components.ecovacs_winbot import PLATFORMS
from custom_components.ecovacs_winbot.const import (
    ACTIVE_POLL_INTERVAL,
    DOMAIN,
    IDLE_CHECK_INTERVAL,
    WinbotService,
)
from custom_components.ecovacs_winbot.winbot import CleanMode, Frame, FrameKind, WinbotError, WinbotStatus
from custom_components.ecovacs_winbot.winbot.models import parse_stats
from homeassistant.components.bluetooth import BluetoothServiceInfoBleak
from homeassistant.components.button import DOMAIN as BUTTON_DOMAIN, SERVICE_PRESS
from homeassistant.components.number import (
    ATTR_VALUE,
    DOMAIN as NUMBER_DOMAIN,
    SERVICE_SET_VALUE,
)
from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN
from homeassistant.components.vacuum import (
    ATTR_FAN_SPEED,
    ATTR_FAN_SPEED_LIST,
    DOMAIN as VACUUM_DOMAIN,
    SERVICE_CLEAN_SPOT,
    SERVICE_PAUSE,
    SERVICE_RETURN_TO_BASE,
    SERVICE_SET_FAN_SPEED,
    SERVICE_START,
    SERVICE_STOP,
    VacuumActivity,
)
from homeassistant.const import (
    ATTR_ENTITY_ID,
    SERVICE_TURN_OFF,
    SERVICE_TURN_ON,
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    Platform,
)
from homeassistant.core import HomeAssistant, State
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er

from .conftest import ADDRESS, BURY_DATA, IDLE, NAME, make_service_info

VACUUM = "vacuum.winbot_0bc4"
STATUS = "sensor.winbot_0bc4_status"
SIGNAL = "sensor.winbot_0bc4_signal_strength"
OUT_OF_WATER = "binary_sensor.winbot_0bc4_out_of_water"
AUTO_SPRAY = "switch.winbot_0bc4_automatic_spraying"
CONNECTION = "switch.winbot_0bc4_bluetooth_connection"
VOLUME = "number.winbot_0bc4_voice_volume"
SPRAY = "button.winbot_0bc4_spray"
WHEELS_FORWARD = "button.winbot_0bc4_spin_wheels_forward"
WHEELS_BACKWARD = "button.winbot_0bc4_spin_wheels_backward"
EVENT = "event.winbot_0bc4_cleaning"
CHARGE_COUNT = "sensor.winbot_0bc4_charge_count"
BUMPER = "event.winbot_0bc4_bumper"
LAST_TRIGGER = "sensor.winbot_0bc4_last_trigger"
ATTACHED = "binary_sensor.winbot_0bc4_attached_to_glass"

READY = replace(IDLE, battery_level=4, charging=False, attached=True, auto_spray=True, volume=35)
CLEANING = replace(READY, state="clean", trigger="app", router="depth", motion_state="working")
PAUSED = replace(CLEANING, motion_state="pause")


async def _setup(hass: HomeAssistant, entry: MockConfigEntry, robot: MagicMock, status: WinbotStatus) -> None:
    """Set up the entry with the robot reporting this status."""
    robot.get_info.return_value = status
    robot.status = status
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
@pytest.mark.parametrize("platform", PLATFORMS)
async def test_entities(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
    mock_config_entry: MockConfigEntry,
    mock_robot: MagicMock,
    platform: Platform,
) -> None:
    """Every entity and its state while the robot is on and idle."""
    with patch("custom_components.ecovacs_winbot.PLATFORMS", [platform]):
        await _setup(hass, mock_config_entry, mock_robot, READY)
    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


@pytest.mark.parametrize(
    ("service", "data", "method", "kwargs"),
    [
        (SERVICE_START, {}, "start", {"mode": CleanMode.DEPTH, "border": True, "duration": 0}),
        (SERVICE_PAUSE, {}, "pause", {}),
        (SERVICE_STOP, {}, "stop", {}),
        (SERVICE_RETURN_TO_BASE, {}, "return_home", {}),
        (SERVICE_CLEAN_SPOT, {}, "start", {"mode": CleanMode.SPOT, "border": False, "duration": 0}),
    ],
)
async def test_vacuum_commands(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_robot: MagicMock,
    service: str,
    data: dict[str, str],
    method: str,
    kwargs: dict[str, object],
) -> None:
    """Each vacuum action sends its command."""
    await _setup(hass, mock_config_entry, mock_robot, READY)
    assert hass.states.get(VACUUM).state == VacuumActivity.IDLE

    await hass.services.async_call(VACUUM_DOMAIN, service, {ATTR_ENTITY_ID: VACUUM, **data}, blocking=True)

    getattr(mock_robot, method).assert_awaited_once_with(**kwargs)


async def test_vacuum_mode(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_robot: MagicMock,
) -> None:
    """Picking a mode while idle only selects it; Start then uses it."""
    await _setup(hass, mock_config_entry, mock_robot, READY)

    await hass.services.async_call(
        VACUUM_DOMAIN,
        SERVICE_SET_FAN_SPEED,
        {ATTR_ENTITY_ID: VACUUM, ATTR_FAN_SPEED: "10_minutes"},
        blocking=True,
    )
    mock_robot.start.assert_not_awaited()
    assert hass.states.get(VACUUM).attributes[ATTR_FAN_SPEED] == "10_minutes"

    await hass.services.async_call(VACUUM_DOMAIN, SERVICE_START, {ATTR_ENTITY_ID: VACUUM}, blocking=True)
    mock_robot.start.assert_awaited_once_with(mode=CleanMode.DEPTH, border=True, duration=10)

    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            VACUUM_DOMAIN,
            SERVICE_SET_FAN_SPEED,
            {ATTR_ENTITY_ID: VACUUM, ATTR_FAN_SPEED: "Turbo"},
            blocking=True,
        )


async def test_vacuum_while_cleaning(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_robot: MagicMock,
) -> None:
    """While cleaning, the reported mode shows, and picking another switches right away."""
    await _setup(hass, mock_config_entry, mock_robot, CLEANING)
    state = hass.states.get(VACUUM)
    assert state.state == VacuumActivity.CLEANING
    assert state.attributes[ATTR_FAN_SPEED] == "deep"

    await hass.services.async_call(
        VACUUM_DOMAIN,
        SERVICE_SET_FAN_SPEED,
        {ATTR_ENTITY_ID: VACUUM, ATTR_FAN_SPEED: "edge"},
        blocking=True,
    )
    mock_robot.start.assert_awaited_once_with(mode=CleanMode.BORDER, border=False, duration=0)


async def test_vacuum_resumes_when_paused(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_robot: MagicMock,
) -> None:
    """Start resumes a paused clean instead of starting a new one."""
    await _setup(hass, mock_config_entry, mock_robot, PAUSED)
    assert hass.states.get(VACUUM).state == VacuumActivity.PAUSED

    await hass.services.async_call(VACUUM_DOMAIN, SERVICE_START, {ATTR_ENTITY_ID: VACUUM}, blocking=True)

    mock_robot.resume.assert_awaited_once_with()
    mock_robot.start.assert_not_awaited()


async def test_vacuum_error(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_robot: MagicMock,
) -> None:
    """Reported error codes show as the error activity."""
    await _setup(hass, mock_config_entry, mock_robot, replace(READY, error_codes=(102,)))
    assert hass.states.get(VACUUM).state == VacuumActivity.ERROR


@pytest.mark.parametrize(
    ("domain", "service", "entity_id", "data", "method", "args"),
    [
        (VACUUM_DOMAIN, SERVICE_START, VACUUM, {}, "start", ()),
        (SWITCH_DOMAIN, SERVICE_TURN_OFF, AUTO_SPRAY, {}, "set_auto_spray", (False,)),
        (SWITCH_DOMAIN, SERVICE_TURN_ON, AUTO_SPRAY, {}, "set_auto_spray", (True,)),
        (NUMBER_DOMAIN, SERVICE_SET_VALUE, VOLUME, {ATTR_VALUE: 21}, "set_volume", (21,)),
        (BUTTON_DOMAIN, SERVICE_PRESS, SPRAY, {}, "spray_once", ()),
    ],
)
async def test_commands_and_failures(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_robot: MagicMock,
    domain: str,
    service: str,
    entity_id: str,
    data: dict[str, object],
    method: str,
    args: tuple[object, ...],
) -> None:
    """Controls send their command, and a failed command is raised as a translated error."""
    await _setup(hass, mock_config_entry, mock_robot, READY)

    await hass.services.async_call(domain, service, {ATTR_ENTITY_ID: entity_id, **data}, blocking=True)
    command = getattr(mock_robot, method)
    if args:
        command.assert_awaited_once_with(*args)
    else:
        command.assert_awaited_once()

    command.side_effect = WinbotError("no reply")
    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(domain, service, {ATTR_ENTITY_ID: entity_id, **data}, blocking=True)
    assert err.value.translation_key == "command_failed"


async def test_connection_switch(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_robot: MagicMock,
) -> None:
    """Turning the connection off disconnects HA and disables the controls until it's back on."""
    await _setup(hass, mock_config_entry, mock_robot, READY)

    assert hass.states.get(CONNECTION).state == STATE_ON
    await hass.services.async_call(
        SWITCH_DOMAIN, SERVICE_TURN_OFF, {ATTR_ENTITY_ID: CONNECTION}, blocking=True
    )
    mock_robot.disconnect.assert_awaited_once()
    mock_robot.is_connected = False
    assert hass.states.get(CONNECTION).state == STATE_OFF
    for entity_id in (VACUUM, AUTO_SPRAY, VOLUME, SPRAY):
        assert hass.states.get(entity_id).state == STATE_UNAVAILABLE

    get_info_calls = mock_robot.get_info.await_count
    await hass.services.async_call(
        SWITCH_DOMAIN, SERVICE_TURN_ON, {ATTR_ENTITY_ID: CONNECTION}, blocking=True
    )
    await hass.async_block_till_done()
    assert hass.states.get(CONNECTION).state == STATE_ON
    assert hass.states.get(VACUUM).state == VacuumActivity.IDLE
    assert mock_robot.get_info.await_count == get_info_calls + 1


async def test_finished_event(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_robot: MagicMock,
) -> None:
    """The event entity fires when a clean ends on its own."""
    await _setup(hass, mock_config_entry, mock_robot, CLEANING)
    assert hass.states.get(EVENT).state == STATE_UNKNOWN

    mock_robot.get_info.return_value = replace(READY, trigger="workComplete")
    freezer.tick(ACTIVE_POLL_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    state = hass.states.get(EVENT)
    assert state.state != STATE_UNKNOWN
    assert state.attributes["event_type"] == "finished"


async def test_robot_off_and_back(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    mock_config_entry: MockConfigEntry,
    mock_robot: MagicMock,
    mock_robot_class: MagicMock,
    service_info: BluetoothServiceInfoBleak,
) -> None:
    """When the robot goes off, the status shows Off, the rest is unavailable, and both changes are logged once."""
    await _setup(hass, mock_config_entry, mock_robot, CLEANING)
    on_disconnect = mock_robot_class.call_args.kwargs["on_disconnect"]
    caplog.set_level(logging.INFO)

    # The connection drops and the robot is gone too: it went off mid-clean.
    mock_robot.is_connected = False
    with patch(
        "custom_components.ecovacs_winbot.coordinator.bluetooth.async_address_present",
        return_value=False,
    ):
        on_disconnect()
        await hass.async_block_till_done()

    assert hass.states.get(STATUS).state == "off"
    assert hass.states.get(VACUUM).state == STATE_UNAVAILABLE
    assert hass.states.get(EVENT).attributes["event_type"] == "interrupted"
    assert caplog.text.count("robot is off") == 1

    # It advertises again.
    mock_robot.get_info.return_value = READY
    inject_bluetooth_service_info(hass, service_info)
    await hass.async_block_till_done()
    assert hass.states.get(VACUUM).state == VacuumActivity.IDLE
    assert caplog.text.count("robot is back on") == 1


async def test_out_of_water_restored(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_robot: MagicMock,
) -> None:
    """Out of water is only pushed during a clean, so the last value survives a restart."""
    mock_restore_cache(hass, [State(OUT_OF_WATER, STATE_ON)])
    await _setup(hass, mock_config_entry, mock_robot, IDLE)
    assert hass.states.get(OUT_OF_WATER).state == STATE_ON


async def test_pushes(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    mock_config_entry: MockConfigEntry,
    mock_robot: MagicMock,
    mock_robot_class: MagicMock,
) -> None:
    """Pushes update the entities; errors fire the event, and unknown messages are logged for reporting."""
    await _setup(hass, mock_config_entry, mock_robot, READY)
    on_status = mock_robot_class.call_args.kwargs["on_status"]

    on_status(CLEANING, Frame(FrameKind.PUSH, "onCleanInfo", None, {}, crc_ok=True))
    await hass.async_block_till_done()
    assert hass.states.get(VACUUM).state == VacuumActivity.CLEANING

    on_status(
        replace(CLEANING, error_codes=(102,), trigger="newTrigger"),
        Frame(FrameKind.PUSH, "onNewThing", None, {"data": {"SN": "SERIAL"}}, crc_ok=True),
    )
    await hass.async_block_till_done()
    event = hass.states.get(EVENT)
    assert event.attributes["event_type"] == "error"
    assert event.attributes["error_codes"] == [102]
    assert "doesn't know yet, please report it: onNewThing" in caplog.text
    assert "doesn't know yet, please report it: newTrigger" in caplog.text
    assert "SERIAL" not in caplog.text


@pytest.mark.parametrize("source", ["button", "app"])
async def test_started_event(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_robot: MagicMock,
    mock_robot_class: MagicMock,
    source: str,
) -> None:
    """The event entity fires when a clean starts, with where it was started from."""
    await _setup(hass, mock_config_entry, mock_robot, READY)
    on_status = mock_robot_class.call_args.kwargs["on_status"]

    on_status(replace(CLEANING, trigger=source), Frame(FrameKind.PUSH, "onCleanInfo", None, {}, crc_ok=True))
    await hass.async_block_till_done()
    event = hass.states.get(EVENT)
    assert event.attributes["event_type"] == "started"
    assert event.attributes["source"] == source

    # Resuming after a pause isn't a new start.
    fired = event.state
    on_status(PAUSED, Frame(FrameKind.PUSH, "onCleanInfo", None, {}, crc_ok=True))
    on_status(CLEANING, Frame(FrameKind.PUSH, "onCleanInfo", None, {}, crc_ok=True))
    await hass.async_block_till_done()
    assert hass.states.get(EVENT).state == fired


async def test_no_started_event_on_return(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_robot: MagicMock,
    mock_robot_class: MagicMock,
) -> None:
    """Returning from idle goes idle -> clean with mode return, which isn't a new clean."""
    await _setup(hass, mock_config_entry, mock_robot, READY)
    on_status = mock_robot_class.call_args.kwargs["on_status"]

    on_status(replace(CLEANING, router="return"), Frame(FrameKind.PUSH, "onCleanInfo", None, {}, crc_ok=True))
    await hass.async_block_till_done()
    assert hass.states.get(EVENT).state == STATE_UNKNOWN

    on_status(
        replace(READY, trigger="workComplete", router="return"),
        Frame(FrameKind.PUSH, "onCleanInfo", None, {}, crc_ok=True),
    )
    await hass.async_block_till_done()
    assert hass.states.get(EVENT).attributes["event_type"] == "returned"


async def test_no_started_event_on_first_status(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_robot: MagicMock,
) -> None:
    """A clean already running when HA connects isn't reported as started."""
    await _setup(hass, mock_config_entry, mock_robot, CLEANING)
    assert hass.states.get(EVENT).state == STATE_UNKNOWN


async def test_out_of_water_event(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_robot: MagicMock,
    mock_robot_class: MagicMock,
) -> None:
    """The event entity fires once when the robot reports out of water."""
    await _setup(hass, mock_config_entry, mock_robot, CLEANING)
    on_status = mock_robot_class.call_args.kwargs["on_status"]
    dry = replace(CLEANING, out_of_water=True)

    on_status(dry, Frame(FrameKind.PUSH, "onSprayInfo", None, {}, crc_ok=True))
    await hass.async_block_till_done()
    event = hass.states.get(EVENT)
    assert event.attributes["event_type"] == "out_of_water"
    assert hass.states.get(OUT_OF_WATER).state == STATE_ON

    on_status(dry, Frame(FrameKind.PUSH, "onSprayInfo", None, {}, crc_ok=True))
    await hass.async_block_till_done()
    assert hass.states.get(EVENT).state == event.state  # not again while still out of water


async def test_pad_dirty_event(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_robot: MagicMock,
    mock_robot_class: MagicMock,
) -> None:
    """A stop because the wiping pad is dirty (bpc) fires its own event, not Done cleaning."""
    await _setup(hass, mock_config_entry, mock_robot, CLEANING)
    on_status = mock_robot_class.call_args.kwargs["on_status"]

    on_status(replace(READY, trigger="bpc"), Frame(FrameKind.PUSH, "onCleanInfo", None, {}, crc_ok=True))
    await hass.async_block_till_done()
    assert hass.states.get(EVENT).attributes["event_type"] == "pad_dirty"


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_w1_pro_alert_after_error(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    mock_config_entry: MockConfigEntry,
    mock_robot: MagicMock,
    mock_robot_class: MagicMock,
) -> None:
    """A W1 Pro reports idle/alert after onError while motionState stays working."""
    spot = replace(CLEANING, model_id="4xq430", router="spot")
    await _setup(hass, mock_config_entry, mock_robot, spot)
    on_status = mock_robot_class.call_args.kwargs["on_status"]

    fault = replace(spot, error_codes=(3035,))
    on_status(fault, Frame(FrameKind.PUSH, "onError", None, {}, crc_ok=True))
    on_status(
        replace(fault, state="idle", trigger="alert"),
        Frame(FrameKind.PUSH, "onCleanInfo", None, {}, crc_ok=True),
    )
    await hass.async_block_till_done()

    assert hass.states.get(LAST_TRIGGER).state == "alert"
    assert hass.states.get(VACUUM).state == VacuumActivity.ERROR
    event = hass.states.get(EVENT)
    assert event.attributes["event_type"] == "error"
    assert event.attributes["error_codes"] == [3035]
    assert "doesn't know yet, please report it: alert" not in caplog.text


@pytest.mark.parametrize("entity_id", [BUMPER, LAST_TRIGGER])
async def test_disabled_by_default(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    mock_robot: MagicMock,
    entity_id: str,
) -> None:
    """Entities that are rarely useful in automations are disabled by default."""
    await _setup(hass, mock_config_entry, mock_robot, READY)
    assert entity_registry.async_get(entity_id).disabled_by is er.RegistryEntryDisabler.INTEGRATION
    assert hass.states.get(entity_id) is None


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
@pytest.mark.parametrize(
    ("trigger", "state"),
    [
        ("button", "button"),
        ("app", "app"),
        ("workComplete", "work_complete"),
        ("bpc", "bpc"),
        ("new", STATE_UNKNOWN),
    ],
)
async def test_last_trigger(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_robot: MagicMock,
    trigger: str,
    state: str,
) -> None:
    """The last trigger sensor shows known triggers, and unknown for new ones (those are logged instead)."""
    await _setup(hass, mock_config_entry, mock_robot, replace(READY, trigger=trigger))
    assert hass.states.get(LAST_TRIGGER).state == state


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_last_trigger_home_assistant(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_robot: MagicMock,
    mock_robot_class: MagicMock,
) -> None:
    """An app trigger right after HA's own command shows as Home Assistant; others stay App or Home Assistant."""
    await _setup(hass, mock_config_entry, mock_robot, READY)
    on_status = mock_robot_class.call_args.kwargs["on_status"]
    push = Frame(FrameKind.PUSH, "onCleanInfo", None, {}, crc_ok=True)

    async def start(**_kwargs: object) -> None:
        mock_robot.status = CLEANING
        on_status(CLEANING, push)

    mock_robot.start.side_effect = start
    await hass.services.async_call(VACUUM_DOMAIN, SERVICE_START, {ATTR_ENTITY_ID: VACUUM}, blocking=True)
    await hass.async_block_till_done()
    assert hass.states.get(LAST_TRIGGER).state == "home_assistant"

    # A change long after HA's last command can't be told apart.
    freezer.tick(timedelta(seconds=30))
    on_status(replace(READY, trigger="app"), push)
    await hass.async_block_till_done()
    assert hass.states.get(LAST_TRIGGER).state == "app"


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_bumper_event(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_robot: MagicMock,
    mock_robot_class: MagicMock,
) -> None:
    """A collision push fires the bumper event with the robot's code, and not the cleaning event."""
    await _setup(hass, mock_config_entry, mock_robot, READY)
    on_status = mock_robot_class.call_args.kwargs["on_status"]

    on_status(READY, Frame(FrameKind.PUSH, "onCollision", None, {"data": {"direction": "br,"}}, crc_ok=True))
    await hass.async_block_till_done()
    bumper = hass.states.get(BUMPER)
    assert bumper.attributes["event_type"] == "bumped"
    assert bumper.attributes["code"] == "br,"
    assert hass.states.get(EVENT).state == STATE_UNKNOWN


async def test_reconnects_after_drop(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_robot: MagicMock,
    mock_robot_class: MagicMock,
) -> None:
    """A dropped connection while the robot is still on is picked up again right away."""
    await _setup(hass, mock_config_entry, mock_robot, CLEANING)
    on_disconnect = mock_robot_class.call_args.kwargs["on_disconnect"]
    calls = mock_robot.get_info.await_count

    on_disconnect()
    await hass.async_block_till_done()

    assert mock_robot.get_info.await_count == calls + 1
    assert hass.states.get(VACUUM).state == VacuumActivity.CLEANING


@pytest.mark.parametrize(
    ("status", "paused", "interval"),
    [
        pytest.param(READY, False, IDLE_CHECK_INTERVAL, id="idle"),
        pytest.param(CLEANING, False, ACTIVE_POLL_INTERVAL, id="cleaning"),
        pytest.param(READY, True, IDLE_CHECK_INTERVAL, id="connection_off"),
    ],
)
async def test_signal_strength(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_robot: MagicMock,
    status: WinbotStatus,
    paused: bool,
    interval: timedelta,
) -> None:
    """Signal strength is refreshed on a timer, whatever the robot is doing.

    The robot's advertisement content doesn't change while it's on, so a new
    reading alone doesn't reach the advertisement callback.
    """
    await _setup(hass, mock_config_entry, mock_robot, status)
    if paused:
        await hass.services.async_call(
            SWITCH_DOMAIN, SERVICE_TURN_OFF, {ATTR_ENTITY_ID: CONNECTION}, blocking=True
        )
    assert hass.states.get(SIGNAL).state == STATE_UNAVAILABLE  # no advertisement seen yet

    # -127 is HA's "no reading" placeholder (seen while another device held the connection): keep the last real value.
    for rssi, shown in ((-70, -70), (-75, -75), (-127, -75)):
        with patch(
            "custom_components.ecovacs_winbot.coordinator.bluetooth.async_last_service_info",
            return_value=make_service_info(ADDRESS, NAME, rssi=rssi),
        ):
            freezer.tick(interval)
            async_fire_time_changed(hass)
            await hass.async_block_till_done()
        assert hass.states.get(SIGNAL).state == str(shown)


async def test_signal_strength_goes_stale(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_robot: MagicMock,
) -> None:
    """Signal strength shows unknown once its advertisement is too old.

    The robot stops advertising during a clean, so the last reading can stay up
    the whole clean, heard by an adapter or proxy far from where the robot is now.
    """
    await _setup(hass, mock_config_entry, mock_robot, CLEANING)
    coordinator = mock_config_entry.runtime_data
    heard = 1000.0
    info = make_service_info(ADDRESS, NAME, rssi=-91, heard=heard)

    def refresh(now: float) -> None:
        with (
            patch(
                "custom_components.ecovacs_winbot.coordinator.bluetooth.async_last_service_info",
                return_value=info,
            ),
            # Bluetooth's own clock, which frozen time doesn't cover on every system.
            patch("custom_components.ecovacs_winbot.coordinator.bluetooth.MONOTONIC_TIME", return_value=now),
        ):
            coordinator._refresh_rssi()

    refresh(heard + 60)
    await hass.async_block_till_done()
    assert hass.states.get(SIGNAL).state == "-91"

    # No newer advertisement: still shown at 120 s, unknown after that.
    refresh(heard + 120)
    await hass.async_block_till_done()
    assert hass.states.get(SIGNAL).state == "-91"
    refresh(heard + 121)
    await hass.async_block_till_done()
    assert hass.states.get(SIGNAL).state == STATE_UNKNOWN

    # Advertising again (after the clean): a reading shows up again.
    info = make_service_info(ADDRESS, NAME, rssi=-52, heard=heard + 300)
    refresh(heard + 301)
    await hass.async_block_till_done()
    assert hass.states.get(SIGNAL).state == "-52"


async def test_statistics(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_robot: MagicMock,
) -> None:
    """Lifetime counters are read on connect and when charging starts, not on every check."""
    await _setup(hass, mock_config_entry, mock_robot, READY)
    assert mock_robot.get_stats.await_count == 1
    assert hass.states.get(CHARGE_COUNT).state == "31"

    freezer.tick(IDLE_CHECK_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert mock_robot.get_stats.await_count == 1

    mock_robot.get_info.return_value = replace(READY, charging=True)
    mock_robot.get_stats.return_value = parse_stats({**BURY_DATA, "charge_count": 32})
    freezer.tick(IDLE_CHECK_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert mock_robot.get_stats.await_count == 2
    assert hass.states.get(CHARGE_COUNT).state == "32"


async def test_statistics_retried(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_robot: MagicMock,
) -> None:
    """If reading the counters fails, they're read again on the next check."""
    mock_robot.get_stats.side_effect = WinbotError("no answer to getBuryData")
    await _setup(hass, mock_config_entry, mock_robot, READY)
    assert hass.states.get(CHARGE_COUNT).state == STATE_UNKNOWN

    mock_robot.get_stats.side_effect = None
    freezer.tick(IDLE_CHECK_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(CHARGE_COUNT).state == "31"


async def test_retired_entities_removed(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    mock_robot: MagicMock,
) -> None:
    """Entities from earlier versions are removed on setup."""
    mock_config_entry.add_to_hass(hass)
    old = [
        entity_registry.async_get_or_create(
            platform, "ecovacs_winbot", f"{ADDRESS}_{key}", config_entry=mock_config_entry
        )
        for platform, key in ((Platform.BUTTON, "start"), (Platform.SWITCH, "app_mode"))
    ]
    await _setup(hass, mock_config_entry, mock_robot, READY)
    for entry in old:
        assert entity_registry.async_get(entry.entity_id) is None


async def test_no_battery_level(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    mock_robot: MagicMock,
) -> None:
    """A Mini 2 has Battery low and Plugged in instead of a Battery sensor, and an old Battery sensor is removed."""
    mock_config_entry.add_to_hass(hass)
    old_battery = entity_registry.async_get_or_create(
        Platform.SENSOR, "ecovacs_winbot", f"{ADDRESS}_battery", config_entry=mock_config_entry
    )
    with patch(
        "custom_components.ecovacs_winbot.coordinator.bluetooth.async_last_service_info",
        return_value=make_service_info(ADDRESS, "WINBOT_zbsb7p_0001"),
    ):
        await _setup(
            hass,
            mock_config_entry,
            mock_robot,
            replace(READY, battery_level=None, battery_low=False, powered=True),
        )

    assert entity_registry.async_get(old_battery.entity_id) is None
    battery_low = entity_registry.async_get_entity_id(
        Platform.BINARY_SENSOR, "ecovacs_winbot", f"{ADDRESS}_battery_low"
    )
    assert battery_low is not None
    assert hass.states.get(battery_low).state == STATE_OFF
    plugged_in = entity_registry.async_get_entity_id(
        Platform.BINARY_SENSOR, "ecovacs_winbot", f"{ADDRESS}_plugged_in"
    )
    assert plugged_in is not None
    assert hass.states.get(plugged_in).state == STATE_ON


async def test_w1_pro_battery_entities(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    mock_robot: MagicMock,
) -> None:
    """A W1 Pro has Battery in percent and Plugged in, and an old Charging sensor is removed."""
    mock_config_entry.add_to_hass(hass)
    old_charging = entity_registry.async_get_or_create(
        Platform.BINARY_SENSOR, "ecovacs_winbot", f"{ADDRESS}_charging", config_entry=mock_config_entry
    )
    with patch(
        "custom_components.ecovacs_winbot.coordinator.bluetooth.async_last_service_info",
        return_value=make_service_info(ADDRESS, "WINBOT_4xq430_0001"),
    ):
        await _setup(
            hass,
            mock_config_entry,
            mock_robot,
            replace(READY, model_id="4xq430", battery_level=85, charging=None, powered=False),
        )

    assert entity_registry.async_get(old_charging.entity_id) is None
    for platform, key, state in (
        (Platform.SENSOR, "battery", "85"),
        (Platform.BINARY_SENSOR, "plugged_in", STATE_OFF),
    ):
        entity_id = entity_registry.async_get_entity_id(platform, "ecovacs_winbot", f"{ADDRESS}_{key}")
        assert entity_id is not None
        assert hass.states.get(entity_id).state == state
    assert not entity_registry.async_get_entity_id(
        Platform.BINARY_SENSOR, "ecovacs_winbot", f"{ADDRESS}_battery_low"
    )


async def test_w1_pro_statistics(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    mock_robot: MagicMock,
) -> None:
    """A W1 Pro only has Out of water count, and old Charge count and Fall count sensors are removed."""
    mock_config_entry.add_to_hass(hass)
    old = [
        entity_registry.async_get_or_create(
            Platform.SENSOR, "ecovacs_winbot", f"{ADDRESS}_{key}", config_entry=mock_config_entry
        )
        for key in ("charge_count", "fall_count")
    ]
    mock_robot.get_stats.return_value = parse_stats({"NoWaterTimes": 3, "cleanCount": 12})
    with patch(
        "custom_components.ecovacs_winbot.coordinator.bluetooth.async_last_service_info",
        return_value=make_service_info(ADDRESS, "WINBOT_4xq430_0001"),
    ):
        await _setup(hass, mock_config_entry, mock_robot, replace(READY, model_id="4xq430"))

    for entry in old:
        assert entity_registry.async_get(entry.entity_id) is None
    no_water = entity_registry.async_get_entity_id(
        Platform.SENSOR, "ecovacs_winbot", f"{ADDRESS}_no_water_count"
    )
    assert no_water is not None
    assert hass.states.get(no_water).state == "3"


async def test_joystick(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_robot: MagicMock,
) -> None:
    """The relative action reads the model from getInfo and leaves Drive alone."""
    await _setup(hass, mock_config_entry, mock_robot, replace(READY, model_id="4xq430"))
    for direction, duration in (("forward", None), ("backward", 0), ("left", 0.5), ("right", 10)):
        data = {ATTR_ENTITY_ID: VACUUM, "direction": direction}
        if duration is not None:
            data["duration"] = duration
        await hass.services.async_call(DOMAIN, WinbotService.JOYSTICK, data, blocking=True)
        mock_robot.joystick.assert_awaited_with(
            direction=direction, duration=1.0 if duration is None else duration
        )
    mock_robot.drive.assert_not_awaited()
    mock_robot.stop.assert_not_awaited()

    mock_robot.joystick.side_effect = WinbotError("no answer to move")
    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(DOMAIN, WinbotService.JOYSTICK, data, blocking=True)
    assert err.value.translation_key == "command_failed"


@pytest.mark.parametrize(
    "data",
    [
        {},
        {"direction": "up"},
        {"direction": "left", "duration": -1},
        {"direction": "right", "duration": 10.1},
        {"direction": "forward", "angle": 90},
        {"direction": "backward", "speed": 2},
    ],
)
async def test_joystick_invalid(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_robot: MagicMock,
    data: dict[str, object],
) -> None:
    """Only relative directions and a duration of 0 to 10 seconds are valid."""
    await _setup(hass, mock_config_entry, mock_robot, replace(READY, model_id="4xq430"))
    with pytest.raises(vol.Invalid):
        await hass.services.async_call(
            DOMAIN, WinbotService.JOYSTICK, {ATTR_ENTITY_ID: VACUUM, **data}, blocking=True
        )
    mock_robot.joystick.assert_not_awaited()


@pytest.mark.parametrize(
    ("status", "key"),
    [
        (replace(READY, model_id="b7oysg"), "joystick_unsupported"),
        (replace(READY, model_id="zbsb7p"), "joystick_unsupported"),
        (replace(READY, attached=False), "not_on_glass"),
        (replace(READY, attached=None), "joystick_unavailable"),
        (replace(READY, error_codes=(3035,)), "joystick_unavailable"),
        (CLEANING, "joystick_unavailable"),
        (PAUSED, "joystick_unavailable"),
    ],
)
async def test_joystick_refreshes_before_moving(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_robot: MagicMock,
    status: WinbotStatus,
    key: str,
) -> None:
    """Use the latest status even on an open connection and never cancel a clean."""
    await _setup(hass, mock_config_entry, mock_robot, replace(READY, model_id="4xq430"))
    mock_robot.get_info.return_value = status
    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            DOMAIN, WinbotService.JOYSTICK, {ATTR_ENTITY_ID: VACUUM, "direction": "forward"}, blocking=True
        )
    assert err.value.translation_key == key
    mock_robot.joystick.assert_not_awaited()
    mock_robot.stop.assert_not_awaited()


async def test_drive(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_robot: MagicMock,
) -> None:
    """The drive action drives, using the app's speed and one second when they're left out."""
    await _setup(hass, mock_config_entry, mock_robot, READY)

    await hass.services.async_call(
        DOMAIN, WinbotService.DRIVE, {ATTR_ENTITY_ID: VACUUM, "angle": 90}, blocking=True
    )
    mock_robot.drive.assert_awaited_once_with(angle=90, speed=2, duration=1.0)

    await hass.services.async_call(
        DOMAIN,
        WinbotService.DRIVE,
        {ATTR_ENTITY_ID: VACUUM, "angle": 45, "speed": 3, "duration": 0},
        blocking=True,
    )
    mock_robot.drive.assert_awaited_with(angle=45, speed=3, duration=0.0)

    mock_robot.drive.side_effect = WinbotError("no reply")
    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(
            DOMAIN, WinbotService.DRIVE, {ATTR_ENTITY_ID: VACUUM, "angle": 90}, blocking=True
        )
    assert err.value.translation_key == "command_failed"


@pytest.mark.parametrize(
    "data",
    [
        {"angle": 361},
        {"angle": -1},
        {"angle": 90, "speed": 4},
        {"angle": 90, "speed": 0},
        {"angle": 90, "duration": 11},
        {"speed": 2},
    ],
)
async def test_drive_invalid(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_robot: MagicMock,
    data: dict[str, object],
) -> None:
    """The drive action only takes angles 0 to 360, speeds 1 to 3 and up to 10 seconds."""
    await _setup(hass, mock_config_entry, mock_robot, READY)

    with pytest.raises(vol.Invalid):
        await hass.services.async_call(
            DOMAIN, WinbotService.DRIVE, {ATTR_ENTITY_ID: VACUUM, **data}, blocking=True
        )
    mock_robot.drive.assert_not_awaited()


@pytest.mark.parametrize(
    ("domain", "service", "data", "method"),
    [
        (VACUUM_DOMAIN, SERVICE_START, {}, "start"),
        (VACUUM_DOMAIN, SERVICE_PAUSE, {}, "pause"),
        (VACUUM_DOMAIN, SERVICE_STOP, {}, "stop"),
        (VACUUM_DOMAIN, SERVICE_RETURN_TO_BASE, {}, "return_home"),
        (VACUUM_DOMAIN, SERVICE_CLEAN_SPOT, {}, "start"),
        (DOMAIN, WinbotService.DRIVE, {"angle": 90}, "drive"),
    ],
)
async def test_needs_glass(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_robot: MagicMock,
    domain: str,
    service: str,
    data: dict[str, object],
    method: str,
) -> None:
    """Vacuum commands and driving are refused while the robot isn't attached to the glass."""
    await _setup(hass, mock_config_entry, mock_robot, replace(READY, attached=False))

    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(domain, service, {ATTR_ENTITY_ID: VACUUM, **data}, blocking=True)
    assert err.value.translation_key == "not_on_glass"
    getattr(mock_robot, method).assert_not_awaited()


async def test_needs_glass_unknown(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_robot: MagicMock,
) -> None:
    """While attachment is unknown, nothing is refused."""
    await _setup(hass, mock_config_entry, mock_robot, replace(READY, attached=None))

    await hass.services.async_call(VACUUM_DOMAIN, SERVICE_START, {ATTR_ENTITY_ID: VACUUM}, blocking=True)
    mock_robot.start.assert_awaited_once()
    assert hass.states.get(SPRAY).state != STATE_UNAVAILABLE


async def test_needs_glass_asks_again(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_robot: MagicMock,
) -> None:
    """A stale "not attached" is checked with the robot before a command is refused."""
    await _setup(hass, mock_config_entry, mock_robot, replace(READY, attached=False))
    # Put on the glass, but the suction push was missed.
    mock_robot.get_info.return_value = READY
    mock_robot.status = READY

    await hass.services.async_call(VACUUM_DOMAIN, SERVICE_START, {ATTR_ENTITY_ID: VACUUM}, blocking=True)
    mock_robot.start.assert_awaited_once()
    assert hass.states.get(ATTACHED).state == STATE_ON


async def test_attached_unknown_when_robot_stops_answering(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_robot: MagicMock,
    mock_robot_class: MagicMock,
) -> None:
    """Attached becomes unknown on a dropped link or a failed check, instead of keeping an old value."""
    await _setup(hass, mock_config_entry, mock_robot, replace(READY, attached=False))
    assert hass.states.get(ATTACHED).state == STATE_OFF
    mock_robot.get_info.side_effect = WinbotError("no answer to getInfo")

    mock_robot_class.call_args.kwargs["on_disconnect"]()
    await hass.async_block_till_done()

    assert hass.states.get(ATTACHED).state == STATE_UNKNOWN
    # Unknown isn't refused, so a start goes through to the robot.
    mock_robot.get_info.side_effect = None
    mock_robot.get_info.return_value = replace(READY, attached=None)
    await hass.services.async_call(VACUUM_DOMAIN, SERVICE_START, {ATTR_ENTITY_ID: VACUUM}, blocking=True)
    mock_robot.start.assert_awaited_once()


async def test_mode_off_the_glass(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_robot: MagicMock,
) -> None:
    """The cleaning mode can be picked while the robot isn't on the glass."""
    await _setup(hass, mock_config_entry, mock_robot, replace(READY, attached=False))

    await hass.services.async_call(
        VACUUM_DOMAIN, SERVICE_SET_FAN_SPEED, {ATTR_ENTITY_ID: VACUUM, ATTR_FAN_SPEED: "edge"}, blocking=True
    )
    assert hass.states.get(VACUUM).attributes[ATTR_FAN_SPEED] == "edge"


async def test_old_mode_names(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_robot: MagicMock,
) -> None:
    """Mode names from v0.2.2 and earlier still work in set_fan_speed."""
    await _setup(hass, mock_config_entry, mock_robot, READY)

    await hass.services.async_call(
        VACUUM_DOMAIN,
        SERVICE_SET_FAN_SPEED,
        {ATTR_ENTITY_ID: VACUUM, ATTR_FAN_SPEED: "10 minutes"},
        blocking=True,
    )
    assert hass.states.get(VACUUM).attributes[ATTR_FAN_SPEED] == "10_minutes"


async def test_mini_2_quick_and_thorough(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_robot: MagicMock,
) -> None:
    """A Mini 2 also has Quick (auto) and Thorough (fine), and shows them while cleaning."""
    with patch(
        "custom_components.ecovacs_winbot.coordinator.bluetooth.async_last_service_info",
        return_value=make_service_info(ADDRESS, "WINBOT_zbsb7p_0001"),
    ):
        await _setup(hass, mock_config_entry, mock_robot, replace(CLEANING, router="fine"))
    state = hass.states.get(VACUUM)
    assert state.attributes[ATTR_FAN_SPEED_LIST] == [
        "deep",
        "edge",
        "spot",
        "5_minutes",
        "10_minutes",
        "quick",
        "thorough",
    ]
    assert state.attributes[ATTR_FAN_SPEED] == "thorough"

    await hass.services.async_call(
        VACUUM_DOMAIN, SERVICE_SET_FAN_SPEED, {ATTR_ENTITY_ID: VACUUM, ATTR_FAN_SPEED: "quick"}, blocking=True
    )
    mock_robot.start.assert_awaited_once_with(mode=CleanMode.AUTO, border=False, duration=0)


async def test_no_quick_and_thorough_on_other_models(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_robot: MagicMock,
) -> None:
    """Other models don't offer Quick and Thorough, and their auto isn't shown as Quick."""
    await _setup(hass, mock_config_entry, mock_robot, replace(CLEANING, router="auto"))
    state = hass.states.get(VACUUM)
    assert "quick" not in state.attributes[ATTR_FAN_SPEED_LIST]
    assert state.attributes[ATTR_FAN_SPEED] == "deep"  # the selected mode

    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            VACUUM_DOMAIN,
            SERVICE_SET_FAN_SPEED,
            {ATTR_ENTITY_ID: VACUUM, ATTR_FAN_SPEED: "thorough"},
            blocking=True,
        )


async def test_spray_follows_glass(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_robot: MagicMock,
    mock_robot_class: MagicMock,
) -> None:
    """The Spray button is unavailable off the glass and comes back when suction turns on."""
    await _setup(hass, mock_config_entry, mock_robot, replace(READY, attached=False))
    assert hass.states.get(SPRAY).state == STATE_UNAVAILABLE
    assert hass.states.get(VACUUM).state == VacuumActivity.IDLE  # it still shows status

    on_status = mock_robot_class.call_args.kwargs["on_status"]
    on_status(
        replace(READY, attached=True),
        Frame(FrameKind.PUSH, "onAdsorption", None, {}, crc_ok=True),
    )
    await hass.async_block_till_done()
    assert hass.states.get(SPRAY).state != STATE_UNAVAILABLE


async def test_wheel_buttons_off_the_glass_only(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_robot: MagicMock,
    mock_robot_class: MagicMock,
) -> None:
    """The wheel-cleaning buttons spin the treads, and are unavailable while the robot is on the glass."""
    await _setup(hass, mock_config_entry, mock_robot, replace(READY, attached=False))

    for entity_id, direction in ((WHEELS_FORWARD, "forward"), (WHEELS_BACKWARD, "backward")):
        await hass.services.async_call(
            BUTTON_DOMAIN, SERVICE_PRESS, {ATTR_ENTITY_ID: entity_id}, blocking=True
        )
        mock_robot.spin_wheels.assert_awaited_with(direction=direction)

    on_status = mock_robot_class.call_args.kwargs["on_status"]
    on_status(
        replace(READY, attached=True),
        Frame(FrameKind.PUSH, "onAdsorption", None, {}, crc_ok=True),
    )
    await hass.async_block_till_done()
    assert hass.states.get(WHEELS_FORWARD).state == STATE_UNAVAILABLE
    assert hass.states.get(WHEELS_BACKWARD).state == STATE_UNAVAILABLE
