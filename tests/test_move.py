"""Tests for the experimental two-way movement, against a simulated box and motor."""
import threading
import time

import pytest

from custom_components.airsend import io2w, move, pairing
from custom_components.airsend.io2w import Position
from custom_components.airsend.move import Outcome

from .fake_duo import CHANNEL, HUB, KEY, MOTOR, FakeDuo, FakeMotor

SECRET = bytes([0x56]) * 16
OPEN = 0x0000
WANTED = 0x4C00  # 62 % open
# Durations close to those deduced from the real box.
SIGNATURE, AIR = 0.022, 0.015


@pytest.fixture(autouse=True)
def allow_sockets(socket_enabled):
    """These tests use UDP on the loopback interface."""


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    monkeypatch.setattr(move, "WAIT", 0.2)


@pytest.fixture
def duo():
    with FakeDuo() as duo:
        motor = FakeMotor()
        motor.key, motor.closed, motor.target = SECRET, OPEN, OPEN
        duo.motors = [motor]
        yield duo
    assert duo.restored


def order(duo, opening=62, secret=SECRET, **kwargs):
    return move.move(duo.address, KEY, HUB, MOTOR, CHANNEL, secret, opening, **kwargs)


def read(duo) -> Position:
    return io2w.read_position(duo.address, KEY, HUB, MOTOR, CHANNEL)


def commands(duo) -> list[int]:
    return [body[8] for body in duo.sent]


def realistic(duo, event_first=False, window=float("inf")) -> None:
    duo.signature, duo.air, duo.event_first = SIGNATURE, AIR, event_first
    duo.motors[0].air, duo.motors[0].window = AIR, window


def test_order_matches_a_public_ssl_command() -> None:
    """Set position to 13 % of closure, from a capture of Home IO Control."""
    body = move.movement_request(bytes.fromhex("e3f1d3"), bytes.fromhex("3943da"), 87)
    assert body.hex() == "50203943dae3f1d30001631a0080d80600"
    assert move.movement_request(HUB, MOTOR, 62)[11:13] == WANTED.to_bytes(2, "big")
    for opening in (-1, 101, 62.0, None):
        with pytest.raises(io2w.Io2wError):
            move.movement_request(HUB, MOTOR, opening)


def test_lengths_hold_the_frames_and_their_answers() -> None:
    body = move.movement_request(HUB, MOTOR, 62)
    answer = pairing.proof(HUB, MOTOR, SECRET, body, bytes(6))
    for frame, size in ((body, move.COMMAND), (answer, move.PROOF)):
        assert io2w.decode(io2w.encode(frame, size)) == frame
        assert size >= move.READ


def test_a_short_length_would_lose_the_acknowledgement(duo, monkeypatch) -> None:
    """Seen on the real shutter, which moved without any acknowledgement."""
    monkeypatch.setattr(move, "PROOF", 22)
    assert order(duo).outcome is Outcome.UNACKNOWLEDGED
    assert duo.motors[0].closed == WANTED


@pytest.mark.parametrize("event_first", [False, True])
def test_moves_whatever_the_order_of_the_packets(duo, event_first) -> None:
    """The challenge may arrive before or after the answer of the box."""
    duo.event_first = event_first
    before = read(duo)
    started = time.monotonic()
    attempt = order(duo)
    assert attempt.outcome is Outcome.ACKNOWLEDGED
    assert attempt.codes == ("00w:3c", "3dw:04")
    assert started + io2w.WAKE * 2 <= attempt.timing.proof_sent_at <= time.monotonic()
    assert duo.transmissions == 3  # reading, order, proof
    assert commands(duo) == [0x03, 0x00, 0x3D]
    assert move.proves_movement(62, before, read(duo), read(duo))


@pytest.mark.parametrize(
    ("behaviour", "outcome", "sent", "closed"),
    [
        ("silent", Outcome.SILENT, [0x00] * io2w.ATTEMPTS, OPEN),
        ("refuse", Outcome.REFUSED, [0x00], OPEN),
        ("stuck", Outcome.ACKNOWLEDGED, [0x00, 0x3D], OPEN),
        ("unheard", Outcome.UNACKNOWLEDGED, [0x00, 0x3D], WANTED),
    ],
)
def test_a_proof_is_never_repeated(duo, behaviour, outcome, sent, closed) -> None:
    """A lost acknowledgement does not mean that the motor did not move."""
    duo.motors[0].behaviour = behaviour
    attempt = order(duo)
    assert attempt.outcome is outcome
    assert commands(duo) == sent
    assert duo.motors[0].closed == closed


def test_a_wrong_key_moves_nothing(duo) -> None:
    assert order(duo, secret=bytes(16)).outcome is Outcome.UNACKNOWLEDGED
    assert duo.motors[0].closed == OPEN


def test_a_late_acknowledgement_is_not_awaited(duo) -> None:
    duo.late = 0.4
    assert order(duo).outcome is Outcome.UNACKNOWLEDGED
    assert commands(duo) == [0x00, 0x3D]
    assert read(duo).closed == 38  # The next session is not disturbed.


