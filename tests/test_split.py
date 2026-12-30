import asyncio, json
from types import SimpleNamespace
from unittest.mock import patch
import pytest
from homeassistant.core import State
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry, mock_restore_cache
from custom_components.govee_ceiling_split import fixture as fx
from custom_components.govee_ceiling_split.cloud import BASE
from custom_components.govee_ceiling_split.const import DOMAIN

RING, PANEL = "light.kitchen_ring", "light.kitchen_main_light"
FP = "0F:6C:AA"
CLOUD = {"api_key": "sekret", "cloud_device": FP, "segments": list(range(13))}
CONTROL = BASE + "/device/control"
DEVICES = {"code": 200, "data": [
    {"sku": "H7076", "device": "11"},
    {"sku": "H60A1", "device": FP, "capabilities": [{"instance": "segmentedColorRgb", "parameters": {"fields": [
        {"fieldName": "segment", "elementRange": {"min": 0, "max": 12}}, {"fieldName": "rgb"}]}}]}]}


@pytest.fixture(autouse=True)
def _custom(hass, enable_custom_integrations):
    hass.config.components.add("govee_light_local")
    with patch.multiple(fx, GAP=0, GATHER=0, RATE_LIMIT_WAIT=0):
        yield


@pytest.fixture
def lan():
    out = []

    async def send(self, *messages, gap=None):
        out.extend((m["cmd"], m["data"]) for m in (json.loads(x)["msg"] for x in messages))
        self._last_sent = fx.time.monotonic()

    with patch.object(fx.Fixture, "send_lan", send):
        yield out


@pytest.fixture
def web(aioclient_mock):
    aioclient_mock.post(CONTROL, json={"code": 200})
    return aioclient_mock


def cloud(web):
    out = []
    for method, url, body, headers in web.mock_calls:
        assert str(url).startswith(BASE) and headers["Govee-API-Key"] == "sekret"
        if method.upper() == "POST":
            c = body["payload"]["capability"]
            assert body["payload"]["device"] == FP and c["value"]["segment"] == list(range(13))
            out.append(c["value"].get("rgb", f"b{c['value'].get('brightness')}"))
    return out


async def setup(hass, data=CLOUD):
    entry = MockConfigEntry(domain=DOMAIN, title="Kitchen", unique_id=FP, data={"host": "127.0.0.1", "fingerprint": FP, **data})
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    return entry


async def call(hass, svc, entity, **data):
    await hass.services.async_call("light", svc, {"entity_id": entity, **data}, blocking=True)
    await hass.async_block_till_done(wait_background_tasks=True)


BLACK = ("colorwc", {"color": {"r": 0, "g": 0, "b": 0}, "colorTemInKelvin": 0})


def white(k, pct):
    return [("colorwc", {"color": {"r": 0, "g": 0, "b": 0}, "colorTemInKelvin": k}), ("brightness", {"value": pct})]


def states(hass):
    return hass.states.get(PANEL).state, hass.states.get(RING).state


async def test_white_and_ring_replace_each_other(hass, lan, web):
    await setup(hass)
    assert lan == [] and cloud(web) == []
    await call(hass, "turn_on", PANEL, brightness_pct=100, color_temp_kelvin=2700)
    assert lan == [*white(2700, 100), ("turn", {"value": 1})] * 2 and cloud(web) == []
    for _ in range(2):
        lan.clear(); web.mock_calls.clear()
        # movie: one call, main light dark, no power cycle
        await call(hass, "turn_on", RING, rgb_color=[0, 0, 255], brightness_pct=100)
        assert lan == [BLACK, ("brightness", {"value": 100})] * 2 and cloud(web)[-1] == 255
        assert states(hass) == ("off", "on")
        lan.clear(); web.mock_calls.clear()
        # back to white: never a ring command, it would end the white
        await call(hass, "turn_on", PANEL, brightness_pct=100, color_temp_kelvin=2700)
        assert lan == white(2700, 100) * 2 and cloud(web) == []
        assert states(hass) == ("on", "off")
    lan.clear()
    await call(hass, "turn_on", PANEL, brightness_pct=30)
    assert lan == [("brightness", {"value": 30})] * 2
    await call(hass, "turn_off", RING)  # already off: must not end the white
    assert cloud(web) == [] and lan[-1][0] == "brightness"
    lan.clear()
    await call(hass, "turn_off", PANEL)
    assert lan == [("turn", {"value": 0})] * 2 and cloud(web) == []


