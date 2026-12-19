"""Tests for the icons of the covers."""
import re
from unittest.mock import patch

from homeassistant.core import HomeAssistant, State
import pytest

try:  # Home Assistant >= 2026.11
    from pytest_homeassistant.common import mock_restore_cache
except ImportError:  # older Home Assistant
    from pytest_homeassistant_custom_component.common import mock_restore_cache

from custom_components.airsend import dashboard
from custom_components.airsend.device import Device, TransferResult

from .conftest import make_entry

ENTITY = "cover.bedroom"
SPURL = "sp://0123456789abcdef@192.0.2.1"  # 16 characters: needed by the two-way link
PROFALUX, IO, AOK, OTHER = 25455, 26848, 880, 3000


async def _setup(hass: HomeAssistant, channel: int, **options) -> None:
    cover = {"type": 4098, "spurl": SPURL, "channel": {"id": channel, "source": 7}, **options}
    entry = make_entry({"bedroom": cover})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


def _icon(hass: HomeAssistant) -> str | None:
    return hass.states.get(ENTITY).attributes.get("icon")


async def _call(hass: HomeAssistant, service: str) -> None:
    await hass.services.async_call("cover", service, {"entity_id": ENTITY}, blocking=True)


def test_every_icon_is_in_the_script() -> None:
    names = re.findall(r'^  "((?:shutter|window)-\w+)":', dashboard.ROW_FILE.read_text(), re.M)
    assert names == [
        f"{kind}-{state}" for kind in ("shutter", "window")
        for state in ("open", "partial", "ventilation", "closed")
    ]


@pytest.mark.parametrize(
    ("position", "state"),
    [(0, "closed"), (1, "ventilation"), (7, "ventilation"), (8, "10"), (38, "40"),
     (99, "90"), (100, "open")],
)
@pytest.mark.parametrize("kind", ["shutter", "window"])
async def test_measured_position(hass, addon, position, state, kind) -> None:
    mock_restore_cache(hass, [State(ENTITY, "open", {"current_position": position})])
    options = {"device_class": "window"} if kind == "window" else {}
    await _setup(hass, IO, position={"controller": "910203", "motor": "010209"}, **options)
    assert _icon(hass) == f"airsend:{kind}-{state}"


@pytest.mark.parametrize(
    ("start", "service", "icon"),
    [(50, "open_cover", "50"), (3, "open_cover", "10"), (0, "open_cover", "closed"),
     (100, "close_cover", "open")],
)
async def test_moving_cover_shows_its_level(hass, addon, start, service, icon) -> None:
    mock_restore_cache(hass, [State(ENTITY, "open", {"current_position": start})])
    await _setup(hass, IO, position={"controller": "910203", "motor": "010209"})
    await _call(hass, service)
    assert hass.states.get(ENTITY).state in ("opening", "closing")
    assert _icon(hass) == f"airsend:shutter-{icon}"



async def test_profalux_follows_the_last_command(hass, addon) -> None:
    await _setup(hass, PROFALUX)
    assert _icon(hass) is None  # nothing is known yet
    for service, state in (("open_cover", "open"), ("stop_cover", "partial"),
                           ("close_cover", "closed")):
        await _call(hass, service)
        assert _icon(hass) == f"airsend:shutter-{state}"
    await hass.services.async_call(
        "button", "press", {"entity_id": "button.bedroom_intermediate_position"}, blocking=True
    )
    assert _icon(hass) == "airsend:shutter-partial"


async def test_one_way_window(hass, addon) -> None:
    await _setup(hass, IO, device_class="window", wait=True)
    await _call(hass, "open_cover")
    assert _icon(hass) == "airsend:window-open"
    assert hass.states.get(ENTITY).attributes["device_class"] == "window"
    await _call(hass, "close_cover")
    assert _icon(hass) == "airsend:window-closed"


@pytest.mark.parametrize(
    ("channel", "options"), [(OTHER, {}), (IO, {"device_class": "awning"})]
)
async def test_other_covers_keep_their_icon(hass, addon, channel, options) -> None:
    await _setup(hass, channel, wait=True, **options)
    await _call(hass, "close_cover")
    assert hass.states.get(ENTITY).state == "closed"
    assert _icon(hass) is None


async def test_unknown_device_class(hass, addon, caplog) -> None:
    await _setup(hass, IO, device_class="roof", wait=True)
    assert "Unknown device_class" in caplog.text
    await _call(hass, "close_cover")
    assert _icon(hass) == "airsend:shutter-closed"


@pytest.mark.parametrize("invert", [False, True])
async def test_aok_remembers_commands_without_a_position(hass, addon, invert) -> None:
    await _setup(hass, AOK, invert=invert)
    assert _icon(hass) is None
    for command, icon in (("open", "open"), ("close", "closed"), ("stop", "partial")):
        await _call(hass, f"{command}_cover")
        state = hass.states.get(ENTITY)
        assert state.attributes["last_command"] == command
        assert state.state == ("closed" if command == "close" else "open")
        assert "current_position" not in state.attributes
        assert _icon(hass) == f"airsend:shutter-{icon}"
    assert not hass.states.async_entity_ids("button")


async def test_aok_restores_stop_and_ignores_failed_commands(hass, addon) -> None:
    mock_restore_cache(hass, [State(ENTITY, "open", {"last_command": "stop"})])
    await _setup(hass, AOK)
    assert _icon(hass) == "airsend:shutter-partial"
    with patch.object(Device, "async_transfer", return_value=TransferResult.SERVER_ERROR):
        await _call(hass, "close_cover")
    assert hass.states.get(ENTITY).attributes["last_command"] == "stop"
    assert _icon(hass) == "airsend:shutter-partial"
