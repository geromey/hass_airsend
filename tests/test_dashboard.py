"""Tests for the dashboard row shipped with the integration."""
from unittest.mock import patch

from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component

from custom_components.airsend import DOMAIN, dashboard

ADD_URL = "homeassistant.components.frontend.add_extra_js_url"


async def test_row_is_served_and_loaded(hass: HomeAssistant, hass_client_no_auth) -> None:
    """The address given to the browsers returns the file."""
    hass.config.components.add("frontend")
    with patch(ADD_URL) as add_url:
        assert await async_setup_component(hass, DOMAIN, {})
    add_url.assert_called_once()
    url = add_url.call_args.args[1]
    assert url.startswith(dashboard.ROW_URL + "?v=")

    client = await hass_client_no_auth()
    response = await client.get(url)
    assert response.status == 200
    assert "javascript" in response.headers["Content-Type"]
    assert await response.read() == dashboard.ROW_FILE.read_bytes()


async def test_setup_without_frontend(hass: HomeAssistant) -> None:
    """The integration still works without the frontend."""
    with patch(ADD_URL) as add_url:
        assert await async_setup_component(hass, DOMAIN, {})
    add_url.assert_not_called()


async def test_missing_row_does_not_block_setup(hass: HomeAssistant, tmp_path) -> None:
    """Covers keep working if the file is missing."""
    hass.config.components.add("frontend")
    with patch(ADD_URL) as add_url, patch.object(
        dashboard, "ROW_FILE", tmp_path / "missing.js"
    ):
        assert await async_setup_component(hass, DOMAIN, {})
    add_url.assert_not_called()