async def test_ring_then_off_then_white(hass, lan, web):
    await setup(hass)
    await call(hass, "turn_on", RING, rgb_color=[0, 0, 255])
    await call(hass, "turn_off", RING)
    web.mock_calls.clear()
    await call(hass, "turn_on", PANEL, color_temp_kelvin=2700)
    assert cloud(web) == [] and states(hass) == ("on", "off")


async def test_coloured_main_joins_ring(hass, lan, web):
    await setup(hass)
    await call(hass, "turn_on", RING, rgb_color=[0, 0, 255])
    web.mock_calls.clear()
    await call(hass, "turn_on", PANEL, rgb_color=[255, 0, 0])
    assert cloud(web) == [255] and states(hass) == ("on", "on")
    web.mock_calls.clear()
    await call(hass, "turn_off", RING)
    assert cloud(web) == [0] and states(hass) == ("on", "off")


async def test_white_wins_over_a_ring_command_under_way(hass, lan, web):
    entry = await setup(hass)
    fixture = entry.runtime_data
    started, go = asyncio.Event(), asyncio.Event()

    async def slow(rgb):
        started.set()
        await go.wait()

    fixture._ring_full = True
    with patch.object(fixture.cloud, "colour", slow):
        task = hass.async_create_task(call(hass, "turn_on", RING, rgb_color=[0, 0, 255]))
        await started.wait()
        await hass.services.async_call("light", "turn_on", {"entity_id": PANEL, "color_temp_kelvin": 2700}, blocking=True)
        lan.clear()
        go.set()
        await task
    assert lan == [white(2700, 100)[0]]
    assert states(hass) == ("on", "off")


async def test_ring_alone_from_off(hass, lan, web):
    await setup(hass)
    await call(hass, "turn_on", RING, rgb_color=[200, 0, 0], brightness=128)
    assert lan[:3] == [BLACK, ("brightness", {"value": 100}), ("turn", {"value": 1})]
    assert cloud(web) == ["b100", 100 << 16]


async def test_slider_drag_is_gathered(hass, lan, web):
    await setup(hass)
    with patch.object(fx, "GATHER", 0.05):
        await asyncio.gather(*(call(hass, "turn_on", RING, rgb_color=[255, 0, 0], brightness=b) for b in range(5, 256, 10)))
    assert cloud(web) == ["b100", 255 << 16]


async def test_errors(hass, lan, aioclient_mock):
    entry = await setup(hass)
    aioclient_mock.post(CONTROL, status=429)
    with pytest.raises(HomeAssistantError, match="limiting"):
        await call(hass, "turn_on", RING)
    assert len(aioclient_mock.mock_calls) == 3
    aioclient_mock.clear_requests()
    aioclient_mock.post(CONTROL, status=401)
    with pytest.raises(HomeAssistantError, match="key") as err:
        await call(hass, "turn_on", RING)
    assert "sekret" not in str(err.value)
    assert [f["context"]["source"] for f in hass.config_entries.flow.async_progress()] == ["reauth"]


async def test_old_entry_asks_for_key(hass, lan, aioclient_mock):
    """The entry made by 0.1.0 has no key."""
    aioclient_mock.get(BASE + "/user/devices", status=401)
    entry = await setup(hass, {})
    [flow] = hass.config_entries.flow.async_progress()
    assert flow["step_id"] == "reauth_confirm"
    r = await hass.config_entries.flow.async_configure(flow["flow_id"], {"api_key": "bad"})
    assert r["errors"] == {"base": "invalid_auth"}
    aioclient_mock.clear_requests()
    aioclient_mock.get(BASE + "/user/devices", json=DEVICES)
    r = await hass.config_entries.flow.async_configure(flow["flow_id"], {"api_key": " sekret "})
    assert r["reason"] == "reauth_successful"
    await hass.async_block_till_done()
    assert {k: entry.data[k] for k in CLOUD} == CLOUD
    assert hass.states.get(RING)


