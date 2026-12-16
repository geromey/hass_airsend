"""Simulated AirSend Duo with one two-way io-homecontrol motor.

Every key and address is fictitious. The server checks signatures, tracks the
radio registers and answers the position request like the real shutter did.
"""
import hashlib
import hmac
import socket
import struct
import threading

from custom_components.airsend import io2w, pairing

KEY = bytes(range(16))
HUB = bytes([0x91, 2, 3])
MOTOR = bytes([1, 2, 9])
CHANNEL = (26848, 123456789)
SESSION = 0x12


def status(closed: int, target: int | None = None, source: bytes = MOTOR) -> bytes:
    """Build the 0x04 answer of a motor."""
    target = closed if target is None else target
    data = bytes([0, 0]) + target.to_bytes(2, "big") + closed.to_bytes(2, "big") + bytes(2)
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
        self.key: bytes | None = None
        self._challenge = b""
        self._hub = b""
        self._previous = b""

    def _answer(self, command: int, data: bytes = b"") -> list[bytes]:
        head = bytes([0x80 | 8 + len(data), 0]) + self._hub + self.source
        return [head + bytes([command]) + data]

    def _ask(self, body: bytes, challenge: bytes) -> list[bytes]:
        self._previous, self._challenge = body, challenge
        return self._answer(0x3C, challenge)

    def answer(self, body: bytes) -> list[bytes]:
        command, self._hub = body[8], body[5:8]
        if command == 0x28:
            if not self.waiting:
                return []
            data = self.kind.to_bytes(2, "big") + bytes(3) + bytes([self.brand, 0x9D, 0xFF, 0xFF])
            return [b"\xd1\0" + self._hub + self.source + b"\x29" + data]
        if command == 0x2A:
            good = self.key and pairing.roll_call(self._hub, self.key, body[9:15]) == body
            return self._answer(0x2B) if good else []
        if body[2:5] != self.source or self.behaviour == "silent":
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
        if command == 0x3D:
            good = pairing.proof(self._hub, self.source, self.key, self._previous, self._challenge)
            assert body == good
            return self._answer(0x33)
        if command == 0x03:
            reply = status(0x3100, source=self.source)
            return [reply[:2] + self._hub + reply[5:]]
        raise AssertionError(hex(command))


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
        self.motors: list[FakeMotor] = []  # motors waiting for a controller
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
            while True:
                raw, client = self._socket.recvfrom(2048)
                if raw == b"quit":
                    return
                if not self.silent:
                    self._serve(raw, client)
        except BaseException as err:  # reported by __exit__
            self.error = err

    def _signed(self, session: int, sequence: int, operation: int, payload: bytes) -> bytes:
        raw = struct.pack("<IBB", 1_000_030, session, sequence)
        raw += struct.pack(">H", operation | 0x2000) + payload
        return raw + hmac.digest(KEY, raw, hashlib.sha1)

    def _serve(self, raw: bytes, client) -> None:
        assert hmac.digest(KEY, raw[:-20], hashlib.sha1) == raw[-20:]
        assert raw[6] & 0xE0 == 0x60
        assert int.from_bytes(raw[-22:-20], "big") == client[1]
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
                self._read = payload[1] - 1 if payload[2] == 0xFF else payload[4] - 1
                self._restarts = payload[-1] == 0x34
                if self.glitches:
                    self.glitches -= 1
                    self.state = io2w.RX
        self._socket.sendto(self._signed(SESSION, raw[5], operation, reply), client)
        for body in answer or ():
            if body[8] == 0x29:
                event = bytes([2, 0, 32, 33, 0]) + io2w.encode(body, 32)
                event += bytes([2, 0, 1, 7, 0]) + bytes(self.regs[13:16]) + b"\xba\x83\x05"
                event += bytes([3, 0, 0xFF, 0xB3, 2, 0, 180, 3, 0, 0, 0])
            else:
                self.state = io2w.IDLE
                self.regs[6] = io2w.SENT
                event = bytes([self._read + 1, 0]) + io2w.encode(body, self._read)
                event += bytes([2, 0, 0, 2, 0, 0])
            self._socket.sendto(self._signed(SESSION | 0x80, 1, 0x123, event), client)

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
        discovery = data.startswith(b"\xaa" * 32 + b"\xff\xb3")
        body = io2w.decode(data[34:] if discovery else data)
        assert body is not None
        self.sent.append(body)
        if self.on_request:
            self.on_request()
        if self.motors:
            return [a for motor in self.motors for a in motor.answer(body)]
        return self.replies.pop(0) if self.replies else ()

    def _spi(self, payload: bytes):
        assert payload[0] == 1
        rest, reply, answer = payload[1:], b"", None
        while rest:
            size = int.from_bytes(rest[:2], "little")
            command, data, rest = rest[2], rest[3:2 + size], rest[2 + size:]
            out = bytes(len(data))
            if command == 0x36:
                self.state = io2w.RX if data else io2w.IDLE
            elif command == 0x34:
                self.state = io2w.RX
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
                if changed:
                    self._signal()
            elif command == 0x3A:
                noise, self._noise = self._noise, 0
                if noise:
                    self._signal()
            elif command == 0xFB:
                out = bytes([self._noise])
            elif command == 0x06:
                self.regs[6] = data[0]
            elif command == 0x7F:
                if self.state == io2w.IDLE:
                    self._loaded = data
                else:
                    assert self.state == 0x13
                    answer = self._transmit(data)
                    if self.only_woken is False:
                        answer = None
                    self.state = io2w.RX
            elif command == 0xC0:
                out = bytes(self.regs)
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
            reply += bytes([size, 0, 0]) + out
        return reply, answer
