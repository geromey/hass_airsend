"""Two-way movement of one paired motor, through an AirSend Duo.

Roof windows and shutters in silent mode use it, see window.py.

A solar motor sends a challenge, then rests again before the box can answer:
the box alone needs about 57 ms, see ``measure_delay``. The challenge remains
valid, so the proof is sent with the same long wake-up preamble as the order.

The proof is sent once and never repeated. Its acknowledgement is often missed,
and only says that the motor accepted the order: use ``proves_movement``.

A motor sometimes refuses an order, then accepts the same one a moment later. A
refused order was not executed: it is sent again when the code of the refusal only
concerns the exchange, see ``TRANSIENT``.
"""
from dataclasses import dataclass, field
from enum import Enum
import logging
import time

from . import io2w, pairing
from .io2w import Io2wError, Position

_LOGGER = logging.getLogger("airsend")

# Bytes read for a challenge or for the acknowledgement of a movement.
READ = pairing.SHORT
# Bytes transmitted. The radio has one length for both directions: below READ, it
# would stop receiving before the box reads the answer.
COMMAND = PROOF = 25
WAIT = 0.6
# A moving motor is awake and hears about one short request out of ten.
HALT_TIME = 10.0
_HALT_WAIT = 0.06

# Codes of a refusal about the exchange itself, not about the motor: wrong proof and
# interrupted session. Their names come from home_io_control. Other codes, such as a
# limit set by the rain or a locked motor, must not be insisted upon.
TRANSIENT = frozenset({0x18, 0x70})
REFUSAL_RETRIES = 2
REFUSAL_PAUSE = 0.5

# Measurement: the radio receives noise at a known rate, which makes it a clock.
# Register MDMCFG4 for 4.8 and 2.4 kbit/s, and bytes per second. The buffer is
# full after 107 and 213 ms. Both must agree, or the rate was not applied.
CLOCKS = {0xB7: 600, 0xB6: 300}
_TRIGGER_RATE = 0xB8  # 9.6 kbit/s: 24 bytes take 20 ms, about as long as a motor
FULL = 64
ROUNDS = 8


class Outcome(Enum):
    """What the motor answered. None of these gives its position."""

    SILENT = "silent"                  # No challenge: the order was not heard.
    UNACKNOWLEDGED = "unacknowledged"  # Challenge answered, then nothing: it may move.
    ACKNOWLEDGED = "acknowledged"
    REFUSED = "refused"


@dataclass(frozen=True)
class Timing:
    """Host durations in ms and a monotonic timestamp. Neither dates events on air."""

    command_answer: float | None = None  # command sent to answer of the box
    challenge: float | None = None       # command sent to event of the challenge
    queued: float | None = None          # event waiting for the answer of the box
    computing: float | None = None       # from there to the proof being sent
    proof_answer: float | None = None    # proof request sent to answer of the box
    proof_sent_at: float | None = None   # monotonic seconds, when loading the proof


@dataclass(frozen=True)
class Attempt:
    """Result of one order."""

    outcome: Outcome
    timing: Timing = field(default_factory=Timing)
    codes: tuple[str, ...] = ()
    refusals: tuple[int | None, ...] = ()  # code of each refusal, None without code


def movement_request(hub: bytes, motor: bytes, opening: int, *, silent: bool = False) -> bytes:
    """Build the order to reach a position, in percent of opening."""
    if not isinstance(opening, int) or not 0 <= opening <= 100:
        raise Io2wError("invalid position")
    target = ((100 - opening) * 512).to_bytes(2, "big")
    speed = 0x05 if silent else 0x06
    return pairing._frame(
        0x40, 0x20, motor, hub, 0x00, b"\x01\x63" + target + bytes((0x80, 0xD8, speed, 0))
    )


def ventilation_request(hub: bytes, motor: bytes) -> bytes:
    """Build the order to reach the ventilation position stored in a window."""
    return pairing._frame(0x40, 0x20, motor, hub, 0x00, b"\x01\x63\xd8\x03\0\0")


def proves_movement(opening: int, before: Position, first: Position, second: Position) -> bool:
    """Return whether two readings after the order prove that it was executed.

    The motor must have been elsewhere and aiming elsewhere before the order,
    otherwise an older order could explain the same readings.
    """
    def there(value: float | None) -> bool:
        return value is not None and abs(value - (100 - opening)) < 0.5

    if None in (before.closed, before.target) or there(before.closed) or there(before.target):
        return False
    return all(there(r.closed) and there(r.target) for r in (first, second))


