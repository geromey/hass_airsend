"""AirSend buttons."""
from typing import Any

from .device import Device, TransferResult

from homeassistant.components.button import ButtonEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.const import CONF_INTERNAL_URL

from . import DOMAIN
from .window import Result, Window, refusal_code


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    internal_url = entry.data.get(CONF_INTERNAL_URL, "")
    devices_config = entry.data.get("devices", {})
    session = async_get_clientsession(hass)
    entities = []
    for name, options in devices_config.items():
        device = Device(name, options, internal_url, session)
        if device.is_button:
            entities.append(AirSendButton(hass, device))
        if device.has_intermediate_position:
            entities.append(AirSendIntermediateButton(device))
    for coordinator in hass.data[DOMAIN][entry.entry_id]["coordinators"].values():
        if coordinator.window:
            entities.append(AirSendVentilationButton(coordinator.device, coordinator.window))
    async_add_entities(entities)


class AirSendButton(ButtonEntity):
    """Representation of an AirSend Button."""

    def __init__(self, hass: HomeAssistant, device: Device) -> None:
        self._device = device
        self._unique_id = DOMAIN + "_" + str(device.unique_channel_name) + "_button"
        self._available = True

    @property
    def unique_id(self):
        return self._unique_id

    @property
    def available(self):
        return self._available

    @property
    def should_poll(self):
        return False

    @property
    def name(self):
        return self._device.name

    @property
    def extra_state_attributes(self):
        return None

    @property
    def assumed_state(self):
        return True

    @property
    def device_info(self) -> DeviceInfo:
        return self._device.device_info

    async def async_press(self, **kwargs: Any) -> None:
        note = {"method": 1, "type": 0, "value": "TOGGLE"}
        result = await self._device.async_transfer(note, self.entity_id)
        available = result != TransferResult.NETWORK_ERROR
        if self._available != available:
            self._available = available
            self.async_write_ha_state()


class AirSendIntermediateButton(ButtonEntity):
    """Send a Profalux cover to the intermediate position stored in its motor."""

    _attr_has_entity_name = True
    _attr_translation_key = "intermediate_position"
    _attr_icon = "mdi:window-shutter-settings"
    _attr_should_poll = False

    def __init__(self, device: Device) -> None:
        self._device = device
        self._attr_unique_id = f"{DOMAIN}_{device.unique_channel_name}_intermediate"
        self._attr_device_info = device.device_info

    async def async_press(self) -> None:
        """Send the command and tell the cover that it is no longer closed."""
        note = {"method": 1, "type": 0, "value": "USERPOSITION"}
        # The addon would overwrite the state of a button it recognizes
        result = await self._device.async_transfer(note, f"{self.entity_id}_press")
        if result not in (TransferResult.SUCCESS, TransferResult.SENT):
            raise HomeAssistantError(f"AirSend command not sent: {result.value}")
        async_dispatcher_send(self.hass, self._device.signal_intermediate)


class AirSendVentilationButton(ButtonEntity):
    """Send a window to the ventilation position stored in its motor."""

    _attr_has_entity_name = True
    _attr_translation_key = "ventilation"
    _attr_icon = "mdi:air-filter"
    _attr_should_poll = False

    def __init__(self, device: Device, window: Window) -> None:
        self._device = device
        self._window = window
        self._attr_unique_id = f"{DOMAIN}_{device.unique_channel_name}_ventilation"
        self._attr_device_info = device.device_info

    async def async_press(self) -> None:
        """Send the two-way order."""
        result = await self._window.async_ventilate()
        if result is Result.REFUSED:
            code = refusal_code(self._window.refusal)
            raise HomeAssistantError(f"{self._device.name} refused the command (code {code})")
        if result not in (Result.SENT, Result.REPLACED):
            raise HomeAssistantError(f"Ventilation of {self._device.name}: {result.value}")
