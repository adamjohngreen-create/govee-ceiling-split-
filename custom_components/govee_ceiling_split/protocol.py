"""The few LAN messages this integration sends. Pure functions, no I/O.

Zone commands are Govee's 20-byte Bluetooth frames carried in a LAN "ptReal"
message: 19 bytes of payload plus an XOR checksum. The frame layout follows
the MIT-licensed teh-hippo/ha-govee-led-ble description of the H60A1.
"""

from __future__ import annotations

import base64
from collections.abc import Iterable
import json

type RGB = tuple[int, int, int]


def message(cmd: str, data: dict) -> bytes:
    """Encode one LAN message."""
    return json.dumps({"msg": {"cmd": cmd, "data": data}}).encode()


def power(on: bool) -> bytes:
    """Switch the whole fixture."""
    return message("turn", {"value": int(on)})


def zones_message(frames: Iterable[bytes]) -> bytes:
    """Wrap one or more frames so that they travel in a single packet."""
    return message(
        "ptReal", {"command": [base64.b64encode(f).decode() for f in frames]}
    )


def _frame(*body: int) -> bytes:
    data = bytes(body).ljust(19, b"\0")
    checksum = 0
    for byte in data:
        checksum ^= byte
    return data + bytes([checksum])


def _mask(zones: Iterable[int]) -> bytes:
    """Bit 0 is zone 1."""
    return sum(1 << (zone - 1) for zone in set(zones)).to_bytes(2, "little")


def zone_rgb(zones: Iterable[int], rgb: RGB) -> bytes:
    """Show a colour on some zones; black switches them off."""
    return _frame(0x33, 0x05, 0x15, 0x01, *rgb, 0, 0, 0, 0, 0, *_mask(zones))


def zone_white(zones: Iterable[int], kelvin: int, preview: RGB) -> bytes:
    """Show true white at a colour temperature on some zones."""
    return _frame(
        0x33, 0x05, 0x15, 0x01, 255, 255, 255,
        *kelvin.to_bytes(2, "big"), *preview, *_mask(zones),
    )  # fmt: skip


def zone_level(zones: Iterable[int], percent: int) -> bytes:
    """Set the relative brightness of some zones."""
    return _frame(0x33, 0x05, 0x15, 0x02, percent, *_mask(zones))


def whole_level(percent: int) -> bytes:
    """Set the brightness of the whole light (on the H60A1, of its panel)."""
    return _frame(0x33, 0x04, percent)
