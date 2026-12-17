"""Tests for two-way roof windows in Home Assistant."""
import asyncio
from datetime import timedelta
import threading

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.util import dt as dt_util

try:  # Home Assistant >= 2026.11
    from pytest_homeassistant.common import async_fire_time_changed
except ImportError:  # older Home Assistant
    from pytest_homeassistant_custom_component.common import async_fire_time_changed

from custom_components.airsend import DOMAIN, box, info, io2w, move, position, window
from custom_components.airsend.move import Attempt, Outcome

from .conftest import make_entry
from .fake_duo import CHANNEL, HUB, KEY, MOTOR, FakeDuo, FakeMotor

SECRET = bytes([0x56]) * 16
COVER = {
    "id": 85196, "type": 4098, "spurl": "sp://0123456789abcdef@192.0.2.1",
    "channel": {"id": CHANNEL[0], "source": CHANNEL[1]},
    "position": {"controller": HUB.hex(), "motor": MOTOR.hex(), "manufacturer": "VELUX"},
}
COVER_ID, RAIN_ID = "cover.mezzanine", "binary_sensor.mezzanine_rain"
BUTTON_ID, NAME_ID = "button.mezzanine_ventilation", "sensor.mezzanine_motor_name"
SILENCE_ID = "switch.mezzanine_silence"
SHUTTER = {"type": [2, 0], "name": None}
WINDOW = {"type": [4, 1], "name": "Window operator"}
WINDOW_TYPE = bytes.fromhex("00000000000000000002010103000300")
DRY, WET = bytes(7), b"\0\xba" + bytes(5)


def limit(data: bytes | None) -> info.Reply:
    body = b"\0" * 8 + bytes([info.LIMIT + 1]) + data if data is not None else None
    return info.Reply(info.LIMIT, (), (body,) if body else ())


class Motor:
    """Replace the radio. Orders give ``outcomes``, and readings ``limits``."""

    def __init__(self) -> None:
        self.orders = []
        self.outcomes = []
        self.limits = []
        self.reads = self.asked = 0
        self.closed = 0.0

    def position(self, *_args):
        self.reads += 1
        return io2w.Position(self.closed, self.closed)

    def ask(self, *args, stop=None):
        assert args[5:] == (SECRET, info.LIMIT)
        self.asked += 1
        reply = self.limits.pop(0) if self.limits else DRY
        if isinstance(reply, Exception):
            raise reply
        return limit(reply)

    def order(self, name):
        def run(*args, stop, **kwargs):
            assert args[1:6] == (b"0123456789abcdef", HUB, MOTOR, CHANNEL, SECRET)
            self.orders.append((name, *args[6:]))
            outcome = self.outcomes.pop(0) if self.outcomes else Outcome.ACKNOWLEDGED
            if callable(outcome):
                outcome = outcome(stop)
            if isinstance(outcome, Exception):
                raise outcome
            return outcome if isinstance(outcome, Attempt) else Attempt(outcome)
        return run


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr(position, "QUIET", 0)
    monkeypatch.setattr(window, "BUSY_RETRY", 1)
    monkeypatch.setattr(box, "TWO_WAY_GAP", 0)
    monkeypatch.setattr(box, "COMMAND_GAP", 0)
    monkeypatch.setattr(window, "CHECK_DELAY", 0)


@pytest.fixture
def motor(monkeypatch) -> Motor:
    fake = Motor()
    monkeypatch.setattr(io2w, "read_position", fake.position)
    monkeypatch.setattr(info, "ask", fake.ask)
    for name in ("move", "halt", "ventilate"):
        monkeypatch.setattr(move, name, fake.order(name))
    return fake


@pytest.fixture
def clock(hass: HomeAssistant):
    async def advance(seconds: float) -> None:
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=seconds))
        await hass.async_block_till_done(wait_background_tasks=True)

    return advance


