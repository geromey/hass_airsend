"""Keep track of the real position of a two-way io-homecontrol cover."""
import logging
from datetime import datetime

from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers.event import async_call_later
from homeassistant.util import dt as dt_util

from . import DOMAIN, io2w
from .device import Device
from .link import Link

_LOGGER = logging.getLogger(DOMAIN)

# Seconds before the first reading after a start.
START_DELAY = 10
# Each reading wakes the motor up, which matters on a solar shutter.
DEFAULT_INTERVAL = 30 * 60
MIN_INTERVAL = 60
# First reading after a movement or a STOP, then until the position is stable.
# The motor also answers while moving. A full travel takes about a minute.
MOVE_DELAY = 10
STOP_DELAY = 6
SETTLE_DELAY = 10
SETTLE_READS = 10
# The addon may still be sending a command after having answered.
QUIET = 4
RETRY_DELAY = 60
RETRIES = 3


def motor_attributes(status: io2w.Position | None) -> dict:
    """State attributes from the last answer of the motor, when it gave them."""
    if status is None:
        return {}
    attrs = {
        "motor_moving": status.moving,
        "battery": status.battery,
        "remaining_time": status.remaining,
        "last_command_by": None if status.last_by_hub is None
        else "this_controller" if status.last_by_hub else "other_controller",
        "last_command_origin": status.origin,
    }
    return {name: value for name, value in attrs.items() if value is not None}


class PositionTracker:
    """Read the position after each command and at regular intervals.

    A failed reading keeps the last known position, marked as stale.
    """

    def __init__(self, hass: HomeAssistant, device: Device, updated: CALLBACK_TYPE) -> None:
        """Parse the options. Raises Io2wError if they are invalid."""
        self._link = Link(device)
        self._interval = self._link.seconds("interval", DEFAULT_INTERVAL, MIN_INTERVAL)
        self._hass = hass
        self._name = device.name
        self._box = self._link.box
        self._updated = updated
        self._cancel_timer: CALLBACK_TYPE | None = None
        self._task = None
        self._reading = False
        self._settle = 0
        self._failures = 0
        # Opening percentage, like everywhere in Home Assistant
        self.position: int | None = None
        self.updated_at: datetime | None = None
        self.stale = True
        self.moving: str | None = None
        # Last answer of the motor, with its battery and last command
        self.status: io2w.Position | None = None

    @callback
    def start(self, position: int | None) -> None:
        """Start from the position known before the restart."""
        self.position = position
        self._schedule(START_DELAY)

    async def stop(self) -> None:
        """Cancel the next reading and wait for the running one."""
        self._unschedule()
        if self._task is not None:
            self._task.cancel()

    @callback
    def refresh(self) -> None:
        """Read the position as soon as possible."""
        self._schedule(0)

    @callback
    def command_sent(self, moving: str | None) -> None:
        """Expect another position. The command itself proves nothing."""
        self.moving = moving
        self.stale = True
        self._settle = SETTLE_READS
        self._failures = 0
        self._schedule(MOVE_DELAY if moving else STOP_DELAY)

    @callback
    def _unschedule(self) -> None:
        if self._cancel_timer is not None:
            self._cancel_timer()
            self._cancel_timer = None

    @callback
    def _schedule(self, delay: float) -> None:
        self._unschedule()
        self._cancel_timer = async_call_later(self._hass, delay, self._due)

    @callback
    def _due(self, _now: datetime) -> None:
        self._cancel_timer = None
        if self._reading or self._box.busy or self._box.idle_seconds < QUIET:
            self._schedule(QUIET)
            return
        # The task starts immediately and may even end before being returned
        self._reading = True
        self._task = self._hass.async_create_background_task(
            self._read(), f"{DOMAIN} position {self._name}"
        )

    async def _read(self) -> None:
        try:
            delay = await self._read_once()
        finally:
            self._reading = False
        # A command sent in the meantime has already planned its own reading
        if self._cancel_timer is None:
            self._schedule(delay)
        self._updated()

    async def _read_once(self) -> float:
        """Read once and return the delay before the next reading."""
        try:
            status = await self._link.position()
        except io2w.Interrupted:
            return QUIET
        except io2w.Io2wError as err:
            return self._failed(err)
        if status.closed is None:
            return self._failed("the motor does not know its position")

        if self._failures:
            _LOGGER.info("Position of '%s' available again", self._name)
        self._failures = 0
        previous, self.position = self.position, round(100 - status.closed)
        self.status = status
        self.updated_at = dt_util.utcnow()
        self.stale = False
        reached = status.target is not None and abs(status.target - status.closed) < 1
        # A solar shutter can keep reporting the starting position throughout
        # a slow move, while already reporting a different target.
        if self._settle and not reached and (status.target is not None or previous != self.position):
            self._settle -= 1
            return SETTLE_DELAY
        self._settle = 0
        self.moving = None
        return self._interval

    def _failed(self, reason) -> float:
        """Keep the last position and choose when to try again."""
        self._failures += 1
        self.stale = True
        self.moving = None
        log = _LOGGER.warning if self._failures == 1 else _LOGGER.debug
        log("Position of '%s' not updated: %s", self._name, reason)
        return RETRY_DELAY if self._failures <= RETRIES else self._interval
