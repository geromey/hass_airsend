"""Tests for the two-way pairing assistant, with simulated box and motor."""
import pytest
from homeassistant.components.cover import CoverEntityFeature
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from custom_components.airsend import io2w, pairing, position
from custom_components.airsend.two_way import TwoWayStore

from .conftest import SPURL, make_entry
from .fake_duo import CHANNEL, KEY, MOTOR, FakeDuo, FakeMotor

COVER = {
    "id": 84972, "type": 4098, "apiKey": "cloudkey", "spurl": SPURL,
    "channel": {"id": CHANNEL[0], "source": CHANNEL[1]},
}
ENTITY = "cover.ping_pong"
NEIGHBOUR = b"\x05\x06\x07"


@pytest.fixture
def motor() -> FakeMotor:
    """Motor that only listens once prepared by the one-way command."""
    fake = FakeMotor()
    fake.waiting = False
    return fake


@pytest.fixture
def duo(socket_enabled, monkeypatch, motor):
    monkeypatch.setattr(pairing, "LISTEN_TIME", 0.1)
    monkeypatch.setattr(pairing, "CALL_TIME", 0.1)
    monkeypatch.setattr(position, "START_DELAY", 3600)
    with FakeDuo() as fake:
        fake.motors = [motor]
        monkeypatch.setattr(io2w, "parse_locator", lambda _spurl: (fake.address, KEY))
        yield fake


@pytest.fixture
def start(hass: HomeAssistant, addon, duo, motor, monkeypatch):
    """Set the integration up and open the assistant."""
    payloads = addon.setdefault("payloads", [])

    async def _start(devices=None, **answers):
        if not hass.config_entries.async_entries("airsend"):
            entry = make_entry(devices or {"ping pong": COVER})
            entry.add_to_hass(hass)
            assert await hass.config_entries.async_setup(entry.entry_id)
            await hass.async_block_till_done()
        entry, = hass.config_entries.async_entries("airsend")
        result = await hass.config_entries.options.async_init(entry.entry_id)
        assert result["menu_options"] == ["remote", "cover"]
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], {"next_step_id": "cover"}
        )
        if result["type"] is FlowResultType.ABORT:
            return result
        answers = {"cover": "ping pong", "kind": "shutter", "watching": True, **answers}
        return await step(result, answers)

    async def step(result, answer):
        result = await hass.config_entries.options.async_configure(result["flow_id"], answer)
        while result["type"] is FlowResultType.SHOW_PROGRESS:
            await hass.async_block_till_done()
            result = await hass.config_entries.options.async_configure(result["flow_id"])
            # Like the real motor after the one-way command
            motor.waiting = motor.key is None and bool(payloads)
        return result

    _start.step = step
    return _start


async def test_complete_pairing(hass, start, duo, motor, addon, hass_storage) -> None:
    result = await start()
    assert (result["type"], result["step_id"]) == (FlowResultType.MENU, "moved")
    # One single command, to this cover and this category, outside the cloud
    payload, = addon["payloads"]
    assert payload == {
        "wait": True,
        "channel": {"id": CHANNEL[0], "source": CHANNEL[1], "seed": 191},
        "thingnotes": {"notes": [{"method": "PUT", "type": "DATA", "value": "0x2e00"}]},
    }
    assert addon["cloud_calls"] == []
    assert motor.key is None and {body[8] for body in duo.sent} == {0x28}

    motor.waiting = True
    result = await start.step(result, {"next_step_id": "pair"})
    assert result.get("step_id") == "check", result
    assert result["description_placeholders"]["position"] == "76"
    stored = hass_storage["airsend.two_way"]["data"]
    assert motor.key.hex() == stored["key"]
    saved, = stored["motors"].values()
    assert saved == {"address": MOTOR.hex(), "paired": False, "manufacturer": "VELUX"}
    assert hass.states.get(ENTITY).attributes.get("position_stale") is None

    result = await start.step(result, {"next_step_id": "save"})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    saved, = hass_storage["airsend.two_way"]["data"]["motors"].values()
    assert saved == {"address": MOTOR.hex(), "paired": True, "manufacturer": "VELUX"}
    assert "position_stale" in hass.states.get(ENTITY).attributes
    assert hass.states.get(ENTITY).attributes["supported_features"] & CoverEntityFeature.SET_POSITION
    assert (await start())["reason"] == "no_covers"