@pytest.fixture
def setup(hass: HomeAssistant, hass_storage, addon):
    """Set up one cover whose motor holds the key of this Home Assistant."""

    async def _setup(known=WINDOW, cover=COVER, controller=HUB):
        hass_storage["airsend.two_way"] = {
            "version": 1, "minor_version": 1, "key": "airsend.two_way",
            "data": {"controller": controller.hex(), "key": SECRET.hex(), "motors": {}},
        }
        if known:
            hass_storage["airsend.motors"] = {
                "version": 1, "minor_version": 1, "key": "airsend.motors",
                "data": {MOTOR.hex(): known},
            }
        entry = make_entry({"Mezzanine": cover})
        entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        addon.setdefault("payloads", [])
        return entry

    return _setup


def _device(hass) -> dr.DeviceEntry:
    entry, = hass.config_entries.async_entries(DOMAIN)
    device, = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    return device


async def _call(hass, service, entity=COVER_ID, **data) -> None:
    await hass.services.async_call(
        entity.split(".")[0], service, {"entity_id": entity, **data}, blocking=True
    )


async def test_entities_and_device(hass, setup, motor) -> None:
    await setup()
    registry = er.async_get(hass)
    assert {e.unique_id for e in registry.entities.values()} == {
        "airsend_85196_cover", "airsend_85196_rain", "airsend_85196_silence",
        "airsend_85196_ventilation", "airsend_85196_motor_name",
    }
    assert len({e.device_id for e in registry.entities.values()}) == 1
    device = _device(hass)
    assert (device.name, device.manufacturer, device.model) == (
        "Mezzanine", "VELUX", "Roof window with rain sensor"
    )
    assert hass.states.get(NAME_ID).state == "Window operator"
    assert registry.async_get(NAME_ID).entity_category == "diagnostic"
    assert hass.states.get(RAIN_ID).name == "Mezzanine Rain"
    assert hass.states.get(RAIN_ID).attributes["device_class"] == "moisture"
    assert hass.states.get(BUTTON_ID).name == "Mezzanine Ventilation"


async def test_window_without_rain_sensor_nor_brand(hass, setup, motor) -> None:
    link = {k: v for k, v in COVER["position"].items() if k != "manufacturer"}
    await setup({"type": [4, 0], "name": None}, {**COVER, "position": link})
    assert hass.states.get(RAIN_ID) is None and hass.states.get(NAME_ID) is None
    assert hass.states.get(BUTTON_ID)
    device = _device(hass)
    assert (device.manufacturer, device.model) == ("AirSend", "Roof window")


@pytest.mark.parametrize(
    ("known", "controller"),
    [({"type": [2, 0], "name": None}, HUB), ({"type": None, "name": None}, HUB),
     (WINDOW, b"\x91\x02\x04")],
)
async def test_other_covers_stay_one_way(
    hass, setup, motor, addon, clock, known, controller
) -> None:
    """A shutter, a motor of unknown type, and a motor that holds another key."""
    await setup(known, controller=controller)
    await clock(window.IDENTIFY_DELAY + 1)
    assert bool(hass.states.get(SILENCE_ID)) == (known == SHUTTER)
    assert len(er.async_get(hass).entities) == (2 if known == SHUTTER else 1)
    assert motor.asked == 0
    await _call(hass, "open_cover")
    await _call(hass, "stop_cover")
    assert motor.orders == [] and len(addon["payloads"]) == 2
    device = _device(hass)
    assert (device.manufacturer, device.model) == ("AirSend", "AirSend Cover")


@pytest.mark.parametrize(
    ("service", "data", "order", "state"),
    [("open_cover", {}, ("move", 100), "opening"), ("close_cover", {}, ("move", 0), "closing"),
     ("set_cover_position", {"position": 30}, ("move", 30), "closing"),
     ("stop_cover", {}, ("halt",), "open")],
)
async def test_two_way_order(hass, setup, motor, addon, clock, service, data, order, state) -> None:
    await setup()
    await clock(11)
    await _call(hass, service, **data)
    assert motor.orders == [order]
    assert addon["payloads"] == []
    current = hass.states.get(COVER_ID)
    assert current.state == state
    assert current.attributes["position_stale"] is True


NOTES = {
    "open_cover": {"method": 1, "type": 0, "value": "UP"},
    "close_cover": {"method": 1, "type": 0, "value": "DOWN"},
    "stop_cover": {"method": 1, "type": 0, "value": "STOP"},
    "set_cover_position": {"method": 1, "type": 9, "value": 30},
}


