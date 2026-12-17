"""Pair a two-way io-homecontrol controller with one motor, through an AirSend Duo.

The one-way command already known by the motor opens the pairing window (see
``Device.async_open_pairing``). This module then looks for the motor, gives it
the key of the controller and checks that the motor really holds that key.

It is a port of the Rust driver that paired a real VELUX shutter. The radio frames
are the same, and only the preparation of the discovery differs. Nothing here can move a shutter, reset a motor or
remove another controller. All functions are blocking.
"""
from dataclasses import dataclass
from enum import Enum
import logging
import secrets
import time

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from . import io2w
from .io2w import IDLE, RX, Io2wError

_LOGGER = logging.getLogger("airsend")

# Public constant of the protocol. The secret is the key of the controller.
TRANSFER_KEY = bytes.fromhex("34c3466ed88f4e8e16aa473949884373")

# Bytes read for a challenge or an acknowledgement, also the short request size.
SHORT = 24
LONG = io2w.SENT
DISCOVERY_SIZE = 54
CALL_SIZE = 60
# Two groups are in use. VELUX and Somfy controllers call 3B, which a VELUX window
# answered. The two VELUX solar shutters were found with 3F.
DISCOVERY_GROUPS = (b"\0\0\x3b", b"\0\0\x3f")
# The motor answers a discovery on one of the three io-homecontrol frequencies.
FREQUENCIES = (868_250_000, 868_950_000, 869_850_000)
LISTEN_TIME = 2.0
CALL_TIME = 1.6
# A motor in pairing mode hears about half of the requests. It is awake, and
# ignores the long preamble that wakes a resting motor: repeat short requests.
ACKNOWLEDGEMENTS = 6
CHALLENGES = 14
TRANSFERS = 3
VERIFICATIONS = 8
# A real window answered three broadcast calls out of five.
BROADCAST_CALLS = 6
POLLS = 64

MANUFACTURERS = {1: "VELUX", 2: "Somfy"}


class Kind(Enum):
    """Product category: one-way destination and two-way type."""

    SHUTTER = 2
    WINDOW = 4

    @property
    def category(self) -> int:
        """Return the one-way destination reaching only this category."""
        return self.value << 6 | 0x3F


class Outcome(Enum):
    """Result of the key exchange."""

    SILENT = "silent"            # No challenge. No key sent.
    REFUSED = "refused"          # The motor refused.
    CONFIRMED = "confirmed"      # The motor acknowledged the key.
    UNCONFIRMED = "unconfirmed"  # Key sent, answer lost: the motor may hold it.


@dataclass(frozen=True)
class Motor:
    """Motor found by a discovery."""

    address: bytes
    type: int
    manufacturer: int


def new_controller() -> bytes:
    """Return a random controller address."""
    address = bytearray(secrets.token_bytes(3))
    address[0] = address[0] & 0x3F | 0x80
    return bytes(address)


# --- Frames ---------------------------------------------------------------


def _frame(flags: int, control: int, target: bytes, hub: bytes, command: int, data=b"") -> bytes:
    if (
        len(target) != 3 or len(hub) != 3 or target == hub or not hub[0]
        or hub == b"\xff" * 3 or target in (bytes(3), b"\xff" * 3)
    ):
        raise Io2wError("invalid io-homecontrol address")
    return bytes([flags | 8 + len(data), control]) + target + hub + bytes([command]) + data


def _block(key: bytes, transcript: bytes, challenge: bytes) -> bytes:
    """Encrypt the block that binds a challenge to a command."""
    checksum = 0
    for byte in transcript:
        feedback = 0x555B if checksum & 0x8000 else 0
        checksum = ((checksum ^ byte) << 1 & 0xFFFF) ^ feedback
    block = transcript[:8].ljust(8, b"\x55") + checksum.to_bytes(2, "big") + challenge
    encryptor = Cipher(algorithms.AES(key), modes.ECB()).encryptor()  # One block only
    return encryptor.update(block) + encryptor.finalize()


def key_transfer(hub: bytes, motor: bytes, key: bytes, challenge: bytes) -> bytes:
    """Build the key transfer, masked by the challenge of the motor."""
    mask = _block(TRANSFER_KEY, b"\x31", challenge)
    return _frame(0, 0x20, motor, hub, 0x32, bytes(a ^ b for a, b in zip(mask, key)))


def proof(hub: bytes, motor: bytes, key: bytes, previous: bytes, challenge: bytes) -> bytes:
    """Prove that the previous command comes from a controller holding the key."""
    return _frame(0, 0x20, motor, hub, 0x3D, _block(key, previous[8:], challenge)[:6])


