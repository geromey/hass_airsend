"""Tests for the two-way position reader, against a simulated box."""
import threading
import time

import pytest

from custom_components.airsend import io2w

from .fake_duo import CHANNEL, HUB, KEY, MOTOR, FakeDuo, frame, status


@pytest.fixture(autouse=True)
def allow_sockets(socket_enabled):
    """These tests use UDP on the loopback interface."""


def read(duo: FakeDuo, **kwargs) -> io2w.Position:
    options = {"key": KEY, "hub": HUB, "motor": MOTOR, "channel": CHANNEL, **kwargs}
    return io2w.read_position(duo.address, **options)


def test_reads_the_position_and_restores_the_radio() -> None:
    with FakeDuo([[status(0x3100, 0x6400)]]) as duo:
        position = read(duo, verify_memory=True)
    assert position == io2w.Position(closed=24.5, target=50.0)
    assert duo.sent == [bytes.fromhex("4b20010209910203") + bytes([3, 3, 0, 0])]
    assert duo.restored and duo.closed == 1


def test_only_the_position_request_can_be_sent() -> None:
    """Whatever the motor answers, nothing else goes on air."""
    for answer in (frame(0x3C, bytes(6)), frame(0xFE, b"\x88"), frame(0x04, b"\0")):
        with FakeDuo([[answer]]) as duo:
            with pytest.raises(io2w.Io2wError):
                read(duo)
        assert {body[8] for body in duo.sent} == {0x03}
        assert duo.restored


def test_ignores_other_devices() -> None:
    with FakeDuo([[status(0xC800, source=b"\x05\x06\x07")], [status(0)]]) as duo:
        assert read(duo).closed == 0
    assert len(duo.sent) == 2


def test_accepts_the_motor_after_an_unrelated_frame() -> None:
    with FakeDuo([[status(0, source=b"\x05\x06\x07")]]) as duo:
        duo.event_first = True
        duo.on_relisten = [status(0x3100)]
        assert read(duo).closed == 24.5
    assert len(duo.sent) == 1
    assert duo.restored and duo.closed == 1


def test_a_queued_reply_does_not_prevent_cancellation() -> None:
    stop = threading.Event()
    with FakeDuo([[status(0)]]) as duo:
        duo.event_first = True
        duo.on_request = stop.set
        with pytest.raises(io2w.Interrupted):
            read(duo, stop=stop)
    assert len(duo.sent) == 1
    assert duo.restored and duo.closed == 1


def test_silent_motor() -> None:
    with FakeDuo() as duo:
        with pytest.raises(io2w.NoAnswer):
            read(duo)
    assert len(duo.sent) == io2w.ATTEMPTS
    assert duo.restored and duo.closed == 1


def test_status_data_hides_the_last_controller() -> None:
    """The answer of a VELUX SSL shutter, with the addresses of this test."""
    data = bytes.fromhex("05 60 c8 00 c7 55 00 00") + HUB + bytes.fromhex("01 00 00")
    assert io2w.status_data(frame(4, data)) == "05 60 c8 00 c7 55 00 00 hub 01 00 00"
    other = data[:8] + b"\x05\x06\x07" + data[11:]
    assert io2w.status_data(frame(4, other)) == "05 60 c8 00 c7 55 00 00 other 01 00 00"
    assert io2w.status_data(frame(4, data[:10])) == "05 60 c8 00 c7 55 00 00 ?? ??"
    assert io2w.status_data(status(0x3100)) == "05 00 31 00 31 00 00 00"