@pytest.mark.parametrize("service", NOTES)
@pytest.mark.parametrize(
    "outcome", [Outcome.SILENT, Outcome.UNACKNOWLEDGED, io2w.Io2wError("the box did not answer")]
)
async def test_one_way_fallback(hass, setup, motor, addon, caplog, service, outcome) -> None:
    motor.outcomes = [outcome]
    await setup()
    await _call(hass, service, **({"position": 30} if service == "set_cover_position" else {}))
    payload, = addon["payloads"]
    assert payload["channel"] == COVER["channel"]
    assert payload["thingnotes"]["notes"] == [NOTES[service]]
    assert "using the one-way command" in caplog.text


REFUSED = Attempt(Outcome.REFUSED, refusals=(0xE3,))


async def test_refusal_is_reported_without_fallback(hass, setup, motor, addon, caplog) -> None:
    motor.outcomes = [REFUSED]
    await setup()
    with pytest.raises(HomeAssistantError, match=r"refused the command \(code E3\)"):
        await _call(hass, "open_cover")
    assert addon["payloads"] == []
    assert hass.states.get(COVER_ID).state != "opening"
    assert "refused a two-way order, code E3. Final result: refused" in caplog.text


async def test_passing_refusal_is_only_logged(hass, setup, motor, addon, caplog) -> None:
    motor.outcomes = [Attempt(Outcome.ACKNOWLEDGED, refusals=(0x70, 0x18))]
    await setup()
    await _call(hass, "open_cover")
    assert addon["payloads"] == []
    assert "refused a two-way order, code 70, 18. Final result: sent" in caplog.text


@pytest.mark.parametrize("late", [io2w.Interrupted("interrupted"), Outcome.SILENT])
async def test_a_stop_replaces_an_order_being_sent(hass, setup, motor, addon, late) -> None:
    """The one-way fallback of the first order must not follow the stop."""
    started = threading.Event()

    def unheard(stop):
        started.set()
        assert stop.wait(5)
        return late

    motor.outcomes = [unheard]
    await setup()
    opening = asyncio.create_task(_call(hass, "open_cover"))
    while not started.is_set():
        await asyncio.sleep(0.01)
    await _call(hass, "stop_cover")
    await opening
    assert motor.orders == [("move", 100), ("halt",)]
    assert addon["payloads"] == []


async def test_ventilation(hass, setup, motor, addon, clock) -> None:
    await setup()
    await clock(11)
    motor.closed = 93.0
    await _call(hass, "press", BUTTON_ID)
    assert motor.orders == [("ventilate",)]
    assert hass.states.get(COVER_ID).attributes["position_stale"] is True
    await clock(7)
    assert hass.states.get(COVER_ID).attributes["current_position"] == 7


LOST = Outcome.UNACKNOWLEDGED


@pytest.mark.parametrize(
    ("outcomes", "message"),
    [([Outcome.SILENT], "not_sent"), ([REFUSED], "code E3"), ([LOST, LOST], "unconfirmed"),
     ([LOST, Outcome.SILENT], "not_sent"), ([LOST, REFUSED], "code E3")],
)
async def test_ventilation_has_no_fallback(hass, setup, motor, addon, outcomes, message) -> None:
    """The window stays closed."""
    motor.closed, motor.outcomes = 100.0, list(outcomes)
    await setup()
    with pytest.raises(HomeAssistantError, match=message):
        await _call(hass, "press", BUTTON_ID)
    assert motor.orders == [("ventilate",)] * len(outcomes)
    assert addon["payloads"] == []


async def test_unconfirmed_ventilation_is_sent_again(hass, setup, motor) -> None:
    motor.outcomes = [LOST]
    await setup()
    await _call(hass, "press", BUTTON_ID)
    assert motor.orders == [("ventilate",)] * 2
    assert motor.reads == 0