def move(
    address, key: bytes, hub: bytes, motor: bytes, channel: tuple[int, int],
    system_key: bytes, opening: int, stop=None, wake: float = io2w.WAKE,
    *, silent: bool = False,
) -> Attempt:
    """Send one order and answer the challenge of the motor, once.

    An order without challenge is sent again: without proof, the motor cannot
    have accepted it. So is an order refused for a passing reason, with a new
    challenge. ``stop`` is ignored from a challenge to the answer to its proof.
    """
    body = movement_request(hub, motor, opening, silent=silent)
    return _order(address, key, hub, motor, channel, system_key, body, stop, wake)


def ventilate(
    address, key: bytes, hub: bytes, motor: bytes, channel: tuple[int, int],
    system_key: bytes, stop=None,
) -> Attempt:
    """Send a window to its ventilation position, like ``move``."""
    body = ventilation_request(hub, motor)
    return _order(address, key, hub, motor, channel, system_key, body, stop, io2w.WAKE)


def halt_at_rest(
    address, key: bytes, hub: bytes, motor: bytes, channel: tuple[int, int],
    system_key: bytes, stop=None,
) -> Attempt:
    """Send a stop to a motor at rest, which only records who sent it.

    Two real shutters at rest did not hear ``halt``, which has no wake-up.
    """
    body = halt_request(hub, motor)
    return _order(address, key, hub, motor, channel, system_key, body, stop, io2w.WAKE)


def _order(address, key, hub, motor, channel, system_key, body, stop, wake) -> Attempt:
    command = io2w.encode(body, COMMAND)
    # The first computation loads the cipher, which takes more than a millisecond.
    io2w.encode(pairing.proof(hub, motor, system_key, body, bytes(6)), PROOF)

    def job(session, word, _prefix):
        profile = bytearray(io2w._profile(word, READ, COMMAND))  # 24 bytes of preamble
        io2w._install(session, bytes(profile), READ, io2w._on_event(READ, PROOF))
        exchange = pairing._Exchange(session, hub, motor, READ, COMMAND)
        refusals = []
        while True:
            for _ in range(io2w.ATTEMPTS):
                io2w._check(stop)
                exchange.rest()
                mark = len(session.trace)
                frame = exchange.ask(0x00, command, WAIT, io2w.WAKE)
                split = len(session.trace)
                if frame is not None:
                    break
            if (challenge := pairing._challenge(frame)) is not None:
                answer = pairing.proof(hub, motor, system_key, body, challenge)
                frame = exchange.ask(0x3D, io2w.encode(answer, PROOF), WAIT, wake)
            if not _try_again(frame, refusals):
                break
            time.sleep(REFUSAL_PAUSE)
        attempt = Attempt(
            _outcome(frame, challenge is not None),
            _timing(session.trace[mark:split], session.trace[split:], wake),
            tuple(exchange.steps),
            tuple(refusals),
        )
        _LOGGER.info("Two-way movement: %s %s", attempt.outcome.value, " ".join(attempt.codes))
        return attempt

    return io2w.converse(address, key, channel, job, stop, verify_memory=True)


def halt_request(hub: bytes, motor: bytes) -> bytes:
    """Build the order to stop where the motor is."""
    return pairing._frame(0x40, 0x20, motor, hub, 0x00, b"\x01\x63\xd2\0\0\0")