def test_status_fields() -> None:
    """Answers read on 19 December 2026, and a moving SSL shutter from home_io_control."""
    shutter = bytes.fromhex("05 60 00 00 00 00 00 00") + HUB + bytes.fromhex("01 00 00")
    with FakeDuo([[frame(4, shutter)]]) as duo:
        status = read(duo)
    assert (status.closed, status.target, status.moving, status.battery) == (0, 0, False, "full")
    assert (status.remaining, status.last_by_hub, status.origin) == (0, True, "user")

    window = io2w.parse_status(frame(4, bytes.fromhex("05 00 c8 00 c8 00 00 00") + HUB + b"\1\0\0"))
    assert (window.closed, window.battery, window.last_by_hub) == (100, None, True)

    moving = bytes.fromhex("04 60 00 00 00 5c 00 01 05 06 07 10 00 00")
    status = io2w.parse_status(frame(4, moving))
    assert (status.moving, status.remaining, status.last_by_hub, status.origin) == (
        True, 1, False, "motor")

    # Short answers, and a motor that pads the last command with zeros.
    short = io2w.parse_status(status_frame := frame(4, bytes.fromhex("05 40 00 00 00 00")))
    assert (short.battery, short.remaining, short.last_by_hub, short.origin) == ("normal", None, None, None)
    assert io2w.parse_position(status_frame) == short
    padded = io2w.parse_status(frame(4, bytes.fromhex("05 20 00 00 00 00 ff ff 00 00 00 01")))
    assert (padded.battery, padded.remaining, padded.last_by_hub) == ("low", None, None)


def test_unknown_position() -> None:
    with FakeDuo([[status(0xF7FF)]]) as duo:
        assert read(duo) == io2w.Position(closed=None, target=None)


def test_a_command_interrupts_the_reading() -> None:
    stop = threading.Event()
    with FakeDuo() as duo:
        duo.on_request = stop.set
        started = time.monotonic()
        with pytest.raises(io2w.Interrupted):
            read(duo, stop=stop)
        assert time.monotonic() - started < 2
    assert len(duo.sent) == 1
    assert duo.restored and duo.closed == 1


def test_wrong_channel_sends_nothing() -> None:
    with FakeDuo(channel=(26848, 1)) as duo:
        with pytest.raises(io2w.Io2wError, match="does not know the channel"):
            read(duo)
    assert duo.sent == [] and duo.restored and duo.closed == 1


def test_silent_box(monkeypatch) -> None:
    monkeypatch.setattr(io2w, "TIMEOUT", 0.2)
    with FakeDuo() as duo:
        duo.silent = True
        with pytest.raises(io2w.Io2wError, match="did not answer"):
            read(duo)


def test_frame_round_trip_and_corruption() -> None:
    body = io2w.position_request(HUB, MOTOR)
    data = io2w.encode(body, io2w.SENT)
    assert io2w.decode(data) == body
    for index in (1, 5, 14):
        changed = bytearray(data)
        changed[index] ^= 0x10
        assert io2w.decode(bytes(changed)) is None
    assert io2w.decode(data[:10]) is None


@pytest.mark.parametrize(
    ("spurl", "host"),
    [
        ("sp://0123456789abcdef@192.0.2.1", "192.0.2.1"),
        ("sp://0123456789abcdef@[fe80::1]?gw=0&rhost=192.0.2.1", "192.0.2.1"),
    ],
)
def test_locator(spurl, host) -> None:
    assert io2w.parse_locator(spurl) == ((host, 33863), b"0123456789abcdef")


@pytest.mark.parametrize("spurl", [None, "", "sp://short@192.0.2.1", "sp://0123456789abcdef@[fe80::1]"])
def test_invalid_locator_is_not_disclosed(spurl) -> None:
    with pytest.raises(io2w.Io2wError) as err:
        io2w.parse_locator(spurl)
    assert "abcdef" not in str(err.value) and "short@" not in str(err.value)


@pytest.mark.parametrize("value", [None, 910203, "91020", "9102zz", b"910203"])
def test_invalid_address(value) -> None:
    with pytest.raises(io2w.Io2wError):
        io2w.parse_address(value)


@pytest.mark.parametrize(
    ("hub", "motor"), [(HUB, HUB), (bytes(3), MOTOR), (HUB, bytes(3)), (HUB, b"\xff" * 3)]
)
def test_invalid_request(hub, motor) -> None:
    with pytest.raises(io2w.Io2wError):
        io2w.position_request(hub, motor)
