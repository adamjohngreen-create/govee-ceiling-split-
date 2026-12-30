"""Setup: pick a light Home Assistant already found, and enter the API key once."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlowWithReload,
)
from homeassistant.const import CONF_API_KEY, CONF_HOST, CONF_NAME
from homeassistant.core import callback
from homeassistant.helpers import selector
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .cloud import CloudAuthError, CloudError, ceiling_lights
from .const import (
    CONF_CLOUD_DEVICE,
    CONF_CURVE,
    CONF_FINGERPRINT,
    CONF_RING_DIMS,
    CONF_SEGMENTS,
    CONF_STEP,
    DEFAULT_CURVE,
    DEFAULT_STEP,
    DOMAIN,
    SUPPORTED_SKU,
)
from .fixture import built_in_devices

CONF_LIGHT = "light"

KEY_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_API_KEY): selector.TextSelector(
            selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)
        )
    }
)


def _plain(identifier: str) -> str:
    return identifier.replace(":", "").upper()


class SplitConfigFlow(ConfigFlow, domain=DOMAIN):
    """Add one ceiling light."""

    VERSION = 1

    def __init__(self) -> None:
        self._title = ""
        self._data: dict[str, Any] = {}

    async def _check_key(self, key: str, fingerprint: str) -> tuple[dict, str | None]:
        """Return the cloud details of this light, or an error."""
        try:
            lights = await ceiling_lights(async_get_clientsession(self.hass), key)
        except CloudAuthError:
            return {}, "invalid_auth"
        except CloudError:
            return {}, "cannot_connect"
        for device, segments in lights.items():
            if _plain(device) == _plain(fingerprint):
                return {
                    CONF_API_KEY: key,
                    CONF_CLOUD_DEVICE: device,
                    CONF_SEGMENTS: segments,
                }, None
        return {}, "not_in_account"

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Offer the supported lights that are not split yet."""
        used = self._async_current_ids()
        found = {
            d.fingerprint: d
            for d in built_in_devices(self.hass)
            if d.sku == SUPPORTED_SKU and d.fingerprint not in used
        }
        if not found:
            return self.async_abort(reason="no_lights")
        if user_input is not None and user_input[CONF_LIGHT] in found:
            device = found[user_input[CONF_LIGHT]]
            await self.async_set_unique_id(device.fingerprint)
            self._abort_if_unique_id_configured()
            self._title = user_input[CONF_NAME]
            self._data = {CONF_HOST: device.ip, CONF_FINGERPRINT: device.fingerprint}
            for entry in self._async_current_entries():
                if key := entry.data.get(CONF_API_KEY):
                    return await self.async_step_key({CONF_API_KEY: key})
            return await self.async_step_key()
        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_LIGHT, default=next(iter(found))
                    ): selector.SelectSelector(
                        selector.SelectSelectorConfig(
                            options=[
                                selector.SelectOptionDict(
                                    value=k, label=f"{d.sku} at {d.ip}"
                                )
                                for k, d in found.items()
                            ]
                        )
                    ),
                    vol.Required(CONF_NAME, default="Ceiling light"): str,
                }
            ),
        )

    async def async_step_key(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the API key."""
        errors = {}
        if user_input is not None:
            cloud, error = await self._check_key(
                user_input[CONF_API_KEY].strip(), self._data[CONF_FINGERPRINT]
            )
            if error is None:
                return self.async_create_entry(
                    title=self._title, data=self._data | cloud
                )
            errors["base"] = error
        return self.async_show_form(
            step_id="key", data_schema=KEY_SCHEMA, errors=errors
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Ask for a missing or refused key."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Check and save the key."""
        errors = {}
        if user_input is not None:
            entry = self._get_reauth_entry()
            cloud, error = await self._check_key(
                user_input[CONF_API_KEY].strip(), entry.data[CONF_FINGERPRINT]
            )
            if error is None:
                return self.async_update_reload_and_abort(entry, data_updates=cloud)
            errors["base"] = error
        return self.async_show_form(
            step_id="reauth_confirm", data_schema=KEY_SCHEMA, errors=errors
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> SplitOptionsFlow:
        """Return the options flow."""
        return SplitOptionsFlow()


class SplitOptionsFlow(OptionsFlowWithReload):
    """Fine-tune the fades."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show the options."""
        if user_input is not None:
            return self.async_create_entry(data=user_input)
        current = self.config_entry.options

        def number(low: float, high: float, step: float) -> selector.NumberSelector:
            return selector.NumberSelector(
                selector.NumberSelectorConfig(min=low, max=high, step=step, mode="box")
            )

        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_CURVE, default=current.get(CONF_CURVE, DEFAULT_CURVE)
                    ): number(1, 3, 0.1),
                    vol.Required(
                        CONF_STEP, default=current.get(CONF_STEP, DEFAULT_STEP)
                    ): number(20, 500, 5),
                    vol.Required(
                        CONF_RING_DIMS, default=current.get(CONF_RING_DIMS, True)
                    ): bool,
                }
            ),
        )
