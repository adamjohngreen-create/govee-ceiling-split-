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
from collections.abc import Callable
from dataclasses import dataclass
import json
import logging
import time

from homeassistant.const import STATE_OFF, STATE_ON
from homeassistant.core import CALLBACK_TYPE, Event, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import async_call_later, async_track_state_change_event
from homeassistant.util.color import color_temperature_to_rgb

from .cloud import CloudAuthError, CloudError, CloudRateLimited, CloudRing
from .const import BUILT_IN_DOMAIN

_LOGGER = logging.getLogger(__name__)

type RGB = tuple[int, int, int]

BLACK: RGB = (0, 0, 0)
COMMAND_PORT = 4003
GAP = 0.15
# Gathers quick changes, such as a dragged slider, into one cloud command.
GATHER = 0.4
RATE_LIMIT_WAIT = 20.0
FADE_STEP = 0.06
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
        self.ring = Part()
        self.panel = Part()
        self._powered = False
        self._percent = 100  # the main light's last sent brightness
        self._fade_task: asyncio.Task[None] | None = None
        self._before_off = (False, True)
        self._ring_shown: RGB | None = None  # None: not known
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
        """Slide the brightness, evenly to the eye rather than to a meter."""
        first, last = self._percent**0.5, target**0.5
        begin = time.monotonic()
        while (done := (time.monotonic() - begin) / seconds) < 1:
            value = max(1, round((first + (last - first) * done) ** 2))
            if value != self._percent:
                self._percent = value
                await self.send_lan(
                    lan_message("brightness", {"value": value}), gap=0
                )
            await asyncio.sleep(FADE_STEP)
        self._percent = target
        await self.send_lan(*[lan_message("brightness", {"value": target})] * 2)

    @callback
    def _start_fade(self, target: int, seconds: float) -> None:
        self._fade_task = self.hass.async_create_background_task(
            self._fade(target, seconds), "govee_ceiling_split fade"
        )

    async def send_lan(self, *messages: bytes, gap: float | None = None) -> None:
        """Send messages to the light, spaced so that it keeps up."""
        host = self._address()
        async with self._lan_lock:
            try:
                transport, _ = await self.hass.loop.create_datagram_endpoint(
                    asyncio.DatagramProtocol, remote_addr=(host, COMMAND_PORT)
                )
            except OSError as err:
                raise HomeAssistantError(
                    f"Could not reach the light at {host}: {err}"
                ) from err
            try:
                for item in messages:
                    _LOGGER.debug("To %s: %s", host, item)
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

    async def sync_ring(self) -> None:
        """Bring the ring to its wanted colour, if it may differ."""
        async with self._ring_lock:
            await asyncio.sleep(GATHER)
            for attempt in range(1, ATTEMPTS + 1):
                wanted = self.ring_colour()
                if not self._powered or self._white or wanted == self._ring_shown:
                    return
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
                    self._ring_shown = wanted
                    self._last_sent = time.monotonic()
                    if self._white:
                        # White was asked for while this command was under way.
                        self._ring_shown = BLACK
                        await self.send_lan(self._panel_colour())
                    return

    async def _sync_ring_or_raise(self) -> None:
        try:
            await self.sync_ring()
        except CloudError as err:
            if isinstance(err, CloudAuthError):
                self._key_refused()
            raise HomeAssistantError(f"The ring did not change: {err}") from err

    async def _sync_ring_quietly(self) -> None:
        try:
            await self._sync_ring_or_raise()
        except HomeAssistantError as err:
            _LOGGER.warning("%s", err)

    # -- changes ---------------------------------------------------------

    async def set_panel(
        self, on: bool, recolour: bool = True, fade: float = 0
    ) -> None:
        """Send the main light. White replaces the ring; a colour joins it."""
        await self._end_fade()
        was_on = self.panel.on
        if self.panel.on and not on:
            self._before_off = (self.ring.on, True)
        self.panel.on = on
        if self._white:
            self.ring.on = False
        self._notify()
        if not on and not self.ring.on:
            if was_on and fade:
                await self._fade(1, fade)
            await self._all_off()
            return
        messages = []
        if on and fade and not was_on:
            # Dim first, or the light would flash at its old brightness.
            self._percent = 1
            messages.append(lan_message("brightness", {"value": 1}))
        if recolour or not on:
            messages.append(self._panel_colour())
        if on and not fade:
            self._percent = percent(self.panel.level)
            messages.append(brightness(self.panel.level))
        if not self._powered:
            messages.append(power(True))
            self._powered = True
        # Repeated, because the local network can lose a message.
        await self.send_lan(*messages, *messages)
        if on and fade:
            self._start_fade(percent(self.panel.level), fade)
        if self._white:
            self._ring_shown = BLACK
        elif recolour or not on:
            if self.ring.on:
                self._ring_shown = None
            self.hass.async_create_background_task(
                self._sync_ring_quietly(), "govee_ceiling_split ring"
            )

    async def set_ring(self, on: bool) -> None:
        """Send the ring. It replaces a white main light."""
        if not on or self._white:
            await self._end_fade()
        if self.ring.on and not on:
            self._before_off = (True, self.panel.on)
        clear = on and (self._white or not self._powered)
        if on and self._white:
            self.panel.on = False
        self.ring.on = on
        self._notify()
        if not on and not self.panel.on:
            await self._all_off()
            return
        if clear:
            # Black first, so the main light does not show through.
            self._ring_shown = None
            self._percent = 100
            messages = [self._panel_colour(), brightness(255)]
            if not self._powered:
                messages.append(power(True))
                self._powered = True
            await self.send_lan(*messages, *messages)
        await self._sync_ring_or_raise()

    async def _all_off(self) -> None:
        self._powered = False
        await self.send_lan(power(False), power(False))
