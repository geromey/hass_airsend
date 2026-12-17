"""Two-way link with one paired io-homecontrol motor."""
import threading

from . import info, io2w
from .box import get_box
from .device import CHANNEL_IO, Device


class Link:
    """Addresses of a motor, its key when it is known, and access to its box."""

    def __init__(self, device: Device, system_key: bytes | None = None) -> None:
        """Parse the options. Raises Io2wError if they are invalid."""
        config = device.position_config
        if not isinstance(config, dict):
            raise io2w.Io2wError("position needs the controller and motor addresses")
        hub = io2w.parse_address(config.get("controller"))
        self.motor = io2w.parse_address(config.get("motor"))
        io2w.position_request(hub, self.motor)
        address, key = io2w.parse_locator(device.spurl)
        try:
            channel = (int(device.channel["id"]), int(device.channel["source"]))
        except (KeyError, TypeError, ValueError) as err:
            raise io2w.Io2wError("position needs a channel with id and source") from err
        if channel[0] != CHANNEL_IO:
            raise io2w.Io2wError("position is only available on io-homecontrol channels")
        self.config = config
        self.box = get_box(device.spurl)
        self._target = (address, key, hub, self.motor, channel)
        self._key = system_key

    def seconds(self, option: str, default: int, minimum: int) -> int:
        """Return an interval found in the options."""
        try:
            return max(minimum, int(self.config.get(option, default)))
        except (TypeError, ValueError) as err:
            raise io2w.Io2wError(f"{option} must be a number of seconds") from err

    async def position(self) -> io2w.Position:
        """Read the position. The motors tested do not ask for the key."""
        return await self.box.read(lambda stop: io2w.read_position(*self._target, stop))

    async def ask(self, request: int) -> info.Reply:
        """Send one of the information requests."""
        return await self.box.read(
            lambda stop: info.ask(*self._target, self._key, request, stop=stop)
        )

    async def order(self, function, *args, stop: threading.Event, **kwargs):
        """Run an order of move.py, before any waiting reading."""
        return await self.box.order(
            lambda event: function(*self._target, self._key, *args, stop=event, **kwargs), stop
        )
