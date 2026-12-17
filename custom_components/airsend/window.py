"""Roof windows paired in two-way mode with this Home Assistant.

A window accepts two-way orders and tells, by the lowest closure that it accepts,
whether its rain sensor is wet. The motor gives its type once, which is kept: an
integration that does not know it yet treats the window like a shutter.
"""
import asyncio
from datetime import timedelta
from enum import Enum
import logging
import threading

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from . import DOMAIN, info, io2w, move
from .device import Device
from .link import Link
from .pairing import Kind

_LOGGER = logging.getLogger(DOMAIN)

_RAIN_SENSOR = 1  # subtype
MODELS = {_RAIN_SENSOR: "Roof window with rain sensor"}

# A VELUX window raises its limit to 93 or 100 % of closure when it rains. This
# threshold comes from home_io_control.
RAIN_LIMIT = 89
RAIN_START = 20
RAIN_INTERVAL = 5 * 60
MIN_RAIN_INTERVAL = 60
RAIN_RETRY = 60
# Delay after a command, or when the box is already used.
BUSY_RETRY = 10
TRIES = 3

# A moving window acknowledged its stop within 2.3 s. Then try one-way.
HALT_TIME = 5.0

# Closure of the ventilation position, in percent: read on the tested window, and the
# limit that another VELUX window keeps in the rain. A full travel takes 27 s.
VENTILATION = 93
CHECKS = 12
CHECK_DELAY = 3

IDENTIFY_DELAY = 40
IDENTIFY_RETRY = 10 * 60


class Result(Enum):
    """What became of a two-way order."""

    SENT = "sent"              # Acknowledged by the window.
    UNCONFIRMED = "unconfirmed"  # It may or may not have been executed.
    NOT_SENT = "not_sent"      # Not heard by the window.
    REFUSED = "refused"
    REPLACED = "replaced"      # Another order came meanwhile.


_RESULTS = {
    move.Outcome.ACKNOWLEDGED: Result.SENT,
    move.Outcome.UNACKNOWLEDGED: Result.UNCONFIRMED,
    move.Outcome.SILENT: Result.NOT_SENT,
    move.Outcome.REFUSED: Result.REFUSED,
}


def refusal_code(code: int | None) -> str:
    """Return the code of a refusal as in the documentation."""
    return "missing" if code is None else f"{code:02X}"


async def _ask(link: Link, request: int) -> info.Reply:
    """Repeat a request until the motor answers. Raises Io2wError otherwise."""
    error = io2w.NoAnswer("the motor did not answer")
    for _ in range(TRIES):
        try:
            reply = await link.ask(request)
        except io2w.Interrupted:
            raise
        except io2w.Io2wError as err:
            error = err
            continue
        if reply.data is not None or reply.refusal is not None:
            return reply
    raise error


class RainCoordinator(DataUpdateCoordinator[bool | None]):
    """Read regularly whether the rain sensor keeps the window closed."""

    def __init__(self, hass: HomeAssistant, device: Device, link: Link) -> None:
        super().__init__(
            hass, _LOGGER, name=f"rain sensor of {device.name}",
            update_interval=timedelta(seconds=RAIN_START),
        )
        self._interval = link.seconds("rain_interval", RAIN_INTERVAL, MIN_RAIN_INTERVAL)
        self._device = device
        self._link = link

    async def _async_update_data(self) -> bool | None:
        box = self._link.box
        self.update_interval = timedelta(seconds=BUSY_RETRY)
        # The addon may still be sending a command after having answered
        if box.busy or box.idle_seconds < BUSY_RETRY:
            return self._unchanged()
        try:
            reply = await _ask(self._link, info.LIMIT)
        except io2w.Interrupted:
            return self._unchanged()
        except io2w.Io2wError as err:
            self.update_interval = timedelta(seconds=RAIN_RETRY)
            raise UpdateFailed(str(err)) from err
        self.update_interval = timedelta(seconds=self._interval)
        limit = None if reply.data is None else info.parse_limit(reply.data)
        if limit is None:
            raise UpdateFailed("the window did not give its limit")
        rain = limit >= RAIN_LIMIT
        if rain and self.data is False:
            # The window closes by itself
            async_dispatcher_send(self.hass, self._device.signal_moved)
        return rain

    def _unchanged(self) -> bool | None:
        """Keep the last value, or stay unknown after a failure."""
        return self.data if self.last_update_success else None