def halt(
    address, key: bytes, hub: bytes, motor: bytes, channel: tuple[int, int],
    system_key: bytes, stop=None, duration: float = HALT_TIME,
) -> Attempt:
    """Stop a moving motor, insisting for ``duration`` seconds at most.

    Unlike a movement, stopping is repeated: the same order, then the same proof.
    The real shutter always acknowledged when it stopped, and never stopped
    without acknowledgement.
    """
    body = halt_request(hub, motor)
    order = _burst(io2w.encode(body, COMMAND))

    def job(session, word, _prefix):
        io2w._install(session, bytes(io2w._profile(word, READ, COMMAND)), READ,
                      io2w._on_event(READ, COMMAND))
        deadline = time.monotonic() + duration
        burst, command, codes, challenged = order, 0x00, [], False
        refusals = []
        while time.monotonic() < deadline:
            io2w._check(stop)
            frame = _fire(session, hub, motor, burst)
            codes.append(f"{command:02x}:{f'{frame[8]:02x}' if frame else '-'}")
            if (challenge := pairing._challenge(frame)) is not None:
                # The motor may give another challenge, which replaces the first.
                proof = pairing.proof(hub, motor, system_key, body, challenge)
                burst, command, challenged = _burst(io2w.encode(proof, PROOF)), 0x3D, True
            elif _try_again(frame, refusals):
                burst, command, challenged = order, 0x00, False
                time.sleep(REFUSAL_PAUSE)
            elif frame and frame[8] in (0x04, 0xFE):
                break
        else:
            frame = None
        attempt = Attempt(
            _outcome(frame, challenged), codes=tuple(codes), refusals=tuple(refusals)
        )
        _LOGGER.info("Two-way stop: %s after %d requests", attempt.outcome.value, len(codes))
        return attempt

    return io2w.converse(address, key, channel, job, stop, verify_memory=True)


def _burst(fifo: bytes) -> bytes:
    """Go idle, empty the buffers and transmit, all in one request to the box.

    Measured on a moving shutter: a longer preamble or another frequency is not
    heard better, and several frames in one request are never accepted.
    """
    return (
        bytes([1, 1, 0, 0x36, 1, 0, 0x3A, 1, 0, 0x3B, 2, 0, 0x06, len(fifo), 1, 0, 0x35])
        + bytes([len(fifo) + 1, 0, 0x7F]) + fifo
    )


def _fire(session, hub: bytes, motor: bytes, burst: bytes) -> bytes | None:
    seen = len(session.events)
    session.exchange(0x125, burst, len(burst) - 1)
    if seen == len(session.events):
        try:
            session.receive(0x125, _HALT_WAIT, until_event=True)
        except TimeoutError:
            return None
    for event in session.events[seen:]:
        frame = io2w._received(event, READ)
        if (
            frame is not None and not frame[0] & 0x20
            and frame[2:5] == hub and frame[5:8] == motor
        ):
            return frame
    return None


def _try_again(frame: bytes | None, refusals: list[int | None]) -> bool:
    """Note a refusal. Return whether the same order may be sent again."""
    if not frame or frame[8] != 0xFE:
        return False
    refusals.append(frame[9] if len(frame) > 9 else None)
    return refusals[-1] in TRANSIENT and len(refusals) <= REFUSAL_RETRIES


def _outcome(frame: bytes | None, challenged: bool) -> Outcome:
    if frame and frame[8] == 0xFE:
        return Outcome.REFUSED
    if frame and frame[8] == 0x04:
        return Outcome.ACKNOWLEDGED
    return Outcome.UNACKNOWLEDGED if challenged else Outcome.SILENT


def _timing(order: list[tuple[float, str, int]], proof: list[tuple[float, str, int]],
            wake: float) -> Timing:
    """Split the time between the order and the answer to its challenge."""
    def times(trace, kind: str) -> list[float]:
        return [moment for moment, name, _ in trace if name == kind]

    def ms(begin: float, end: float) -> float:
        return round(1000 * (end - begin), 3)

    # The first request starts the wake-up preamble, the second loads the order.
    start, answer = times(order, "sent")[1], times(order, "answer")[1]
    if not proof:
        return Timing(command_answer=ms(start, answer))
    event, sent = times(order, "event")[-1], times(proof, "sent")[0]
    ready = max(event, times(order, "answer")[-1])
    return Timing(
        ms(start, answer), ms(start, event), ms(event, ready), ms(ready, sent),
        ms(sent, times(proof, "answer")[0]),
        times(proof, "sent")[1 if wake else 0],
    )


# --- Delay of the box, without transmitting ---------------------------------


@dataclass(frozen=True)
class Round:
    """One measurement, kept even when it looks wrong."""

    rate: int                # MDMCFG4 asked for, then read back with IOCFG0
    registers: str
    count: int               # bytes received, 64 when the clock stopped
    box: float | None        # ms from the frame to the handling of its answer
    host: float              # ms from the event to the request
    reply_first: bool        # the answer of the box came before the event
    strays: int              # events of the box before the measurement


@dataclass(frozen=True)
class Delay:
    """Result of ``measure_delay``. Nothing is discarded."""

    clocks: dict[int, float]  # observed rate of each clock, 1.0 when as expected
    rounds: tuple[Round, ...]
    error: str | None = None  # what ended the measurement early


