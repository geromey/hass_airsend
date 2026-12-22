"""Simulated AirSend Duo with one two-way io-homecontrol motor.

Every key and address is fictitious. The server checks signatures, tracks the
radio registers and answers the position request like the real shutter did.
"""
import hashlib
import hmac
import socket
import struct
import threading
import time

from custom_components.airsend import info, io2w, pairing, remote

KEY = bytes(range(16))
HUB = bytes([0x91, 2, 3])
MOTOR = bytes([1, 2, 9])
CHANNEL = (26848, 123456789)
SESSION = 0x12


def status(closed: int, target: int | None = None, source: bytes = MOTOR) -> bytes:
    """Build the 0x04 answer of a motor."""
    target = closed if target is None else target
    # Bit 0: stopped. Real motors stopped at rest keep it, with an unknown target
    state = 0x05 if target in (closed, 0xD200) else 0x04
    data = bytes([state, 0]) + target.to_bytes(2, "big") + closed.to_bytes(2, "big") + bytes(2)
    return frame(4, data, source)


def frame(command: int, data: bytes = b"", source: bytes = MOTOR) -> bytes:
    return bytes([0x80 | 8 + len(data), 0]) + HUB + source + bytes([command]) + data


class FakeMotor:
    """Motor in pairing mode. It computes the key like a real one would."""

    def __init__(self, source=MOTOR, kind=0x0080, brand=1, behaviour="normal") -> None:
        self.source = source
        self.kind = kind
        self.brand = brand
        self.behaviour = behaviour
        self.deaf = 0  # requests missed before each answer during the exchange
        self._missed = 0
        self.waiting = True
        self.groups = pairing.DISCOVERY_GROUPS  # discovery groups that it hears
        self.key: bytes | None = None
        self._challenge = b""
        self._hub = b""
        self._previous = b""
        # Two-way movements. ``window`` is the time left to answer a challenge,
        # counted from its end, and ``air`` the time it takes to send an answer.
        self.closed = self.target = 0x3100
        self.positions: list[int] = []  # closures given by the next readings
        self.window = float("inf")
        self.air = 0.0
        self.waits: list[float] = []  # time taken by each proof
        self._asked = 0.0
        self.hears: list[bool] = []  # whether a moving motor hears the next requests
        # Answers to the information requests. Other ones are refused as unknown.
        self.info: dict[int, bytes] = {}
        self.guarded = False  # ask for the key before giving information
        self.refusals: list[int] = []  # codes given to the next proofs of an order
        self.last: bytes | None = None  # controller of the last command, told if set
        self.mute = 0  # calls to all the holders of the key that it misses

    def _answer(self, command: int, data: bytes = b"") -> list[bytes]:
        head = bytes([0x80 | 8 + len(data), 0]) + self._hub + self.source
        return [head + bytes([command]) + data]

    def _present(self, command: int) -> list[bytes]:
        data = self.kind.to_bytes(2, "big") + bytes(3) + bytes([self.brand, 0x9D, 0xFF, 0xFF])
        return [b"\xd1\0" + self._hub + self.source + bytes([command]) + data]

    def _ask(self, body: bytes, challenge: bytes) -> list[bytes]:
        self._previous, self._challenge = body, challenge
        return self._answer(0x3C, challenge)

    def answer(self, body: bytes) -> list[bytes]:
        command, self._hub = body[8], body[5:8]
        if command == 0x28:
            if not self.waiting or body[2:5] not in self.groups:
                return []
            return self._present(0x29)
        if command == 0x2A:
            if self.mute:
                self.mute -= 1
                return []
            good = self.key and pairing.roll_call(self._hub, self.key, body[9:15]) == body
            return self._present(0x2B) if good else []
        if body[2:5] != self.source or self.behaviour == "silent":
            return []
        if self.hears and not self.hears.pop(0):
            return []
        if command in (0x2C, 0x31) and self._missed < self.deaf:
            self._missed += 1
            return []
        self._missed = 0
        if command == 0x2C:
            return self._answer(0x2D)
        if command == 0x31:
            return self._ask(body, bytes([1, 2, 3, 4, 5, 6]))
        if command == 0x32:
            if self.behaviour == "refuse":
                return self._answer(0xFE, b"\x88")
            mask = pairing._block(pairing.TRANSFER_KEY, b"\x31", self._challenge)
            self.key = bytes(a ^ b for a, b in zip(mask, body[9:]))
            if self.behaviour == "proof":
                return self._ask(body, bytes([9, 8, 7, 6, 5, 4]))
            return [] if self.behaviour == "lost" else self._answer(0x33)
        if command == 0x00:
            if self.behaviour == "refuse":
                return self._answer(0xFE, b"\x88")
            self._asked = time.monotonic()
            return self._ask(body, bytes([3, 1, 4, 1, 5, 9]))
        if command in info.REQUESTS:
            assert body[9:] == info.REQUESTS[command]
            return self._ask(body, bytes([2, 7, 1, 8, 2, 8])) if self.guarded else self._inform(body)
        if command == 0x3D and self._previous[8] == 0x00:
            return self._move(body)
        if command == 0x3D:
            good = pairing.proof(self._hub, self.source, self.key, self._previous, self._challenge)
            assert body == good
            if self._previous[8] in info.REQUESTS:
                return self._inform(self._previous)
            return self._answer(0x33)
        if command == 0x03:
            closed = self.positions.pop(0) if self.positions else self.closed
            reply = status(closed, self.target, source=self.source)
            if self.last:
                data = reply[9:] + self.last + b"\x01\0\0"
                reply = bytes([0x80 | 8 + len(data)]) + reply[1:9] + data
            return [reply[:2] + self._hub + reply[5:]]
        raise AssertionError(hex(command))

    def _inform(self, body: bytes) -> list[bytes]:
        data = self.info.get(body[8])
        return self._answer(0xFE, b"\x08") if data is None else self._answer(body[8] + 1, data)

    def _move(self, body: bytes) -> list[bytes]:
        """Execute the order if its proof is right and early enough."""
        self.waits.append(time.monotonic() - self._asked - self.air)
        if self.refusals:
            return self._answer(0xFE, bytes([self.refusals.pop(0)]))
        good = pairing.proof(self._hub, self.source, self.key, self._previous, self._challenge)
        if body != good or self.waits[-1] > self.window:
            return []
        old = self.target
        if self.last:
            self.last = self._hub
        if self.behaviour != "stuck":
            self.target = int.from_bytes(self._previous[11:13], "big")
            if self.target == 0xD803:  # ventilation position
                self.closed = 0xBA00
            elif self.target != 0xD200:  # stop where it is
                self.closed = self.target
        if self.behaviour == "unheard":
            return []
        # A real SSL shutter gives its former target here, never its position.
        return self._answer(0x04, b"\x2c\0" + old.to_bytes(2, "big") + bytes(2))


