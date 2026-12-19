"""Tests for the real position of a two-way cover in Home Assistant."""
import hashlib
from datetime import timedelta

import pytest
from homeassistant.components.cover import CoverEntityFeature
from homeassistant.core import HomeAssistant, State
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

try:  # Home Assistant >= 2026.11
    from pytest_homeassistant.common import async_fire_time_changed, mock_restore_cache
except ImportError:  # older Home Assistant
    from pytest_homeassistant_custom_component.common import (
        async_fire_time_changed,
        mock_restore_cache,
    )

from custom_components.airsend import io2w, position
from custom_components.airsend.io2w import Position

from .conftest import make_entry

ENTITY = "cover.mezzanine"
COVER = {
    "type": 4098,
    "spurl": "sp://0123456789abcdef@192.0.2.1",
    "channel": {"id": 26848, "source": 123456789},
    "position": {"controller": "910203", "motor": "010209"},
}


class Motor:
    """Replace the UDP reading by a list of results."""

    def __init__(self) -> None:
        self.results = []
        self.reads = 0

    def read(self, address, key, hub, motor, channel, stop=None):
        assert (address, hub.hex(), motor.hex()) == (("192.0.2.1", 33863), "910203", "010209")
        assert channel == (26848, 123456789)
        self.reads += 1
        result = self.results.pop(0)
        if isinstance(result, Exception):
            raise result
        return Position(*result)


@pytest.fixture
def motor(monkeypatch) -> Motor:
    fake = Motor()
    monkeypatch.setattr(io2w, "read_position", fake.read)
    monkeypatch.setattr(position, "QUIET", 0)
    return fake


@pytest.fixture
def clock(hass: HomeAssistant):
    async def advance(seconds: float) -> None:
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=seconds))
        await hass.async_block_till_done(wait_background_tasks=True)

    return advance


async def _setup(hass: HomeAssistant, cover=COVER):
    entry = make_entry({"mezzanine": cover})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def _call(hass: HomeAssistant, service: str) -> None:
    await hass.services.async_call("cover", service, {"entity_id": ENTITY}, blocking=True)


async def test_position_is_an_opening(hass, addon, motor, clock) -> None:
    motor.results = [(24.5, 24.5)]
    await _setup(hass)
    await clock(11)
    state = hass.states.get(ENTITY)
    assert state.state == "open"
    assert state.attributes["current_position"] == 76
    assert state.attributes["position_stale"] is False
    assert state.attributes["supported_features"] == (
        CoverEntityFeature.OPEN | CoverEntityFeature.CLOSE
        | CoverEntityFeature.STOP | CoverEntityFeature.SET_POSITION
    )
    # No address of the two-way link in the state machine
    assert "910203" not in str(state.attributes) and "010209" not in str(state.attributes)
    # The fake motor gives no status fields
    assert "battery" not in state.attributes


async def test_motor_status_attributes(hass, addon, motor, clock, monkeypatch) -> None:
    monkeypatch.setattr(io2w, "read_position", lambda *_args, **_kwargs: Position(
        0, 0, moving=False, battery="full", remaining=0, last_by_hub=False, origin="user"))
    await _setup(hass)
    await clock(11)
    attributes = hass.states.get(ENTITY).attributes
    assert {name: attributes.get(name) for name in (
        "motor_moving", "battery", "remaining_time", "last_command_by", "last_command_origin")} == {
        "motor_moving": False, "battery": "full", "remaining_time": 0,
        "last_command_by": "other_controller", "last_command_origin": "user"}


async def _set_position(hass, opening):
    await hass.services.async_call(
        "cover", "set_cover_position", {"entity_id": ENTITY, "position": opening}, blocking=True
    )


@pytest.mark.parametrize(
    ("initial", "target", "direction"),
    [(100, 62, "closing"), (20, 62, "opening"), (62, 0, "closing"), (62, 100, "opening")],
)
async def test_slider_uses_level_and_waits_for_the_motor(
    hass, addon, motor, clock, initial, target, direction
) -> None:
    motor.results = [
        (100 - initial, 100 - initial),
        (100 - (initial + target) / 2, 100 - target),
        (100 - target, 100 - target),
    ]
    await _setup(hass)
    await clock(11)
    await _set_position(hass, target)
    payload, = addon["payloads"]
    assert payload["channel"] == COVER["channel"]
    assert payload["thingnotes"]["notes"] == [{"method": 1, "type": 9, "value": target}]
    state = hass.states.get(ENTITY)
    assert state.state == direction
    assert state.attributes["current_position"] == initial
    assert state.attributes["position_stale"] is True
    await clock(11)
    assert hass.states.get(ENTITY).attributes["current_position"] == (initial + target) // 2
    await clock(11)
    state = hass.states.get(ENTITY)
    assert state.attributes["current_position"] == target
    assert state.attributes["position_stale"] is False
    assert state.state == ("open" if target else "closed")


