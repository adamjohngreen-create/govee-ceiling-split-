"""Control the ring and the main light of a Govee H60A1 separately."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_API_KEY, CONF_HOST, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .cloud import CloudRing
from .const import CONF_CLOUD_DEVICE, CONF_FINGERPRINT, CONF_SEGMENTS
from .fixture import Fixture

PLATFORMS = [Platform.LIGHT]

type SplitConfigEntry = ConfigEntry[Fixture]


async def async_setup_entry(hass: HomeAssistant, entry: SplitConfigEntry) -> bool:
    """Set up one light. Nothing is sent until someone uses it."""
    if CONF_API_KEY not in entry.data:
        raise ConfigEntryAuthFailed("A Govee API key is needed for the ring")
    fixture = Fixture(
        hass,
        entry.data[CONF_HOST],
        entry.data[CONF_FINGERPRINT],
        CloudRing(
            async_get_clientsession(hass),
            entry.data[CONF_API_KEY],
            entry.data[CONF_CLOUD_DEVICE],
            entry.data[CONF_SEGMENTS],
        ),
        lambda: entry.async_start_reauth(hass),
    )
    entry.runtime_data = fixture
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    fixture.start()
    entry.async_on_unload(fixture.stop)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: SplitConfigEntry) -> bool:
    """Unload one light."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