class FakeRemote(FakeMotor):
    """Two-way remote that shares its key, like a VELUX KLR 200."""

    def __init__(self, key: bytes, source=b"\x31\x32\x33", behaviour="normal") -> None:
        super().__init__(source, kind=0xFFC0, behaviour=behaviour)
        self.shared = key
        self.groups = remote.GROUPS
        self._first: bytes | None = None  # it only serves the first address it heard

    def answer(self, body: bytes) -> list[bytes]:
        command = body[8]
        if command in (0x28, 0x2C):
            if body[2:5] in (*self.groups, self.source):
                self._first = self._first or body[5:8]
            if command == 0x2C and self._first != body[5:8]:
                return [bytes([0x89, 0]) + body[5:8] + self.source + b"\xfe\x08"]
            return super().answer(body)
        if body[2:5] != self.source:
            return []
        if command == 0x38:
            assert body[:2] == bytes([0x4E, 4])
            if self.behaviour == "refuse":
                return self._answer(0xFE, b"\x08")
            mask = pairing._block(pairing.TRANSFER_KEY, body[8:], body[9:])
            self._previous, = self._answer(0x32, bytes(a ^ b for a, b in zip(mask, self.shared)))
            return [self._previous]
        assert command == 0x3C
        if self.behaviour == "ends":
            return []
        if self.behaviour == "unproved":
            return self._answer(0x3D, bytes(6))
        return [pairing.proof(self.source, self._hub, self.shared, self._previous, body[9:])]