async def test_slider_does_not_invent_a_position(hass, addon, motor, clock) -> None:
    motor.results = [io2w.NoAnswer("no answer"), (60, 60)]
    await _setup(hass)
    await _set_position(hass, 62)
    assert hass.states.get(ENTITY).attributes.get("current_position") is None
    await clock(11)
    assert hass.states.get(ENTITY).attributes["position_stale"] is True
    await clock(61)
    assert hass.states.get(ENTITY).attributes["current_position"] == 40


async def test_slider_keeps_the_estimate_on_failure(
    hass, addon, motor, frozen, monkeypatch
) -> None:
    motor.results = [(0, 0)] + [io2w.NoAnswer("no answer")] * 3
    await _setup(hass)
    await frozen(11)
    await _set_position(hass, 62)
    await frozen(5)
    # A moving shutter misses requests: the estimate goes on, the reading is stale.
    state = hass.states.get(ENTITY)
    assert state.state == "closing"
    first = state.attributes["current_position"]
    assert 62 < first < 100
    assert state.attributes["position_estimated"] is True
    assert state.attributes["position_stale"] is True
    assert (state.attributes["travel_from"], state.attributes["travel_to"]) == (100, 62)
    # Long after the expected end: no more estimate, the last one stays, marked as such.
    monkeypatch.setattr(position, "TRAVEL_MARGIN", -3600)
    await frozen(3)
    state = hass.states.get(ENTITY)
    assert state.state == "open"
    estimate = state.attributes["current_position"]
    assert 62 <= estimate < first
    assert state.attributes["position_stale"] is True
    assert state.attributes["position_estimated"] is True
    assert "travel_to" not in state.attributes
    await frozen(10)
    assert hass.states.get(ENTITY).attributes["current_position"] == estimate


async def test_legacy_position_cover_still_inverts_the_level(hass, addon) -> None:
    cover = {k: v for k, v in COVER.items() if k != "position"}
    await _setup(hass, {**cover, "type": 4099, "invert": True})
    await _set_position(hass, 62)
    assert addon["payloads"][-1]["thingnotes"]["notes"][0]["value"] == 38
    assert hass.states.get(ENTITY).attributes["current_position"] == 62


async def test_untracked_cover_keeps_its_controls(hass, addon) -> None:
    await _setup(hass, {k: v for k, v in COVER.items() if k != "position"})
    assert not hass.states.get(ENTITY).attributes["supported_features"] & CoverEntityFeature.SET_POSITION


async def test_fully_closed(hass, addon, motor, clock) -> None:
    motor.results = [(100.0, 100.0)]
    await _setup(hass)
    await clock(11)
    assert hass.states.get(ENTITY).state == "closed"


async def test_movement_is_followed_until_it_ends(hass, addon, motor, clock) -> None:
    motor.results = [(100.0, 100.0), (60.0, 0.0), (20.0, 0.0), (0.0, 0.0)]
    await _setup(hass)
    await clock(11)
    await _call(hass, "open_cover")
    state = hass.states.get(ENTITY)
    # The command proves nothing: keep the last position and say it is stale
    assert (state.state, state.attributes["current_position"]) == ("opening", 0)
    assert state.attributes["position_stale"] is True
    for delay, expected in ((11, ("opening", 40)), (11, ("opening", 80)), (11, ("open", 100))):
        await clock(delay)
        state = hass.states.get(ENTITY)
        assert (state.state, state.attributes["current_position"]) == expected
    reads = motor.reads
    await clock(60)
    assert motor.reads == reads


async def test_command_without_effect(hass, addon, motor, clock) -> None:
    """A shutter that ignored the command shows where it really is."""
    motor.results = [(33.5, 33.5), (33.5, 33.5)]
    await _setup(hass)
    await clock(11)
    await _call(hass, "open_cover")
    await clock(31)
    state = hass.states.get(ENTITY)
    assert (state.state, state.attributes["current_position"]) == ("open", 66)
    assert state.attributes["position_stale"] is False


async def test_stop_is_read_soon(hass, addon, motor, clock) -> None:
    motor.results = [(0.0, 0.0), (40.0, 40.0)]
    await _setup(hass)
    await clock(11)
    await _call(hass, "stop_cover")
    await clock(7)
    assert hass.states.get(ENTITY).attributes["current_position"] == 60


