"""What one ceiling light should show, and how it is sent there.

The main light is set over the local network, which only knows the light as a
whole. This model ignores ring commands sent that way, so those go through
Govee's cloud.

True white and the ring cannot be on together: white switches the ring off, and
any ring command takes the main light out of white. So each one replaces the
other here. Only a coloured main light, which is dim, can join the ring.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Coroutine
from dataclasses import dataclass
import json
import logging
import time
from typing import Any

from homeassistant.const import STATE_OFF, STATE_ON
from homeassistant.core import CALLBACK_TYPE, Event, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import async_call_later, async_track_state_change_event
from homeassistant.util.color import color_temperature_to_rgb

from .cloud import CloudAuthError, CloudError, CloudRateLimited, CloudRing
from .const import BUILT_IN_DOMAIN, DEFAULT_CURVE, DEFAULT_STEP

_LOGGER = logging.getLogger(__name__)

type RGB = tuple[int, int, int]

BLACK: RGB = (0, 0, 0)
COMMAND_PORT = 4003
GAP = 0.15
# Gathers quick changes, such as a dragged slider, into one cloud command.
GATHER = 0.4
RATE_LIMIT_WAIT = 20.0
ATTEMPTS = 3
# The built-in integration only polls, so its state lags behind our commands.
SETTLE = 20.0


@dataclass
class Part:
    """The wanted state of the ring or the main light."""

    on: bool = False
    level: int = 255
    rgb: RGB | None = None
    kelvin: int = 2700


def lan_message(cmd: str, data: dict) -> bytes:
    """Encode one local network message."""
    return json.dumps({"msg": {"cmd": cmd, "data": data}}).encode()


def power(on: bool) -> bytes:
    """Switch the whole light."""
    return lan_message("turn", {"value": int(on)})


def colour(rgb: RGB, kelvin: int = 0) -> bytes:
    """Set a colour, or true white when kelvin is given."""
    r, g, b = rgb
    return lan_message(
        "colorwc", {"color": {"r": r, "g": g, "b": b}, "colorTemInKelvin": kelvin}
    )


def brightness(level: int) -> bytes:
    """Set the brightness from Home Assistant's 0-255 scale."""
    return lan_message("brightness", {"value": percent(level)})


