"""Tests for the import of the key of a two-way remote, with a simulated box."""
import logging

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from custom_components.airsend import box, io2w, move, pairing, position, remote, remote_flow

from .conftest import SPURL, make_entry
from .fake_duo import CHANNEL, HUB, KEY, MOTOR, FakeDuo, FakeMotor, FakeRemote

SHARED = bytes([0x67]) * 16
OWN = "56" * 16
WINDOW = b"\x05\x06\x07"
ONE_WAY = b"\x21\x22\x23"  # the same for all channels, like AirSend
SOURCES = {"shutter": CHANNEL[1], "window": 987654321}
MOTORS = {"shutter": MOTOR, "window": WINDOW}


def cover(name: str, **options) -> dict:
    return {"id": SOURCES[name] % 1000, "type": 4098, "spurl": SPURL,
            "channel": {"id": CHANNEL[0], "source": SOURCES[name]}, **options}


COVERS = {name: cover(name) for name in SOURCES}


@pytest.fixture
def motors():
    shutter = FakeMotor()
    window = FakeMotor(WINDOW, kind=0x0101)
    for motor in (shutter, window):
        motor.key, motor.waiting, motor.last = SHARED, False, ONE_WAY
    window.closed = window.target = 0
    return {"shutter": shutter, "window": window}


@pytest.fixture
def duo(socket_enabled, monkeypatch, motors):
    monkeypatch.setattr(pairing, "LISTEN_TIME", 0.05)
    monkeypatch.setattr(pairing, "CALL_TIME", 0.05)
    monkeypatch.setattr(remote, "WAIT", 0.05)
    monkeypatch.setattr(io2w, "WAKE", 0.02)
    monkeypatch.setattr(io2w, "ANSWER", 0.1)
    monkeypatch.setattr(remote, "BROADCASTS", 1)
    monkeypatch.setattr(remote, "WOKEN_CALLS", 2)
    monkeypatch.setattr(box, "TWO_WAY_GAP", 0)
    monkeypatch.setattr(remote_flow, "SHARING_TIME", 4)
    monkeypatch.setattr(remote_flow, "READING_PAUSE", 0)
    monkeypatch.setattr(remote_flow, "MOVE_TIME", 0)
    monkeypatch.setattr(position, "START_DELAY", 3600)
    with FakeDuo() as fake:
        fake.motors = [FakeRemote(SHARED), *motors.values()]
        monkeypatch.setattr(io2w, "parse_locator", lambda _spurl: (fake.address, KEY))
        yield fake


@pytest.fixture
def one_way(addon, motors):
    """Each channel reaches its own motor, which remembers the common address."""
    heard = {"wiring": {name: [name] for name in SOURCES}, "missed": 0, "tells": True}

    def receive(payload):
        if heard["missed"]:
            heard["missed"] -= 1
            return
        name = next(n for n, s in SOURCES.items() if s == payload["channel"]["source"])
        value = payload["thingnotes"]["notes"][0]["value"]
        for target in heard["wiring"][name]:
            motor = motors[target]
            if heard["tells"]:
                motor.last = ONE_WAY
            if value in ("UP", "DOWN"):
                motor.closed += 0x1000 if value == "DOWN" else -0x1000
                motor.target = motor.closed

    addon["on_payload"] = receive
    return heard


@pytest.fixture
def flow(hass: HomeAssistant, duo, one_way, addon, hass_storage):
    # The memory of the simulated box only holds one channel
    async def _start(devices=None, stored=None):
        if stored is not None:
            hass_storage["airsend.two_way"] = {
                "version": 1, "minor_version": 1, "key": "airsend.two_way",
                "data": {"controller": HUB.hex(), "key": OWN, "motors": {}, **stored},
            }
        entry = make_entry(devices or COVERS)
        entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        result = await hass.config_entries.options.async_init(entry.entry_id)
        result = await step(result, {"next_step_id": "remote"})
        return result if result["type"] is FlowResultType.ABORT else await step(result, {})

    async def step(result, answer):
        configure = hass.config_entries.options.async_configure
        result = await configure(result["flow_id"], answer)
        while result["type"] is FlowResultType.SHOW_PROGRESS:
            await hass.async_block_till_done()
            result = await configure(result["flow_id"])
        return result

    _start.step = step
    return _start


