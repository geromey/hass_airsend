"""Two-way io-homecontrol position reading through an AirSend Duo.

This module talks to the box directly over UDP, because AirSendWebService only
sends one-way io-homecontrol frames. Its readings only send the position request
(0x03). Pairing lives in pairing.py, which reuses the session defined here.
A reading cannot move a shutter, pair a controller or change a key, and
never writes to the memory of the box, which holds the rolling counters.

It is a port of the Rust driver used to pair the shutter. The radio profile is
the one AirSendWebService uses for io-homecontrol, with automatic switching from
transmission to reception. The usual profile is restored after each reading.

Only the standard library is used and all functions are blocking.
"""
from dataclasses import dataclass, field, replace
import hashlib
import hmac
import logging
import re
import socket
import struct
import time

_LOGGER = logging.getLogger("airsend")

PORT = 33863
TIMEOUT = 2.0

# io-homecontrol channel 2, used by two-way devices.
FREQUENCY_HZ = 868_950_000

# CC1101 strobes and registers, as seen through SPI.
IDLE, RX = 0x01, 0x0D
# Bytes read after each reception, enough for a complete status frame.
READ = 32
# Bytes transmitted for the request, idle bits included.
SENT = 35
# A resting motor needs a long preamble to wake up.
WAKE = 0.6
ANSWER = 0.6
ATTEMPTS = 4
INSTALLS = 4

# Fully closed, in the unit used by the motor. Higher values are not positions.
CLOSED = 0xC800

LISTEN = bytes([
    1, 48, 0, 0x40, 0x6F, 0x2E, 0x06, 0x4A, 0xFF, 0xB3, 0x2B, 0, 0, 0, 0, 6, 0,
    0x21, 0x6C, 0xB3, 0xBA, 0x83, 0x05, 0x22, 0xF8, 0x34, 0x07, 0x3F, 0x18,
    0x16, 0x6C, 0x43, 0x40, 0x91, 0x87, 0x6B, 0xFB, 0xB6, 0x10, 0xE9, 0x2A, 0,
    0x1F, 0x41, 0, 0x59, 0x7F, 0x3F, 0x81, 0x35, 0x09, 4, 0, 0x36, 0x3A, 0x34,
    0x3D,
])
CHECK = bytes([
    1, 4, 0, 0xCD, 0, 0, 0, 2, 0, 0xCA, 0, 2, 0, 0xF5, 0, 2, 0, 0xF4, 0, 3, 0,
    0xC4, 0, 0,
])


class Io2wError(Exception):
    """The reading failed. The message never contains a key or an address."""


class Interrupted(Io2wError):
    """The reading gave way to a command."""


class NoAnswer(Io2wError):
    """The motor did not answer."""


class Unrestored(Io2wError):
    """The usual radio profile could not be confirmed after the reading."""


@dataclass(frozen=True)
class Position:
    """Status reported by the motor, as percentages of closure.

    Only the answer to a position request fills the other fields, when the
    motor gives them. They do not take part in comparisons.
    """

    closed: float | None
    target: float | None
    moving: bool | None = field(default=None, compare=False)
    # "full", "normal" or "low". A motor powered by the mains gives none.
    battery: str | None = field(default=None, compare=False)
    # Seconds before the end of the movement.
    remaining: int | None = field(default=None, compare=False)
    # Whether this controller sent the last command, and what kind of
    # controller sent it.
    last_by_hub: bool | None = field(default=None, compare=False)
    origin: str | None = field(default=None, compare=False)
    # Address of the controller that sent the last command. Never log it.
    last: bytes | None = field(default=None, compare=False, repr=False)


BATTERY = {1: "low", 2: "normal", 3: "full"}
# Command originators of io-homecontrol.
ORIGINS = {
    0x00: "local_user", 0x01: "user", 0x02: "rain", 0x03: "timer", 0x04: "security",
    0x05: "ups", 0x06: "smart_controller", 0x07: "scenario", 0x08: "automatic_controller",
    0x09: "wind", 0x0B: "load_shedding", 0x0C: "light", 0x0D: "environment",
    0x10: "motor", 0xFE: "automatic_cycle", 0xFF: "emergency",
}