@pytest.mark.parametrize("answer", ["nothing_moved", "other_moved"])
async def test_the_user_can_stop_before_the_key(start, duo, motor, answer, hass_storage) -> None:
    result = await start.step(await start(), {"next_step_id": answer})
    assert result["reason"] == answer
    assert motor.key is None and {body[8] for body in duo.sent} == {0x28}
    assert hass_storage["airsend.two_way"]["data"]["motors"] == {}


async def test_must_be_watched(start, addon, duo) -> None:
    result = await start(watching=False)
    assert result["errors"] == {"watching": "not_watching"}
    assert addon["payloads"] == [] and duo.sent == []


async def test_a_neighbour_already_waiting_stops_everything(start, addon, duo) -> None:
    duo.motors.append(FakeMotor(NEIGHBOUR))
    result = await start()
    assert result["step_id"] == "waiting"
    result = await start.step(result, {"next_step_id": "not_moved"})
    assert result["reason"] == "other_device_waiting"
    assert addon["payloads"] == [] and {body[8] for body in duo.sent} == {0x28}


async def test_resumes_a_failed_attempt(start, addon, duo, motor, monkeypatch) -> None:
    """The motor still waits after a failure: do not prepare it twice."""
    result = await start()
    motor.waiting = True

    def fail(*_args, **_kwargs):
        raise io2w.Io2wError("the radio profile was not applied")

    discover = pairing.discover
    monkeypatch.setattr(pairing, "discover", fail)
    result = await start.step(result, {"next_step_id": "pair"})
    assert result["reason"] == "box_error" and motor.key is None
    monkeypatch.setattr(pairing, "discover", discover)
    result = await start()
    assert result["step_id"] == "waiting" and len(addon["payloads"]) == 1
    result = await start.step(result, {"next_step_id": "already_moved"})
    assert result["step_id"] == "check" and motor.key
    assert len(addon["payloads"]) == 1


async def test_continues_alone_with_a_confirmed_motor(start, addon, duo, motor) -> None:
    """The user already said which cover moved: do not ask again."""
    result = await start()
    motor.waiting, motor.behaviour = True, "silent"
    result = await start.step(result, {"next_step_id": "pair"})
    assert result["reason"] == "silent"
    motor.behaviour = "normal"
    result = await start()
    assert result["step_id"] == "check" and motor.key
    assert len(addon["payloads"]) == 1


async def test_one_failed_discovery_is_not_fatal(start, motor, monkeypatch) -> None:
    result = await start()
    motor.waiting = True
    discover, calls = pairing.discover, []

    def flaky(*args, **kwargs):
        calls.append(1)
        if len(calls) % 2:
            raise io2w.Io2wError("the radio profile was not applied")
        return discover(*args, **kwargs)

    monkeypatch.setattr(pairing, "discover", flaky)
    result = await start.step(result, {"next_step_id": "pair"})
    assert result["step_id"] == "check" and len(calls) == 6


@pytest.mark.parametrize(
    ("setup", "reason"),
    [
        (lambda duo, motor: duo.motors.append(FakeMotor(NEIGHBOUR)), "several_answers"),
        (lambda duo, motor: duo.motors.clear(), "no_answer"),
        (lambda duo, motor: setattr(motor, "kind", 0x0101), "wrong_type"),
        (lambda duo, motor: setattr(motor, "brand", 9), "wrong_type"),
        (lambda duo, motor: setattr(motor, "behaviour", "silent"), "silent"),
        (lambda duo, motor: setattr(motor, "behaviour", "refuse"), "refused"),
    ],
)
async def test_nothing_is_paired(start, duo, motor, setup, reason) -> None:
    result = await start()
    motor.waiting = True
    setup(duo, motor)
    result = await start.step(result, {"next_step_id": "pair"})
    assert (result["type"], result["reason"]) == (FlowResultType.ABORT, reason)
    assert all(m.key is None for m in duo.motors)