def choice(*covers, may_move=False, again=False) -> dict:
    return {"covers": list(covers), "may_move": may_move, "again": again}


def values(addon) -> list[str]:
    return [p["thingnotes"]["notes"][0]["value"] for p in addon.get("payloads", [])]


async def test_connects_every_cover(hass, flow, duo, addon, hass_storage, caplog) -> None:
    caplog.set_level(logging.DEBUG)
    result = await flow()
    assert result["step_id"] == "found", result
    assert result["description_placeholders"]["count"] == "2"
    assert addon.get("payloads", []) == []
    result = await flow.step(result, choice("shutter", "window"))
    assert result["step_id"] == "result" and result["menu_options"][0] == "connect"
    text = result["description_placeholders"]["covers"]
    assert "**shutter** : VELUX, shutter, 76% open" in text
    assert "**window** : VELUX, window, 100% open" in text
    assert hass_storage["airsend.two_way"]["data"]["motors"] == {}
    result = await flow.step(result, {"next_step_id": "connect"})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    stored = hass_storage["airsend.two_way"]["data"]
    assert stored["key"] == SHARED.hex()  # nothing was paired before
    assert stored["motors"] == {
        f"{CHANNEL[0]}_{SOURCES[name]}": {
            "address": MOTORS[name].hex(), "paired": True, "manufacturer": "VELUX"
        } for name in SOURCES
    }
    assert "position_stale" in hass.states.get("cover.shutter").attributes
    # Only stops, no key sent and no movement
    assert set(values(addon)) == {"STOP"}
    assert not {0x31, 0x32} & {body[8] for body in duo.sent}
    assert all(body[9:] == b"\x01\x63\xd2\0\0\0" for body in duo.sent if body[8] == 0)
    for secret in (SHARED, MOTOR, WINDOW, ONE_WAY, HUB, b"\x31\x32\x33"):
        assert secret.hex() not in "".join(
            r.getMessage() for r in caplog.records if r.name == "airsend"
        )


async def test_keeps_the_key_of_the_motors_already_paired(
    hass, flow, motors, duo, hass_storage
) -> None:
    """The new motor gets the key of the remote, the other one keeps its own."""
    motors["shutter"].key = bytes.fromhex(OWN)
    pair = {f"{CHANNEL[0]}_{CHANNEL[1]}": {"address": MOTOR.hex(), "paired": True}}
    result = await flow(stored={"motors": pair})
    assert result["description_placeholders"]["count"] == "1"
    result = await flow.step(result, choice("window"))
    result = await flow.step(result, {"next_step_id": "connect"})
    await hass.async_block_till_done()
    stored = hass_storage["airsend.two_way"]["data"]
    assert stored["key"] == OWN
    assert stored["motors"][f"{CHANNEL[0]}_{CHANNEL[1]}"] == pair[f"{CHANNEL[0]}_{CHANNEL[1]}"]
    assert stored["motors"][f"{CHANNEL[0]}_{SOURCES['window']}"]["key"] == SHARED.hex()

    from custom_components.airsend.two_way import TwoWayStore
    store = await TwoWayStore.async_load(hass)
    for name, key in (("shutter", bytes.fromhex(OWN)), ("window", SHARED)):
        assert store.system_key(store.with_position(COVERS[name])["position"]) == key