class FakeDuo:
    """UDP server. ``replies`` holds the answers to the successive requests."""

    def __init__(self, replies=(), channel=CHANNEL) -> None:
        self.replies = list(replies)
        self.requests: list[tuple[int, int, int, bytes]] = []
        self.sent: list[bytes] = []
        self.on_request = None
        self.silent = False
        self.state = io2w.RX
        self.regs = bytearray(io2w.LISTEN[4:29])
        self.memory = bytearray(642)
        self.memory[:4] = bytes([3, 1, 0x58, 0xC6])
        self.memory[12:22] = struct.pack("<HQ", *channel)
        self.closed = 0
        self.glitches = 0  # profiles after which the radio listens again
        self.edges = False  # run the reception program when its signal changes
        self._restarts = True
        self.only_woken: bool | None = None  # hears only long or short preambles
        self._noise = 0
        self.missed_calls: int | None = None  # no direct call heard, and broadcasts missed
        self._broadcast = False
        self.motors: list[FakeMotor] = []  # motors waiting for a controller
        # Seconds needed to check or write one signature, and to send each answer.
        self.signature = 0.0
        self.air = 0.0
        self.event_first = False  # send the answer of the motor before that of the box
        self.on_relisten: list[bytes] = []  # frames arriving whenever reception restarts
        self.late = 0.0  # extra delay of the acknowledgement of a movement
        # Receive noise at the configured rate when no synchronization is set.
        self.noise_clock = False
        self.transmissions = 0
        self.stray = False  # run the reception program when the profile is written
        self._listening = 0.0
        self._written = False
        self._program = b""
        self._read = 44
        self._loaded = b""
        self._transmitting = False
        self._socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._socket.bind(("127.0.0.1", 0))
        self.address = self._socket.getsockname()
        self.error: BaseException | None = None
        self._thread = threading.Thread(target=self._run, daemon=True)

    @property
    def restored(self) -> bool:
        return self.state == io2w.RX and bytes(self.regs) == io2w.LISTEN[4:29]

    def __enter__(self):
        self._thread.start()
        return self

    def __exit__(self, *_exc) -> None:
        self._socket.sendto(b"quit", self.address)
        self._thread.join(5)
        self._socket.close()
        if self.error:
            raise self.error

    def _run(self) -> None:
        try:
            client = None
            while True:
                if client and (self._noise_due() or self._written):
                    self._written = False
                    self._socket.sendto(self._signed(SESSION | 0x80, 1, 0x123, self._execute()), client)
                try:
                    self._socket.settimeout(0.001 if self.noise_clock else None)
                    raw, client = self._socket.recvfrom(2048)
                except TimeoutError:
                    continue
                if raw == b"quit":
                    return
                if not self.silent:
                    self._serve(raw, client)
        except BaseException as err:  # reported by __exit__
            self.error = err

    def _noise_bytes(self) -> int:
        """Return the bytes received since the radio listens, 64 at most."""
        if not self.noise_clock or self.state != io2w.RX or self.regs[18]:
            return 0
        rate = (256 + self.regs[17]) * 2 ** (self.regs[16] & 15) / 2**28 * 26_000_000
        return min(64, int((time.monotonic() - self._listening) * rate / 8))

    def _noise_due(self) -> bool:
        threshold = 4 * (self.regs[3] & 15) + 4
        return self.regs[2] == 0x40 and self._noise_bytes() >= threshold

    def _execute(self) -> bytes:
        """Run the reception program and return the event."""
        rest, event = self._program[1:], b""
        while rest:
            size = rest[0]
            reply, _ = self._spi(b"\x01" + bytes([size, 0]) + rest[1:1 + size])
            event += reply[:1] + reply[2:]
            rest = rest[1 + size:]
        return event

    def _signed(self, session: int, sequence: int, operation: int, payload: bytes) -> bytes:
        time.sleep(self.signature)
        raw = struct.pack("<IBB", 1_000_030, session, sequence)
        raw += struct.pack(">H", operation | 0x2000) + payload
        return raw + hmac.digest(KEY, raw, hashlib.sha1)

    def _serve(self, raw: bytes, client) -> None:
        assert hmac.digest(KEY, raw[:-20], hashlib.sha1) == raw[-20:]
        assert raw[6] & 0xE0 == 0x60
        assert int.from_bytes(raw[-22:-20], "big") == client[1]
        time.sleep(self.signature)
        operation = int.from_bytes(raw[6:8], "big") & 0x1FFF
        payload = raw[8:-22]
        self.requests.append((raw[4], raw[5], operation, payload))
        reply = b""
        answer = None
        if operation == 0 and not payload:
            info = struct.pack("<IBBH", 1_000_030, 0, 0, 0)
            info += bytes([9, 9, 9, 9, SESSION, 0x34, 0x35, 1])
            info += struct.pack("<I", 1_000_000) + struct.pack(">H", 1280)
            self._socket.sendto(info, client)
            return
        if operation == 0:
            assert payload == b"\x01"
            self.closed += 1
            reply = b"\x01"
        elif operation == 0x107:
            address, size = struct.unpack("<HH", payload[4:])
            reply = bytes(self.memory[address:address + size])
        elif operation == 0x125:
            reply, answer = self._spi(payload)
        else:
            # Writing to the memory (0x106) or anything else is forbidden.
            assert operation in (0x1FFF, 0x122, 0x123), hex(operation)
            if operation == 0x123:
                self._program = payload
                self._read = payload[1] - 1 if payload[2] == 0xFF else payload[4] - 1
                self._restarts = payload[-1] == 0x34
                if self.glitches:
                    self.glitches -= 1
                    self.state = io2w.RX
        started = time.monotonic()

        def send_reply() -> None:
            self._socket.sendto(self._signed(SESSION, raw[5], operation, reply), client)

        if not (answer and self.event_first):
            send_reply()
        for body in answer or ():
            late = self.late if self.sent[-1][8] == 0x3D else 0
            time.sleep(max(0.0, started + self.air + late - time.monotonic()))
            if self._broadcast:
                event = bytes([2, 0, 32, 33, 0]) + io2w.encode(body, 32)
                event += bytes([2, 0, 1, 7, 0]) + bytes(self.regs[13:16]) + b"\xba\x83\x05"
                event += bytes([3, 0, 0xFF, 0xB3, 2, 0, 180, 3, 0, 0, 0])
            else:
                self.state = io2w.IDLE
                if self.regs[6] < self._read:
                    continue  # The radio stopped before the box had to read.
                self.regs[6] = self._program[-1]
                event = bytes([self._read + 1, 0]) + io2w.encode(body, self._read)
                event += bytes([2, 0, 0, 2, 0, 0])
            self._socket.sendto(self._signed(SESSION | 0x80, 1, 0x123, event), client)
        if answer and self.event_first:
            send_reply()

    def _signal(self) -> None:
        """Run the reception program, like the real box on a change of signal.

        Without synchronization, the radio then fills its buffer with noise.
        """
        if not self.edges:
            return
        self.state, self._noise = io2w.IDLE, 0
        if self._restarts:
            if self.regs[18] == 0:
                self._noise = self.regs[6]
            else:
                self.state = io2w.RX

    def _transmit(self, data: bytes):
        """Receive a request and return the answers of the motors."""
        assert self.regs[6] == len(data)
        self._broadcast = data.startswith(b"\xaa" * 16)
        body = io2w.decode(data.lstrip(b"\xaa")[2:] if self._broadcast else data)
        assert body is not None
        self.sent.append(body)
        if self.on_request:
            self.on_request()
        if body[8] == 0x2A and self.missed_calls is not None:
            if not self._broadcast:
                return ()
            if self.missed_calls:
                self.missed_calls -= 1
                return ()
        if self.motors:
            return [a for motor in self.motors for a in motor.answer(body)]
        return self.replies.pop(0) if self.replies else ()

    def _spi(self, payload: bytes):
        assert payload[0] == 1
        rest, reply, answer = payload[1:], b"", None
        while rest:
            size = int.from_bytes(rest[:2], "little")
            command, data, rest = rest[2], rest[3:2 + size], rest[2 + size:]
            if 0x30 <= command <= 0x3D:  # a strobe, like the bytes that follow it
                self.transmissions += bytes([command, *data]).count(0x35)
            out = bytes(len(data))
            if command == 0x36:
                self.state = io2w.IDLE
                if b"\x34" in data:
                    self.state = io2w.RX
                    self._listening = time.monotonic()
            elif command == 0x34:
                if self.state != io2w.RX:  # otherwise it keeps receiving
                    self._listening = time.monotonic()
                self.state = io2w.RX
                if self.on_relisten:
                    answer = [self.on_relisten.pop(0)]
            elif command == 0x35 and not data:
                self.state = 0x13
                if self._loaded:
                    answer = self._transmit(self._loaded)
                    if self.only_woken:
                        answer = None
                    if self._loaded.startswith(b"\xaa"):
                        assert (self.regs[18], self.regs[23]) == (0, 0x30)
                        self._transmitting = True
                    else:
                        self.state = io2w.RX
                        self._loaded = b""
            elif command == 0x40:
                changed = self.regs[2] != data[2]
                self.regs[:] = data[:25]
                self._written = self.stray
                if changed:
                    self._signal()
            elif command == 0x3A:
                noise, self._noise = self._noise, 0
                if noise:
                    self._signal()
            elif command == 0xFB:
                out = bytes([self._noise or self._noise_bytes()])
            elif command in (0x02, 0x06, 0x10):
                self.regs[command] = data[0]
            elif command == 0xFF:
                pass  # noise
            elif command == 0x7F:
                if self.state == io2w.IDLE or self.noise_clock and self.state == io2w.RX:
                    self._loaded = data
                else:
                    assert self.state == 0x13
                    answer = self._transmit(data)
                    if self.only_woken is False:
                        answer = None
                    self.state = io2w.RX
            elif command == 0xC0:
                out = bytes(self.regs)
            elif command in (0x82, 0x90):
                out = bytes([self.regs[command & 0x3F]])
            elif command == 0xCD:
                out = bytes(self.regs[13:16])
            elif command == 0xC4:
                out = bytes(self.regs[4:6])
            elif command == 0xFE:
                out = b"\x07" + bytes(7)
            elif command == 0xF5:
                out = bytes([self.state])
                if self._transmitting:
                    self.state = io2w.IDLE
                    self._transmitting = False
                    self._loaded = b""
            elif command == 0xFA:
                out = bytes([len(self._loaded)])
            else:
                assert command in (0x3B, 0x3D, 0xCA, 0xF4), hex(command)
                if command == 0x3B:
                    self._loaded = b""
            reply += bytes([size, 0, 0]) + out
        return reply, answer