async def test_window(start, addon, motor) -> None:
    result = await start(kind="window")
    assert addon["payloads"][0]["channel"]["seed"] == 0x13F
    motor.waiting, motor.kind = True, 0x0101  # with a rain sensor
    result = await start.step(result, {"next_step_id": "pair"})
    assert result["step_id"] == "check"


async def test_lost_answer_is_recovered(hass, start, motor, duo, addon, monkeypatch) -> None:
    """The motor kept the key but nothing confirmed it: do not pair it again."""
    motor.behaviour = "lost"
    result = await start()
    motor.waiting = True
    monkeypatch.setattr(pairing, "verify", lambda *a, **k: (False, None))
    result = await start.step(result, {"next_step_id": "pair"})
    assert result["reason"] == "unconfirmed" and motor.key
    monkeypatch.undo()
    monkeypatch.setattr(io2w, "parse_locator", lambda _spurl: (duo.address, KEY))
    motor.waiting = False
    addon["payloads"].clear()
    duo.sent.clear()
    result = await start()
    assert result["step_id"] == "check"
    assert addon["payloads"] == [] and {body[8] for body in duo.sent} == {0x2A, 0x03}


async def test_a_motor_that_holds_the_key_is_found_after_moving(
    start, addon, motor, duo, monkeypatch
) -> None:
    """Seen on a real shutter: it got the key, then no longer answered."""
    result = await start()
    motor.waiting = True
    verify, calls = pairing.verify, []

    def late(*args, **kwargs):
        calls.append(1)
        return verify(*args, **kwargs) if len(calls) > 2 else (False, None)

    monkeypatch.setattr(pairing, "verify", late)
    result = await start.step(result, {"next_step_id": "pair"})
    assert result["reason"] == "unconfirmed" and motor.key
    motor.waiting = False
    result = await start()
    assert result["step_id"] == "moved"
    motor.waiting = False
    result = await start.step(result, {"next_step_id": "pair"})
    assert result["step_id"] == "check"


async def test_wrong_cover_is_not_used(hass, start, motor, hass_storage) -> None:
    result = await start()
    motor.waiting = True
    result = await start.step(result, {"next_step_id": "pair"})
    result = await start.step(result, {"next_step_id": "wrong_position"})
    assert result["reason"] == "wrong_position"
    assert hass_storage["airsend.two_way"]["data"]["motors"] == {}


async def test_command_not_sent(start, addon, aioclient_mock, duo, motor) -> None:
    """A refused command is not repeated and nothing else is tried."""
    from .conftest import ADDON_URL

    aioclient_mock.clear_requests()
    aioclient_mock.post(ADDON_URL + "airsend/transfer", status=500)
    aioclient_mock.get(ADDON_URL, status=404)
    assert (await start())["reason"] == "not_sent"
    sent = [call for call in aioclient_mock.mock_calls if call[0].upper() == "POST"]
    assert len(sent) == 1 and motor.key is None


async def test_only_io_covers_without_position(start) -> None:
    devices = {
        "profalux": {**COVER, "channel": {"id": 25455, "source": 1}},
        "cloud only": {k: v for k, v in COVER.items() if k != "spurl"},
        "tracked": {**COVER, "position": {"controller": "910203", "motor": "010209"}},
    }
    assert (await start(devices))["reason"] == "no_covers"


async def test_airsend_yaml_has_priority(hass: HomeAssistant, hass_storage) -> None:
    hass_storage["airsend.two_way"] = {
        "version": 1, "minor_version": 1, "key": "airsend.two_way",
        "data": {"controller": "910203", "key": "00" * 16, "motors": {
            f"{CHANNEL[0]}_{CHANNEL[1]}": {"address": MOTOR.hex(), "paired": True}}},
    }
    store = await TwoWayStore.async_load(hass)
    assert store.with_position(COVER)["position"] == {"controller": "910203", "motor": "010209"}
    own = {**COVER, "position": {"controller": "a", "motor": "b"}}
    assert store.with_position(own) is own
    assert "position" not in COVER