def roll_call(hub: bytes, key: bytes, challenge: bytes) -> bytes:
    """Build a call that only devices holding the same key answer."""
    data = challenge + _block(key, b"\x2a", challenge)[:6]
    return _frame(0xC0, 0x30, b"\0\0\x3b", hub, 0x2A, data)


# --- Broadcasts -----------------------------------------------------------


def _broadcast_fifo(body: bytes, size: int) -> bytes:
    """Encode a request with its own preamble and synchronization."""
    bits = io2w._bits(body) + [1] * 41
    bits += [0] * (-len(bits) % 8)
    data = bytes(int("".join(map(str, bits[i:i + 8])), 2) for i in range(0, len(bits), 8))
    return b"\xaa" * (size - 2 - len(data)) + b"\xff\xb3" + data


def _listening(word: bytes) -> bytearray:
    profile = bytearray(io2w.LISTEN)
    profile[6:8] = b"\x40\x47"
    profile[10] = 32
    profile[17:20] = word
    profile[27] = 0x33
    return profile


def _broadcast_answer(payload: bytes, word: bytes, hub: bytes, command: int) -> Motor | None:
    if (
        len(payload) != 59 or payload[0] != 2 or payload[2:4] != b"\x20\x21"
        or payload[42:48] != word + b"\xba\x83\x05"
    ):
        return None
    frame = io2w.decode(payload[5:37])
    if frame is None or len(frame) != 18 or frame[0] & 0x20 or frame[8] != command:
        return None
    source = frame[5:8]
    if frame[2:5] != hub or source in (bytes(3), b"\xff" * 3, hub):
        return None
    return Motor(source, int.from_bytes(frame[9:11], "big"), frame[14])


# Registers, state, bytes received, bytes to send and transmission power.
_CHECK = ((0xC0, 25), (0xF5, 1), (0xFB, 1), (0xFA, 1), (0xFE, 8))


def _prepare_broadcast(session, send: bytes) -> bytes:
    """Install the transmission profile without sending, and return the state.

    Changing the profile makes the box run its reception program. The usual one
    then listens again, and since this profile does not wait for a
    synchronization word, the buffer fills with noise. Another program that
    does not listen is therefore used until the profile is stable.
    """
    state = b""

    def install() -> str | None:
        nonlocal state
        session.idle()
        time.sleep(0.15)
        session.exchange(0x123, io2w._reads(32, last=0x3D), 0)
        session.spi((0x36, 0), (0x3A, 0), (0x3B, 0))
        session.exchange(0x125, send, 50)
        time.sleep(0.05)
        session.idle()
        session.spi((0x3A, 0), (0x3B, 0))
        time.sleep(0.05)
        session.exchange(0x123, io2w._reads(32), 0)
        state = session.spi(*_CHECK)
        return io2w._difference(send, state[:25], state[25:28], state[28])

    io2w._retry(install)
    return state


def _broadcast(
    session, body: bytes, size: int, answer: int, word: bytes, send_word: bytes
) -> set[Motor]:
    """Send one request of ``size`` bytes, then listen on a single frequency."""
    listen = _listening(word)
    send = _listening(send_word)[:51]
    send[10], send[22], send[27] = size, 0, 0x30
    before = _prepare_broadcast(session, bytes(send))
    load = bytes([1, size + 1, 0, 0x7F]) + _broadcast_fifo(body, size)
    session.exchange(0x125, load, len(load) - 1)
    loaded = before[:27] + bytes([size]) + before[28:]
    if session.spi(*_CHECK) != loaded or session.spi(*_CHECK) != loaded:
        raise Io2wError("the request was not loaded")
    # Transmit, wait for the end and listen, all in one request to the box.
    seen = len(session.events)
    poll = bytes([2, 0, 0xF5, 0, 2, 0, 0xFA, 0])
    run = bytes([1, 1, 0, 0x35]) + poll * POLLS + bytes(listen[1:])
    _check_transmission(session.exchange(0x125, run, len(run) - 1), size)
    try:
        session.receive(0x125, LISTEN_TIME)
    except TimeoutError:
        pass
    else:
        raise Io2wError("unexpected answer from the box")
    status = session.spi((0xC0, 25), (0xF5, 1), (0xFA, 1))
    if status != bytes(listen[4:29]) + bytes([RX, 0]):
        raise Io2wError("unexpected radio state")
    answers = (
        _broadcast_answer(event, word, body[5:8], answer) for event in session.events[seen:]
    )
    return {motor for motor in answers if motor}