class Window:
    """Two-way orders of one window."""

    def __init__(self, hass: HomeAssistant, device: Device, link: Link, known: dict) -> None:
        self._hass = hass
        self._device = device
        self._link = link
        self._name = device.name
        self._orders = 0
        self._current: threading.Event | None = None
        self.motor_name: str | None = known["name"]
        self.refusal: int | None = None  # code of the last refusal
        self.rain: RainCoordinator | None = None
        if known["type"][1] == _RAIN_SENSOR:
            self.rain = RainCoordinator(hass, device, link)

    async def async_move(self, opening: int) -> Result:
        """Go to an opening, in percent."""
        return await self._order(move.move, opening)

    async def async_stop(self) -> Result:
        """Stop where the window is."""
        return await self._order(move.halt, duration=HALT_TIME)

    async def async_ventilate(self) -> Result:
        """Go to the ventilation position of the window.

        No one-way command is known for it. Without confirmation, the order is sent
        once more, which is harmless, then the position tells whether it worked.
        """
        result = await self._order(move.ventilate)
        if unsure := result is Result.UNCONFIRMED:
            result = await self._order(move.ventilate)
        if result is Result.REPLACED:
            return result
        async_dispatcher_send(self._hass, self._device.signal_moved)
        if unsure and result is not Result.SENT:
            return await self._ventilated(result)
        return result

    async def _ventilated(self, result: Result) -> Result:
        """Return SENT if the window stops at its ventilation position."""
        orders, previous = self._orders, None
        for _ in range(CHECKS):
            await asyncio.sleep(CHECK_DELAY)
            if self._orders != orders:
                return Result.REPLACED
            try:
                closed = (await self._link.position()).closed
            except io2w.Io2wError:  # Interrupted too: another cover has priority
                continue
            if closed is None:
                continue
            if abs(closed - VENTILATION) < 1:
                return Result.SENT
            if closed == previous:
                break
            previous = closed
        return Result.REPLACED if self._orders != orders else result

    async def _order(self, function, *args, **kwargs) -> Result:
        """Send one order. It replaces the previous one if it is still being sent."""
        if self._current:
            self._current.set()
        self._orders += 1
        stop = self._current = threading.Event()
        try:
            attempt = await self._link.order(function, *args, stop=stop, **kwargs)
            result = _RESULTS[attempt.outcome]
            if attempt.refusals:
                self.refusal = attempt.refusals[-1]
                _LOGGER.warning(
                    "'%s' refused a two-way order, code %s. Final result: %s", self._name,
                    ", ".join(map(refusal_code, attempt.refusals)), result.value,
                )
        except io2w.Interrupted:
            result = Result.REPLACED
        except io2w.Io2wError as err:
            _LOGGER.warning("Two-way order to '%s': %s", self._name, err)
            result = Result.UNCONFIRMED
        finally:
            if self._current is stop:
                self._current = None
        if stop.is_set() and result is not Result.SENT:
            return Result.REPLACED
        return result


class _KnownMotors:
    """What the motors said about themselves, to ask them only once."""

    def __init__(self, hass: HomeAssistant) -> None:
        self._store = Store(hass, 1, f"{DOMAIN}.motors", private=True, atomic_writes=True)
        self._data: dict[str, dict] = {}

    async def async_load(self) -> None:
        self._data = await self._store.async_load() or {}

    def get(self, motor: bytes) -> dict | None:
        return self._data.get(motor.hex())

    async def async_set(self, motor: bytes, kind, name: str | None) -> None:
        self._data[motor.hex()] = {"type": list(kind) if kind else None, "name": name}
        await self._store.async_save(self._data)


def is_window(kind) -> bool:
    """Return True for the type of a window."""
    return bool(kind) and kind[0] == Kind.WINDOW.value


async def async_setup_windows(hass: HomeAssistant, entry: ConfigEntry, two_way, coordinators) -> None:
    """Find the windows among the covers whose two-way key is known."""
    motors = _KnownMotors(hass)
    await motors.async_load()
    for coordinator in coordinators.values():
        device = coordinator.device
        if (key := two_way.system_key(device.position_config)) is None:
            continue
        try:
            link = Link(device, key)
            if (known := motors.get(link.motor)) is None:
                _identify_later(hass, entry, motors, device, link, IDENTIFY_DELAY, TRIES)
            elif is_window(known["type"]):
                coordinator.window = Window(hass, device, link, known)
                device.set_product(
                    link.config.get("manufacturer"), MODELS.get(known["type"][1], "Roof window")
                )
        except io2w.Io2wError as err:
            _LOGGER.error("Two-way link of '%s' not used: %s", device.name, err)


@callback
def _identify_later(hass, entry, motors, device, link, delay: float, rounds: int) -> None:
    """Ask the motor for its type, then use it as a window if it is one."""

    async def identify() -> None:
        again, left = IDENTIFY_RETRY, rounds - 1
        try:
            reply = await _ask(link, info.TYPE)
            kind = None if reply.data is None else info.parse_type(reply.data)
            name = None
            if is_window(kind):
                reply = await _ask(link, info.NAME)
                name = None if reply.data is None else info.parse_name(reply.data) or None
        except io2w.Interrupted:
            again, left = IDENTIFY_DELAY, rounds
        except io2w.Io2wError as err:
            _LOGGER.info("Type of '%s' not read: %s", device.name, err)
        else:
            await motors.async_set(link.motor, kind, name)
            if is_window(kind):
                hass.config_entries.async_schedule_reload(entry.entry_id)
            return
        if left:
            _identify_later(hass, entry, motors, device, link, again, left)

    @callback
    def due(_now) -> None:
        if link.box.busy or link.box.idle_seconds < BUSY_RETRY:
            _identify_later(hass, entry, motors, device, link, BUSY_RETRY, rounds)
            return
        entry.async_create_background_task(hass, identify(), f"{DOMAIN} type of {device.name}")

    entry.async_on_unload(async_call_later(hass, delay, due))
