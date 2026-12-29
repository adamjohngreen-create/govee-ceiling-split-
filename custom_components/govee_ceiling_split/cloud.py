"""The two calls to Govee's official cloud API that the ring needs."""

from __future__ import annotations

from typing import Any
import uuid

from aiohttp import ClientError, ClientSession, ClientTimeout

from .const import SUPPORTED_SKU

BASE = "https://openapi.api.govee.com/router/api/v1"
SEGMENT_TYPE = "devices.capabilities.segment_color_setting"
DEFAULT_SEGMENTS = list(range(13))


class CloudError(Exception):
    """Govee could not be reached or refused the request."""


class CloudAuthError(CloudError):
    """The API key was refused."""


class CloudRateLimited(CloudError):
    """Too many commands in a short time."""


async def _request(
    session: ClientSession, key: str, method: str, path: str, body: dict | None = None
) -> dict[str, Any]:
    try:
        async with session.request(
            method,
            BASE + path,
            headers={"Govee-API-Key": key},
            json=body,
            timeout=ClientTimeout(total=15),
            allow_redirects=False,
        ) as response:
            status = response.status
            data = await response.json(content_type=None) if status == 200 else {}
    except (ClientError, TimeoutError, ValueError) as err:
        # The type only: some error texts repeat request details.
        raise CloudError(f"No usable answer from Govee ({type(err).__name__})") from None
    code = data.get("code", 200) if isinstance(data, dict) else 0
    if 401 in (status, code) or 403 in (status, code):
        raise CloudAuthError("Govee refused the API key")
    if 429 in (status, code):
        raise CloudRateLimited("Govee is limiting commands to this light")
    if status != 200 or code != 200:
        raise CloudError(f"Govee answered with an error ({status}/{code})")
    return data


async def ceiling_lights(session: ClientSession, key: str) -> dict[str, list[int]]:
    """Return the account's supported lights and the segments of each ring."""
    data = await _request(session, key, "GET", "/user/devices")
    return {
        str(device.get("device")): _segments(device)
        for device in data.get("data") or []
        if device.get("sku") == SUPPORTED_SKU
    }


def _segments(device: dict[str, Any]) -> list[int]:
    for capability in device.get("capabilities") or []:
        if capability.get("instance") != "segmentedColorRgb":
            continue
        for field in (capability.get("parameters") or {}).get("fields") or []:
            limits = field.get("elementRange") or {}
            if field.get("fieldName") == "segment" and "max" in limits:
                return list(range(int(limits.get("min", 0)), int(limits["max"]) + 1))
    return DEFAULT_SEGMENTS


class CloudRing:
    """Sends commands for one light's ring."""

    def __init__(
        self, session: ClientSession, key: str, device: str, segments: list[int]
    ) -> None:
        self._session = session
        self._key = key
        self._device = device
        self._segments = segments

    async def command(self, kind: str, instance: str, value: Any) -> None:
        """Send one command to this light."""
        await _request(
            self._session,
            self._key,
            "POST",
            "/device/control",
            {
                "requestId": str(uuid.uuid4()),
                "payload": {
                    "sku": SUPPORTED_SKU,
                    "device": self._device,
                    "capability": {"type": kind, "instance": instance, "value": value},
                },
            },
        )

    async def colour(self, rgb: tuple[int, int, int]) -> None:
        """Show one colour on the whole ring; black switches it off."""
        r, g, b = rgb
        await self.command(
            SEGMENT_TYPE,
            "segmentedColorRgb",
            {"segment": self._segments, "rgb": r << 16 | g << 8 | b},
        )

    async def full_brightness(self) -> None:
        """Undo any dimming of the ring that was set in the Govee app."""
        await self.command(
            SEGMENT_TYPE,
            "segmentedBrightness",
            {"segment": self._segments, "brightness": 100},
        )
