"""Tests for the two-way pairing, against a simulated box and motor."""
import threading

import pytest

from custom_components.airsend import io2w, pairing
from custom_components.airsend.pairing import Motor, Outcome

from .fake_duo import CHANNEL, HUB, KEY, MOTOR, FakeDuo, FakeMotor, status

SECRET = bytes([0x56]) * 16
OTHER = b"\x05\x06\x07"


@pytest.fixture(autouse=True)
def allow_sockets(socket_enabled):
    """These tests use UDP on the loopback interface."""


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    monkeypatch.setattr(pairing, "LISTEN_TIME", 0.1)
    monkeypatch.setattr(pairing, "CALL_TIME", 0.1)


def install(duo, **kwargs):
    return pairing.install_key(duo.address, KEY, HUB, MOTOR, CHANNEL, SECRET, **kwargs)


def verify(duo, secret=SECRET):
    return pairing.verify(duo.address, KEY, HUB, MOTOR, CHANNEL, secret)


def commands(duo) -> list[int]:
    return [body[8] for body in duo.sent]


@pytest.mark.parametrize("checking_key", [True, False])
def test_busy_radio_does_not_extend_the_reply_deadline(monkeypatch, checking_key) -> None:
    """Each restart queues another unrelated frame before the box replies."""
    monkeypatch.setattr(pairing, "VERIFICATIONS", 1)
    monkeypatch.setattr(pairing, "BROADCAST_CALLS", 1)
    monkeypatch.setattr(io2w, "ATTEMPTS", 1)
    monkeypatch.setattr(io2w, "ANSWER", pairing.CALL_TIME)
    other = status(0, source=OTHER)
    with FakeDuo([[other]]) as duo:
        duo.event_first = True
        duo.air = 0.04
        duo.on_relisten = [other] * 8
        if checking_key:
            assert verify(duo) == (False, None)
            assert commands(duo) == [0x2A, 0x2A]  # direct call, then broadcast
        else:
            with pytest.raises(io2w.NoAnswer):
                io2w.read_position(duo.address, KEY, HUB, MOTOR, CHANNEL)
            assert commands(duo) == [0x03]
    assert 0 < len(duo.on_relisten) < 8
    assert duo.restored and duo.closed == (2 if checking_key else 1)


def test_frames_match_a_public_velux_exchange() -> None:
    """Public exchange between a KLR 200 and a KUX 100, from Home IO Control."""
    key = bytes.fromhex("decafc0ffee0ff1cebadbeeff00dba11")
    hub, motor = bytes.fromhex("438d43"), bytes.fromhex("38eda1")
    assert pairing.key_transfer(hub, motor, key, bytes.fromhex("9c9ccde3201c")).hex() == (
        "182038eda1438d4332" "70313eeabc6fcfbcabe18346b9e700a1"
    )
    call = pairing.roll_call(hub, key, bytes.fromhex("4a15c21f9733"))
    assert call.hex() == "d43000003b438d432a" "4a15c21f9733" "f497fd5ac26e"
    previous = bytes.fromhex("4b2038eda1438d4337b62bbb")
    answer = pairing.proof(hub, motor, key, previous, bytes.fromhex("6445e081dc93"))
    assert answer.hex() == "0e2038eda1438d43" "3df0303cc778ef"


def test_discovery_finds_the_waiting_motor_only() -> None:
    with FakeDuo() as duo:
        duo.motors = [FakeMotor()]
        assert pairing.discover(duo.address, KEY, HUB, CHANNEL) == {Motor(MOTOR, 0x80, 1)}
        duo.motors[0].waiting = False
        assert pairing.discover(duo.address, KEY, HUB, CHANNEL) == set()
    assert commands(duo) == [0x28] * 7  # one answer, then two groups on three frequencies
    assert duo.restored and duo.closed == 2


@pytest.mark.parametrize("group", pairing.DISCOVERY_GROUPS)
def test_discovery_calls_both_groups(group) -> None:
    """A real window answered 3B after a discovery to 3F had failed."""
    with FakeDuo() as duo:
        duo.motors = [FakeMotor(kind=0x0101)]
        duo.motors[0].groups = (group,)
        assert pairing.discover(duo.address, KEY, HUB, CHANNEL) == {Motor(MOTOR, 0x0101, 1)}
    assert duo.sent[-1][2:5] == group


def test_discovery_frame_matches_a_public_velux_exchange() -> None:
    with FakeDuo() as duo:
        pairing.discover(duo.address, KEY, bytes.fromhex("438d43"), CHANNEL)
    assert duo.sent[0].hex() == "c81000003b438d4328"


def test_discovery_reports_every_motor() -> None:
    with FakeDuo() as duo:
        duo.motors = [FakeMotor(), FakeMotor(OTHER, kind=0x0101, brand=2)]
        found = pairing.discover(duo.address, KEY, HUB, CHANNEL)
    assert found == {Motor(MOTOR, 0x80, 1), Motor(OTHER, 0x0101, 2)}


