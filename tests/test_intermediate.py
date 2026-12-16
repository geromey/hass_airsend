"""Tests for the intermediate position of Profalux covers."""
import pytest

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

from custom_components.airsend import DOMAIN

from .conftest import make_entry

SPURL = "sp://0123456789abcdef@192.0.2.1"


def _cover(channel: int, **options) -> dict:
    return {"id": channel, "type": 4098, "spurl": SPURL,
            "channel": {"id": channel, "source": 7}, **options}


async def _setup(hass: HomeAssistant, devices: dict) -> er.EntityRegistry:
    entry = make_entry(devices)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return er.async_get(hass)


async def _press(hass: HomeAssistant, entity_id: str) -> None:
    await hass.services.async_call("button", "press", {"entity_id": entity_id}, blocking=True)


async def test_only_profalux_covers_have_the_button(hass, addon) -> None:
    registry = await _setup(
        hass, {"Profalux": _cover(25455), "Velux": _cover(26848), "Awning": _cover(880)}
    )
    buttons = [e for e in registry.entities.values() if e.domain == "button"]
    assert [e.unique_id for e in buttons] == ["airsend_25455_intermediate"]
    cover = registry.async_get("cover.profalux")
    assert buttons[0].device_id == cover.device_id
    assert hass.states.get(buttons[0].entity_id).name == "Profalux Intermediate position"


async def test_press_sends_the_command_and_opens_the_cover(hass, addon) -> None:
    registry = await _setup(hass, {"Profalux": _cover(25455)})
    button = registry.async_get_entity_id("button", DOMAIN, "airsend_25455_intermediate")
    hass.states.async_set("cover.profalux", "closed", hass.states.get("cover.profalux").attributes)
    await _press(hass, button)
    payload = addon["payloads"][-1]
    assert payload["channel"] == {"id": 25455, "source": 7}
    assert payload["thingnotes"]["notes"] == [{"method": 1, "type": 0, "value": "USERPOSITION"}]
    assert hass.states.get("cover.profalux").state == "open"


async def test_failure_is_reported_and_never_sent_to_the_cloud(hass, addon) -> None:
    """The cloud API would replace the unknown command by a TOGGLE."""
    registry = await _setup(hass, {"Profalux": _cover(25455, apiKey="key")})
    button = registry.async_get_entity_id("button", DOMAIN, "airsend_25455_intermediate")
    addon["down"] = True
    with pytest.raises(HomeAssistantError):
        await _press(hass, button)
    assert not [c for c in addon["cloud_calls"] if "/command/" in c]


@pytest.mark.parametrize("invert", [False, True])
async def test_last_command_tracks_presets_without_reporting_a_percentage(hass, addon, invert):
    """The dashboard must distinguish opening, stopping and recalling the preset."""
    registry = await _setup(hass, {"Profalux": _cover(25455, invert=invert)})
    button = registry.async_get_entity_id("button", DOMAIN, "airsend_25455_intermediate")
    entity = "cover.profalux"
    for command, expected_state, radio_command in [
        ("open", "open", "DOWN" if invert else "UP"),
        ("favorite", "open", "USERPOSITION"),
        ("stop", "open", "STOP"),
        ("favorite", "open", "USERPOSITION"),
        ("close", "closed", "UP" if invert else "DOWN"),
    ]:
        if command == "favorite":
            await _press(hass, button)
        else:
            await hass.services.async_call(
                "cover", f"{command}_cover", {"entity_id": entity}, blocking=True
            )
        await hass.async_block_till_done()
        state = hass.states.get(entity)
        assert state.state == expected_state
        assert state.attributes["last_command"] == command
        assert "current_position" not in state.attributes
        assert addon["payloads"][-1]["thingnotes"]["notes"][0]["value"] == radio_command
    assert len(addon["payloads"]) == 5


async def test_failed_favorite_does_not_replace_previous_command(hass, addon):
    registry = await _setup(hass, {"Profalux": _cover(25455)})
    button = registry.async_get_entity_id("button", DOMAIN, "airsend_25455_intermediate")
    await hass.services.async_call(
        "cover", "close_cover", {"entity_id": "cover.profalux"}, blocking=True
    )
    addon["down"] = True
    with pytest.raises(HomeAssistantError):
        await _press(hass, button)
    assert hass.states.get("cover.profalux").attributes["last_command"] == "close"


async def test_last_command_restored_on_reload(hass, addon):
    entry = make_entry({"Profalux": _cover(25455)})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    button = er.async_get(hass).async_get_entity_id(
        "button", DOMAIN, "airsend_25455_intermediate"
    )
    await _press(hass, button)
    await hass.async_block_till_done()
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get("cover.profalux").attributes["last_command"] == "favorite"
    assert len(addon["payloads"]) == 1
