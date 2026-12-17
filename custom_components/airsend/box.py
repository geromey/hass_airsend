"""Exclusive access to an AirSend box.

A box has a single radio and serves one conversation at a time. Commands sent
in parallel make it answer 500 and lose frames, and a command sent during a
two-way position reading breaks that reading. Everything local that uses the
radio therefore goes through the box lock.

Commands have priority: a waiting command asks the running reading to stop.
The serialization of commands comes from edwin-anne/hass_airsend.
"""
import asyncio
import contextlib
import threading
import time

from .io2w import box_host

# Seconds the transmitter is left free between two commands.
COMMAND_GAP = 0.3
# The addon may still be sending a one-way command after having answered: a
# two-way order would cut it.
TWO_WAY_GAP = 4

_BOXES: dict[str, "Box"] = {}


class Box:
    """Lock shared by every device using the same AirSend box."""

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._abort = threading.Event()
        self._waiting = 0
        self._last_command: float | None = None
        self._last_one_way = float("-inf")

    @property
    def busy(self) -> bool:
        """Return True while something uses the box or waits for it."""
        return self._lock.locked() or self._waiting > 0

    @property
    def command_waiting(self) -> bool:
        """Return True if a command is waiting for its turn."""
        return self._waiting > 0

    @property
    def idle_seconds(self) -> float:
        """Return the time since the last command ended."""
        if self._last_command is None:
            return float("inf")
        return time.monotonic() - self._last_command

    @contextlib.asynccontextmanager
    async def command(self, two_way: bool = False):
        """Hold the box for a command, interrupting a running reading."""
        self._waiting += 1
        self._abort.set()
        try:
            await self._lock.acquire()
        finally:
            self._waiting -= 1
            if not self._waiting:
                self._abort.clear()
        try:
            left = COMMAND_GAP - self.idle_seconds
            if two_way:
                left = max(left, TWO_WAY_GAP - (time.monotonic() - self._last_one_way))
            if left > 0:
                await asyncio.sleep(left)
            yield
        finally:
            self._last_command = time.monotonic()
            if not two_way:
                self._last_one_way = self._last_command
            self._lock.release()

    async def read(self, job):
        """Run a blocking reading in a thread while holding the box.

        ``job`` receives an event that is set when it must stop early. The box
        stays locked until the thread has really finished, even if the caller
        is cancelled: the job still has to restore the radio.
        """
        async with self._lock:
            return await _in_thread(job, _Stop(self._abort))

    async def order(self, job, stop: threading.Event):
        """Run a blocking two-way order, with the priority of a command.

        Unlike a reading, only ``stop`` or a cancellation ends it early.
        """
        async with self.command(two_way=True):
            return await _in_thread(job, stop)


async def _in_thread(job, stop):
    """Run ``job`` and wait for its real end, even if the caller is cancelled."""
    future = asyncio.get_running_loop().run_in_executor(None, job, stop)
    try:
        return await asyncio.shield(future)
    except asyncio.CancelledError:
        stop.set()
        with contextlib.suppress(Exception):
            await future
        raise


class _Stop:
    """Stop request of one reading: a waiting command or a cancellation."""

    def __init__(self, abort: threading.Event) -> None:
        self._abort = abort
        self._cancelled = threading.Event()

    def set(self) -> None:
        self._cancelled.set()

    def is_set(self) -> bool:
        return self._abort.is_set() or self._cancelled.is_set()


def get_box(spurl: str) -> Box:
    """Return the lock of the box designated by a locator."""
    key = box_host(spurl) or spurl
    return _BOXES.setdefault(key, Box())