def _check_transmission(reply: bytes, size: int) -> None:
    end = 3 + 8 * POLLS
    if reply[:2] != b"\x01\0" or reply[end:end + 2] != b"\x30\0":
        raise Io2wError("unexpected register answer")
    sent, left, state = False, size, None
    for i in range(3, end, 8):
        state, count = reply[i + 3], reply[i + 7]
        if count > left or state == 0x16:
            raise Io2wError("the transmission failed")
        left = count
        sent |= state == 0x13
    if not sent or state != IDLE or left:
        raise Io2wError("the transmission failed")


def discover(address, key: bytes, hub: bytes, channel: tuple[int, int], stop=None) -> set[Motor]:
    """Return the motors waiting for a controller. Pairs nothing.

    A motor that already has a two-way controller does not answer.
    """

    def job(session, word, prefix):
        if session.payload_limit < 572:
            raise Io2wError("unsupported AirSend box")
        for group in DISCOVERY_GROUPS:
            request = _frame(0xC0, 0x10, group, hub, 0x28)
            for frequency in FREQUENCIES:
                io2w._check(stop)
                listen = io2w.frequency_word(prefix, frequency)
                if found := _broadcast(session, request, DISCOVERY_SIZE, 0x29, listen, word):
                    return found
        return set()

    return io2w.converse(address, key, channel, job, stop, verify_memory=True)


# --- Key exchange ---------------------------------------------------------


class _Exchange:
    """Requests sent to one motor, with automatic switching to reception."""

    def __init__(self, session, hub: bytes, motor: bytes, read: int, first: int) -> None:
        self._session = session
        self._hub = hub
        self._motor = motor
        self._read = read
        self._first = first
        self.steps: list[str] = []

    def ask(self, command: int, fifo: bytes, wait: float, wake: float = 0) -> bytes | None:
        """Send once and note the codes exchanged, which are not secret."""
        frame = self.send(fifo, wait, wake)
        self.steps.append(f"{command:02x}{'w' if wake else ''}:{f'{frame[8]:02x}' if frame else '-'}")
        return frame

    def rest(self) -> None:
        """Prepare the radio for a new request."""
        session = self._session
        session.idle()
        session.spi((0x3A, 0), (0x3B, 0))
        session.exchange(0x125, bytes([1, 2, 0, 0x06, self._first]), 4)
        if session.spi((0xF5, 1), (0xFA, 1), (0xFB, 1)) != bytes([IDLE, 0, 0]):
            raise Io2wError("the radio is not ready")

    def send(self, fifo: bytes, wait: float, wake: float = 0) -> bytes | None:
        """Send once and return the answer of this motor, if any."""
        session = self._session
        seen = len(session.events)
        load = bytes([1, len(fifo) + 1, 0, 0x7F]) + fifo
        if wake:
            start = time.monotonic()
            session.spi((0x35, 0))
            time.sleep(max(0.0, wake - (time.monotonic() - start)))
        else:
            load += b"\x01\0\x35"
        session.exchange(0x125, load, len(load) - 1)
        deadline = time.monotonic() + wait
        while True:
            while seen == len(session.events):
                if (left := deadline - time.monotonic()) <= 0:
                    return None
                try:
                    if session.receive(0x125, left, until_event=True) is not None:
                        raise Io2wError("unexpected answer from the box")
                except TimeoutError:
                    pass
            frame = io2w._received(session.events[seen], self._read)
            seen += 1
            if (
                frame is not None and not frame[0] & 0x20
                and frame[2:5] == self._hub and frame[5:8] == self._motor
            ):
                return frame
            session.spi((0x36, 0), (0x3A, 0), (0x34, 0))


def _challenge(frame: bytes | None) -> bytes | None:
    return frame[9:] if frame and frame[8] == 0x3C and len(frame) == 15 else None


