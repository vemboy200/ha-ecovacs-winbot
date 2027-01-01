"""Connection manager for one Winbot.

HA stays connected while the robot is on, so it gets every push (start,
error, finished) the moment it happens, however the clean was started. After
15 minutes with nothing happening HA lets go and stops checking, so the robot
can switch itself off; it reconnects when the robot comes back on or a control
is used. The robot accepts one Bluetooth connection at a time, so turning the "Bluetooth connection"
switch off makes HA let go for the ECOVACS HOME app or any other device. Whether the robot is on comes
from its advertisements.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
import dataclasses
import logging
import time
from typing import TypedDict

from bleak_retry_connector import NO_RSSI_VALUE

from homeassistant.components import bluetooth
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

from .const import (
    ACTIVE_POLL_INTERVAL,
    DOMAIN,
    EVENT_BUMPED,
    EVENT_ERROR,
    EVENT_FINISHED,
    EVENT_INTERRUPTED,
    EVENT_OUT_OF_WATER,
    EVENT_PAD_DIRTY,
    EVENT_RETURNED,
    EVENT_STARTED,
    FALLBACK_AVAILABILITY_SECONDS,
    HA_TRIGGER_WINDOW_SECONDS,
    IDLE_CHECK_INTERVAL,
    IDLE_RELEASE_AFTER,
    RSSI_MAX_AGE_SECONDS,
    TRIGGERS,
)
from .winbot import (
    CleanMode,
    Frame,
    WinbotClient,
    WinbotError,
    WinbotStats,
    WinbotStatus,
    WinbotTimeoutError,
    redact,
)
from .winbot.products import has_relative_joystick, model_id_from_name, model_name

_LOGGER = logging.getLogger(__name__)

type WinbotConfigEntry = ConfigEntry[WinbotCoordinator]

# Push messages seen so far (docs/protocol.md). Anything else gets logged as a warning.
KNOWN_PUSHES = {"onBatteryInfo", "onCleanInfo", "onAdsorption", "onGlassType", "onSprayInfo", "onCollision"}


class ModelFields(TypedDict, total=False):
    """The device registry's model fields."""

    model: str
    model_id: str


def device_model(model_id: str | None) -> ModelFields:
    """Return the device registry's model fields for a model id ("Winbot" if it isn't known)."""
    if not model_id:
        return {"model": "Winbot"}
    return {"model": model_name(model_id) or "Winbot", "model_id": model_id}


