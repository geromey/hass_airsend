"""Tests for the information given by a motor, against a simulated box and motor."""
import pytest

from custom_components.airsend import info, io2w, pairing

from .fake_duo import CHANNEL, HUB, KEY, MOTOR, FakeDuo, FakeMotor

SECRET = bytes([0x56]) * 16
NAME = b"Patio Awning".ljust(16, b"\0")
# Contents of the answers of real devices, from Home IO Control.
SSL_NAME = b"\0Shutter".ljust(16, b"\0")
SSL_TYPE = bytes.fromhex("00000000000000000002008000000000")
# Lowest closure accepted by a VELUX window, in dry weather.
DRY = bytes(7)
RS100_PRODUCT = b"5163341E02" + bytes.fromhex("0400ffff")


@pytest.fixture(autouse=True)
def allow_sockets(socket_enabled):
    """These tests use UDP on the loopback interface."""


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    monkeypatch.setattr(info, "WAIT", 0.2)


@pytest.fixture
def duo():
    with FakeDuo() as duo:
        motor = FakeMotor()
        motor.key = SECRET
        motor.info = {
            info.NAME: NAME, info.PRODUCT: RS100_PRODUCT, info.TYPE: SSL_TYPE, info.LIMIT: DRY,
        }
        duo.motors = [motor]
        yield duo
    assert duo.restored


def ask(duo, request=info.NAME) -> info.Reply:
    return info.ask(duo.address, KEY, HUB, MOTOR, CHANNEL, SECRET, request)


def commands(duo) -> list[int]:
    return [body[8] for body in duo.sent]


def test_frames_match_a_public_somfy_exchange() -> None:
    """Name of an awning, from Home IO Control."""
    key = bytes.fromhex("decafc0ffee0ff1cebadbeeff00dba11")
    hub, motor = bytes.fromhex("c0ffee"), bytes.fromhex("30e1f2")
    body = pairing._frame(0x40, 0x20, motor, hub, info.NAME)
    assert body.hex() == "482030e1f2c0ffee50"
    answer = pairing.proof(hub, motor, key, body, bytes.fromhex("e68b2c7767e2"))
    assert answer.hex() == "0e2030e1f2c0ffee" "3d286ef4b71e4d"


@pytest.mark.parametrize("request_code", info.REQUESTS)
def test_direct_answer(duo, request_code) -> None:
    reply = ask(duo, request_code)
    assert reply.data == duo.motors[0].info[request_code]
    assert reply.refusal is None
    assert commands(duo) == [request_code]


@pytest.mark.parametrize("request_code", info.REQUESTS)
def test_answer_after_a_challenge(duo, request_code) -> None:
    duo.motors[0].guarded = True
    reply = ask(duo, request_code)
    assert reply.data == duo.motors[0].info[request_code]
    assert reply.codes == (f"{request_code:02x}w:3c", f"3dw:{request_code + 1:02x}")
    assert len(reply.frames) == 2
    assert commands(duo) == [request_code, 0x3D]


@pytest.mark.parametrize("guarded", [False, True])
def test_unknown_request(duo, guarded) -> None:
    duo.motors[0].guarded, duo.motors[0].info = guarded, {}
    reply = ask(duo)
    assert reply.refusal == b"\x08" and reply.data is None


def test_silence_is_not_repeated(duo) -> None:
    duo.motors[0].behaviour = "silent"
    reply = ask(duo)
    assert (reply.data, reply.refusal, reply.frames) == (None, None, ())
    assert commands(duo) == [info.NAME]


def test_a_lost_answer_after_the_proof(duo) -> None:
    duo.motors[0].guarded, duo.motors[0].hears = True, [True, False]
    reply = ask(duo)
    assert (reply.data, reply.refusal) == (None, None)
    assert commands(duo) == [info.NAME, 0x3D]


def test_the_longest_answer_needs_a_longer_reading(duo, monkeypatch) -> None:
    """A name takes 272 bits. The window used for a position cuts it."""
    body = bytes([0x98, 0]) + HUB + MOTOR + b"\x51" + NAME
    assert len(body) == 25 and len(io2w._bits(body)) == 272
    fifo = io2w.encode(body, 48)
    assert io2w.decode(fifo[:io2w.READ]) is None
    assert io2w.decode(fifo[:info.READ]) == body
    assert info.SENT >= info.READ
    # FIFO threshold in reception, in steps of four bytes.
    assert 4 * (io2w._profile(b"\0\0\0", info.READ, info.SENT)[7] & 15) + 4 == info.READ
    monkeypatch.setattr(info, "SENT", 35)
    assert ask(duo).data is None


@pytest.mark.parametrize("request_code", [0x00, 0x03, 0x2C, 0x31, 0x52, 0x58, None])
def test_refuses_any_other_request(duo, request_code) -> None:
    with pytest.raises(io2w.Io2wError, match="not a reading"):
        ask(duo, request_code)
    assert duo.requests == []


def test_a_change_in_the_memory_is_reported(duo) -> None:
    duo.on_request = lambda: duo.memory.__setitem__(100, 1)
    with pytest.raises(io2w.Io2wError, match="memory"):
        ask(duo)


@pytest.mark.parametrize(
    ("data", "name"),
    [(NAME, "Patio Awning"), (SSL_NAME, "Shutter"), (b"\x0cWindow operator", "Window operator"), (bytes(16), ""), (b"", ""),
     ("Été".encode("latin-1").ljust(16, b" "), "Été")],
)
def test_name(data, name) -> None:
    assert info.parse_name(data) == name


def test_product_and_type() -> None:
    assert info.parse_product(RS100_PRODUCT) == "5163341E02"
    assert info.parse_product(bytes(14)) == ""
    assert info.parse_product(b"\x01\xff" + bytes(12)) == ""
    assert info.parse_type(SSL_TYPE) == (2, 0)
    assert info.parse_type(bytes(5)) is None


@pytest.mark.parametrize(
    ("data", "limit"),
    [(DRY, 0), (b"\0\xba" + bytes(5), 93), (b"\0\xc8" + bytes(5), 100),
     (b"\0\xd4" + bytes(5), None), (b"\0\xba", None), (b"", None)],
)
def test_limit(data, limit) -> None:
    assert info.parse_limit(data) == limit