async def test_checks_covers_already_connected(hass, flow, hass_storage) -> None:
    """Everything is connected: identify again, and keep airsend.yaml."""
    pair = {f"{CHANNEL[0]}_{CHANNEL[1]}": {"address": MOTOR.hex(), "paired": True}}
    window = cover("window", position={"controller": HUB.hex(), "motor": WINDOW.hex()})
    result = await flow(
        {"shutter": COVERS["shutter"], "window": window},
        {"key": SHARED.hex(), "motors": pair},
    )
    assert result["description_placeholders"]["motors"].count("already connected") == 2
    assert result["data_schema"]({"may_move": False, "again": False})["covers"] == []
    result = await flow.step(result, choice("shutter", "window"))
    text = result["description_placeholders"]["covers"]
    assert "already connected, confirmed" in text and "declared in airsend.yaml, not" in text
    await flow.step(result, {"next_step_id": "connect"})
    await hass.async_block_till_done()
    assert list(hass_storage["airsend.two_way"]["data"]["motors"]) == list(pair)


async def test_wakes_the_motors_before_the_two_way_stop(flow, monkeypatch, caplog) -> None:
    """Two real shutters at rest did not hear a stop without wake-up."""
    caplog.set_level(logging.INFO)

    def unheard(*_args, **_kwargs):
        raise AssertionError("no wake-up")

    monkeypatch.setattr(move, "halt", unheard)
    result = await flow.step(await flow(), choice("shutter"))
    assert "76% open" in result["description_placeholders"]["covers"]
    assert "two-way stop acknowledged 00w:3c 3dw:04" in caplog.text


async def test_a_late_reading_of_the_two_way_stop_is_not_a_reaction(
    flow, one_way, monkeypatch, addon
) -> None:
    """Only the one-way stop identifies a motor, even if a reading was missed."""
    result = await flow()
    one_way["missed"] = remote_flow.STOPS
    read = remote_flow.RemoteImport._read

    async def miss(self, motor):
        return await read(self, motor) if addon.get("payloads") else None

    monkeypatch.setattr(remote_flow.RemoteImport, "_read", miss)
    result = await flow.step(result, choice("shutter"))
    assert "no motor reacted" in result["description_placeholders"]["covers"]


async def test_a_missed_stop_is_repeated(flow, one_way, addon) -> None:
    result = await flow()
    one_way["missed"] = 2
    result = await flow.step(result, choice("shutter"))
    assert "76% open" in result["description_placeholders"]["covers"]
    assert values(addon) == ["STOP"] * 3


@pytest.mark.parametrize("may_move", [True, False])
async def test_moves_only_if_allowed(flow, one_way, addon, motors, may_move, caplog) -> None:
    """These motors do not note who stops them at rest."""
    one_way["tells"] = False
    result = await flow()
    result = await flow.step(result, choice("shutter", may_move=may_move))
    text = result["description_placeholders"]["covers"]
    if may_move:
        assert values(addon) == ["STOP"] * 3 + ["DOWN", "STOP"]
        assert "76% open" in text
        assert round(motors["shutter"].closed / 512) == 24  # brought back
    else:
        assert set(values(addon)) == {"STOP"}
        assert "no motor reacted" in text and "connect" not in result["menu_options"]
        assert "some covers were not identified" in caplog.text


async def test_a_channel_with_two_motors_is_not_connected(flow, one_way) -> None:
    one_way["wiring"]["shutter"] = ["shutter", "window"]
    result = await flow.step(await flow(), choice("shutter"))
    assert "several motors reacted" in result["description_placeholders"]["covers"]
    assert "connect" not in result["menu_options"]


async def test_command_not_sent(flow, addon) -> None:
    result = await flow()
    addon["down"] = True
    result = await flow.step(result, choice("shutter"))
    assert "did not send" in result["description_placeholders"]["covers"]