@pytest.mark.parametrize("second", [LOST, Outcome.SILENT, REFUSED])
async def test_position_confirms_the_ventilation(hass, setup, motor, monkeypatch, second) -> None:
    """Seen on the real window, already at 7 % when the last order was not confirmed."""
    motor.outcomes = [LOST, second]
    readings = [0.0, io2w.NoAnswer("no answer"), 41.5, 88.0, 93.0]

    def read(*_args):
        reading = readings.pop(0)
        if isinstance(reading, Exception):
            raise reading
        return io2w.Position(reading, None)

    await setup()
    monkeypatch.setattr(io2w, "read_position", read)
    await _call(hass, "press", BUTTON_ID)
    assert readings == []


async def test_another_order_ends_the_check(hass, setup, motor, monkeypatch) -> None:
    motor.outcomes = [LOST, LOST]
    reading = threading.Event()
    closed = iter(range(90))

    def read(*_args):
        reading.set()
        return io2w.Position(next(closed), None)

    await setup()
    monkeypatch.setattr(io2w, "read_position", read)
    monkeypatch.setattr(window, "CHECK_DELAY", 0.05)
    pressed = asyncio.create_task(_call(hass, "press", BUTTON_ID))
    while not reading.is_set():
        await asyncio.sleep(0.01)
    await _call(hass, "stop_cover")
    await pressed  # No error: the user asked for something else
    assert motor.orders == [("ventilate",), ("ventilate",), ("halt",)]


async def test_rain(hass, setup, motor, clock) -> None:
    motor.limits = [DRY, WET, b"\0\xc8" + bytes(5), DRY]
    await setup()
    assert hass.states.get(RAIN_ID).state == "unknown"
    states = []
    await clock(11)  # the first position, which uses the box
    await clock(window.RAIN_START + 2)
    states.append(hass.states.get(RAIN_ID).state)
    assert hass.states.get(COVER_ID).attributes["position_stale"] is False
    await clock(window.RAIN_INTERVAL - 5)
    assert motor.asked == 1
    motor.closed = 93.0
    await clock(window.RAIN_INTERVAL + 2)
    states.append(hass.states.get(RAIN_ID).state)
    # The window closed by itself: its position is read again
    assert hass.states.get(COVER_ID).attributes["position_stale"] is True
    await clock(7)
    assert hass.states.get(COVER_ID).attributes["current_position"] == 7
    for _ in range(2):
        await clock(window.RAIN_INTERVAL + 2)
        states.append(hass.states.get(RAIN_ID).state)
    assert states == ["off", "on", "on", "off"]


async def test_rain_is_unknown_without_answer(hass, setup, motor, clock) -> None:
    lost = io2w.Io2wError("the box did not answer")
    # A lost answer is asked again at once, three times in all
    motor.limits = [None, WET, None, lost, None, WET]
    await setup()
    await clock(11)  # the first position, which uses the box
    await clock(window.RAIN_START + 2)
    assert hass.states.get(RAIN_ID).state == "on"
    await clock(window.RAIN_INTERVAL + 2)
    assert (hass.states.get(RAIN_ID).state, motor.asked) == ("unknown", 5)
    await clock(window.RAIN_RETRY + 2)
    assert hass.states.get(RAIN_ID).state == "on"


async def test_interrupted_rain_reading_keeps_its_value(hass, setup, motor, clock) -> None:
    motor.limits = [WET, io2w.Interrupted("interrupted"), DRY]
    await setup()
    await clock(11)  # the first position, which uses the box
    await clock(window.RAIN_START + 2)
    await clock(window.RAIN_INTERVAL + 2)
    assert hass.states.get(RAIN_ID).state == "on"
    await clock(2)
    assert hass.states.get(RAIN_ID).state == "off"


async def test_invalid_rain_interval(hass, setup, motor, addon, caplog) -> None:
    """A mistake in the options leaves a usable cover."""
    await setup(cover={**COVER, "position": {**COVER["position"], "rain_interval": "often"}})
    assert "rain_interval must be a number of seconds" in caplog.text
    await _call(hass, "open_cover")
    assert addon["payloads"]