class WinbotCoordinator(DataUpdateCoordinator[WinbotStatus]):
    """Keep track of one robot: awake/asleep, connection, status, events."""

    config_entry: WinbotConfigEntry

    def __init__(self, hass: HomeAssistant, entry: WinbotConfigEntry, address: str) -> None:
        """Initialize."""
        super().__init__(hass, _LOGGER, config_entry=entry, name=DOMAIN, update_interval=None)
        self.address = address
        self.awake = bluetooth.async_address_present(hass, address, connectable=True)
        self.paused = (
            False  # True = Bluetooth connection switched off: HA lets go so another device can connect
        )
        # True = idle long enough that HA let go so the robot can switch itself off.
        self.released = False
        # True after "off" was logged, so "back on" is logged once to match.
        self._logged_off = False
        self._last_activity = time.monotonic()
        self.client: WinbotClient | None = None
        self._lock = asyncio.Lock()
        self._unsubs: list[CALLBACK_TYPE] = []
        self._active_poll: CALLBACK_TYPE | None = None
        self._event_listeners: list[Callable[[str, dict[str, object] | None], None]] = []
        self.data = WinbotStatus()
        self.stats = WinbotStats()
        # Lifetime counters only change with a clean or a charge, so they're read on
        # connect and after those, not on every status check.
        self._stats_due = True
        self.rssi: int | None = None
        # When the advertisement behind self.rssi was heard (Bluetooth's monotonic clock).
        self._rssi_time: float | None = None
        # Whether the last "app" trigger came from Home Assistant (the robot reports the app and
        # HA alike). Only known when it arrived right after HA's own command on the same connection.
        self.trigger_from_ha = False
        self._command_time: float | None = None
        self.model_id = self._initial_model_id()
        self._device_info_written: tuple[str | None, ...] = (None, None, None)
        self._rssi_written: tuple[int | None, float] = (None, 0.0)

    def _initial_model_id(self) -> str | None:
        """Read the model id from the advertised name, or from the device registry while the robot is off."""
        info = bluetooth.async_last_service_info(self.hass, self.address, connectable=True)
        if info and (model_id := model_id_from_name(info.name)):
            return model_id
        device = dr.async_get(self.hass).async_get_device_by_identifier(
            (DOMAIN, self.address), self.config_entry.entry_id
        )
        return device.model_id if device else None

    # Lifecycle

    @callback
    def async_start(self) -> None:
        """Start listening for advertisements."""
        bluetooth.async_set_fallback_availability_interval(
            self.hass, self.address, FALLBACK_AVAILABILITY_SECONDS
        )
        self._unsubs.append(
            bluetooth.async_register_callback(
                self.hass,
                self._async_on_advertisement,
                bluetooth.BluetoothCallbackMatcher(address=self.address, connectable=True),
                bluetooth.BluetoothScanningMode.ACTIVE,
            )
        )
        self._unsubs.append(
            bluetooth.async_track_unavailable(
                self.hass, self._async_on_unavailable, self.address, connectable=True
            )
        )
        # Backup status check, and a reconnect if the connection dropped. A timer,
        # because HA only calls _async_on_advertisement when the advertisement
        # content changes, and the robot's doesn't while it sits idle.
        self._unsubs.append(async_track_time_interval(self.hass, self._async_idle_tick, IDLE_CHECK_INTERVAL))
        if self.awake:
            self._schedule_check()

    @property
    def current_rssi(self) -> int | None:
        """The signal, or None if the robot hasn't been heard lately.

        The robot stops advertising during a clean, so the last reading can be
        from long ago, heard by an adapter or proxy far from where the robot is now.
        """
        if self._rssi_time is None or bluetooth.MONOTONIC_TIME() - self._rssi_time > RSSI_MAX_AGE_SECONDS:
            return None
        return self.rssi

    @callback
    def _refresh_rssi(self) -> None:
        """Show the signal of the latest advertisement, or none once it's too old.

        Needed on a timer: HA doesn't call _async_on_advertisement when only the signal changed.
        """
        if not self.awake:
            return
        info = bluetooth.async_last_service_info(self.hass, self.address, connectable=True)
        if info:
            # An advertisement without a reading (-127) still shows the robot is advertising.
            self._rssi_time = info.time
            if info.rssi != NO_RSSI_VALUE:
                self.rssi = info.rssi
        if self.current_rssi != self._rssi_written[0]:
            self._rssi_written = (self.current_rssi, time.monotonic())
            self.async_update_listeners()

    @callback
    def _async_idle_tick(self, _now: object) -> None:
        self._refresh_rssi()
        if not self.awake or self.data.is_active:  # the active poll covers cleaning
            return
        if self.released or self.paused:
            return
        if self.data.charging:
            # Stay connected while it charges. Letting go isn't needed: it switches
            # itself off once full even while connected (docs/protocol.md). The idle
            # clock starts when it's unplugged.
            self._mark_active()
        elif time.monotonic() - self._last_activity >= IDLE_RELEASE_AFTER.total_seconds():
            self._release()
            return
        self._schedule_check()

    @callback
    def _release(self) -> None:
        """Let go of the idle robot so it can switch itself off."""
        _LOGGER.debug(
            "%s: idle for %s, letting go so the robot can switch off", self.address, IDLE_RELEASE_AFTER
        )
        self.released = True
        if self.client:
            self.config_entry.async_create_background_task(
                self.hass, self.client.disconnect(), f"{DOMAIN} release {self.address}"
            )
        self.async_update_listeners()

    @callback
    def _mark_active(self) -> None:
        """Something happened (cleaning, a button press, a command): restart the idle clock."""
        self._last_activity = time.monotonic()
        self.released = False

    async def async_shutdown(self) -> None:
        """Stop everything and disconnect."""
        await super().async_shutdown()
        for unsub in self._unsubs:
            unsub()
        self._unsubs.clear()
        self._stop_active_poll()
        if self.client:
            await self.client.disconnect()

    # Events (finished / returned / interrupted / error)

    @callback
    def async_add_event_listener(
        self, listener: Callable[[str, dict[str, object] | None], None]
    ) -> CALLBACK_TYPE:
        """Listen for robot events. Returns an unsubscribe callback."""
        self._event_listeners.append(listener)
        return lambda: self._event_listeners.remove(listener)

    @callback
    def _fire(self, event_type: str, attributes: dict[str, object] | None = None) -> None:
        _LOGGER.debug("%s: event %s %s", self.address, event_type, attributes)
        for listener in list(self._event_listeners):
            listener(event_type, attributes)

    # Bluetooth callbacks

    @callback
    def _async_on_advertisement(
        self, service_info: bluetooth.BluetoothServiceInfoBleak, change: bluetooth.BluetoothChange
    ) -> None:
        if self.client:
            self.client.set_ble_device(service_info.device)
        self._rssi_time = service_info.time
        if service_info.rssi != NO_RSSI_VALUE:
            # -127 means HA has no reading, not a real signal; keep the last real one.
            self.rssi = service_info.rssi
        was_awake, self.awake = self.awake, True
        if not was_awake:
            if self._logged_off:
                _LOGGER.info("%s: robot is back on", self.address)
                self._logged_off = False
            else:
                _LOGGER.debug("%s: robot is on", self.address)
            self._mark_active()
            self._stats_due = True
            self._rssi_written = (self.current_rssi, time.monotonic())
            self.async_update_listeners()
            self._schedule_check()
            return
        self._maybe_write_rssi()

    @callback
    def _maybe_write_rssi(self) -> None:
        """Update entities when the signal moved by 3 dB or more, or every 60 s.

        Advertisements arrive several times a second; writing state on each one would flood the recorder.
        """
        last_rssi, last_time = self._rssi_written
        now = time.monotonic()
        rssi = self.current_rssi
        if rssi is None or (last_rssi is not None and abs(rssi - last_rssi) < 3 and now - last_time < 60):
            return
        self._rssi_written = (rssi, now)
        self.async_update_listeners()

    @callback
    def _async_on_unavailable(self, _service_info: bluetooth.BluetoothServiceInfoBleak) -> None:
        if self._connected:
            return  # still talking to it; advertisements may pause while connected
        self._mark_off()

    @callback
    def _mark_off(self) -> None:
        if not self.awake:
            return
        # Info, not warning: switching itself off after a few idle minutes is normal.
        _LOGGER.info(
            "%s: robot is off or out of range (no advertisements), its entities are unavailable", self.address
        )
        self._logged_off = True
        if self.data.is_active:
            self._fire(EVENT_INTERRUPTED)
        self.awake = False
        self.async_update_listeners()

    @callback
    def _on_unexpected_disconnect(self) -> None:
        _LOGGER.debug("%s: connection dropped", self.address)
        self._stop_active_poll()
        if not self.hass.is_running:
            return  # HA shutting down closed it; the robot didn't go anywhere
        if not bluetooth.async_address_present(self.hass, self.address, connectable=True):
            # The unavailable callback was skipped while connected, so check here.
            self._mark_off()
            return
        self._forget_attached()
        self._schedule_check()  # get back in
        self.async_update_listeners()

    @callback
    def _forget_attached(self) -> None:
        """Make "attached to the glass" unknown while the robot isn't answering.

        Suction changes are only pushed. If one is missed while the link is down, a stale
        "not attached" would keep refusing commands after the robot was put on the glass.
        """
        if self.data.attached is None:
            return
        self.data = dataclasses.replace(self.data, attached=None)
        if self.client is not None:
            self.client.status = dataclasses.replace(self.client.status, attached=None)
        self.async_update_listeners()

    @callback
    def _on_status(self, status: WinbotStatus, frame: Frame) -> None:
        """Handle a push from the robot."""
        if frame.command == "onCleanInfo":  # cleaning, or a button press; battery pushes don't count
            self._mark_active()
        if frame.command == "onCollision":
            # Always "br," so far, whichever edge or bumper was hit (docs/protocol.md).
            self._fire(EVENT_BUMPED, {"code": frame.data.get("direction")})
        if frame.command not in KNOWN_PUSHES:
            # Still learning the protocol (errors especially): make new messages easy to spot and report.
            _LOGGER.warning(
                "Winbot sent a message this integration doesn't know yet, please report it: %s %s",
                frame.command,
                redact(frame.body),
            )
        self._handle_new_status(status)

    # Core logic

    @property
    def _connected(self) -> bool:
        return self.client is not None and self.client.is_connected

    @property
    def connected(self) -> bool:
        """Return True while HA holds the Bluetooth connection."""
        return self._connected

    @callback
    def _forget_trigger_source(self) -> None:
        """On a new connection: the app may have used the robot while HA wasn't connected."""
        self.trigger_from_ha = False
        self._command_time = None

    @callback
    def _handle_new_status(self, status: WinbotStatus) -> None:
        old = self.data
        if (status.state, status.trigger) != (old.state, old.trigger):
            self.trigger_from_ha = (
                status.trigger == "app"
                and self._command_time is not None
                and time.monotonic() - self._command_time <= HA_TRIGGER_WINDOW_SECONDS
            )
        if status.error_codes != old.error_codes and any(status.error_codes):
            # Error codes aren't mapped to meanings yet; log them with the context we have.
            _LOGGER.warning(
                "Winbot reported error codes %s (state %s, trigger %s, mode %s)",
                list(status.error_codes),
                status.state,
                status.trigger,
                status.router,
            )
            if old.state is not None:  # not on the first status after setup, or every restart would fire it
                self._fire(EVENT_ERROR, {"error_codes": list(status.error_codes)})
        if status.trigger is not None and status.trigger != old.trigger and status.trigger not in TRIGGERS:
            _LOGGER.warning(
                "Winbot reported a trigger this integration doesn't know yet, please report it: %s (state %s)",
                status.trigger,
                status.state,
            )
        if (status.finished and not old.finished) or (status.charging and old.charging is False):
            self._stats_due = True
        if status.state == "clean" and old.state not in ("clean", None) and status.router != CleanMode.RETURN:
            # A new clean, from the robot's button or from the app or HA (both report "app").
            # A return from idle also goes idle -> clean, with mode "return"; that isn't a start (#7).
            self._fire(EVENT_STARTED, {"source": status.trigger})
        if status.out_of_water and not old.out_of_water:
            self._fire(EVENT_OUT_OF_WATER)
        if status.finished and not old.finished and old.state is not None:
            # A return also ends with workComplete. Its idle push already shows
            # the previous cleaning mode, so tell them apart by the old one.
            self._fire(EVENT_RETURNED if old.router == CleanMode.RETURN else EVENT_FINISHED)
        if status.pad_dirty and not old.pad_dirty and old.state is not None:
            self._fire(EVENT_PAD_DIRTY)
        self.async_set_updated_data(status)
        self._update_device_info(status)
        if status.is_active:
            self._mark_active()
            self._start_active_poll()
        else:
            self._stop_active_poll()

    @callback
    def _schedule_check(self) -> None:
        if self.paused or self.released:
            return
        self.config_entry.async_create_background_task(
            self.hass, self._async_check(), f"{DOMAIN} check {self.address}", eager_start=True
        )

    async def _async_check(self) -> None:
        """Connect if needed, ask for the full status, then decide whether to stay."""
        if self._lock.locked():
            return
        async with self._lock:
            try:
                client = self._get_client()
                fresh = not client.is_connected
                status = await client.get_info()
            except WinbotTimeoutError as err:
                _LOGGER.debug("%s: status check failed: %s", self.address, err)
                # The link can stay open after the robot stops answering (seen on a
                # Mini 2 unplugged on the glass, #7). Close it so the next check reconnects.
                self._forget_attached()
                if self.client is not None and self.client.is_connected:
                    await self.client.disconnect()
                return
            except WinbotError as err:
                _LOGGER.debug("%s: status check failed: %s", self.address, err)
                self._forget_attached()
                return
            if fresh:
                self._forget_trigger_source()
            self._handle_new_status(status)
            if self._stats_due:
                await self._async_read_stats(client)

    async def _async_read_stats(self, client: WinbotClient) -> None:
        try:
            self.stats = await client.get_stats()
        except WinbotError as err:
            _LOGGER.debug("%s: reading statistics failed: %s", self.address, err)
            return
        self._stats_due = False
        self.async_update_listeners()

    def _get_client(self) -> WinbotClient:
        if self.client is not None and self.client.is_connected:
            # The robot stops advertising while connected, so HA's Bluetooth
            # stack may no longer know the device; the open connection still works.
            return self.client
        ble_device = bluetooth.async_ble_device_from_address(self.hass, self.address, connectable=True)
        if ble_device is None:
            raise WinbotError("robot not in range of a connectable Bluetooth adapter or proxy")
        if self.client is None:
            self.client = WinbotClient(
                ble_device, on_status=self._on_status, on_disconnect=self._on_unexpected_disconnect
            )
        else:
            self.client.set_ble_device(ble_device)
        return self.client

    @callback
    def _start_active_poll(self) -> None:
        if self._active_poll is None:
            self._active_poll = async_track_time_interval(
                self.hass, self._async_active_poll_tick, ACTIVE_POLL_INTERVAL
            )

    @callback
    def _async_active_poll_tick(self, _now: object) -> None:
        self._refresh_rssi()
        self._schedule_check()

    @callback
    def _stop_active_poll(self) -> None:
        if self._active_poll:
            self._active_poll()
            self._active_poll = None

    @callback
    def _update_device_info(self, status: WinbotStatus) -> None:
        if status.model_id:
            self.model_id = status.model_id
        info = (status.serial_number, status.firmware_version, status.model_id)
        if not any(info) or info == self._device_info_written:
            return
        self._device_info_written = info
        # get_or_create updates the existing device and avoids the deprecated async_get_device lookup.
        dr.async_get(self.hass).async_get_or_create(
            config_entry_id=self.config_entry.entry_id,
            identifiers={(DOMAIN, self.address)},
            serial_number=status.serial_number,
            sw_version=status.firmware_version,
            **device_model(status.model_id),
        )

    # Used by entities

    async def async_run_command(
        self, method: str, *args: object, needs_glass: bool = False, **kwargs: object
    ) -> None:
        """Run a client command (connecting first if needed).

        needs_glass: refuse while the robot reports it isn't attached to the glass (suction
        off), like the app. The W1 Pro joystick also checks for a confirmed attachment
        and an idle or manually driven robot before starting a new sequence.
        """
        if self.paused:
            raise WinbotError("the Bluetooth connection switch is off")
        self._mark_active()
        async with self._lock:
            client = self._get_client()
            fresh = not client.is_connected
            joystick = method == "joystick"
            if fresh or joystick:
                # Refresh under the command lock. A queued joystick press must use the
                # current attachment, error and cleaning state, even on an open link.
                status = await client.get_info()
                if fresh:
                    self._forget_trigger_source()
                self._handle_new_status(status)
            elif needs_glass and self.data.attached is False:
                # Suction changes are only pushed, so a missed one leaves this stale:
                # ask again before refusing (#7).
                try:
                    self._handle_new_status(await client.get_info())
                except WinbotError as err:
                    _LOGGER.debug("%s: refreshing before %s failed: %s", self.address, method, err)
                    self._forget_attached()
            if needs_glass and self.data.attached is False:
                raise ServiceValidationError(translation_domain=DOMAIN, translation_key="not_on_glass")
            if joystick:
                if not has_relative_joystick(self.model_id):
                    raise ServiceValidationError(
                        translation_domain=DOMAIN, translation_key="joystick_unsupported"
                    )
                if not self.data.joystick_ready:
                    raise ServiceValidationError(
                        translation_domain=DOMAIN, translation_key="joystick_unavailable"
                    )
            self._command_time = time.monotonic()
            try:
                await getattr(client, method)(*args, **kwargs)
            finally:
                # A drive lasts up to 10 s, and the robot goes idle about a second after it.
                self._command_time = time.monotonic()
        # The robot pushes onCleanInfo after clean commands; this covers a late push.
        self._handle_new_status(client.status)

    async def async_set_paused(self, paused: bool) -> None:
        """Pause (True) or resume (False) HA's use of the connection."""
        self.paused = paused
        if paused:
            self._stop_active_poll()
            if self.client:
                await self.client.disconnect()
        else:
            self._mark_active()
            if self.awake:
                self._schedule_check()
        self.async_update_listeners()
