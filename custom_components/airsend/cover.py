"""AirSend covers."""
import logging
from typing import Any

from homeassistant.components.cover import (
    CoverDeviceClass,
    CoverEntity,
    CoverEntityFeature,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import DOMAIN
from .coordinator import AirSendCoordinator
from .device import CHANNEL_IO, TransferResult
from .io2w import Io2wError
from .position import PositionTracker, motor_attributes, travel_attributes
from .window import VENTILATION as VENTILATION_CLOSURE, Result, refusal_code

_LOGGER = logging.getLogger(DOMAIN)

CHANNEL_AOK = 880

# Highest opening shown as ventilation, in percent.
VENTILATION = 7


def _level(position: int) -> str:
    """Return the icon state of an opening: closed, 10 to 90, or open."""
    if position in (0, 100):
        return "closed" if position == 0 else "open"
    return str(min(90, max(10, int(position / 10 + 0.5) * 10)))


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up AirSend covers from a config entry."""
    coordinators: dict[str, AirSendCoordinator] = (
        hass.data[DOMAIN][entry.entry_id]["coordinators"]
    )
    entities = []
    for coordinator in coordinators.values():
        if coordinator.device.is_cover:
            entities.append(AirSendCover(hass, coordinator))
    async_add_entities(entities)


class AirSendCover(CoordinatorEntity, RestoreEntity, CoverEntity):
    """Representation of an AirSend Cover."""

    def __init__(self, hass: HomeAssistant, coordinator: AirSendCoordinator) -> None:
        super().__init__(coordinator)
        self._hass = hass
        self._device = coordinator.device
        self._unique_id = DOMAIN + "_" + str(coordinator.device.unique_channel_name) + "_cover"
        self._closed = None
        if coordinator.device.is_cover_with_position:
            self._attr_current_cover_position = 50
        if (device_class := self._device.device_class) is not None:
            try:
                self._attr_device_class = CoverDeviceClass(device_class)
            except ValueError:
                _LOGGER.error("Unknown device_class of '%s': %s", self._device.name, device_class)
        self._remember_command = self._device.has_intermediate_position or (
            self._device.channel.get("id") == CHANNEL_AOK and not self._device.is_cover_with_position
        )
        self._last_command: str | None = None
        self._tracker: PositionTracker | None = None
        if self._device.position_config is not None:
            try:
                self._tracker = PositionTracker(
                    hass, self._device, self._position_updated, window=bool(coordinator.window)
                )
            except Io2wError as err:
                _LOGGER.error("Position of '%s' not read: %s", self._device.name, err)

    @callback
    def _intermediate_sent(self) -> None:
        """Record the requested preset without inventing a measured percentage."""
        self._closed = False
        self._last_command = "favorite"
        self.async_write_ha_state()

    @callback
    def _moved(self, reason: str | None = None) -> None:
        """Read the position: rain or another entity may have moved the cover.

        After the ventilation order, the window moves to a known opening.
        """
        if reason == "ventilation":
            self._tracker.command_sent(None, 100 - VENTILATION_CLOSURE, "ventilation")
        else:
            self._tracker.command_sent(None)
        self.async_write_ha_state()

    @callback
    def _position_updated(self) -> None:
        self.async_write_ha_state()

    @property
    def unique_id(self):
        return self._unique_id

    @property
    def available(self):
        return self.coordinator.data.get("available", True)

    @property
    def should_poll(self):
        return False

    @property
    def name(self):
        return self._device.name

    @property
    def extra_state_attributes(self):
        attrs = self._device.extra_state_attributes or {}
        if self._remember_command and self._last_command:
            attrs = {**attrs, "last_command": self._last_command}
        if self._device.is_inverted:
            attrs = {**attrs, "inverted": True}
        if self._tracker:
            attrs = {
                **attrs,
                "position_stale": self._tracker.stale,
                "position_estimated": self._tracker.estimated,
                "position_updated": self._tracker.updated_at,
                **motor_attributes(self._tracker.status),
                **travel_attributes(self._tracker.travel),
            }
        return attrs or None

    @property
    def assumed_state(self):
        return True

    @property
    def supported_features(self) -> CoverEntityFeature:
        # Keep the slider available while the first motor reading is pending.
        features = super().supported_features
        if self._tracker:
            features |= CoverEntityFeature.SET_POSITION
        return features

    @property
    def current_cover_position(self) -> int | None:
        if self._tracker:
            return self._tracker.position
        return self._attr_current_cover_position

    @property
    def is_opening(self) -> bool | None:
        return self._tracker.moving == "opening" if self._tracker else None

    @property
    def is_closing(self) -> bool | None:
        return self._tracker.moving == "closing" if self._tracker else None

    @property
    def icon(self) -> str | None:
        """Return an icon of the dashboard script, or None for the usual one.

        Every icon belongs to one series: closed, ventilation, opening levels
        from 10 to 90 %, and open. A cover read in two-way shows its opening
        level, every 10 %, even while it moves. Without a position, the
        favorite position and a stop show the 50 % level. Arrows remain on
        the others while they move. Other kinds of covers keep their icon.
        """
        if self.entity_id is None:  # Read by Home Assistant before the entity is added
            return None
        kind = self.device_class
        if self.coordinator.window:
            kind = CoverDeviceClass.WINDOW
        elif kind is None and (self._remember_command or self._device.channel.get("id") == CHANNEL_IO):
            kind = CoverDeviceClass.SHUTTER
        if kind not in (CoverDeviceClass.SHUTTER, CoverDeviceClass.WINDOW):
            return None
        closed, position = self.is_closed, self.current_cover_position
        moving = self.is_opening or self.is_closing
        if self._tracker and position is not None and (moving or position > VENTILATION):
            return f"airsend:{kind.value}-{_level(position)}"
        if closed is None or moving:
            return None
        if closed:
            state = "closed"
        elif self._remember_command:
            # No position: after a stop, the motor can be anywhere
            state = "50" if self._last_command in ("favorite", "stop") else "open"
        elif position is None or position == 100:
            state = "open"
        else:
            state = "ventilation" if position <= VENTILATION else _level(position)
        return f"airsend:{kind.value}-{state}"

    @property
    def device_info(self) -> DeviceInfo:
        return self._device.device_info

    @property
    def is_closed(self):
        if self._tracker:
            position = self._tracker.position
            return None if position is None else position == 0
        if self._remember_command:
            return self._closed
        if self._device.is_async and self._hass:
            component = self._hass.states.get(self.entity_id)
            if component is not None:
                is_open_state = component.state not in ('open', 'on', 'up')
                # Invert the closed logic if needed
                self._closed = not is_open_state if self._device.is_inverted else is_open_state
        return self._closed

    async def async_added_to_hass(self):
        """Restore last known state when added to hass."""
        await super().async_added_to_hass()
        last_state = await self.async_get_last_state()
        if last_state and last_state.state not in ('unavailable', 'unknown'):
            if self._device.is_cover_with_position:
                if last_state.attributes.get('current_position') is not None:
                    self._attr_current_cover_position = last_state.attributes['current_position']
                if last_state.state == 'closed':
                    self._attr_current_cover_position = 0
                elif last_state.state == 'open':
                    self._attr_current_cover_position = 100
            if last_state.state == 'closed':
                self._closed = True
            elif last_state.state == 'open':
                self._closed = False
        if self._remember_command and last_state and last_state.state in ("open", "closed"):
            command = last_state.attributes.get("last_command")
            if command in ("open", "close", "stop") or (
                command == "favorite" and self._device.has_intermediate_position
            ):
                self._last_command = command
        if self._device.has_intermediate_position:
            self.async_on_remove(
                async_dispatcher_connect(
                    self.hass, self._device.signal_intermediate, self._intermediate_sent
                )
            )
        if self._tracker:
            await self._tracker.async_load()
            self._tracker.start(
                last_state.attributes.get("current_position") if last_state else None
            )
            self.async_on_remove(
                async_dispatcher_connect(self.hass, self._device.signal_moved, self._moved)
            )
        self.async_write_ha_state()
        # Validate reachability right after startup (bridge may still be
        # coming up after a host/VM restart) instead of waiting one interval
        await self.coordinator.async_request_refresh()

    async def async_will_remove_from_hass(self) -> None:
        """Stop reading the position."""
        if self._tracker:
            await self._tracker.stop()
        await super().async_will_remove_from_hass()

    async def async_update(self) -> None:
        """Handle homeassistant.update_entity."""
        await super().async_update()
        if self._tracker:
            self._tracker.refresh()

    async def _send(
        self, note: dict, moving: str | None = None, order=None, target: int | None = None
    ) -> bool:
        """Send a command and update availability accordingly.

        Only normal-speed commands and Stop can fall back to a one-way note.
        ``target`` is the opening asked for, to show the movement.
        """
        motor = self.coordinator.orders
        silent = bool(motor and motor.silent)
        if self._tracker and motor and (self.coordinator.window or silent):
            result = await order(motor)
            if result is Result.REPLACED:
                return False
            if result in (Result.SENT, Result.REFUSED):
                if result is Result.SENT:
                    self._tracker.command_sent(moving, target, "silent" if silent else "normal")
                else:
                    self._tracker.command_sent(None)
                self.async_write_ha_state()
                if result is Result.REFUSED:
                    code = refusal_code(motor.refusal)
                    raise HomeAssistantError(
                        f"{self._device.name} refused the command (code {code})"
                    )
                return True
            if silent and note["value"] != "STOP":
                # One-way movement would silently switch back to normal speed.
                self._tracker.command_sent(None)
                self.async_write_ha_state()
                reason = "was not sent" if result is Result.NOT_SENT else "was not confirmed"
                raise HomeAssistantError(
                    f"Silent move of {self._device.name} {reason}. Check the position."
                )
            _LOGGER.warning(
                "Two-way order to '%s' %s, using the one-way command",
                self._device.name, result.value,
            )
        elif motor:
            motor.cancel()
        # The addon overwrites the state of the entity that sent the command with
        # an assumed one. Preserve motor readings and Profalux preset commands.
        managed = self._tracker or self._device.has_intermediate_position
        sender = f"{self.entity_id}_position" if managed else self.entity_id
        result = await self._device.async_transfer(note, sender)
        available = result != TransferResult.NETWORK_ERROR
        if available != self.coordinator.data.get("available", True):
            self.coordinator.async_set_available(available)
        if not available:
            # Confirm reachability right away instead of waiting for the next probe
            await self.coordinator.async_request_refresh()
        sent = result in (TransferResult.SUCCESS, TransferResult.SENT)
        if self._tracker:
            # Even after an error, the command may have been sent
            if sent:
                self._tracker.command_sent(moving, target, "normal")
            else:
                self._tracker.command_sent(None)
            self.async_write_ha_state()
        return sent

    def _up_note(self) -> dict:
        """Return UP note, inverted if needed."""
        value = "DOWN" if self._device.is_inverted else "UP"
        return {"method": 1, "type": 0, "value": value}

    def _down_note(self) -> dict:
        """Return DOWN note, inverted if needed."""
        value = "UP" if self._device.is_inverted else "DOWN"
        return {"method": 1, "type": 0, "value": value}

    async def async_open_cover(self, **kwargs: Any) -> None:
        if await self._send(self._up_note(), "opening", lambda w: w.async_move(100), 100):
            self._last_command = "open"
            self._closed = False
            if self._device.is_cover_with_position:
                self._attr_current_cover_position = 100
            self.async_write_ha_state()

    async def async_close_cover(self, **kwargs: Any) -> None:
        if await self._send(self._down_note(), "closing", lambda w: w.async_move(0), 0):
            self._last_command = "close"
            self._closed = True
            if self._device.is_cover_with_position:
                self._attr_current_cover_position = 0
            self.async_write_ha_state()

    async def async_stop_cover(self, **kwargs: Any) -> None:
        note = {"method": 1, "type": 0, "value": "STOP"}
        if await self._send(note, order=lambda w: w.async_stop()):
            self._last_command = "stop"
            self._closed = False
            if self._device.is_cover_with_position:
                self._attr_current_cover_position = 50
            self.async_write_ha_state()

    async def async_set_cover_position(self, **kwargs: Any) -> None:
        position = int(kwargs["position"])
        # Invert position value if needed
        actual_position = (100 - position) if self._device.is_inverted else position
        note = {"method": 1, "type": 9, "value": actual_position}
        if self._tracker:
            # LEVEL uses opening percentages. Only a motor reading updates the slider.
            current = self._tracker.position
            moving = None
            if current is not None and current != position and not self._tracker.stale:
                moving = "opening" if position > current else "closing"
            await self._send(note, moving, lambda w: w.async_move(position), position)
            return
        if await self._send(note):
            self._attr_current_cover_position = position
            self._last_command = None
            self._closed = position == 0
            self.async_write_ha_state()