# --- Radio frames ---------------------------------------------------------


def _crc(data: bytes) -> int:
    value = 0
    for byte in data:
        value ^= byte
        for _ in range(8):
            value = (value >> 1) ^ (0x8408 if value & 1 else 0)
    return value


def _bits(body: bytes) -> list[int]:
    """Start bits, then each byte LSB first between a stop and a start bit."""
    if len(body) < 9 or len(body) != 1 + (body[0] & 31):
        raise Io2wError("invalid frame length")
    bits = [0, 0]
    for byte in body + struct.pack("<H", _crc(body)):
        bits += [1, 0]
        bits += [byte >> i & 1 for i in range(8)]
    return bits


def encode(body: bytes, size: int) -> bytes:
    """Encode a frame for the transmitter, followed by bits at one."""
    bits = _bits(body)
    if len(bits) >= size * 8:
        raise Io2wError("frame too long")
    bits += [1] * (size * 8 - len(bits))
    return bytes(
        int("".join(map(str, bits[i:i + 8])), 2) for i in range(0, len(bits), 8)
    )


def decode(fifo: bytes) -> bytes | None:
    """Return the frame received, or None if it is incomplete or corrupt."""
    bits = [byte >> (7 - i) & 1 for byte in fifo for i in range(8)]

    def read(index: int) -> int:
        start = 4 + 10 * index
        chunk = bits[start:start + 8]
        if len(chunk) < 8:
            raise IndexError
        return sum(bit << i for i, bit in enumerate(chunk))

    try:
        body = bytes(read(i) for i in range(1 + (read(0) & 31)))
        expected = _bits(body)
    except (IndexError, Io2wError):
        return None
    # The first two bits are not reliable on the Duo.
    if len(bits) < len(expected) or bits[2:len(expected)] != expected[2:]:
        return None
    return body


def position_request(hub: bytes, motor: bytes) -> bytes:
    """Build the position request, the only frame a reading can send."""
    if (
        len(hub) != 3 or len(motor) != 3 or hub == motor or not hub[0]
        or hub == b"\xff" * 3 or motor in (bytes(3), b"\xff" * 3)
    ):
        raise Io2wError("invalid io-homecontrol address")
    return b"\x4b\x20" + motor + hub + b"\x03\x03\x00\x00"


def parse_position(frame: bytes) -> Position:
    """Decode the answer to the position request."""
    command = frame[8]
    if command == 0xFE:
        raise Io2wError("the motor refused the request")
    if command == 0x3C:
        raise Io2wError("the motor requires the two-way key")
    if command != 0x04 or len(frame) < 15:
        raise Io2wError(f"unexpected answer 0x{command:02x}")

    def percent(offset: int) -> float | None:
        raw = int.from_bytes(frame[offset:offset + 2], "big")
        return raw / 512 if raw <= CLOSED else None

    return Position(closed=percent(13), target=percent(11))


def parse_status(frame: bytes) -> Position:
    """Decode the answer to the position request, with the other status fields.

    The answer to a command has another layout after the positions: only
    use this function for the answer to a position request.
    Data: state, battery, target, position, remaining seconds, then the
    controller that sent the last command and the kind of controller.
    """
    position = parse_position(frame)
    _LOGGER.debug("Status data: %s", status_data(frame))
    data = frame[9:]
    remaining = int.from_bytes(data[6:8], "big") if len(data) >= 8 else None
    last = data[8:11] if len(data) >= 12 and any(data[8:11]) else None
    return replace(
        position,
        moving=not data[0] & 1,
        battery=BATTERY.get(data[1] >> 5 & 3),
        remaining=None if remaining == 0xFFFF else remaining,
        last_by_hub=None if last is None else last == frame[2:5],
        origin=None if last is None else ORIGINS.get(data[11], f"0x{data[11]:02x}"),
        last=last,
    )