@pytest.fixture
def duo(socket_enabled, monkeypatch):
    monkeypatch.setattr(info, "WAIT", 0.1)
    monkeypatch.setattr(io2w, "WAKE", 0.05)
    with FakeDuo() as fake:
        motor = FakeMotor(kind=0x0101)
        motor.key = SECRET
        motor.info = {
            info.TYPE: WINDOW_TYPE, info.NAME: b"\x0cWindow operator", info.LIMIT: WET,
        }
        fake.motors = [motor]
        monkeypatch.setattr(io2w, "parse_locator", lambda _spurl: (fake.address, KEY))
        yield fake
    assert fake.restored


async def test_window_found_then_used(hass, setup, duo, clock, addon, hass_storage) -> None:
    """Everything from the first start, with the simulated box and motor."""
    await setup(known=None)
    assert hass.states.get(BUTTON_ID) is None
    await clock(11)  # the first position, which uses the box
    await clock(window.IDENTIFY_DELAY + 1)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass_storage["airsend.motors"]["data"] == {MOTOR.hex(): WINDOW}
    assert hass.states.get(BUTTON_ID)
    assert hass.states.get(NAME_ID).state == "Window operator"
    await clock(11)  # the first position, which uses the box
    await clock(window.RAIN_START + 2)
    assert hass.states.get(RAIN_ID).state == "on"
    await _call(hass, "set_cover_position", position=62)
    assert duo.motors[0].closed == 0x4C00
    await _call(hass, "press", BUTTON_ID)
    assert duo.motors[0].closed == 0xBA00
    await _call(hass, "stop_cover")
    assert duo.motors[0].target == 0xD200
    assert addon["payloads"] == []
    # Asked only once
    assert sum(body[8] == info.TYPE for body in duo.sent) == 1


async def test_shutter_is_asked_once(hass, setup, duo, clock, hass_storage) -> None:
    duo.motors[0].info = {info.TYPE: bytes(10) + b"\0\x80" + bytes(4)}
    entry = await setup(known=None)
    await clock(11)
    await clock(window.IDENTIFY_DELAY + 1)
    assert hass_storage["airsend.motors"]["data"] == {MOTOR.hex(): {"type": [2, 0], "name": None}}
    assert await hass.config_entries.async_reload(entry.entry_id)
    await clock(11)
    await clock(window.IDENTIFY_DELAY + 1)
    assert [body[8] for body in duo.sent if body[8] in info.REQUESTS] == [info.TYPE]
    assert hass.states.get(BUTTON_ID) is None


async def test_silent_motor_is_asked_again_later(hass, setup, duo, clock, hass_storage) -> None:
    duo.motors[0].behaviour = "silent"
    await setup(known=None)
    for _ in range(window.TRIES + 2):
        await clock(window.IDENTIFY_RETRY + 1)
    assert "airsend.motors" not in hass_storage
    asked = sum(body[8] == info.TYPE for body in duo.sent)
    assert asked == window.TRIES ** 2


@pytest.mark.parametrize("kind", [WINDOW, SHUTTER])
async def test_silence_speed_and_stop(hass, setup, duo, addon, kind):
    await setup(kind)
    assert hass.states.get(SILENCE_ID).state == "off"
    await _call(hass, "turn_on", SILENCE_ID)
    assert hass.states.get(SILENCE_ID).state == "on"
    assert not duo.sent and not addon["payloads"]
    await _call(hass, "open_cover")
    await _call(hass, "set_cover_position", position=50)
    await _call(hass, "close_cover")
    await _call(hass, "stop_cover")
    commands = [frame for frame in duo.sent if frame[8] == 0]
    assert [frame[11:13].hex() for frame in commands] == ["0000", "6400", "c800", "d200"]
    assert all(frame[13:] == bytes.fromhex("80d80500") for frame in commands[:3])
    assert not addon["payloads"]
    await _call(hass, "turn_off", SILENCE_ID)
    await _call(hass, "open_cover")
    if kind == WINDOW:
        assert duo.sent[-2][13:] == bytes.fromhex("80d80600")
    else:
        assert addon["payloads"][0]["thingnotes"]["notes"] == [NOTES["open_cover"]]