async def test_failure_keeps_the_last_position(hass, addon, motor, clock, caplog) -> None:
    motor.results = [(50.0, 50.0), io2w.NoAnswer("the motor did not answer"), (None, None), (10.0, 10.0)]
    await _setup(hass)
    await clock(11)
    for _ in range(2):
        await clock(position.DEFAULT_INTERVAL + 1)
        state = hass.states.get(ENTITY)
        assert (state.state, state.attributes["current_position"]) == ("open", 50)
        assert state.attributes["position_stale"] is True
    # Only the first failure in a row is a warning
    assert sum(r.levelname == "WARNING" and "not updated" in r.message for r in caplog.records) == 1
    await clock(61)
    state = hass.states.get(ENTITY)
    assert state.attributes["current_position"] == 90
    assert state.attributes["position_stale"] is False


async def test_interrupted_reading_is_repeated(hass, addon, motor, clock, monkeypatch) -> None:
    monkeypatch.setattr(position, "QUIET", 5)
    motor.results = [io2w.Interrupted("interrupted"), (50.0, 50.0)]
    await _setup(hass)
    await clock(11)
    assert hass.states.get(ENTITY).state == "unknown"
    await clock(6)
    assert hass.states.get(ENTITY).attributes.get("current_position") == 50


async def test_restart_keeps_a_stale_position(hass, addon, motor) -> None:
    mock_restore_cache(hass, [State(ENTITY, "open", {"current_position": 76})])
    await _setup(hass)
    state = hass.states.get(ENTITY)
    assert (state.state, state.attributes["current_position"]) == ("open", 76)
    assert state.attributes["position_stale"] is True


async def test_update_entity_reads_now(hass, addon, motor, clock) -> None:
    motor.results = [(0.0, 0.0), (30.0, 30.0)]
    await _setup(hass)
    await clock(11)
    await async_setup_component(hass, "homeassistant", {})
    await hass.services.async_call(
        "homeassistant", "update_entity", {"entity_id": ENTITY}, blocking=True
    )
    await clock(1)
    assert hass.states.get(ENTITY).attributes["current_position"] == 70


async def test_unload_stops_reading(hass, addon, motor, clock) -> None:
    motor.results = [(0.0, 0.0)]
    entry = await _setup(hass)
    assert await hass.config_entries.async_unload(entry.entry_id)
    await clock(position.DEFAULT_INTERVAL + 1)
    assert motor.reads == 0


@pytest.mark.parametrize(
    "change",
    [
        {"position": {"controller": 910203, "motor": "010209"}},
        {"position": "yes"},
        {"spurl": "sp://0123456789abcdef@[fe80::1]"},
        {"channel": {"id": 26848}},
        {"channel": {"id": 25455, "source": 123456789}},
    ],
)
async def test_invalid_options_keep_the_cover(hass, addon, motor, clock, caplog, change) -> None:
    """A mistake in the options only disables the reading."""
    await _setup(hass, {**COVER, **change})
    await clock(11)
    assert motor.reads == 0
    assert "Position of 'mezzanine' not read" in caplog.text
    assert "0123456789abcdef" not in caplog.text
    assert "position_stale" not in hass.states.get(ENTITY).attributes
    await _call(hass, "open_cover")
    assert addon["payloads"]


async def test_addon_cannot_overwrite_the_position(hass, addon, motor, clock) -> None:
    """The addon publishes an assumed state for the entity that sent a command."""
    await _setup(hass)
    await _call(hass, "open_cover")
    uid = hashlib.sha256(ENTITY.encode()).hexdigest()[:12]
    assert addon["payloads"][-1]["thingnotes"]["uid"] != f"0x{uid}"


async def test_slow_shutter_repeats_old_position_until_arrival(hass, addon, motor, clock):
    motor.results = [(100, 100)] + [(100, 0)] * 8 + [(0, 0)]
    await _setup(hass)
    await clock(11)
    await _call(hass, "open_cover")
    for _ in range(8):
        await clock(11)
        # The repeated starting position does not stop the estimate.
        attributes = hass.states.get(ENTITY).attributes
        assert attributes["current_position"] > 0
        assert attributes["position_estimated"] is True
        assert hass.states.get(ENTITY).state == "opening"
    await clock(11)
    attributes = hass.states.get(ENTITY).attributes
    assert (attributes["current_position"], attributes["position_estimated"]) == (100, False)
    assert hass.states.get(ENTITY).state == "open"


@pytest.fixture
def frozen(hass: HomeAssistant, freezer):
    """Advance the clock of the travels too."""
    async def advance(seconds: float) -> None:
        freezer.tick(timedelta(seconds=seconds))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    return advance


def _travel(state) -> tuple[float, float, float]:
    attrs = state.attributes
    seconds = (dt_util.parse_datetime(attrs["travel_end"])
               - dt_util.parse_datetime(attrs["travel_start"])).total_seconds()
    return attrs["travel_from"], attrs["travel_to"], round(seconds, 1)


