"""Simulated AirSend Duo with one two-way io-homecontrol motor.

Every key and address is fictitious. The server checks signatures, tracks the
radio registers and answers the position request like the real shutter did.
"""
import hashlib
import hmac
import socket
import struct
import threading

from custom_components.airsend import io2w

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
        self._socket.sendto(self._signed(SESSION, raw[5], operation, reply), client)
        for body in answer or ():
            self.state = io2w.IDLE
            event = bytes([io2w.READ + 1, 0]) + io2w.encode(body, io2w.READ)
            event += bytes([2, 0, 0, 2, 0, 0])
            self._socket.sendto(self._signed(SESSION | 0x80, 1, 0x123, event), client)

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
            elif command == 0x40:
                self.regs[:] = data[:25]
            elif command == 0x06:
                self.regs[6] = data[0]
            elif command == 0x7F:
                assert self.state == 0x13 and self.regs[6] == len(data)
                body = io2w.decode(data)
                assert body is not None
                self.sent.append(body)
                if self.on_request:
                    self.on_request()
                self.state = io2w.RX
                answer = self.replies.pop(0) if self.replies else ()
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
            else:
                assert command in (0x3A, 0x3B, 0xFA, 0xFB, 0xCA, 0xF4), hex(command)
            reply += bytes([size, 0, 0]) + out
        return reply, answer