def install_key(
    address, key: bytes, hub: bytes, motor: bytes, channel: tuple[int, int],
    system_key: bytes, stop=None,
) -> Outcome:
    """Give the key to a motor found by ``discover``.

    Save the key before calling: the motor may keep it even if its answer is
    lost. Once the exchange has started, ``stop`` is ignored until it ends.
    """
    acknowledge = io2w.encode(_frame(0x40, 0x20, motor, hub, 0x2C), SHORT)
    begin = io2w.encode(_frame(0x40, 0x20, motor, hub, 0x31), SHORT)

    def job(session, word, _prefix):
        io2w._install(session, io2w._profile(word, SHORT, SHORT), SHORT)
        exchange = _Exchange(session, hub, motor, SHORT, SHORT)
        try:
            outcome = run(exchange)
        finally:
            _LOGGER.info("Key exchange: %s", " ".join(exchange.steps))
        if outcome is not Outcome.CONFIRMED:
            _LOGGER.warning("Key exchange %s: %s", outcome.value, " ".join(exchange.steps))
        return outcome

    def run(exchange):
        for _ in range(ACKNOWLEDGEMENTS):
            io2w._check(stop)
            exchange.rest()
            if frame := exchange.ask(0x2C, acknowledge, 0.4):
                if frame[8] == 0xFE:
                    return Outcome.REFUSED
                break
        time.sleep(0.3)
        outcome = Outcome.SILENT
        transfers = 0
        for _ in range(CHALLENGES):
            if transfers == TRANSFERS:
                break
            if outcome is Outcome.SILENT:
                io2w._check(stop)
            exchange.rest()
            frame = exchange.ask(0x31, begin, 0.6)
            if frame and frame[8] == 0xFE:
                return Outcome.REFUSED
            if (challenge := _challenge(frame)) is None:
                continue
            transfer = key_transfer(hub, motor, system_key, challenge)
            outcome = Outcome.UNCONFIRMED
            transfers += 1
            frame = exchange.ask(0x32, io2w.encode(transfer, LONG), 0.6)
            if (challenge := _challenge(frame)) is not None:
                answer = proof(hub, motor, system_key, transfer, challenge)
                frame = exchange.ask(0x3D, io2w.encode(answer, LONG), 0.6)
            if frame and frame[8] == 0x33:
                return Outcome.CONFIRMED
            if frame and frame[8] == 0xFE:
                return Outcome.REFUSED
        return outcome

    return io2w.converse(address, key, channel, job, stop, verify_memory=True)


def verify(
    address, key: bytes, hub: bytes, motor: bytes, channel: tuple[int, int],
    system_key: bytes, stop=None,
) -> tuple[bool, float | None]:
    """Return whether the motor proves that it holds the key, and its closure.

    A resting motor needs a long preamble, but a motor that is still awake after
    the pairing ignores it: use both in turn. A real window never answered this
    way, for an unknown reason, but answered the call sent like a discovery.
    """
    holds, closed = _verify_directly(address, key, hub, motor, channel, system_key, stop)
    if holds or not _answers_broadcast(address, key, hub, motor, channel, system_key, stop):
        return holds, closed
    try:
        return True, io2w.read_position(address, key, hub, motor, channel, stop, True).closed
    except io2w.NoAnswer:
        return True, None


def _answers_broadcast(address, key, hub, motor, channel, system_key, stop) -> bool:
    """Return whether the motor answers a call that only holders of the key answer."""

    def job(session, word, _prefix):
        if session.payload_limit < 572:
            raise Io2wError("unsupported AirSend box")
        for attempt in range(1, BROADCAST_CALLS + 1):
            io2w._check(stop)
            call = roll_call(hub, system_key, secrets.token_bytes(6))
            found = _broadcast(session, call, CALL_SIZE, 0x2B, word, word)
            if any(other.address == motor for other in found):
                _LOGGER.info("Pairing check: broadcast call %d answered", attempt)
                return True
        _LOGGER.warning("Pairing check: no answer to %d broadcast calls", BROADCAST_CALLS)
        return False

    return io2w.converse(address, key, channel, job, stop, verify_memory=True)


def _verify_directly(
    address, key, hub, motor, channel, system_key, stop
) -> tuple[bool, float | None]:
    """Check the key and read the position with the profile of the readings."""
    ask_position = io2w.encode(io2w.position_request(hub, motor), LONG)

    def job(session, word, _prefix):
        profile = bytearray(io2w._profile(word))
        profile[23] = 0x72  # 24 bytes of preamble, for requests without wake-up
        io2w._install(session, bytes(profile), io2w.READ)
        exchange = _Exchange(session, hub, motor, io2w.READ, LONG)

        def repeat(command: int, answer: int, build) -> bytes | None:
            for attempt in range(VERIFICATIONS):
                io2w._check(stop)
                exchange.rest()
                frame = exchange.ask(command, build(), CALL_TIME, io2w.WAKE * (attempt % 2))
                if frame and frame[8] == answer:
                    return frame
            return None

        def call() -> bytes:
            return io2w.encode(roll_call(hub, system_key, secrets.token_bytes(6)), LONG)

        holds = closed = None
        try:
            holds = repeat(0x2A, 0x2B, call)
            if holds and (frame := repeat(0x03, 0x04, lambda: ask_position)):
                closed = io2w.parse_position(frame).closed
        finally:
            log = _LOGGER.info if closed is not None else _LOGGER.warning
            log("Pairing check: %s", " ".join(exchange.steps))
        return bool(holds), closed

    return io2w.converse(address, key, channel, job, stop, verify_memory=True)