@pytest.mark.parametrize("kind", [WINDOW, SHUTTER])
async def test_silence_no_fast_fallback_except_stop(hass, setup, motor, addon, kind):
    await setup(kind)
    await _call(hass, "turn_on", SILENCE_ID)
    motor.outcomes = [Outcome.UNACKNOWLEDGED, REFUSED, Outcome.SILENT]
    with pytest.raises(HomeAssistantError, match="not confirmed"):
        await _call(hass, "close_cover")
    assert hass.states.get(COVER_ID).attributes["position_stale"]
    with pytest.raises(HomeAssistantError, match="code E3"):
        await _call(hass, "open_cover")
    await _call(hass, "stop_cover")
    assert [p["thingnotes"]["notes"] for p in addon["payloads"]] == [[NOTES["stop_cover"]]]


@pytest.mark.parametrize("match", ["both", "controller", "motor", "invalid"])
async def test_separate_shutter_key(hass, setup, motor, hass_storage, match):
    controller = "910204" if match == "motor" else HUB.hex()
    address = "123456" if match == "controller" else MOTOR.hex()
    key = "invalid" if match == "invalid" else SECRET.hex()
    hass_storage["airsend.shutter_keys"] = {
        "version": 1, "minor_version": 1, "key": "airsend.shutter_keys",
        "data": {f"{controller}:{address}": key},
    }
    await setup(None, controller=bytes.fromhex("910205"))
    assert hass.states.get(BUTTON_ID) is None
    if match != "both":
        assert hass.states.get(SILENCE_ID) is None
        return
    await _call(hass, "turn_on", SILENCE_ID)
    await _call(hass, "open_cover")
    assert motor.orders == [("move", 100)]


async def test_silence_survives_reload_without_moving(hass, setup, motor, addon):
    entry = await setup(SHUTTER)
    await _call(hass, "turn_on", SILENCE_ID)
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get(SILENCE_ID).state == "on"
    assert not motor.orders and not addon["payloads"]


@pytest.mark.parametrize("kind", [SHUTTER, WINDOW])
async def test_silent_move_lost_ack_checks_target_without_resending(hass, setup, duo, addon, kind):
    """The shutter reports its old position but already has the requested target."""
    await setup(kind)
    await _call(hass, "turn_on", SILENCE_ID)
    motor = duo.motors[0]
    motor.behaviour = "unheard"
    motor.positions = [0]
    await _call(hass, "set_cover_position", position=50)
    assert [frame[8] for frame in duo.sent] == [0x00, 0x3D, 0x03]
    assert motor.target == 0x6400
    assert hass.states.get(COVER_ID).attributes.get("current_position") != 50
    assert not addon["payloads"]


@pytest.mark.parametrize("target,closed,accepted", [
    (50, 0, True), (None, 50, True), (25, 50, False), (None, 25, False), (None, None, False),
])
async def test_silent_move_checks_the_requested_target(
    hass, setup, motor, addon, monkeypatch, target, closed, accepted
):
    await setup(SHUTTER)
    await _call(hass, "turn_on", SILENCE_ID)
    motor.outcomes = [Outcome.UNACKNOWLEDGED]
    monkeypatch.setattr(io2w, "read_position", lambda *_: io2w.Position(closed, target))
    if accepted:
        await _call(hass, "set_cover_position", position=50)
    else:
        with pytest.raises(HomeAssistantError, match="not confirmed"):
            await _call(hass, "set_cover_position", position=50)
    assert motor.orders == [("move", 50)]
    assert not addon["payloads"]


async def test_stop_preempts_silent_move_check(hass, setup, motor, addon, monkeypatch):
    started = threading.Event()

    def read(*args):
        started.set()
        assert wait_for_stop(args[-1])
        raise io2w.Interrupted("stop")

    def wait_for_stop(stop):
        for _ in range(500):
            if stop.is_set():
                return True
            threading.Event().wait(0.01)
        return False

    await setup(SHUTTER)
    await _call(hass, "turn_on", SILENCE_ID)
    motor.outcomes = [Outcome.UNACKNOWLEDGED]
    monkeypatch.setattr(io2w, "read_position", read)
    moving = asyncio.create_task(_call(hass, "set_cover_position", position=50))
    assert await asyncio.to_thread(started.wait, 5)
    await _call(hass, "stop_cover")
    await moving
    assert motor.orders == [("move", 50), ("halt",)]
    assert not addon["payloads"]