def test_an_acknowledgement_is_not_a_position(duo) -> None:
    """The motor accepted the order but did not move."""
    duo.motors[0].behaviour = "stuck"
    before = read(duo)
    attempt = order(duo)
    assert attempt.outcome is Outcome.ACKNOWLEDGED
    assert not hasattr(attempt, "closed") and not hasattr(attempt, "target")
    assert not move.proves_movement(62, before, read(duo), read(duo))


def test_what_proves_a_movement() -> None:
    opened, moving = Position(0, 0), Position(12.5, 38)
    there, coarse = Position(38, 38), Position(38.4, 38)
    assert move.proves_movement(62, opened, there, coarse)
    assert not move.proves_movement(62, opened, moving, there)
    assert not move.proves_movement(62, opened, there, Position(38, 100))
    assert not move.proves_movement(62, opened, there, Position(None, 38))
    # The motor was already there, or already going there because of another order.
    assert not move.proves_movement(62, there, there, there)
    assert not move.proves_movement(62, moving, there, there)
    assert not move.proves_movement(62, Position(None, None), there, there)


def test_a_command_interrupts_before_the_order_only(duo) -> None:
    stop = threading.Event()
    duo.on_request = stop.set
    assert order(duo, stop=stop).outcome is Outcome.ACKNOWLEDGED
    duo.sent.clear()
    with pytest.raises(io2w.Interrupted):
        order(duo, opening=10, stop=stop)
    assert commands(duo) == []


@pytest.mark.parametrize("event_first", [False, True])
def test_where_the_time_goes(duo, event_first) -> None:
    """The host adds little, even when the event waits for the answer of the box."""
    realistic(duo, event_first)
    attempt = order(duo, wake=0)
    assert attempt.outcome is Outcome.ACKNOWLEDGED
    timing, (wait,) = attempt.timing, duo.motors[0].waits
    # One signature to send the challenge and one to check the request.
    assert 2 * SIGNATURE <= wait < 4 * SIGNATURE
    assert timing.computing < 10
    if event_first:
        # The box signs its answer after the event, and handles nothing meanwhile.
        assert timing.queued >= 1000 * SIGNATURE * 0.9
    else:
        assert timing.queued == 0


@pytest.mark.parametrize(
    ("window", "outcome"), [(0.020, Outcome.UNACKNOWLEDGED), (0.5, Outcome.ACKNOWLEDGED)]
)
def test_a_late_proof_looks_like_the_real_failure(duo, window, outcome) -> None:
    """Challenge received, no acknowledgement, same position and same target."""
    realistic(duo, window=window)
    attempt = order(duo, wake=0)
    assert attempt.outcome is outcome
    assert attempt.codes[0] == "00w:3c"
    assert (duo.motors[0].closed == OPEN) is (outcome is Outcome.UNACKNOWLEDGED)


def halt(duo, secret=SECRET, **kwargs):
    motor = duo.motors[0]
    motor.closed, motor.target = 0x2600, WANTED  # moving
    return move.halt(duo.address, KEY, HUB, MOTOR, CHANNEL, secret, **kwargs)


def test_stops_a_motor_that_misses_most_requests(duo) -> None:
    """The order is repeated until the challenge, then the proof until its answer."""
    duo.motors[0].hears = [False, False, True, False, False, False, True]
    attempt = halt(duo)
    assert attempt.outcome is Outcome.ACKNOWLEDGED
    assert attempt.codes == ("00:-", "00:-", "00:3c", "3d:-", "3d:-", "3d:-", "3d:04")
    assert commands(duo) == [0x00] * 3 + [0x3D] * 4
    assert len({bytes(body) for body in duo.sent}) == 2
    assert duo.sent[0][9:] == b"\x01\x63\xd2\0\0\0"
    assert read(duo) == Position(19, None)


@pytest.mark.parametrize(
    ("hears", "secret", "outcome"),
    [
        ([False] * 99, SECRET, Outcome.SILENT),
        ([True] + [False] * 99, SECRET, Outcome.UNACKNOWLEDGED),
        ([], bytes(16), Outcome.UNACKNOWLEDGED),
    ],
)
def test_gives_up_stopping_after_a_while(duo, hears, secret, outcome) -> None:
    duo.motors[0].hears = hears
    assert halt(duo, secret, duration=0.4).outcome is outcome
    assert duo.motors[0].target == WANTED


def test_a_refused_stop_is_not_repeated(duo) -> None:
    duo.motors[0].behaviour = "refuse"
    assert halt(duo).outcome is Outcome.REFUSED
    assert commands(duo) == [0x00]


def test_a_command_interrupts_the_repeated_stop(duo) -> None:
    stop = threading.Event()
    duo.on_request, duo.motors[0].hears = stop.set, [False] * 99
    with pytest.raises(io2w.Interrupted):
        halt(duo, stop=stop)
    assert commands(duo) == [0x00]


