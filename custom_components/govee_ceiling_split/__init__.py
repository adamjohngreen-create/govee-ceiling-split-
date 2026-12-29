"""Control the ring and the main panel of a Govee H60A1 separately, locally."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, Platform
from homeassistant.core import HomeAssistant

from .const import (
    CONF_FINGERPRINT,
    CONF_PANEL_DIMMING,
    CONF_PANEL_ZONE,
    DEFAULT_PANEL_ZONE,
    DIM_WHOLE,
)
from .fixture import Fixture

PLATFORMS = [Platform.LIGHT]

type SplitConfigEntry = ConfigEntry[Fixture]


async def async_setup_entry(hass: HomeAssistant, entry: SplitConfigEntry) -> bool:
    """Set up one light. Nothing is sent until someone uses it."""
    fixture = Fixture(
        hass,
        entry.data[CONF_HOST],
        entry.data.get(CONF_FINGERPRINT),
        int(entry.options.get(CONF_PANEL_ZONE, DEFAULT_PANEL_ZONE)),
        entry.options.get(CONF_PANEL_DIMMING, DIM_WHOLE),
    )
    entry.runtime_data = fixture
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    fixture.start()
    entry.async_on_unload(fixture.stop)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: SplitConfigEntry) -> bool:
    """Unload one light."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
