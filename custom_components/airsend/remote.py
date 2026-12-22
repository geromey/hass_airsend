"""Take the two-way key that a remote shares, then find the motors that hold it.

The user starts the copy on the remote. This module never sends a key and never
moves a motor. ``report`` receives one line per step, without key or address.
"""
import hmac
import secrets
import time

from . import io2w, pairing
from .io2w import Io2wError
from .pairing import Motor

# A VELUX KLR 200 that shares its key answers discoveries sent on 869.85 MHz to
# these groups. It answered on 868.25 MHz: listen there first.
GROUPS = (bytes.fromhex("00fffb"), bytes.fromhex("0002fb"))
SEND_HZ = 869_850_000
FREQUENCIES = (868_250_000, 868_950_000, 869_850_000)
# Types of the controllers, which answer a discovery like a motor does.
CONTROLLERS = (11, 1023)
READ, SENT = 36, 37
WAIT = 0.65
TRIES = 4

BROADCASTS = 3
WOKEN_CALLS = 5


class NotShared(Io2wError):
    """The remote answered but did not give a usable key."""


def describe(motor: Motor) -> str:
    """Describe a motor for the log, without its address."""
    return f"type {motor.type >> 6}.{motor.type & 0x3F}, manufacturer {motor.manufacturer}"


def receive_key(
    address, key: bytes, _hub: bytes, channel: tuple[int, int], hub: bytes, report, stop=None
) -> tuple[bytes, bool] | None:
    """Look once for a remote that shares its key.

    Return the key and whether the remote proved it, or None without remote.
    ``hub`` is the address shown to the remote. Keep the same one until the key
    is received: a real remote refused each new address after the first one.
    """

    def job(session, word, prefix):
        if session.payload_limit < 572:
            raise Io2wError("unsupported AirSend box")
        send = io2w.frequency_word(prefix, SEND_HZ)
        for frequency in FREQUENCIES:
            listen = io2w.frequency_word(prefix, frequency)
            for group in GROUPS:
                io2w._check(stop)
                seen = len(session.events)
                request = pairing._frame(0xC0, 0x10, group, hub, 0x28)
                found = pairing._broadcast(
                    session, request, pairing.DISCOVERY_SIZE, 0x29, listen, send
                )
                report(
                    f"remote search, group {group.hex()}, {frequency / 1e6:.2f} MHz: "
                    f"{len(session.events) - seen} receptions, {len(found)} answers"
                )
                remotes = {device for device in found if device.type >> 6 in CONTROLLERS}
                for device in found:
                    report(f"answer from {describe(device)}")
                if len(remotes) > 1:
                    raise NotShared("several remotes answered")
                if remotes:
                    return _copy(session, word, hub, remotes.pop().address, report, stop)
        return None

    return io2w.converse(address, key, channel, job, stop, verify_memory=True)


def _copy(
    session, word: bytes, hub: bytes, remote: bytes, report, stop
) -> tuple[bytes, bool]:
    """Ask for the key, then for the proof that the remote holds it.

    A real remote once ended the copy as soon as it had sent the key, and never
    answered the challenge. The motors can then tell if the key is right.
    """
    io2w._install(session, io2w._profile(word, READ, SENT), READ, io2w._on_event(READ, SENT))
    exchange = pairing._Exchange(session, hub, remote, READ, SENT)

    def ask(request: bytes, expected: int, length: int) -> bytes | None:
        for _ in range(TRIES):
            io2w._check(stop)
            exchange.rest()
            reply = exchange.ask(request[8], io2w.encode(request, SENT), WAIT)
            size = f", {len(reply)} bytes" if reply else ""
            report(f"key copy {exchange.steps[-1]}{size}")
            if reply is None:
                continue
            if reply[8] == 0xFE:
                raise NotShared(
                    f"the remote refused the request {request[8]:02x}, code {reply[9:].hex()}"
                )
            if reply[8] == expected and len(reply) == length:
                return reply
        return None

    if ask(pairing._frame(0x40, 0, remote, hub, 0x2C), 0x2D, 9) is None:
        report("the remote did not acknowledge, asking for the key anyway")
    request = pairing._frame(0x40, 4, remote, hub, 0x38, secrets.token_bytes(6))
    transfer = ask(request, 0x32, 25)
    if transfer is None:
        raise NotShared("the remote did not send its key")
    mask = pairing._block(pairing.TRANSFER_KEY, request[8:], request[9:])
    system_key = bytes(a ^ b for a, b in zip(mask, transfer[9:]))
    challenge = secrets.token_bytes(6)
    try:
        answer = ask(pairing._frame(0x40, 0, remote, hub, 0x3C, challenge), 0x3D, 15)
    except NotShared as err:
        report(str(err))
        answer = None
    if answer is None:
        report("key received, the remote ended the copy before proving it")
        return system_key, False
    good = pairing.proof(remote, hub, system_key, transfer, challenge)
    if not hmac.compare_digest(answer[9:], good[9:]):
        raise NotShared("the remote did not prove the key")
    report("key received and proved")
    return system_key, True