@pytest.mark.parametrize(
    ("behaviour", "outcome", "sent", "held"),
    [
        ("normal", Outcome.CONFIRMED, [0x2C, 0x31, 0x32], True),
        ("proof", Outcome.CONFIRMED, [0x2C, 0x31, 0x32, 0x3D], True),
        ("refuse", Outcome.REFUSED, [0x2C, 0x31, 0x32], False),
        ("lost", Outcome.UNCONFIRMED, [0x2C] + [0x31, 0x32] * 3, True),
        ("silent", Outcome.SILENT, [0x2C] * 6 + [0x31] * 14, False),
    ],
)
def test_key_exchange(behaviour, outcome, sent, held) -> None:
    with FakeDuo() as duo:
        duo.motors = [FakeMotor(behaviour=behaviour)]
        assert install(duo) is outcome
        assert commands(duo) == sent
        assert duo.motors[0].key == (SECRET if held else None)
        duo.sent.clear()
        assert verify(duo) == (held, 24.5 if held else None)
        assert verify(duo, bytes(16)) == (False, None)
        assert set(commands(duo)) == ({0x2A, 0x03} if held else {0x2A})
    assert duo.restored


def test_the_key_is_never_sent_in_clear() -> None:
    with FakeDuo() as duo:
        duo.motors = [FakeMotor()]
        install(duo)
    assert all(SECRET not in body for body in duo.sent)


def test_a_command_stops_the_pairing_before_the_key_only() -> None:
    stop = threading.Event()
    with FakeDuo() as duo:
        duo.motors = [FakeMotor(behaviour="lost")]
        duo.on_request = lambda: commands(duo)[-1] == 0x2C and stop.set()
        with pytest.raises(io2w.Interrupted):
            install(duo, stop=stop)
        assert commands(duo) == [0x2C]
        stop.clear()
        duo.on_request = lambda: commands(duo)[-1] == 0x32 and stop.set()
        assert install(duo, stop=stop) is Outcome.UNCONFIRMED
        assert duo.motors[0].key == SECRET
    assert duo.restored


def test_refuses_a_box_that_does_not_know_the_cover() -> None:
    with FakeDuo(channel=(26848, 1)) as duo:
        duo.motors = [FakeMotor()]
        with pytest.raises(io2w.Io2wError):
            install(duo)
    assert duo.sent == []


def test_categories() -> None:
    """191 is the category that prepared the real shutter."""
    assert pairing.Kind.SHUTTER.category == 191
    assert pairing.Kind.WINDOW.category == 0x13F
    for _ in range(50):
        address = pairing.new_controller()
        assert len(address) == 3 and address[0] & 0xC0 == 0x80


def test_installs_the_radio_profile_again() -> None:
    """Seen on the real box: nothing is transmitted until the radio is ready."""
    for glitches in (1, io2w.INSTALLS - 1):
        with FakeDuo() as duo:
            duo.motors = [FakeMotor()]
            duo.glitches = glitches
            assert len(pairing.discover(duo.address, KEY, HUB, CHANNEL)) == 1
            duo.glitches = glitches
            assert install(duo) is Outcome.CONFIRMED
            assert commands(duo) == [0x28, 0x2C, 0x31, 0x32]
        assert duo.restored


def test_gives_up_without_transmitting() -> None:
    with FakeDuo() as duo:
        duo.motors = [FakeMotor()]
        duo.glitches = 2 * io2w.INSTALLS  # two programs per attempt
        with pytest.raises(io2w.Io2wError, match="registers ok, state 0d0000, power True"):
            pairing.discover(duo.address, KEY, HUB, CHANNEL)
        assert duo.sent == []
    assert duo.restored


def test_the_previous_program_does_not_fill_the_buffer_with_noise() -> None:
    """Seen on the real box: 54 bytes received before the transmission."""
    with FakeDuo() as duo:
        duo.motors = [FakeMotor()]
        duo.edges = True
        for _ in range(3):
            assert len(pairing.discover(duo.address, KEY, HUB, CHANNEL)) == 1
        assert install(duo) is Outcome.CONFIRMED
        assert verify(duo) == (True, 24.5)
        position = io2w.read_position(duo.address, KEY, HUB, MOTOR, CHANNEL)
        assert position.closed == 24.5
    assert duo.restored


def test_insists_when_the_motor_misses_requests() -> None:
    """The real motor heard about half of them."""
    with FakeDuo() as duo:
        duo.motors = [FakeMotor()]
        duo.motors[0].deaf = 5
        assert install(duo) is Outcome.CONFIRMED
    assert commands(duo) == [0x2C] * 6 + [0x31] * 6 + [0x32]


@pytest.mark.parametrize("awake", [True, False])
def test_verifies_a_motor_awake_or_resting(awake) -> None:
    """A motor awake ignores long preambles, and a resting one short ones."""
    with FakeDuo() as duo:
        duo.motors = [FakeMotor()]
        duo.motors[0].key = SECRET
        duo.only_woken = not awake
        assert verify(duo) == (True, 24.5)
        assert commands(duo) == ([0x2A, 0x03] if awake else [0x2A, 0x2A, 0x03, 0x03])


def test_verifies_a_motor_that_only_answers_broadcasts() -> None:
    """The real window missed every direct call and two broadcasts out of five."""
    with FakeDuo() as duo:
        duo.motors = [FakeMotor(kind=0x0101)]
        duo.motors[0].key = SECRET
        duo.missed_calls = 2
        assert verify(duo) == (True, 24.5)
        assert commands(duo) == [0x2A] * (pairing.VERIFICATIONS + 3) + [0x03]
        duo.sent.clear()
        assert verify(duo, bytes(16)) == (False, None)
        assert commands(duo) == [0x2A] * (pairing.VERIFICATIONS + pairing.BROADCAST_CALLS)
    assert duo.restored and duo.closed == 5


def test_another_holder_of_the_key_does_not_confirm_the_motor() -> None:
    with FakeDuo() as duo:
        duo.motors = [FakeMotor(OTHER)]
        duo.motors[0].key = SECRET
        duo.missed_calls = 0
        assert verify(duo) == (False, None)