async def test_add_lights(hass, lan, aioclient_mock):
    second = {**DEVICES, "data": [*DEVICES["data"], {"sku": "H60A1", "device": "BB"}]}
    aioclient_mock.get(BASE + "/user/devices", json=second)
    devs = [SimpleNamespace(sku="H60A1", ip="10.0.0.1", fingerprint=FP), SimpleNamespace(sku="H60A1", ip="10.0.0.2", fingerprint="BB"),
            SimpleNamespace(sku="H7076", ip="10.0.0.3", fingerprint="CC")]
    built = MockConfigEntry(domain="govee_light_local"); built.runtime_data = SimpleNamespace(devices=devs)
    flow = hass.config_entries.flow
    with patch.object(hass.config_entries, "async_loaded_entries", return_value=[built]):
        r = await flow.async_init(DOMAIN, context={"source": "user"})
        r = await flow.async_configure(r["flow_id"], {"light": FP, "name": "Kitchen"})
        assert r["step_id"] == "key"
        r = await flow.async_configure(r["flow_id"], {"api_key": "sekret"})
        assert r["type"] == "create_entry"
        devs[0].ip = "10.0.0.50"
        assert r["result"].runtime_data._address() == "10.0.0.50"
        r = await flow.async_init(DOMAIN, context={"source": "user"})
        r = await flow.async_configure(r["flow_id"], {"light": "BB", "name": "Hall"})
        assert r["type"] == "create_entry" and r["data"]["cloud_device"] == "BB"  # key reused
        r = await flow.async_init(DOMAIN, context={"source": "user"})
        assert r["reason"] == "no_lights"


async def test_restores(hass, lan, web):
    mock_restore_cache(hass, [State(RING, "on", {"brightness": 77, "color_mode": "rgb", "rgb_color": [1, 2, 3]})])
    await setup(hass)
    s = hass.states.get(RING)
    assert s.state == "on" and s.attributes["brightness"] == 77 and lan == [] and cloud(web) == []


async def test_follows_builtin(hass, lan, web):
    er.async_get(hass).async_get_or_create("light", "govee_light_local", FP, suggested_object_id="h60a1")
    hass.states.async_set("light.h60a1", "on")
    entry = await setup(hass)
    await call(hass, "turn_on", RING); await call(hass, "turn_on", PANEL, rgb_color=[9, 9, 9])
    entry.runtime_data._last_sent = float("-inf")
    for state, want in (("off", "off"), ("on", "on"), ("unavailable", "on")):
        hass.states.async_set("light.h60a1", state)
        await hass.async_block_till_done()
        assert hass.states.get(RING).state == hass.states.get(PANEL).state == want


async def test_send_command(hass, lan, web):
    await setup(hass)
    base = {"entity_id": PANEL}
    await hass.services.async_call(DOMAIN, "send_command", {**base, "route": "local", "command": {"cmd": "turn", "data": {"value": 1}}}, blocking=True)
    assert lan == [("turn", {"value": 1})]
    await hass.services.async_call(DOMAIN, "send_command", {**base, "route": "cloud", "command": {"type": "t", "instance": "i", "value": {"segment": list(range(13)), "rgb": 5}}}, blocking=True)
    assert cloud(web) == [5]


async def test_real_udp(hass, socket_enabled, web):
    got = []

    class Lamp(asyncio.DatagramProtocol):
        def datagram_received(self, data, addr):
            got.append(json.loads(data)["msg"]["cmd"])

    t, _ = await hass.loop.create_datagram_endpoint(Lamp, local_addr=("127.0.0.1", 0))
    with patch.object(fx, "COMMAND_PORT", t.get_extra_info("sockname")[1]):
        await setup(hass)
        await call(hass, "turn_on", PANEL)
        await asyncio.sleep(0.05)
    t.close()
    assert got == ["colorwc", "brightness", "turn"] * 2


