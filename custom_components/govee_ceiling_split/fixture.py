"""What one ceiling light should show, and how it is sent there."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
import logging
import time

from homeassistant.const import STATE_OFF, STATE_ON
from homeassistant.core import CALLBACK_TYPE, Event, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import async_call_later, async_track_state_change_event
from homeassistant.util.color import color_temperature_to_rgb

from . import protocol
from .const import BUILT_IN_DOMAIN, DIM_WHOLE, ZONES

_LOGGER = logging.getLogger(__name__)

COMMAND_PORT = 4003
GAP = 0.15
# The built-in integration only polls, so its state lags behind our commands.
SETTLE = 20.0


@dataclass
class Part:
    """The wanted state of the ring or the panel."""

    on: bool = False
    level: int = 255
    rgb: protocol.RGB | None = None
    kelvin: int = 2700

    @property
    def preview(self) -> protocol.RGB:
        """The colour, or the nearest RGB to the chosen white."""
        if self.rgb is not None:
            return self.rgb
        r, g, b = color_temperature_to_rgb(self.kelvin)
        return (round(r), round(g), round(b))


def built_in_devices(hass: HomeAssistant) -> list:
    """Lights the built-in integration knows; empty if that ever changes shape."""
    try:
        return [
            device
            for entry in hass.config_entries.async_loaded_entries(BUILT_IN_DOMAIN)
            for device in entry.runtime_data.devices
        ]
    except (AttributeError, TypeError):
        return []


class Fixture:
    """One light. It never opens the port that Govee lights reply to."""

    def __init__(
        self,
        hass: HomeAssistant,
        host: str,
        fingerprint: str | None,
        panel_zone: int,
        dimming: str,
    ) -> None:
        self.hass = hass
        self.host = host
        self.fingerprint = fingerprint
        self.panel_zones = (panel_zone,)
        self.ring_zones = tuple(z for z in range(1, ZONES + 1) if z != panel_zone)
        self.dimming = dimming
        self.ring = Part()
        self.panel = Part()
        self._powered = False
        self._before_off = (False, True)
        self._last_sent = float("-inf")
        self._lock = asyncio.Lock()
        self._listeners: list[Callable[[], None]] = []
        self._unsub: list[CALLBACK_TYPE] = []
        self._pending: CALLBACK_TYPE | None = None

    # -- listeners -------------------------------------------------------

    @callback
    def listen(self, update: Callable[[], None]) -> CALLBACK_TYPE:
        """Call update when a part changes."""
        self._listeners.append(update)
        return lambda: self._listeners.remove(update)

    @callback
    def _notify(self) -> None:
        for update in list(self._listeners):
            update()

    # -- following the built-in light ------------------------------------

    @property
    def linked_entity(self) -> str | None:
        """The built-in integration's entity for this same light."""
        if not self.fingerprint:
            return None
        return er.async_get(self.hass).async_get_entity_id(
            "light", BUILT_IN_DOMAIN, self.fingerprint
        )

    @callback
    def start(self) -> None:
        """Follow on/off changes made elsewhere, such as in the Govee app."""
        self._powered = self.ring.on or self.panel.on
        if entity_id := self.linked_entity:
            self._unsub.append(
                async_track_state_change_event(self.hass, entity_id, self._linked)
            )

    @callback
    def stop(self) -> None:
        """Stop following."""
        while self._unsub:
            self._unsub.pop()()
        if self._pending:
            self._pending()
            self._pending = None

    @callback
    def _linked(self, _event: Event) -> None:
        wait = self._last_sent + SETTLE - time.monotonic()
        if wait <= 0:
            self._reconcile()
        elif self._pending is None:
            self._pending = async_call_later(self.hass, wait, self._reconcile)

    @callback
    def _reconcile(self, _now=None) -> None:
        self._pending = None
        entity_id = self.linked_entity
        state = self.hass.states.get(entity_id) if entity_id else None
        if state is None:
            return
        if state.state == STATE_OFF and self._powered:
            self._before_off = (self.ring.on, self.panel.on)
            self.ring.on = self.panel.on = self._powered = False
        elif state.state == STATE_ON and not self._powered:
            self.ring.on, self.panel.on = self._before_off
            self._powered = True
        else:
            return
        self._notify()

    # -- sending ---------------------------------------------------------

    def _address(self) -> str:
        """Follow the light when the router gives it a new address."""
        if self.fingerprint:
            for device in built_in_devices(self.hass):
                if getattr(device, "fingerprint", None) == self.fingerprint:
                    return getattr(device, "ip", None) or self.host
        return self.host

    async def _send(self, *messages: bytes) -> None:
        host = self._address()
        try:
            transport, _ = await self.hass.loop.create_datagram_endpoint(
                asyncio.DatagramProtocol, remote_addr=(host, COMMAND_PORT)
            )
        except OSError as err:
            raise HomeAssistantError(f"Could not reach the light at {host}: {err}") from err
        try:
            for item in messages:
                _LOGGER.debug("To %s: %s", host, item)
                transport.sendto(item)
                self._last_sent = time.monotonic()
                await asyncio.sleep(GAP)
        finally:
            transport.close()

    def picture(self) -> bytes:
        """Everything the light should show, in one packet."""
        ring, panel = self.ring, self.panel
        frames: list[bytes] = []

        # The ring ignores the light's own brightness, so its colour is scaled.
        shade = ring.level / 255 if ring.on else 0
        frames.append(
            protocol.zone_rgb(
                self.ring_zones, tuple(round(c * shade) for c in ring.preview)
            )
        )

        if not panel.on:
            frames.append(protocol.zone_rgb(self.panel_zones, (0, 0, 0)))
        elif panel.rgb is not None:
            frames.append(protocol.zone_rgb(self.panel_zones, panel.rgb))
        else:
            frames.append(
                protocol.zone_white(self.panel_zones, panel.kelvin, panel.preview)
            )

        percent = max(1, round(panel.level / 255 * 100)) if panel.on else 100
        if self.dimming == DIM_WHOLE:
            frames.append(protocol.whole_level(percent))
        else:
            frames.append(protocol.whole_level(100))
            frames.append(protocol.zone_level(self.panel_zones, percent))
        return protocol.zones_message(frames)

    async def apply(self) -> None:
        """Send the wanted state. Sent twice, because UDP can lose a packet."""
        async with self._lock:
            if not (self.ring.on or self.panel.on):
                self._powered = False
                await self._send(protocol.power(False), protocol.power(False))
                return
            picture = self.picture()
            if self._powered:
                await self._send(picture, picture)
            else:
                # Painting first avoids a flash of whatever was showing before.
                self._powered = True
                await self._send(picture, protocol.power(True), picture, picture)

    async def switch(self, part: Part, on: bool) -> None:
        """Turn one part on or off, leaving the other alone."""
        if not on and part.on:
            self._before_off = (self.ring.on, self.panel.on)
        part.on = on
        self._notify()
        await self.apply()

    async def test_zone(self, zone: int) -> None:
        """Light one zone red and the rest off, to find the panel's number."""
        async with self._lock:
            rest = [z for z in range(1, ZONES + 1) if z != zone]
            picture = protocol.zones_message(
                [
                    protocol.zone_rgb(rest, (0, 0, 0)),
                    protocol.zone_rgb([zone], (255, 0, 0)),
                    protocol.whole_level(100),
                ]
            )
            self._powered = True
            await self._send(protocol.power(True), picture, picture)
