"""Setup: pick a light Home Assistant already found, or type its address."""

from __future__ import annotations

from ipaddress import IPv4Address
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlowWithReload,
)
from homeassistant.const import CONF_HOST, CONF_NAME
from homeassistant.core import callback
from homeassistant.helpers import selector

from .const import (
    CONF_FINGERPRINT,
    CONF_PANEL_DIMMING,
    CONF_PANEL_ZONE,
    DEFAULT_PANEL_ZONE,
    DIM_WHOLE,
    DIM_ZONE,
    DOMAIN,
    SUPPORTED_SKU,
    ZONES,
)
from .fixture import built_in_devices

MANUAL = "manual"
CONF_LIGHT = "light"


class SplitConfigFlow(ConfigFlow, domain=DOMAIN):
    """Add one ceiling light."""

    VERSION = 1

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Offer the H60A1 lights that are not split yet."""
        used = self._async_current_ids()
        found = {
            d.fingerprint: d
            for d in built_in_devices(self.hass)
            if d.sku == SUPPORTED_SKU and d.fingerprint not in used
        }
        if not found:
            return await self.async_step_manual()
        if user_input is not None:
            if user_input[CONF_LIGHT] == MANUAL:
                return await self.async_step_manual()
            if device := found.get(user_input[CONF_LIGHT]):
                await self.async_set_unique_id(device.fingerprint)
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title=user_input[CONF_NAME],
                    data={CONF_HOST: device.ip, CONF_FINGERPRINT: device.fingerprint},
                )
        options = [
            selector.SelectOptionDict(value=k, label=f"{d.sku} at {d.ip}")
            for k, d in found.items()
        ]
        options.append(selector.SelectOptionDict(value=MANUAL, label="Type an address"))
        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_LIGHT, default=next(iter(found))
                    ): selector.SelectSelector(
                        selector.SelectSelectorConfig(options=options)
                    ),
                    vol.Required(CONF_NAME, default="Ceiling light"): str,
                }
            ),
        )

    async def async_step_manual(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Add a light by its address."""
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                host = str(IPv4Address(user_input[CONF_HOST].strip()))
            except ValueError:
                errors[CONF_HOST] = "invalid_host"
            else:
                self._async_abort_entries_match({CONF_HOST: host})
                return self.async_create_entry(
                    title=user_input[CONF_NAME], data={CONF_HOST: host}
                )
        return self.async_show_form(
            step_id="manual",
            data_schema=self.add_suggested_values_to_schema(
                vol.Schema(
                    {
                        vol.Required(CONF_HOST): str,
                        vol.Required(CONF_NAME, default="Ceiling light"): str,
                    }
                ),
                user_input,
            ),
            errors=errors,
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> SplitOptionsFlow:
        """Return the options flow."""
        return SplitOptionsFlow()


class SplitOptionsFlow(OptionsFlowWithReload):
    """Adjust for firmware that numbers or dims its zones differently."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show the options."""
        if user_input is not None:
            user_input[CONF_PANEL_ZONE] = int(user_input[CONF_PANEL_ZONE])
            return self.async_create_entry(data=user_input)
        current = self.config_entry.options
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_PANEL_ZONE,
                        default=current.get(CONF_PANEL_ZONE, DEFAULT_PANEL_ZONE),
                    ): selector.NumberSelector(
                        selector.NumberSelectorConfig(
                            min=1, max=ZONES, step=1, mode="box"
                        )
                    ),
                    vol.Required(
                        CONF_PANEL_DIMMING,
                        default=current.get(CONF_PANEL_DIMMING, DIM_WHOLE),
                    ): selector.SelectSelector(
                        selector.SelectSelectorConfig(
                            options=[DIM_WHOLE, DIM_ZONE],
                            translation_key=CONF_PANEL_DIMMING,
                        )
                    ),
                }
            ),
        )
