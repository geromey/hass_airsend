"""Keep track of the real position of a two-way io-homecontrol cover.

During a movement, a travel estimated from its start, its target and a speed
gives the position every second between two readings, marked as estimated.
Each reading corrects it.
"""
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta

from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.storage import Store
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
# First reading after a movement or a STOP. The box needs QUIET seconds first.
# A silent shutter answers within a second, a shutter at normal speed often
# only after about 10 s: a reading without answer is tried again soon.
MOVE_DELAY = 4
STOP_DELAY = 6
# Each request wakes the motor and uses radio time: the delay doubles after
# each reading without answer, up to MAX_MOVING_RETRY.
MOVING_RETRY = 2
MAX_MOVING_RETRY = 16
# With more seconds left, read again halfway, else just after the end.
MID_TRAVEL = 30
# The motor reports its stop about 2 s after reaching its target.
END_MARGIN = 3
MIN_READ_DELAY = 2
# Readings without answer are tried again until this long after the expected end.
TRAVEL_MARGIN = 30
# Motors that do not report whether they move: read until the position is stable.
SETTLE_DELAY = 10
SETTLE_READS = 10
# The addon may still be sending a command after having answered.
QUIET = 4
RETRY_DELAY = 60
RETRIES = 3

# Speeds in percent of the travel per second, measured on two VELUX SSL shutters
# on 19 December 2026 and on a VELUX roof window on 17 December 2026. The silent
# speed of the window is assumed from the ratio of the shutters. Readings replace
# them with learned speeds.
DEFAULT_SPEEDS = {
    "shutter": {"normal": 2.23, "silent": 1.02},
    "window": {"normal": 3.8, "silent": 1.74, "ventilation": 2.05},
}
# Share of a new measurement in a learned speed.
LEARNING_RATE = 0.5
# Two readings of one travel measure a speed when they are this far apart.
LEARN_SECONDS = 3
LEARN_PERCENT = 1.5
MIN_SPEED, MAX_SPEED = 0.2, 10.0

# Seconds between two estimated positions during a movement.
ESTIMATE_INTERVAL = 1

SPEED_STORE = f"{DOMAIN}.speeds"
SAVE_DELAY = 10


@dataclass(frozen=True)
class Travel:
    """Estimated movement, in percent of opening like Home Assistant."""

    start: datetime
    origin: float
    target: float
    speed: float  # percent per second
    mode: str | None  # learned speed it measures, None for a movement from elsewhere

    @property
    def seconds(self) -> float:
        return abs(self.target - self.origin) / self.speed

    @property
    def end(self) -> datetime:
        return self.start + timedelta(seconds=self.seconds)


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


def travel_attributes(travel: Travel | None) -> dict:
    """State attributes the dashboard uses to show the movement."""
    if travel is None:
        return {}
    return {
        "travel_from": round(travel.origin, 1),
        "travel_to": round(travel.target, 1),
        "travel_start": travel.start.isoformat(),
        "travel_end": travel.end.isoformat(),
    }


class SpeedStore:
    """Learned speeds of all covers, kept across restarts."""

    def __init__(self, hass: HomeAssistant) -> None:
        self._store = Store(hass, 1, SPEED_STORE, atomic_writes=True)
        self.data: dict[str, dict[str, float]] = {}

    @classmethod
    async def async_get(cls, hass: HomeAssistant) -> "SpeedStore":
        key = f"{DOMAIN}_speeds"
        if (speeds := hass.data.get(key)) is None:
            speeds = hass.data[key] = cls(hass)
            speeds.data = await speeds._store.async_load() or {}
        return speeds

    def save(self) -> None:
        self._store.async_delay_save(lambda: self.data, SAVE_DELAY)


