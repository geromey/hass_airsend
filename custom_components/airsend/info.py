"""Read what a paired two-way motor says about itself, through an AirSend Duo.

It only sends the requests below, and the proof of the two-way key when the motor
asks for it. None of them moves a cover or writes to the motor.
"""
from dataclasses import dataclass
import logging

from . import io2w, pairing
from .io2w import Io2wError

_LOGGER = logging.getLogger("airsend")

NAME, PRODUCT, TYPE = 0x50, 0x54, 0x56
# Lowest closure that the motor accepts now, which a rain sensor raises.
LIMIT = 0x25
# Data sent with each request.
REQUESTS = {NAME: b"", PRODUCT: b"", TYPE: b"", LIMIT: bytes(3)}

# The name and the type take 34 bytes on air, more than a position. The box reads
# multiples of four. The radio has one length for both directions: below READ, it
# would stop receiving before the box reads the answer.
READ = 36
SENT = 37
WAIT = 1.0


@dataclass(frozen=True)
class Reply:
    """Outcome of one request. The frames contain the addresses."""

    request: int
    codes: tuple[str, ...]
    frames: tuple[bytes, ...]

    def _data(self, command: int) -> bytes | None:
        last = self.frames[-1] if self.frames else None
        return last[9:] if last and last[8] == command else None

    @property
    def data(self) -> bytes | None:
        """Content of the expected answer, or None without this answer."""
        return self._data(self.request + 1)

    @property
    def refusal(self) -> bytes | None:
        """Error code of the motor. 0x08 means that it does not know the request."""
        return self._data(0xFE)


def ask(
    address, key: bytes, hub: bytes, motor: bytes, channel: tuple[int, int],
    system_key: bytes, request: int, stop=None,
) -> Reply:
    """Send one request once, then one proof if the motor asks for it.

    No answer does not mean that the motor lacks the request: it may be the radio.
    """
    if request not in REQUESTS:
        raise Io2wError("this request is not a reading")
    body = pairing._frame(0x40, 0x20, motor, hub, request, REQUESTS[request])

    def job(session, word, _prefix):
        io2w._install(session, io2w._profile(word, READ, SENT), READ, io2w._on_event(READ, SENT))
        exchange = pairing._Exchange(session, hub, motor, READ, SENT)
        io2w._check(stop)
        exchange.rest()
        frames = [exchange.ask(request, io2w.encode(body, SENT), WAIT, io2w.WAKE)]
        if (challenge := pairing._challenge(frames[0])) is not None:
            proof = pairing.proof(hub, motor, system_key, body, challenge)
            frames.append(exchange.ask(0x3D, io2w.encode(proof, SENT), WAIT, io2w.WAKE))
        _LOGGER.info("Two-way information: %s", " ".join(exchange.steps))
        return Reply(request, tuple(exchange.steps), tuple(f for f in frames if f))

    return io2w.converse(address, key, channel, job, stop, verify_memory=True)


def parse_name(data: bytes) -> str:
    """Decode the name, sometimes preceded by a control byte. Empty if there is none."""
    text = data.decode("latin-1")
    return "".join(char for char in text if char.isprintable()).strip()


def parse_product(data: bytes) -> str:
    """Decode the product number. Empty if the motor gives zeros or no text."""
    text = data[:10].split(b"\0")[0]
    return text.decode("ascii").strip() if text.isascii() and text.decode("ascii").isprintable() else ""


def parse_type(data: bytes) -> tuple[int, int] | None:
    """Return the type and the subtype, packed like in a discovery answer."""
    if len(data) < 12:
        return None
    value = int.from_bytes(data[10:12], "big")
    return value >> 6, value & 0x3F


def parse_limit(data: bytes) -> float | None:
    """Return the lowest closure accepted by the motor, in percent."""
    value = int.from_bytes(data[1:3], "big")
    return value / 512 if len(data) >= 3 and value <= io2w.CLOSED else None