def find_motors(
    address, key: bytes, hub: bytes, channel: tuple[int, int], system_key: bytes,
    report, stop=None,
) -> set[Motor]:
    """Return the motors that answered a series of calls signed with the key.

    Each call reaches some of the motors only: repeat this function.
    """

    def job(session, word, _prefix):
        if session.payload_limit < 572:
            raise Io2wError("unsupported AirSend box")
        found: set[Motor] = set()

        def note(kind: str, motors: set[Motor], receptions: int) -> None:
            new = motors - found
            report(f"{kind} call: {receptions} receptions, {len(motors)} motors, {len(new)} new")
            found.update(motors)

        for _ in range(BROADCASTS):
            io2w._check(stop)
            seen = len(session.events)
            call = pairing.roll_call(hub, system_key, secrets.token_bytes(6))
            motors = pairing._broadcast(session, call, pairing.CALL_SIZE, 0x2B, word, word)
            note("short", motors, len(session.events) - seen)
        io2w._install(session, io2w._profile(word), io2w.READ)
        exchange = pairing._Exchange(session, hub, b"", io2w.READ, io2w.SENT)
        for _ in range(WOKEN_CALLS):
            io2w._check(stop)
            exchange.rest()
            seen = len(session.events)
            call = pairing.roll_call(hub, system_key, secrets.token_bytes(6))
            motors = _woken_call(session, io2w.encode(call, io2w.SENT), hub, stop)
            note("wake-up", motors, len(session.events) - seen)
        return {motor for motor in found if motor.type >> 6 not in CONTROLLERS}

    return io2w.converse(address, key, channel, job, stop, verify_memory=True)


def _woken_call(session, fifo: bytes, hub: bytes, stop) -> set[Motor]:
    """Wake the motors up, call them and collect the answers until the deadline."""
    seen = len(session.events)
    start = time.monotonic()
    session.spi((0x35, 0))
    time.sleep(max(0.0, io2w.WAKE - (time.monotonic() - start)))
    load = bytes([1, len(fifo) + 1, 0, 0x7F]) + fifo
    session.exchange(0x125, load, len(load) - 1)
    found = set()
    deadline = time.monotonic() + pairing.CALL_TIME
    while (left := deadline - time.monotonic()) > 0:
        io2w._check(stop)
        if seen == len(session.events):
            try:
                if session.receive(0x125, min(left, 0.1), until_event=True) is not None:
                    raise Io2wError("unexpected answer from the box")
            except TimeoutError:
                pass
            continue
        frame = io2w._received(session.events[seen], io2w.READ)
        seen += 1
        if (
            frame is not None and len(frame) == 18 and not frame[0] & 0x20
            and frame[2:5] == hub and frame[8] == 0x2B
            and frame[5:8] not in (bytes(3), b"\xff" * 3, hub)
        ):
            found.add(Motor(frame[5:8], int.from_bytes(frame[9:11], "big"), frame[14]))
        # Listen again: other motors may still answer.
        session.spi((0x36, 0), (0x3A, 0), (0x34, 0))
    return found