@pytest.fixture
def wire(hass, web):
    """Everything the light gets, in order: (time, what, value)."""
    out = []

    class Transport:
        def sendto(self, data):
            m = json.loads(data)["msg"]
            out.append((fx.time.monotonic(), m["cmd"], m["data"].get("value", m["data"].get("colorTemInKelvin"))))

        def close(self):
            pass

    async def open_(self):
        return Transport()

    async def colour(self, rgb):
        await asyncio.sleep(0.05)
        out.append((fx.time.monotonic(), "ring", rgb))

    async def full(self):
        pass

    from custom_components.govee_ceiling_split.cloud import CloudRing
    with patch.object(fx.Fixture, "_open", open_), patch.object(CloudRing, "colour", colour), patch.object(CloudRing, "full_brightness", full):
        yield out


def order(wire):
    """Collapse to the order of events, with brightness runs as (first, last)."""
    out = []
    for _, what, value in wire:
        if what == "brightness":
            if out and out[-1][0] == "b":
                out[-1][1].append(value)
            else:
                out.append(["b", [value]])
        elif not out or out[-1] != [what, value]:
            out.append([what, value])
    return out


async def run(hass, svc, entity, **data):
    await hass.services.async_call("light", svc, {"entity_id": entity, **data}, blocking=True)


async def test_fade_white_to_ring_and_back(hass, wire):
    entry = await setup(hass)
    f = entry.runtime_data
    f.step = 0.005
    await call(hass, "turn_on", PANEL, brightness_pct=100, color_temp_kelvin=2700)
    wire.clear()
    await run(hass, "turn_on", RING, rgb_color=[0, 0, 255], transition=0.6)
    assert states(hass) == ("off", "on")  # shown at once
    await f._fade_task
    o = order(wire)
    assert [x[0] for x in o] == ["b", "colorwc", "b", "colorwc", "b", "ring", "b"]
    down, up = o[0][1], o[-1][1]
    assert down == sorted(down, reverse=True) and down[-1] == 1 and len(set(down)) > 25
    assert o[4][1] == [1] and o[5][1] == (0, 0, 255)
    assert up == sorted(up) and up[-1] == 100 and len(set(up)) > 25
    wire.clear()
    await run(hass, "turn_on", PANEL, brightness_pct=100, color_temp_kelvin=2700, transition=0.6)
    await f._fade_task
    o = order(wire)
    assert [x[0] for x in o] == ["b", "colorwc", "b"] and o[1][1] == 2700
    assert o[0][1][-1] == 1 and o[2][1][0] == 1 and o[2][1] == sorted(o[2][1]) and o[2][1][-1] == 100


async def test_ring_that_does_not_dim(hass, wire):
    entry = await setup(hass)
    f = entry.runtime_data
    f.ring_dims = False
    await call(hass, "turn_on", PANEL, color_temp_kelvin=2700)
    wire.clear()
    await run(hass, "turn_on", RING, rgb_color=[0, 0, 255], transition=0.3)
    await f._fade_task
    assert order(wire)[-1] == ["ring", (0, 0, 255)] and order(wire)[-2] == ["b", [100]]


async def test_dim_and_fade_out(hass, wire):
    entry = await setup(hass)
    f = entry.runtime_data
    await call(hass, "turn_on", PANEL, color_temp_kelvin=2700)
    wire.clear()
    await run(hass, "turn_on", PANEL, brightness_pct=30, transition=0.2)
    await f._fade_task
    [(_, v)] = order(wire)
    assert v == sorted(v, reverse=True) and v[-1] == 30
    await run(hass, "turn_off", PANEL, transition=0.2)
    await f._fade_task
    assert order(wire)[-1] == ["turn", 0] and f._percent == 1
    wire.clear()
    await call(hass, "turn_on", PANEL, brightness_pct=60, color_temp_kelvin=2700)
    assert order(wire)[-1] in (["turn", 1], ["b", [60]]) and f._percent == 60


