import asyncio, base64, json
from types import SimpleNamespace
from unittest.mock import patch
import pytest
from govee_local_api.message import SegmentColorMessages
from homeassistant.core import State
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry, mock_restore_cache
from custom_components.govee_ceiling_split import fixture as fx, protocol as p
from custom_components.govee_ceiling_split.const import DOMAIN

RING, PANEL = "light.kitchen_ring", "light.kitchen_main_light"


@pytest.fixture(autouse=True)
def _custom(enable_custom_integrations):
    with patch.object(fx, "GAP", 0):
        yield


@pytest.fixture
def sent():
    out = []

    async def send(self, *messages):
        out.extend(json.loads(m)["msg"] for m in messages)
        self._last_sent = fx.time.monotonic()

    with patch.object(fx.Fixture, "_send", send):
        yield out


async def setup(hass, options=None, **data):
    entry = MockConfigEntry(domain=DOMAIN, title="Kitchen", data={"host": "127.0.0.1", **data}, options=options or {})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def call(hass, svc, entity, **data):
    await hass.services.async_call("light", svc, {"entity_id": entity, **data}, blocking=True)


def frames(msg):
    return [base64.b64decode(c) for c in msg["data"]["command"]]


def lamp(msgs):
    """A pretend H60A1: returns power, master level and each zone's (rgb, kelvin)."""
    zones, power, level = {}, None, None
    for m in msgs:
        if m["cmd"] == "turn":
            power = m["data"]["value"]
            continue
        for f in frames(m):
            assert len(f) == 20
            x = 0
            for b in f:
                x ^= b
            assert x == 0
            if f[1] == 4:
                level = f[2]
            elif f[3] == 1:
                for z in range(14):
                    if int.from_bytes(f[12:19], "little") >> z & 1:
                        zones[z + 1] = (tuple(f[4:7]), int.from_bytes(f[7:9], "big"))
    return power, level, zones


def test_frames_match_independent_sources():
    # the H60A1 vector published in ha-govee-led-ble's tests
    assert p.zone_white(range(1, 15), 3000, (255, 185, 105))[:19] == bytes.fromhex("33051501ffffff0bb8ffb969ff3f").ljust(19, b"\0")
    assert p.zone_level((1, 2, 14), 40)[:7] == bytes.fromhex("33051502280320")
    # the library behind the built-in integration
    lib = json.loads(bytes(SegmentColorMessages(b"\xff\x1f", (1, 2, 3))))["msg"]["data"]["command"][0]
    assert base64.b64decode(lib) == p.zone_rgb(range(1, 14), (1, 2, 3))


async def test_nothing_is_sent_at_startup(hass, sent):
    await setup(hass)
    assert sent == []
    assert hass.states.get(RING).state == "off"


async def test_parts_are_independent(hass, sent):
    await setup(hass)
    await call(hass, "turn_on", PANEL, brightness_pct=100, color_temp_kelvin=2700)
    power, level, zones = lamp(sent)
    assert (power, level) == (1, 100)
    assert zones[14] == ((255, 255, 255), 2700)
    assert all(zones[z] == ((0, 0, 0), 0) for z in range(1, 14))
    sent.clear()
    await call(hass, "turn_on", RING, rgb_color=[0, 0, 255], brightness_pct=100)
    power, level, zones = lamp(sent)
    assert power is None  # already on: no power command, so no flicker
    assert zones[14] == ((255, 255, 255), 2700) and zones[1] == ((0, 0, 255), 0)
    sent.clear()
    await call(hass, "turn_off", PANEL)
    power, _, zones = lamp(sent)
    assert power is None and zones[14] == ((0, 0, 0), 0) and zones[13] == ((0, 0, 255), 0)
    assert hass.states.get(RING).state == "on" and hass.states.get(PANEL).state == "off"
    sent.clear()
    await call(hass, "turn_off", RING)
    assert lamp(sent)[0] == 0


async def test_dimming(hass, sent):
    await setup(hass)
    await call(hass, "turn_on", RING, rgb_color=[200, 0, 0], brightness=128)
    await call(hass, "turn_on", PANEL, brightness_pct=30)
    _, level, zones = lamp(sent)
    assert level == 30 and zones[1][0] == (100, 0, 0)