class PositionTracker:
    """Read the position after each command and at regular intervals.

    A failed reading keeps the last known position, marked as stale.
    """

    def __init__(
        self, hass: HomeAssistant, device: Device, updated: CALLBACK_TYPE, window: bool = False
    ) -> None:
        """Parse the options. Raises Io2wError if they are invalid."""
        self._link = Link(device)
        self._interval = self._link.seconds("interval", DEFAULT_INTERVAL, MIN_INTERVAL)
        self._hass = hass
        self._name = device.name
        self._key = device.unique_channel_name
        self._defaults = DEFAULT_SPEEDS["window" if window else "shutter"]
        self._speeds: SpeedStore | None = None
        self._box = self._link.box
        self._updated = updated
        self._cancel_timer: CALLBACK_TYPE | None = None
        self._cancel_estimate: CALLBACK_TYPE | None = None
        self._task = None
        self._reading = False
        self._settle = 0
        self._failures = 0
        self._missed = 0
        # Last reading in motion: time, opening and target, to learn the speed
        self._last: tuple[datetime, float, float] | None = None
        # Opening percentage, like everywhere in Home Assistant: the last
        # reading, or an estimate during a movement.
        self.position: int | None = None
        self._measured: int | None = None
        self.estimated = False
        self.updated_at: datetime | None = None
        self.stale = True
        self.moving: str | None = None
        self._travel: Travel | None = None
        # Last answer of the motor, with its battery and last command
        self.status: io2w.Position | None = None

    @property
    def travel(self) -> Travel | None:
        return self._travel

    @travel.setter
    def travel(self, travel: Travel | None) -> None:
        """Estimate the position every second during the travel."""
        self._travel = travel
        if self._cancel_estimate is not None:
            self._cancel_estimate()
            self._cancel_estimate = None
        if travel is not None:
            self._cancel_estimate = async_call_later(
                self._hass, ESTIMATE_INTERVAL, self._estimate
            )

    @callback
    def _estimate(self, now: datetime) -> None:
        self._cancel_estimate = None
        travel = self._travel
        if travel is None:
            return
        seconds = travel.seconds
        share = min(1.0, (now - travel.start).total_seconds() / seconds) if seconds > 0 else 1.0
        position = round(travel.origin + (travel.target - travel.origin) * max(0.0, share))
        if share < 1:
            self._cancel_estimate = async_call_later(
                self._hass, ESTIMATE_INTERVAL, self._estimate
            )
        if position != self.position:
            self.position = position
            self.estimated = True
            self._updated()

    async def async_load(self) -> None:
        """Load the learned speeds."""
        self._speeds = await SpeedStore.async_get(self._hass)

    @callback
    def start(self, position: int | None) -> None:
        """Start from the position known before the restart."""
        self.position = self._measured = position
        self._schedule(START_DELAY)

    async def stop(self) -> None:
        """Cancel the next reading and wait for the running one."""
        self._unschedule()
        self.travel = None
        if self._task is not None:
            self._task.cancel()

    @callback
    def refresh(self) -> None:
        """Read the position as soon as possible."""
        self._schedule(0)

    @callback
    def command_sent(
        self, moving: str | None, target: int | None = None, mode: str | None = None
    ) -> None:
        """Expect another position. The command itself proves nothing.

        ``target`` is the opening asked for, and ``mode`` the speed of the
        movement: normal, silent or ventilation. With both, the position is
        estimated every second until the next readings.
        """
        self.stale = True
        self._settle = SETTLE_READS
        self._failures = 0
        self._missed = 0
        self._last = None
        self.travel = None
        if target is not None and self.position is not None and target != self.position:
            self.travel = Travel(
                dt_util.utcnow(), self.position, target, self._speed(mode), mode
            )
            moving = moving or ("opening" if target > self.position else "closing")
        self.moving = moving
        self._schedule(MOVE_DELAY if moving else STOP_DELAY)

    def _speed(self, mode: str | None) -> float:
        """Learned speed of this cover for a mode, or the default one."""
        learned = self._speeds.data.get(self._key, {}) if self._speeds else {}
        return learned.get(mode) or self._defaults.get(mode) or self._defaults["normal"]

    def _learn(self, mode: str | None, now: datetime, opening: float, target: float) -> None:
        """Update the speed of the mode with two readings of the same movement."""
        last, self._last = self._last, (now, opening, target)
        if mode is None or last is None or abs(last[2] - target) >= 0.5:
            return
        seconds = (now - last[0]).total_seconds()
        moved = abs(opening - last[1])
        if seconds < LEARN_SECONDS or moved < LEARN_PERCENT:
            return
        measured = moved / seconds
        if not MIN_SPEED <= measured <= MAX_SPEED or self._speeds is None:
            return
        speed = self._speed(mode) * (1 - LEARNING_RATE) + measured * LEARNING_RATE
        self._speeds.data.setdefault(self._key, {})[mode] = round(speed, 3)
        self._speeds.save()
        _LOGGER.debug("Speed of '%s' in %s mode: %.2f %%/s", self._name, mode, speed)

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
            if self.travel and dt_util.utcnow() < self.travel.end + timedelta(seconds=TRAVEL_MARGIN):
                # A moving shutter misses many requests: keep the estimate.
                _LOGGER.debug("Position of '%s' not read while moving: %s", self._name, err)
                self._missed += 1
                return min(MOVING_RETRY * 2 ** (self._missed - 1), MAX_MOVING_RETRY)
            return self._failed(err)
        if status.closed is None:
            return self._failed("the motor does not know its position")

        if self._failures:
            _LOGGER.info("Position of '%s' available again", self._name)
        self._failures = 0
        self._missed = 0
        now = dt_util.utcnow()
        opening = 100 - status.closed
        previous, self._measured = self._measured, round(opening)
        self.status = status
        self.updated_at = now
        self.stale = False
        if status.moving is not None:
            self._set_measured()
            return self._follow(status, opening, now)
        reached = status.target is not None and abs(status.target - status.closed) < 1
        # A solar shutter can keep reporting the starting position throughout
        # a slow move, while already reporting a different target.
        if self._settle and not reached and (status.target is not None or previous != self._measured):
            self._settle -= 1
            travel = self.travel
            if travel is None or previous != self._measured:
                self._set_measured()
                if travel is not None:
                    # The estimate goes on from this reading.
                    self.travel = Travel(now, opening, travel.target, travel.speed, travel.mode)
            # Else the estimate goes on: the same reading may be the old position.
            return SETTLE_DELAY
        self._set_measured()
        self._settle = 0
        self.moving = None
        self.travel = None
        return self._interval

    def _set_measured(self) -> None:
        self.position = self._measured
        self.estimated = False

    def _follow(self, status: io2w.Position, opening: float, now: datetime) -> float:
        """Follow a motor that reports whether it moves."""
        if not status.moving:
            self._settle = 0
            self._last = None
            self.moving = None
            self.travel = None
            return self._interval
        travel = self.travel
        target = 100 - status.target if status.target is not None else travel and travel.target
        if travel is None and self._settle <= 0:
            self._settle = SETTLE_READS  # a movement started elsewhere
        self._settle -= 1
        if target is None or self._settle < 0:
            # Moving towards an unknown place, or for too long: read later.
            self.travel = None
            self.moving = None
            return SETTLE_DELAY if self._settle >= 0 else self._interval
        # A movement from elsewhere: the remaining time gives its speed.
        mode = travel.mode if travel and abs(travel.target - target) < 0.5 else None
        if mode is None and status.remaining:
            speed = abs(target - opening) / status.remaining
            speed = min(max(speed, MIN_SPEED), MAX_SPEED)
        else:
            self._learn(mode, now, opening, target)
            speed = self._speed(mode)
        if abs(target - opening) < 0.5:
            # At the target, the stop is reported a little later.
            self.travel = None
            return END_MARGIN
        self.travel = Travel(now, opening, target, speed, mode)
        self.moving = "opening" if target > opening else "closing"
        left = self.travel.seconds
        return max(MIN_READ_DELAY, left / 2 if left > MID_TRAVEL else left + END_MARGIN)

    def _failed(self, reason) -> float:
        """Keep the last position and choose when to try again."""
        self._failures += 1
        self.stale = True
        self.moving = None
        self.travel = None
        log = _LOGGER.warning if self._failures == 1 else _LOGGER.debug
        log("Position of '%s' not updated: %s", self._name, reason)
        return RETRY_DELAY if self._failures <= RETRIES else self._interval