def status_data(frame: bytes) -> str:
    """Show the data of a status answer without the address it may contain.

    Some motors end the answer with the address of the controller that sent
    the last command (data bytes 8 to 10). It becomes ``hub`` when it is the
    address of this controller and ``other`` otherwise.
    """
    data = frame[9:]
    shown = [f"{byte:02x}" for byte in data[:8]]
    if len(data) >= 11:
        shown.append("hub" if data[8:11] == frame[2:5] else "other")
        shown += [f"{byte:02x}" for byte in data[11:]]
    else:
        shown += ["??"] * len(data[8:])
    return " ".join(shown)


# --- Radio programs -------------------------------------------------------


def _reads(count: int = 44, last: int = 0x34) -> bytes:
    """Program run by the box on each reception in the usual profile.

    It ends by listening again, or by doing nothing if ``last`` is 0x3D.
    """
    return (
        bytes([0x11, 2, 0xFB, 0, count + 1, 0xFF]) + bytes(count)
        + bytes([2, 0xF5, 0, 7, 0xCD, 0, 0, 0, 0, 0, 0, 3, 0xC4, 0, 0, 2, 0xF4,
                 0, 3, 0x36, 0x3A, last])
    )


def _profile(word: bytes, read: int = READ, sent: int = SENT) -> bytes:
    """Read ``read`` bytes per reception and first transmit ``sent`` bytes."""
    profile = bytearray(LISTEN[:51])
    profile[6:8] = b"\x40\x47"
    profile[7] = 0x40 | (read // 4 - 1)
    profile[10] = sent
    profile[17:20] = word
    # Preamble of 24 bytes, or 8 bytes when the wake-up already extends it.
    profile[23] = 0x42 if sent == SENT else 0x72
    profile[27] = 0x33  # Receive as soon as the transmission ends.
    return bytes(profile)


def _on_event(read: int = READ, sent: int = SENT) -> bytes:
    """Read the data, go idle, empty the buffer, prepare the next length."""
    return (
        bytes([0x11, read + 1, 0xFF]) + bytes(read)
        + bytes([2, 0x36, 0x3A, 2, 0x06, sent])
    )


def _received(payload: bytes, read: int = READ) -> bytes | None:
    if len(payload) != read + 8 or payload[0] != read + 1:
        return None
    return decode(payload[2:2 + read])


def frequency_word(prefix: bytes, frequency: int = FREQUENCY_HZ) -> bytes:
    """Frequency setting for the reference clock declared by this box."""
    clock = 2 * int.from_bytes(prefix[1:4], "little")
    if prefix[0] != 3 or not 25_990_000 <= clock <= 26_010_000:
        raise Io2wError("unsupported AirSend box")
    return ((frequency * 65536 + clock // 2) // clock).to_bytes(3, "big")


# --- UDP session ----------------------------------------------------------


class _Session:
    """One conversation with the box. A single request at a time, no replay."""

    def __init__(self, sock: socket.socket, key: bytes) -> None:
        self._socket = sock
        self._key = key
        self._port = sock.getsockname()[1]
        self.events: list[bytes] = []
        # Host time, kind and operation of each packet, to tell where time goes.
        self.trace: list[tuple[float, str, int]] = []
        self._id = self._sequence = 0
        self._clock = int(time.time())
        self._origin = time.monotonic()
        self._send(0, b"")
        sock.settimeout(TIMEOUT)
        raw = self._recv()
        # The box does not sign this answer. All others must be signed.
        if len(raw) != 22 or raw[4] & 0x80 or raw[6:8] != b"\0\0" or raw[12] & 0x80:
            raise Io2wError("unexpected session answer")
        self._id, self._sequence, _, self.flags = raw[12:16]
        self._clock = int.from_bytes(raw[16:20], "little")
        self.payload_limit = int.from_bytes(raw[20:22], "big")
        self._origin = time.monotonic()

    def _recv(self) -> bytes:
        try:
            return self._socket.recv(2048)
        except TimeoutError:
            raise
        except OSError as err:
            raise Io2wError(f"network error {type(err).__name__}") from err

    def _send(self, operation: int, payload: bytes) -> None:
        clock = self._clock + int(time.monotonic() - self._origin) + 30
        raw = (
            struct.pack("<IBB", clock & 0xFFFFFFFF, self._id, self._sequence)
            + struct.pack(">H", operation | 0x6000)
            + payload
            + struct.pack(">H", self._port)
        )
        try:
            self._socket.send(raw + hmac.digest(self._key, raw, hashlib.sha1))
        except OSError as err:
            raise Io2wError(f"network error {type(err).__name__}") from err
        self.trace.append((time.monotonic(), "sent", operation))

    def _authenticate(self, raw: bytes) -> tuple[int, int, int, int, bytes]:
        if len(raw) < 28 or not raw[6] & 0x20:
            raise Io2wError("unsigned answer from the box")
        data, tag = raw[:-20], raw[-20:]
        if not hmac.compare_digest(hmac.digest(self._key, data, hashlib.sha1), tag):
            raise Io2wError("wrong signature: check the spurl secret")
        flags = raw[6] & 0xE0
        end = len(data) - (2 if flags & 0x40 else 0)
        operation = int.from_bytes(raw[6:8], "big") & 0x1FFF
        if raw[4] & 0x7F != self._id:
            raise Io2wError("answer from another session")
        return raw[4], raw[5], flags, operation, data[8:end]

    def receive(self, operation: int, timeout: float, until_event=False) -> bytes | None:
        """Return the answer, or None on an event when ``until_event`` is set."""
        deadline = time.monotonic() + timeout
        while (left := deadline - time.monotonic()) > 0:
            self._socket.settimeout(left)
            raw = self._recv()
            arrival = time.monotonic()
            session, sequence, flags, op, payload = self._authenticate(raw)
            event = bool(session & 0x80)
            self.trace.append((arrival, "event" if event else "answer", op))
            if event and op == 0x123:
                self.events.append(payload)
                if until_event:
                    return None
                continue
            if op == 0 and len(payload) == 1 and (operation or session & 0x80):
                continue
            if (
                (session, sequence, flags, op) != (self._id, self._sequence, 0x20, operation)
                or len(payload) > self.payload_limit
            ):
                raise Io2wError("unexpected answer from the box")
            return payload
        raise TimeoutError

    def exchange(self, operation: int, payload: bytes, size: int) -> bytes:
        self._send(operation, payload)
        try:
            reply = self.receive(operation, TIMEOUT)
        except TimeoutError as err:
            raise Io2wError("the box did not answer") from err
        if reply is None or len(reply) != size:
            raise Io2wError("unexpected answer length from the box")
        self._sequence = self._sequence + 1 & 0xFF
        return reply

    def close(self) -> None:
        """End the session. The Duo may acknowledge it without a signature."""
        self._sequence = 0
        self._send(0, b"\x01")
        self._socket.settimeout(0.5)
        try:
            self._recv()
        except TimeoutError:
            pass

    # SPI helpers. One block per command: length, zero, command, data.

    def spi(self, *operations: tuple[int, int]) -> bytes:
        request = b"\x01" + b"".join(
            bytes([size + 1, 0, command]) + bytes(size) for command, size in operations
        )
        reply = self.exchange(0x125, request, len(request) - 1)
        data = b""
        for _, size in operations:
            if reply[:2] != bytes([size + 1, 0]):
                raise Io2wError("unexpected register answer")
            data += reply[3:3 + size]
            reply = reply[3 + size:]
        return data

    def idle(self) -> None:
        self.spi((0x36, 0))
        for _ in range(4):
            if self.spi((0xF5, 1))[0] & 0x1F == IDLE:
                return
        raise Io2wError("the radio did not stop")

    def memory(self) -> bytes:
        return b"".join(
            self.exchange(0x107, b"SA\0\0" + struct.pack("<HH", address, size), size)
            for address, size in ((0, 222), (222, 210), (432, 210))
        )

    def restore(self, word: bytes) -> None:
        """Stop transmitting and put the usual listening profile back."""
        self.idle()
        self.spi((0x3A, 0), (0x3B, 0))
        self.exchange(0x123, _reads(), 0)
        reply = self.exchange(0x125, LISTEN, 56)
        if reply[:2] != b"\x30\0" or reply[50:52] != b"\x04\0":
            raise Io2wError("unexpected profile answer")
        time.sleep(0.22)
        check = self.exchange(0x125, CHECK, 23)
        # Frequency, channel, reception state and synchronization word.
        if (
            check[3:6] != word or check[9] or check[13] & 0x1F != RX
            or check[21:23] != b"\xff\xb3"
        ):
            raise Io2wError("unexpected radio state")
        status = self.spi((0xC0, 25), (0xFA, 1), (0xFB, 1))
        if status != LISTEN[4:29] + b"\0\0":
            raise Io2wError("unexpected radio profile")


# --- Position reading -----------------------------------------------------


def _check(stop) -> None:
    if stop is not None and stop.is_set():
        raise Interrupted("interrupted by a command")


def _ask(session: _Session, hub: bytes, motor: bytes, fifo: bytes, stop) -> bytes | None:
    """Send the request once and return the answer of this motor, if any."""
    session.idle()
    session.spi((0x3A, 0), (0x3B, 0))
    session.exchange(0x125, bytes([1, 2, 0, 0x06, SENT]), 4)
    if session.spi((0xF5, 1), (0xFA, 1), (0xFB, 1)) != bytes([IDLE, 0, 0]):
        raise Io2wError("the radio is not ready")
    seen = len(session.events)
    # Transmitting with an empty buffer extends the preamble until the frame
    # is loaded. The motor does not hear a short preamble.
    start = time.monotonic()
    session.spi((0x35, 0))
    while (left := WAKE - (time.monotonic() - start)) > 0:
        _check(stop)
        time.sleep(min(left, 0.05))
    load = bytes([1, len(fifo) + 1, 0, 0x7F]) + fifo
    session.exchange(0x125, load, len(load) - 1)
    return _wait_for_motor(session, seen, hub, motor, READ, ANSWER, stop)


def _wait_for_motor(
    session: _Session, seen: int, hub: bytes, motor: bytes, read: int, wait: float, stop=None,
) -> bytes | None:
    """Wait for this motor without extending the deadline on unrelated frames."""
    deadline = time.monotonic() + wait
    while True:
        # Restarting reception can itself queue another event before spi returns.
        # Check the deadline and cancellation even if the queue never empties.
        _check(stop)
        left = deadline - time.monotonic()
        if left <= 0:
            return None
        if seen == len(session.events):
            timeout = min(left, 0.1) if stop is not None else left
            try:
                if session.receive(0x125, timeout, until_event=True) is not None:
                    raise Io2wError("unexpected answer from the box")
            except TimeoutError:
                pass
            continue
        frame = _received(session.events[seen], read)
        seen += 1
        if (
            frame is not None and not frame[0] & 0x20
            and frame[2:5] == hub and frame[5:8] == motor
        ):
            return frame
        # Another device: listen again without transmitting.
        session.spi((0x36, 0), (0x3A, 0), (0x34, 0))


def _has_channel(memory: bytes, channel: int, source: int) -> bool:
    entry = struct.pack("<HQ", channel, source)
    return sum(
        memory[i:i + 10] == entry for i in range(12, len(memory) - 13, 14)
    ) == 1


def read_position(
    address: tuple[str, int],
    key: bytes,
    hub: bytes,
    motor: bytes,
    channel: tuple[int, int],
    stop=None,
    verify_memory: bool = False,
) -> Position:
    """Read the real position of one motor. Never moves it.

    ``channel`` is the one-way channel of the same shutter. The box must know
    it, which prevents using the addresses of another installation.
    ``stop`` is polled so that a waiting command can interrupt the reading.
    ``verify_memory`` also compares the memory of the box before and after.
    """
    fifo = encode(position_request(hub, motor), SENT)

    def job(session: _Session, word: bytes, _prefix: bytes) -> bytes | None:
        _install(session, _profile(word), READ)
        for _ in range(ATTEMPTS):
            _check(stop)
            if (frame := _ask(session, hub, motor, fifo, stop)) is not None:
                return frame
        return None

    frame = converse(address, key, channel, job, stop, verify_memory)
    if frame is None:
        raise NoAnswer("the motor did not answer")
    return parse_status(frame)


def converse(address, key: bytes, channel: tuple[int, int], job, stop=None,
             verify_memory: bool = False):
    """Run ``job`` in a session with the box, then restore the usual radio profile.

    ``job`` receives the session, the usual frequency word and the prefix of the
    memory, which holds the reference clock.
    """
    _check(stop)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        try:
            sock.connect(address)
        except OSError as err:
            raise Io2wError(f"network error {type(err).__name__}") from err
        try:
            session = _Session(sock, key)
        except TimeoutError as err:
            raise Io2wError("the box did not answer") from err
        try:
            if not session.flags & 1 or session.payload_limit < 222:
                raise Io2wError("unsupported AirSend box")
            session.exchange(0x1FFF, bytes([1, 32]), 0)
            memory = session.memory()
            word = frequency_word(memory[:4])
            if word != LISTEN[17:20]:
                raise Io2wError("unsupported AirSend box")
            if not _has_channel(memory, *channel):
                raise Io2wError("this box does not know the channel of the shutter")
            session.exchange(0x122, bytes([0, 0, 0, 9, 0x3D, 0]), 0)
            _check(stop)
            try:
                result = job(session, word, memory[:4])
            finally:
                _restore(session, word)
            if verify_memory and session.memory() != memory:
                raise Io2wError("the memory of the box changed during the exchange")
        finally:
            session.close()
    return result


def _install(session: _Session, profile: bytes, read: int, program: bytes | None = None) -> None:
    def install() -> str | None:
        session.idle()
        time.sleep(0.15)
        session.exchange(0x125, profile, len(profile) - 1)
        session.exchange(0x123, program or _on_event(read), 0)
        check = session.spi((0xC0, 25), (0xF5, 1), (0xFE, 8))
        return _difference(profile, check[:25], check[25:26], check[26])

    _retry(install)


def _retry(install) -> None:
    """Install a radio profile, several times if needed.

    The box sometimes leaves the radio in another state the first time, for a
    reason that is not known. Nothing has been transmitted at this point.
    """
    problem = None
    for attempt in range(INSTALLS):
        if attempt:
            _LOGGER.debug("Radio profile not applied, trying again: %s", problem)
        if (problem := install()) is None:
            return
    raise Io2wError(f"the radio profile was not applied ({problem})")


def _difference(profile: bytes, registers: bytes, state: bytes, power: int) -> str | None:
    """Describe what differs from an idle radio with this profile, if anything."""
    wrong = [f"{i:02x}" for i in range(25) if registers[i] != profile[4 + i]]
    if not wrong and state == bytes([IDLE]) + bytes(len(state) - 1) and power:
        return None
    return f"registers {' '.join(wrong) or 'ok'}, state {state.hex()}, power {bool(power)}"


def _restore(session: _Session, word: bytes) -> None:
    try:
        session.restore(word)
    except Io2wError:
        try:
            session.restore(word)
        except Io2wError as err:
            raise Unrestored(f"radio profile not restored: {err}") from err


# --- Configuration --------------------------------------------------------


def box_host(spurl: str) -> str | None:
    """Return the IPv4 address or host name found in a locator, if any."""
    if match := re.search(r"[?&]rhost=([^&\s]+)", spurl):
        return match.group(1)
    if match := re.search(r"@([^\[\]/?:\s]+)", spurl):
        return match.group(1)
    return None


def parse_locator(spurl: str) -> tuple[tuple[str, int], bytes]:
    """Return the address and the key of a local locator."""
    match = re.match(r"sp://([^@/\s]+)@", spurl or "")
    host = box_host(spurl or "")
    if not match or not host:
        raise Io2wError("a local spurl with an IPv4 address is required")
    key = match.group(1).encode()
    if len(key) != 16:
        raise Io2wError("unexpected spurl secret length")
    return (host, PORT), key


def parse_address(value) -> bytes:
    """Parse a quoted io-homecontrol address made of six hexadecimal digits."""
    if not isinstance(value, str) or not re.fullmatch(r"[0-9A-Fa-f]{6}", value):
        raise Io2wError("io addresses need six hexadecimal digits between quotes")
    return bytes.fromhex(value)