async def test_motor_movement_gives_the_travel_and_the_speed(
    hass, addon, motor, frozen, hass_storage
) -> None:
    motor.results = [
        (100.0, 100.0, False), (90.0, 0.0, True), (48.0, 0.0, True), (0.0, 0.0, True),
        (0.0, 0.0, False),
    ]
    await _setup(hass)
    await frozen(11)
    await _call(hass, "open_cover")
    state = hass.states.get(ENTITY)
    # Estimated from the last reading at the default speed, before any answer.
    assert state.state == "opening"
    assert _travel(state) == (0, 100, round(100 / position.DEFAULT_SPEEDS["shutter"]["normal"], 1))
    await frozen(5)
    state = hass.states.get(ENTITY)
    assert (state.attributes["current_position"], state.attributes["position_stale"]) == (10, False)
    assert _travel(state)[:2] == (10, 100)
    # More than MID_TRAVEL seconds left: the next reading is halfway.
    await frozen(21)
    state = hass.states.get(ENTITY)
    assert state.attributes["current_position"] == 52
    # 42 % in 21 s: half of the measurement goes into the learned speed.
    speed = round((position.DEFAULT_SPEEDS["shutter"]["normal"] + 2.0) / 2, 3)
    assert _travel(state) == (52, 100, round(48 / speed, 1))
    await frozen(position.SAVE_DELAY + 1)
    assert list(hass_storage[position.SPEED_STORE]["data"].values()) == [{"normal": speed}]
    # Just after the expected end, then the stop reported a little later.
    await frozen(15)
    state = hass.states.get(ENTITY)
    assert (state.state, state.attributes["current_position"]) == ("opening", 100)
    assert "travel_to" not in state.attributes
    await frozen(position.END_MARGIN + 1)
    state = hass.states.get(ENTITY)
    assert (state.state, state.attributes["motor_moving"]) == ("open", False)
    reads = motor.reads
    await frozen(120)
    assert motor.reads == reads


async def test_movement_from_elsewhere_uses_the_remaining_time(hass, addon, motor, frozen) -> None:
    motor.results = [(100.0, 100.0, False), (50.0, 0.0, True, None, 25)]
    assert await async_setup_component(hass, "homeassistant", {})
    await _setup(hass)
    await frozen(11)
    await hass.services.async_call(
        "homeassistant", "update_entity", {"entity_id": ENTITY}, blocking=True
    )
    await frozen(1)
    state = hass.states.get(ENTITY)
    assert state.state == "opening"
    assert _travel(state) == (50, 100, 25.0)


async def test_learned_speed_is_used_for_the_next_command(hass, addon, motor, frozen, hass_storage) -> None:
    hass_storage[position.SPEED_STORE] = {
        "version": 1, "key": position.SPEED_STORE,
        "data": {"26848_123456789": {"normal": 4.0}},
    }
    motor.results = [(100.0, 100.0, False)]
    await _setup(hass)
    await frozen(11)
    await _call(hass, "open_cover")
    assert _travel(hass.states.get(ENTITY)) == (0, 100, 25.0)


async def test_readings_without_answer_are_spaced_while_moving(hass, addon, motor, frozen) -> None:
    motor.results = [(100.0, 100.0, False)] + [io2w.Io2wError("no answer")] * 5 + [
        (50.0, 0.0, True)
    ]
    await _setup(hass)
    await frozen(11)
    await _call(hass, "open_cover")
    reads = []
    for _ in range(60):
        await frozen(1)
        reads.append(motor.reads)
    # Readings at 4 s, then 2, 4, 8 and 16 s after each reading without answer.
    times = [reads.index(count) + 1 for count in range(2, 8)]
    assert times == [4, 6, 10, 18, 34, 34 + 16]


async def test_position_is_estimated_every_second_until_a_reading(
    hass, addon, motor, frozen
) -> None:
    motor.results = [(100.0, 100.0, False), (70.0, 0.0, True)]
    await _setup(hass)
    await frozen(11)
    await _call(hass, "open_cover")
    speed = position.DEFAULT_SPEEDS["shutter"]["normal"]
    positions = []
    for _ in range(3):
        await frozen(1)
        state = hass.states.get(ENTITY)
        assert state.attributes["position_estimated"] is True
        positions.append(state.attributes["current_position"])
    # About the default speed each second.
    steps = [b - a for a, b in zip([0] + positions, positions)]
    assert all(round(speed) - 1 <= step <= round(speed) + 1 for step in steps), positions
    # The reading at 4 s corrects the estimate, which goes on from there.
    await frozen(1)
    state = hass.states.get(ENTITY)
    assert (state.attributes["current_position"], state.attributes["position_estimated"]) == (30, False)
    await frozen(1)
    state = hass.states.get(ENTITY)
    assert state.attributes["position_estimated"] is True
    assert 30 < state.attributes["current_position"] <= 30 + round(speed) + 1
