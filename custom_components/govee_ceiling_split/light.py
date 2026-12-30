"""The ring and panel light entities."""

from __future__ import annotations

from typing import Any

import voluptuous as vol

from homeassistant.components.light import (
    ATTR_BRIGHTNESS,
    ATTR_COLOR_MODE,
    ATTR_COLOR_TEMP_KELVIN,
    ATTR_RGB_COLOR,
    ATTR_TRANSITION,
    ColorMode,
    LightEntity,
    LightEntityFeature,
)
from homeassistant.const import STATE_ON
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_platform
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity

from . import SplitConfigEntry
from .cloud import CloudError
from .const import DOMAIN, MAX_KELVIN, MIN_KELVIN, SUPPORTED_SKU
from .fixture import Fixture, Part, lan_message


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SplitConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add both lights."""
    fixture = entry.runtime_data
    async_add_entities(
        [
            SplitLight(entry, fixture, fixture.ring, "ring", "Ring"),
            SplitLight(entry, fixture, fixture.panel, "panel", "Main light"),
        ]
    )
    entity_platform.async_get_current_platform().async_register_entity_service(
        "send_command",
        {
            vol.Required("route"): vol.In(["local", "cloud"]),
            vol.Required("command"): dict,
        },
        "async_send_command",
    )


class SplitLight(RestoreEntity, LightEntity):
    """One part of the fixture, shown as a light of its own."""

    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_assumed_state = True  # the light does not report its parts separately
    _attr_supported_color_modes = {ColorMode.RGB, ColorMode.COLOR_TEMP}
    _attr_min_color_temp_kelvin = MIN_KELVIN
    _attr_max_color_temp_kelvin = MAX_KELVIN

    def __init__(
        self, entry: SplitConfigEntry, fixture: Fixture, part: Part, key: str, name: str
    ) -> None:
        self._fixture = fixture
        self._part = part
        self._key = key
        self._attr_name = name
        self._attr_icon = "mdi:circle-outline" if key == "ring" else "mdi:ceiling-light"
        if key == "panel":  # the ring is too limited in commands to fade
            self._attr_supported_features = LightEntityFeature.TRANSITION
        self._attr_unique_id = f"{entry.entry_id}_{key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name=entry.title,
            manufacturer="Govee",
            model=SUPPORTED_SKU,
        )

    async def async_added_to_hass(self) -> None:
        """Pick up where the last run left off, without touching the light."""
        await super().async_added_to_hass()
        self.async_on_remove(self._fixture.listen(self.async_write_ha_state))
        if (last := await self.async_get_last_state()) is None:
            return
        part, attrs = self._part, last.attributes
        part.on = last.state == STATE_ON
        if level := attrs.get(ATTR_BRIGHTNESS):
            part.level = int(level)
        if attrs.get(ATTR_COLOR_MODE) == ColorMode.RGB and attrs.get(ATTR_RGB_COLOR):
            part.rgb = tuple(attrs[ATTR_RGB_COLOR])
        elif kelvin := attrs.get(ATTR_COLOR_TEMP_KELVIN):
            part.kelvin = int(kelvin)

    @property
    def is_on(self) -> bool:
        """Whether this part is lit."""
        return self._part.on

    @property
    def brightness(self) -> int:
        """Brightness of this part."""
        return self._part.level

    @property
    def color_mode(self) -> ColorMode:
        """Colour or white."""
        return ColorMode.COLOR_TEMP if self._part.rgb is None else ColorMode.RGB

    @property
    def rgb_color(self) -> tuple[int, int, int] | None:
        """The colour, if one is showing."""
        return self._part.rgb

    @property
    def color_temp_kelvin(self) -> int | None:
        """The white, if one is showing."""
        return self._part.kelvin if self._part.rgb is None else None

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn this part on, leaving the other as it is."""
        was_on = self._part.on
        if ATTR_BRIGHTNESS in kwargs:
            self._part.level = kwargs[ATTR_BRIGHTNESS]
        if ATTR_RGB_COLOR in kwargs:
            self._part.rgb = tuple(kwargs[ATTR_RGB_COLOR])
        elif ATTR_COLOR_TEMP_KELVIN in kwargs:
            self._part.rgb = None
            self._part.kelvin = max(
                MIN_KELVIN, min(MAX_KELVIN, int(kwargs[ATTR_COLOR_TEMP_KELVIN]))
            )
        if self._key == "ring":
            await self._fixture.set_ring(True)
        else:
            only_dimmed = was_on and set(kwargs) - {ATTR_TRANSITION} == {ATTR_BRIGHTNESS}
            await self._fixture.set_panel(
                True, recolour=not only_dimmed, fade=kwargs.get(ATTR_TRANSITION, 0)
            )

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn this part off, leaving the other as it is."""
        if self._key == "ring":
            await self._fixture.set_ring(False)
        else:
            await self._fixture.set_panel(False, fade=kwargs.get(ATTR_TRANSITION, 0))

    async def async_send_command(self, route: str, command: dict[str, Any]) -> None:
        """Send one raw command, for troubleshooting."""
        try:
            if route == "local":
                await self._fixture.send_lan(
                    lan_message(command["cmd"], command["data"])
                )
            else:
                await self._fixture.cloud.command(
                    command["type"], command["instance"], command["value"]
                )
        except KeyError as err:
            raise HomeAssistantError(f"The command has no {err}") from err
        except CloudError as err:
            raise HomeAssistantError(str(err)) from err