async def test_new_command_cuts_a_fade_short(hass, wire):
    """Play and pause in quick succession, at any point, must end up right."""
    entry = await setup(hass)
    f = entry.runtime_data
    await call(hass, "turn_on", PANEL, brightness_pct=100, color_temp_kelvin=2700)
    for wait in (0.02, 0.12, 0.22, 0.27, 0.32, 0.4):
        await run(hass, "turn_on", RING, rgb_color=[0, 0, 255], transition=0.3)
        await asyncio.sleep(wait)
        await run(hass, "turn_on", PANEL, brightness_pct=100, color_temp_kelvin=2700, transition=0.3)
        await f._fade_task
        await hass.async_block_till_done(wait_background_tasks=True)
        o = order(wire)
        modes = [x for x in o if x[0] in ("colorwc", "ring")]
        assert modes[-1] == ["colorwc", 2700], wait
        assert [x for x in o if x[0] == "b"][-1][1][-1] == 100, wait
        assert states(hass) == ("on", "off")
    for wait in (0.02, 0.1, 0.2):
        await run(hass, "turn_on", RING, rgb_color=[0, 0, 255], transition=0.1)
        await f._fade_task
        await run(hass, "turn_on", PANEL, brightness_pct=100, color_temp_kelvin=2700, transition=0.3)
        await asyncio.sleep(wait)
        await run(hass, "turn_on", RING, rgb_color=[0, 0, 255], transition=0.1)
        await f._fade_task
        o = order(wire)
        assert [x for x in o if x[0] in ("colorwc", "ring")][-1] == ["ring", (0, 0, 255)], wait
        assert o[-1][1][-1] == 100 and states(hass) == ("off", "on")


async def test_options(hass, lan, web):
    entry = await setup(hass)
    o = await hass.config_entries.options.async_init(entry.entry_id)
    await hass.config_entries.options.async_configure(o["flow_id"], {"fade_curve": 1.8, "fade_step_ms": 60, "ring_dims": False})
    await hass.async_block_till_done()
    f = entry.runtime_data
    assert (f.curve, f.step, f.ring_dims) == (1.8, 0.06, False)


async def test_colour_joins_and_leaves_a_lit_ring_softly(hass, wire):
    entry = await setup(hass)
    f = entry.runtime_data
    f.step = 0.005
    await call(hass, "turn_on", RING, rgb_color=[0, 0, 255])
    for svc, data, want in (
        ("turn_on", {"rgb_color": [255, 103, 8], "brightness_pct": 100}, ("on", "on")),
        ("turn_off", {}, ("off", "on")),
    ):
        wire.clear()
        await run(hass, svc, PANEL, transition=0.6, **data)
        assert states(hass) == want
        await f._fade_task
        o = order(wire)
        assert o[0][0] == "b" and o[0][1][-1] == 1
        rings = [i for i, x in enumerate(o) if x[0] == "ring"]
        assert len(rings) == 1 and o[rings[0]][1] == (0, 0, 255)
        assert all(x[1] == [1] for x in o[1 : rings[0]] if x[0] == "b")  # dark while the ring is out
        assert o[-1][1] == sorted(o[-1][1]) and o[-1][1][-1] == 100


async def test_pause_play_in_quick_succession_keeps_the_ring(hass, wire):
    entry = await setup(hass)
    f = entry.runtime_data
    await call(hass, "turn_on", RING, rgb_color=[0, 0, 255])
    for wait in (0.01, 0.08, 0.13, 0.17, 0.2, 0.25, 0.3):
        await run(hass, "turn_on", PANEL, rgb_color=[255, 103, 8], transition=0.3)
        await asyncio.sleep(wait)
        await run(hass, "turn_off", PANEL, transition=0.3)
        await f._fade_task
        await hass.async_block_till_done(wait_background_tasks=True)
        modes = [x for x in order(wire) if x[0] in ("colorwc", "ring")]
        assert modes[-1] == ["ring", (0, 0, 255)] and f._percent == 100, wait
        assert states(hass) == ("off", "on")