@pytest.mark.parametrize(
    ("behaviour", "reason", "log"),
    [("refuse", "no_remote", "refused the request 38, code 08"),
     ("unproved", "no_remote", "did not prove"),
     (None, "no_remote", "0 answers")],
)
async def test_no_key(flow, duo, behaviour, reason, log, caplog, hass_storage, monkeypatch) -> None:
    monkeypatch.setattr(remote_flow, "SHARING_TIME", 1)
    duo.motors[0:1] = [FakeRemote(SHARED, behaviour=behaviour)] if behaviour else []
    result = await flow()
    assert (result["type"], result["reason"]) == (FlowResultType.ABORT, reason)
    warning, = [r for r in caplog.records if "Remote import" in r.getMessage()
                and r.levelno == logging.WARNING]
    assert log in warning.getMessage() and "stopped (no_remote)" in warning.getMessage()
    assert hass_storage["airsend.two_way"]["data"]["motors"] == {}


async def test_the_motors_confirm_a_key_without_proof(flow, duo, caplog) -> None:
    """Seen on a real KLR 200: the copy ended once the key was sent."""
    caplog.set_level(logging.INFO)
    duo.motors[0].behaviour = "ends"
    result = await flow()
    assert result["description_placeholders"]["count"] == "2"
    assert "before proving it" in caplog.text


async def test_a_key_without_proof_nor_motor_is_dropped(flow, duo, motors) -> None:
    duo.motors[0].behaviour = "ends"
    for motor in motors.values():
        motor.key = None
    assert (await flow())["reason"] == "unproved"


async def test_the_remote_always_sees_the_same_address(flow, duo, monkeypatch) -> None:
    """Seen on a real KLR 200: it refused another address after the first one."""
    broadcast, calls = pairing._broadcast, []

    def deaf(*args):
        found = broadcast(*args)
        calls.append(1)
        return set() if len(calls) <= 7 else found

    monkeypatch.setattr(pairing, "_broadcast", deaf)
    assert (await flow())["step_id"] == "found"
    assert len({body[5:8] for body in duo.sent if body[8] in (0x28, 0x2C, 0x38)}) == 1


async def test_no_motor(flow, motors, caplog) -> None:
    for motor in motors.values():
        motor.key = None
    result = await flow()
    assert result["reason"] == "no_motors"
    assert "wake-up call" in caplog.text


async def test_a_silent_motor_is_found_by_another_search(flow, motors) -> None:
    motors["window"].mute = remote.BROADCASTS + remote.WOKEN_CALLS + 1
    result = await flow()
    assert result["description_placeholders"]["count"] == "2"


async def test_search_again_keeps_the_motors(flow, duo) -> None:
    result = await flow()
    late = FakeMotor(b"\x08\x08\x08", kind=0x0080)
    late.key, late.waiting = SHARED, False
    duo.motors.append(late)
    result = await flow.step(result, choice(again=True))
    assert result["description_placeholders"]["count"] == "3"


async def test_a_radio_error_is_not_fatal(flow, monkeypatch, caplog) -> None:
    receive, calls = remote.receive_key, []

    def flaky(*args, **kwargs):
        calls.append(1)
        if len(calls) < 3:
            raise io2w.Io2wError("the radio profile was not applied")
        return receive(*args, **kwargs)

    monkeypatch.setattr(remote, "receive_key", flaky)
    assert (await flow())["step_id"] == "found"


async def test_box_out_of_order(flow, monkeypatch, caplog) -> None:
    def fail(*_args, **_kwargs):
        raise io2w.Io2wError("the box did not answer")

    monkeypatch.setattr(remote, "receive_key", fail)
    result = await flow()
    assert result["reason"] == "box_error"
    assert caplog.text.count("the box did not answer") >= 5


async def test_nothing_is_saved_when_discarded(flow, hass_storage) -> None:
    result = await flow.step(await flow(), choice("shutter"))
    result = await flow.step(result, {"next_step_id": "discard"})
    assert result["reason"] == "discarded"
    data = hass_storage["airsend.two_way"]["data"]
    assert data["motors"] == {} and data["key"] != SHARED.hex()


async def test_without_io_cover(flow) -> None:
    result = await flow({"other": {**COVERS["shutter"], "channel": {"id": 25455, "source": 1}}})
    assert result["reason"] == "no_io_covers"