def percent(level: int) -> int:
    """Turn Home Assistant's 0-255 scale into the light's 1-100."""
    return max(1, round(level / 255 * 100))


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
        fingerprint: str,
        cloud: CloudRing,
        key_refused: Callable[[], None],
    ) -> None:
        self.hass = hass
        self.host = host
        self.fingerprint = fingerprint
        self.cloud = cloud
        self._key_refused = key_refused
        self.curve = DEFAULT_CURVE
        self.step = DEFAULT_STEP / 1000
        self.ring_dims = True  # whether the light's brightness also dims the ring
        self.ring = Part()
        self.panel = Part()
        self._powered = False
        self._percent = 100  # the main light's last sent brightness
        self._fade_task: asyncio.Task[None] | None = None
        self._before_off = (False, True)
        self._ring_shown: RGB | None = None  # None: not known
        self._wipes = 0  # counts commands that disturb the ring
        self._ring_full = False
        self._last_sent = float("-inf")
        self._lan_lock = asyncio.Lock()
        self._ring_lock = asyncio.Lock()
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
        """Stop following, and end a fade."""
        if self._fade_task:
            self._fade_task.cancel()
            self._fade_task = None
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

    # -- local network ---------------------------------------------------

    def _address(self) -> str:
        """Follow the light when the router gives it a new address."""
        for device in built_in_devices(self.hass):
            if getattr(device, "fingerprint", None) == self.fingerprint:
                return getattr(device, "ip", None) or self.host
        return self.host

    async def _end_fade(self) -> None:
        """Make room for a newer command."""
        if task := self._fade_task:
            self._fade_task = None
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def _fade(self, target: int, seconds: float) -> None:
        """Slide the brightness from where it is now."""
        if self._percent != target:
            first, last = (v ** (1 / self.curve) for v in (self._percent, target))
            async with self._lan_lock:
                transport = await self._open()
                try:
                    begin = time.monotonic()
                    while (done := (time.monotonic() - begin) / seconds) < 1:
                        value = round((first + (last - first) * done) ** self.curve)
                        if value != self._percent:
                            self._percent = max(1, value)
                            transport.sendto(
                                lan_message("brightness", {"value": self._percent})
                            )
                            self._last_sent = time.monotonic()
                        await asyncio.sleep(self.step)
                finally:
                    transport.close()
        await self._set_percent(target)

    async def _set_percent(self, value: int) -> None:
        self._percent = value
        await self.send_lan(*[lan_message("brightness", {"value": value})] * 2, gap=0.05)

    @callback
    def _in_background(self, change: Coroutine[Any, Any, None]) -> None:
        """Run a slow change that a newer command can cut short."""

        async def run() -> None:
            try:
                await change
            except HomeAssistantError as err:
                _LOGGER.warning("%s", err)

        self._fade_task = self.hass.async_create_background_task(
            run(), "govee_ceiling_split fade"
        )

    async def _open(self) -> asyncio.DatagramTransport:
        host = self._address()
        try:
            transport, _ = await self.hass.loop.create_datagram_endpoint(
                asyncio.DatagramProtocol, remote_addr=(host, COMMAND_PORT)
            )
        except OSError as err:
            raise HomeAssistantError(
                f"Could not reach the light at {host}: {err}"
            ) from err
        return transport

    async def send_lan(self, *messages: bytes, gap: float | None = None) -> None:
        """Send messages to the light, spaced so that it keeps up."""
        async with self._lan_lock:
            transport = await self._open()
            try:
                for item in messages:
                    _LOGGER.debug("To %s: %s", self.host, item)
                    transport.sendto(item)
                    self._last_sent = time.monotonic()
                    await asyncio.sleep(GAP if gap is None else gap)
            finally:
                transport.close()

    def _panel_colour(self) -> bytes:
        panel = self.panel
        if not panel.on:
            return colour(BLACK)
        if panel.rgb is not None:
            return colour(panel.rgb)
        return colour(BLACK, panel.kelvin)

    @property
    def _white(self) -> bool:
        return self.panel.on and self.panel.rgb is None

    # -- cloud -----------------------------------------------------------

    def ring_colour(self) -> RGB:
        """The ring's colour with its brightness mixed in."""
        ring = self.ring
        if not ring.on:
            return BLACK
        rgb = ring.rgb or color_temperature_to_rgb(ring.kelvin)
        r, g, b = (round(c * ring.level / 255) for c in rgb)
        return (r, g, b)

    async def sync_ring(self, gather: float | None = None) -> None:
        """Bring the ring to its wanted colour, if it may differ."""
        async with self._ring_lock:
            await asyncio.sleep(GATHER if gather is None else gather)
            for attempt in range(1, ATTEMPTS + 1):
                wanted = self.ring_colour()
                if not self._powered or self._white or wanted == self._ring_shown:
                    return
                wipes = self._wipes
                try:
                    if wanted != BLACK and not self._ring_full:
                        await self.cloud.full_brightness()
                        self._ring_full = True
                    await self.cloud.colour(wanted)
                except CloudRateLimited:
                    if attempt == ATTEMPTS:
                        raise
                    await asyncio.sleep(RATE_LIMIT_WAIT)
                else:
                    # If the ring was disturbed meanwhile, which came last is a guess.
                    self._ring_shown = wanted if wipes == self._wipes else None
                    self._last_sent = time.monotonic()
                    if self._white:
                        # White was asked for while this command was under way.
                        self._ring_shown = BLACK
                        await self.send_lan(self._panel_colour())
                    return

    async def _sync_ring_or_raise(self, gather: float | None = None) -> None:
        try:
            await self.sync_ring(gather)
        except CloudError as err:
            if isinstance(err, CloudAuthError):
                self._key_refused()
            raise HomeAssistantError(f"The ring did not change: {err}") from err

    async def _sync_ring_quietly(self, gather: float | None = None) -> None:
        try:
            await self._sync_ring_or_raise(gather)
        except HomeAssistantError as err:
            _LOGGER.warning("%s", err)

    # -- changes ---------------------------------------------------------

    async def set_panel(
        self, on: bool, recolour: bool = True, fade: float = 0
    ) -> None:
        """Send the main light. White replaces the ring; a colour joins it."""
        await self._end_fade()
        was_on, ring_was_on = self.panel.on, self.ring.on
        if was_on and not on:
            self._before_off = (ring_was_on, True)
        self.panel.on = on
        if self._white:
            self.ring.on = False
        self._notify()
        if not on and not self.ring.on:
            if was_on and fade:
                self._in_background(self._fade_out(fade))
            else:
                await self._all_off()
            return
        if on and fade:
            if was_on and not recolour:
                self._in_background(self._fade(percent(self.panel.level), fade))
                return
            if not was_on and self._white:
                self._in_background(self._fade_to_white(fade, ring_was_on))
                return
        if fade and self.ring.on and self._powered:
            self._in_background(self._fade_through(fade))
            return
        messages = []
        if recolour or not on:
            messages.append(self._panel_colour())
        if on:
            self._percent = percent(self.panel.level)
            messages.append(brightness(self.panel.level))
        if not self._powered:
            messages.append(power(True))
            self._powered = True
        # Repeated, because the local network can lose a message.
        await self.send_lan(*messages, *messages)
        if self._white:
            self._wipes += 1
            self._ring_shown = BLACK
        elif recolour or not on:
            self._wipes += 1
            if self.ring.on:
                self._ring_shown = None
            self.hass.async_create_background_task(
                self._sync_ring_quietly(), "govee_ceiling_split ring"
            )

    async def set_ring(self, on: bool, fade: float = 0) -> None:
        """Send the ring. It replaces a white main light."""
        if not on or self._white:
            await self._end_fade()
        if self.ring.on and not on:
            self._before_off = (True, self.panel.on)
        was_white = self._white
        clear = on and (was_white or not self._powered)
        if on and was_white:
            self.panel.on = False
        self.ring.on = on
        self._notify()
        if not on and not self.panel.on:
            if fade and self.ring_dims:
                self._in_background(self._fade_out(fade))
            else:
                await self._all_off()
            return
        if clear and fade:
            self._in_background(self._fade_to_ring(fade, was_white))
            return
        if clear:
            await self._make_way(100)
        await self._sync_ring_or_raise()

    async def _make_way(self, value: int) -> None:
        """Set the main light at this brightness, ready for the ring to be put back."""
        self._wipes += 1
        self._ring_shown = None
        self._percent = value
        messages = [self._panel_colour(), lan_message("brightness", {"value": value})]
        if not self._powered:
            messages.append(power(True))
            self._powered = True
        await self.send_lan(*messages, *messages, gap=0.08)

    async def _fade_to_ring(self, seconds: float, was_white: bool) -> None:
        if was_white and self._powered:
            await self._fade(1, seconds / 2)
        await self._make_way(1 if self.ring_dims else 100)
        # Shielded: once on its way, a cloud command cannot be called back, and
        # sync_ring repairs the white if that was asked for in the meantime.
        await asyncio.shield(
            self.hass.async_create_background_task(
                self._sync_ring_quietly(0), "govee_ceiling_split ring"
            )
        )
        if self.ring_dims:
            await self._fade(100, seconds / 2)

    async def _fade_through(self, seconds: float) -> None:
        """Change the main light under a lit ring.

        That blanks the ring until the cloud puts it back, so do it while dim.
        """
        await self._fade(1, seconds / 3)
        await self._make_way(1)
        await asyncio.shield(
            self.hass.async_create_background_task(
                self._sync_ring_quietly(0), "govee_ceiling_split ring"
            )
        )
        target = percent(self.panel.level) if self.panel.on else 100
        await self._fade(target, seconds * 2 / 3)

    async def _fade_to_white(self, seconds: float, from_ring: bool) -> None:
        if from_ring and self.ring_dims and self._powered:
            await self._fade(1, seconds / 4)
            seconds *= 0.75
        self._percent = 1
        dim = lan_message("brightness", {"value": 1})
        messages = [dim, self._panel_colour(), self._panel_colour(), dim]
        if not self._powered:
            messages.append(power(True))
            self._powered = True
        await self.send_lan(*messages, gap=0.05)
        self._wipes += 1
        self._ring_shown = BLACK
        await self._fade(percent(self.panel.level), seconds)

    async def _fade_out(self, seconds: float) -> None:
        await self._fade(1, seconds)
        await self._all_off()

    async def _all_off(self) -> None:
        self._powered = False
        await self.send_lan(power(False), power(False))