def _clock_program(rate: int) -> bytes:
    """Read the data, then count time by receiving noise in an empty buffer.

    The signal that runs this program is held, so that noise does not run it again.
    """
    return (
        bytes([0x11, READ + 1, 0xFF]) + bytes(READ)
        + bytes([2, 0x36, 0x3A, 2, 0x02, 0x6F, 2, 0x06, 0xFF, 2, 0x10, rate, 1, 0x34])
    )


def measure_delay(address, key: bytes, channel: tuple[int, int], stop=None,
                  rounds: int = ROUNDS) -> Delay:
    """Measure the time the box needs to deliver a frame and handle its answer.

    Noise stands for the challenge. The answer has the size of a real one and is
    loaded but never transmitted: no strobe here starts a transmission.
    """
    fill = bytes([1, PROOF + 1, 0, 0x7F]) + bytes(PROOF) + bytes([2, 0, 0xFB, 0])
    inert = io2w._reads(32, last=0x3D)

    def job(session, word, _prefix):
        profile = bytearray(io2w._profile(word, READ, PROOF))
        profile[20], profile[22] = _TRIGGER_RATE, 0  # no synchronization word
        profile[27] = 0x30  # Even by accident, stay idle after a transmission.
        profile = bytes(profile)
        io2w._install(session, profile, READ, inert)

        def ready(rate: int, signal: int, program: bytes) -> None:
            """Set the radio. The box may run its program when the signal changes.

            An inert program is therefore used until the radio is stable.
            """
            session.exchange(0x123, inert, 0)
            session.idle()
            session.spi((0x3A, 0), (0x3B, 0))
            changed = bytearray(profile)
            changed[6], changed[10], changed[20] = signal, 0xFF, rate
            session.exchange(0x125, bytes(changed), len(changed) - 1)
            time.sleep(0.05)
            session.idle()
            session.spi((0x3A, 0), (0x3B, 0))
            session.exchange(0x123, program, 0)
            if session.spi((0xF5, 1), (0xFB, 1)) != bytes([io2w.IDLE, 0]):
                raise Io2wError("the radio is not ready")

        def count() -> tuple[float, int]:
            """Load the answer, then read how many bytes the radio received."""
            mark = len(session.trace)
            value = session.exchange(0x125, fill, len(fill) - 1)[-1] & 0x7F
            return session.trace[mark][0], value

        def elapsed(rate: int, wait: float) -> tuple[float, int]:
            io2w._check(stop)
            ready(rate, 0x6F, inert)
            mark = len(session.trace)
            session.spi((0x34, 0))
            time.sleep(wait)
            sent, value = count()
            return sent - session.trace[mark][0], value

        # The difference between two waits depends on the clock only.
        clocks = {}
        for rate, speed in CLOCKS.items():
            (short, few), (long, many) = elapsed(rate, 0), elapsed(rate, 0.025)
            clocks[rate] = round((many - few) / speed / (long - short), 2)

        def measure(rate: int) -> Round:
            io2w._check(stop)
            before = len(session.events)
            ready(_TRIGGER_RATE, 0x40, _clock_program(rate))
            seen, mark = len(session.events), len(session.trace)
            session.spi((0x34, 0))
            if seen == len(session.events):
                try:
                    if session.receive(0x125, WAIT, until_event=True) is not None:
                        raise Io2wError("unexpected answer from the box")
                except TimeoutError as err:
                    raise Io2wError("the box reported no reception") from err
            kinds = [kind for _, kind, _ in session.trace[mark:]]
            event = session.trace[mark + kinds.index("event")][0]
            sent, value = count()
            return Round(
                rate,
                session.spi((0x90, 1), (0x82, 1)).hex(),
                value,
                round(1000 * value / CLOCKS[rate], 1) if value < FULL else None,
                round(1000 * (sent - event), 3),
                kinds.index("answer") < kinds.index("event"),
                seen - before,
            )

        rates, results = list(CLOCKS), []
        try:
            for i in range(rounds):
                results.append(measure(rates[i % len(rates)]))
        except io2w.Interrupted:
            raise
        except Io2wError as err:
            return Delay(clocks, tuple(results), str(err))
        return Delay(clocks, tuple(results))

    return io2w.converse(address, key, channel, job, stop, verify_memory=True)
