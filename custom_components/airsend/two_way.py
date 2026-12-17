"""Keep the two-way controller of this Home Assistant and its motors.

The file lives in .storage, readable by Home Assistant only, and is part of its
backups. Losing it means pairing the motors again.
"""
import secrets

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store

from . import DOMAIN
from .pairing import new_controller

_VERSION = 1


def _channel_key(channel: dict) -> str:
    return f"{channel.get('id')}_{channel.get('source')}"


class TwoWayStore:
    """Controller address, its secret key, and the motors that received it."""

    def __init__(self, store: Store, data: dict | None) -> None:
        self._store = store
        self._data = data or {}

    @classmethod
    async def async_load(cls, hass: HomeAssistant) -> "TwoWayStore":
        """Read the file. Creates nothing."""
        store = Store(hass, _VERSION, f"{DOMAIN}.two_way", private=True, atomic_writes=True)
        return cls(store, await store.async_load())

    async def async_controller(self) -> tuple[bytes, bytes]:
        """Return the controller address and key, created and saved once."""
        if "key" not in self._data:
            self._data = {
                "controller": new_controller().hex(),
                "key": secrets.token_bytes(16).hex(),
                "motors": {},
            }
            await self._store.async_save(self._data)
        return bytes.fromhex(self._data["controller"]), bytes.fromhex(self._data["key"])

    def _motor(self, channel: dict) -> dict:
        return self._data.get("motors", {}).get(_channel_key(channel), {})

    def pending(self, channel: dict) -> bytes | None:
        """Return the motor of an unfinished pairing, which may hold the key."""
        motor = self._motor(channel)
        return bytes.fromhex(motor["address"]) if motor and not motor["paired"] else None

    def system_key(self, position) -> bytes | None:
        """Return the key if this controller is the one of these options."""
        controller = position.get("controller") if isinstance(position, dict) else None
        if not isinstance(controller, str) or controller.lower() != self._data.get("controller"):
            return None
        return bytes.fromhex(self._data["key"])

    async def async_set_motor(
        self, channel: dict, address: bytes, paired: bool, manufacturer: str | None = None
    ) -> None:
        """Save the motor of a cover. Unpaired motors are not used."""
        known = self._motor(channel)
        if not manufacturer and known.get("address") == address.hex():
            manufacturer = known.get("manufacturer")
        motor = {"address": address.hex(), "paired": paired}
        if manufacturer:
            motor["manufacturer"] = manufacturer
        self._data["motors"][_channel_key(channel)] = motor
        await self._store.async_save(self._data)

    async def async_forget_motor(self, channel: dict) -> None:
        """Forget a motor that is not the expected one."""
        self._data["motors"].pop(_channel_key(channel), None)
        await self._store.async_save(self._data)

    def with_position(self, options: dict) -> dict:
        """Add the addresses of a paired motor, unless airsend.yaml has some."""
        motor = self._motor(options.get("channel") or {})
        if not motor.get("paired") or "position" in options:
            return options
        position = {"controller": self._data["controller"], "motor": motor["address"]}
        if "manufacturer" in motor:
            position["manufacturer"] = motor["manufacturer"]
        return {**options, "position": position}