async def test_zone_options(hass, sent):
    await setup(hass, {"panel_zone": 1, "panel_dimming": "zone"})
    await call(hass, "turn_on", PANEL, brightness_pct=30)
    _, level, zones = lamp(sent)
    assert level == 100 and zones[1][1] == 2700 and zones[14][0] == (0, 0, 0)
    assert any(f[3] == 2 and f[4] == 30 and f[5] == 1 for m in sent if m["cmd"] == "ptReal" for f in frames(m))


async def test_restores(hass, sent):
    mock_restore_cache(hass, [State(RING, "on", {"brightness": 77, "color_mode": "rgb", "rgb_color": [1, 2, 3]})])
    await setup(hass)
    s = hass.states.get(RING)
    assert s.state == "on" and s.attributes["brightness"] == 77 and s.attributes["rgb_color"] == (1, 2, 3)
    assert sent == []


async def test_test_zone(hass, sent):
    await setup(hass)
    await hass.services.async_call(DOMAIN, "test_zone", {"entity_id": PANEL, "zone": 14}, blocking=True)
    _, _, zones = lamp(sent)
    assert zones[14][0] == (255, 0, 0) and zones[3][0] == (0, 0, 0)


async def test_follows_builtin(hass, sent):
    er.async_get(hass).async_get_or_create("light", "govee_light_local", "AA:BB", suggested_object_id="h60a1")
    hass.states.async_set("light.h60a1", "off")
    entry = await setup(hass, fingerprint="AA:BB")
    await call(hass, "turn_on", RING)
    await call(hass, "turn_on", PANEL)
    hass.states.async_set("light.h60a1", "on")
    await hass.async_block_till_done()
    entry.runtime_data._last_sent = float("-inf")
    entry.runtime_data.stop(); entry.runtime_data.start()
    sent.clear()
    hass.states.async_set("light.h60a1", "off")
    await hass.async_block_till_done()
    assert hass.states.get(RING).state == hass.states.get(PANEL).state == "off"
    hass.states.async_set("light.h60a1", "on")
    await hass.async_block_till_done()
    assert hass.states.get(RING).state == hass.states.get(PANEL).state == "on"
    hass.states.async_set("light.h60a1", "unavailable")
    await hass.async_block_till_done()
    assert hass.states.get(RING).state == "on" and sent == []


async def test_config_flow_picks_found_light(hass, sent):
    dev = SimpleNamespace(sku="H60A1", ip="192.168.1.9", fingerprint="AA:BB")
    other = SimpleNamespace(sku="H7076", ip="192.168.1.8", fingerprint="CC")
    built = MockConfigEntry(domain="govee_light_local")
    built.runtime_data = SimpleNamespace(devices=[dev, other])
    with patch.object(hass.config_entries, "async_loaded_entries", return_value=[built]):
        r = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
        assert r["step_id"] == "user"
        r = await hass.config_entries.flow.async_configure(r["flow_id"], {"light": "AA:BB", "name": "Kitchen"})
        assert r["type"] == "create_entry" and r["data"] == {"host": "192.168.1.9", "fingerprint": "AA:BB"}
        await hass.async_block_till_done()
        dev.ip = "192.168.1.50"
        assert r["result"].runtime_data._address() == "192.168.1.50"


async def test_manual_and_options_flow(hass, sent):
    r = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    assert r["step_id"] == "manual"
    r = await hass.config_entries.flow.async_configure(r["flow_id"], {"host": "nope", "name": "Kitchen"})
    assert r["errors"] == {"host": "invalid_host"}
    r = await hass.config_entries.flow.async_configure(r["flow_id"], {"host": "10.0.0.2", "name": "Kitchen"})
    entry = r["result"]
    await hass.async_block_till_done()
    o = await hass.config_entries.options.async_init(entry.entry_id)
    o = await hass.config_entries.options.async_configure(o["flow_id"], {"panel_zone": 3, "panel_dimming": "zone"})
    await hass.async_block_till_done()
    assert entry.runtime_data.panel_zones == (3,)
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_real_udp(hass, socket_enabled):
    got = []

    class Lamp(asyncio.DatagramProtocol):
        def datagram_received(self, data, addr):
            got.append(json.loads(data)["msg"])

    t, _ = await hass.loop.create_datagram_endpoint(Lamp, local_addr=("127.0.0.1", 0))
    with patch.object(fx, "COMMAND_PORT", t.get_extra_info("sockname")[1]):
        await setup(hass)
        await call(hass, "turn_on", PANEL)
        await asyncio.sleep(0.05)
    t.close()
    assert [m["cmd"] for m in got] == ["ptReal", "turn", "ptReal", "ptReal"]
    assert lamp(got)[2][14][1] == 2700