def measure(duo, **kwargs) -> move.Delay:
    duo.noise_clock = True
    delay = move.measure_delay(duo.address, KEY, CHANNEL, **kwargs)
    assert duo.transmissions == 0 and duo.sent == []
    return delay


@pytest.mark.parametrize("stray", [False, True])
def test_measures_the_delay_without_transmitting(stray) -> None:
    """Both clocks agree, even if writing the profile runs the program."""
    with FakeDuo() as duo:
        duo.signature, duo.stray = SIGNATURE, stray
        delay = measure(duo, rounds=4)
    assert duo.restored
    assert all(0.7 < clock < 1.3 for clock in delay.clocks.values())
    assert [r.rate for r in delay.rounds] == list(move.CLOCKS) * 2
    for result in delay.rounds:
        assert result.registers == f"{result.rate:02x}6f"
        assert 1000 * 2 * SIGNATURE - 4 <= result.box < 1000 * 4 * SIGNATURE
        assert result.host < 1000 * SIGNATURE * 1.5 and bool(result.strays) is stray
    requests = [payload for _, _, operation, payload in duo.requests if operation == 0x125]
    load = max((p for p in requests if b"\x7f" + bytes(move.PROOF) in p), key=len)
    assert 8 + len(load) + 2 <= 55  # same number of hash blocks as a real proof


def test_keeps_measurements_that_look_wrong() -> None:
    """A full buffer stops the clock. The first real trial lost its results."""
    with FakeDuo() as duo:
        duo.signature = 0.06
        delay = measure(duo, rounds=2)
    assert [(r.count, r.box) for r in delay.rounds][0] == (64, None)
    assert delay.rounds[1].box > 106


def test_keeps_the_rounds_done_before_an_error(monkeypatch) -> None:
    with FakeDuo() as duo:
        original, triggered = FakeDuo._noise_due, []

        def due(self) -> bool:
            if original(self):
                triggered.append(True)
            return original(self) and len(triggered) == 1

        monkeypatch.setattr(FakeDuo, "_noise_due", due)
        delay = measure(duo, rounds=3)
    assert len(delay.rounds) == 1 and "no reception" in delay.error


def test_ventilation(duo) -> None:
    """Order accepted by a real VELUX window, which went to 93 % of closure."""
    body = move.ventilation_request(HUB, MOTOR)
    assert body[9:].hex() == "0163d8030000"
    attempt = move.ventilate(duo.address, KEY, HUB, MOTOR, CHANNEL, SECRET)
    assert attempt.outcome is Outcome.ACKNOWLEDGED
    assert duo.sent[0] == body
    assert read(duo) == Position(93, None)


# --- Refusals -------------------------------------------------------------


@pytest.fixture
def no_pause(monkeypatch):
    monkeypatch.setattr(move, "REFUSAL_PAUSE", 0)


@pytest.mark.parametrize("codes", [[0x70], [0x18, 0x70]])
def test_a_passing_refusal_is_tried_again(duo, no_pause, codes) -> None:
    """Seen on the real window: refused, then accepted a few seconds later."""
    duo.motors[0].refusals = list(codes)
    attempt = order(duo)
    assert attempt.outcome is Outcome.ACKNOWLEDGED
    assert attempt.refusals == tuple(codes)
    assert commands(duo) == [0x00, 0x3D] * (len(codes) + 1)
    assert duo.motors[0].closed == WANTED


def test_gives_up_after_three_refusals(duo, no_pause) -> None:
    duo.motors[0].refusals = [0x70] * 9
    attempt = order(duo)
    assert attempt.outcome is Outcome.REFUSED
    assert attempt.refusals == (0x70,) * 3
    assert commands(duo) == [0x00, 0x3D] * 3
    assert duo.motors[0].closed == OPEN


@pytest.mark.parametrize("code", [0x08, 0x38, 0xE3, 0x00])
@pytest.mark.parametrize("function", ["order", "halt"])
def test_other_refusals_are_final(duo, code, function) -> None:
    """Rain, a locked motor or an unknown code."""
    duo.motors[0].refusals = [code]
    attempt = order(duo) if function == "order" else halt(duo)
    assert attempt.outcome is Outcome.REFUSED
    assert attempt.refusals == (code,)
    assert commands(duo) == [0x00, 0x3D]


def test_a_stop_is_tried_again_after_a_passing_refusal(duo, no_pause) -> None:
    duo.motors[0].refusals = [0x70]
    attempt = halt(duo)
    assert attempt.outcome is Outcome.ACKNOWLEDGED
    assert attempt.codes == ("00:3c", "3d:fe", "00:3c", "3d:04")
    assert read(duo) == Position(19, None)


def test_a_command_interrupts_after_a_refusal(duo, monkeypatch) -> None:
    stop = threading.Event()
    duo.motors[0].refusals = [0x70] * 9
    monkeypatch.setattr(move.time, "sleep", lambda delay: stop.set() if delay == 0.5 else None)
    with pytest.raises(io2w.Interrupted):
        order(duo, stop=stop)
    assert commands(duo) == [0x00, 0x3D]
    assert duo.motors[0].closed == OPEN
