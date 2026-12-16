"""Serve and load the dashboard row shipped with the integration."""
import hashlib
import logging
from pathlib import Path

from homeassistant.core import HomeAssistant

ROW_FILE = Path(__file__).parent / "www" / "airsend-cover-row.js"
ROW_URL = "/airsend/airsend-cover-row.js"

_LOGGER = logging.getLogger("airsend")


async def async_setup_dashboard(hass: HomeAssistant) -> None:
    """Load the row in every dashboard, without any file or resource to add."""
    if "frontend" not in hass.config.components:
        return

    from homeassistant.components.frontend import add_extra_js_url
    from homeassistant.components.http import StaticPathConfig

    try:
        content = await hass.async_add_executor_job(ROW_FILE.read_bytes)
    except OSError as err:
        # Covers must keep working without the row
        _LOGGER.warning("Dashboard row not loaded: %s", err)
        return
    await hass.http.async_register_static_paths(
        [StaticPathConfig(ROW_URL, str(ROW_FILE), True)]
    )
    # The content changes the address, so browsers never keep an old version
    version = hashlib.sha256(content).hexdigest()[:8]
    add_extra_js_url(hass, f"{ROW_URL}?v={version}")
