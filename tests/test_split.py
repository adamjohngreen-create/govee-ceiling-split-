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


def levels(lan):
    return [d["value"] for c, d in lan if c == "brightness"]


async def test_fade_in_from_ring(hass, lan, web):
    await setup(hass)
    await call(hass, "turn_on", RING, rgb_color=[0, 0, 255])
    lan.clear(); web.mock_calls.clear()
    with patch.object(fx, "FADE_STEP", 0.005):
        await call(hass, "turn_on", PANEL, brightness_pct=100, color_temp_kelvin=2700, transition=0.4)
    assert lan[0] == ("brightness", {"value": 1}) and lan[1] == white(2700, 1)[0]  # dim before white
    v = levels(lan)
    assert v == sorted(v) and v[-2:] == [100, 100] and len(set(v)) > 30
    assert max(b - a for a, b in zip(v, v[1:])) <= 8
    assert cloud(web) == [] and states(hass) == ("on", "off")
    lan.clear()
    with patch.object(fx, "FADE_STEP", 0.005):
        await call(hass, "turn_on", PANEL, brightness_pct=30, transition=0.2)
    v = levels(lan)
    assert v == sorted(v, reverse=True) and v[-1] == 30 and {c for c, _ in lan} == {"brightness"}
    lan.clear()
    with patch.object(fx, "FADE_STEP", 0.005):
        await call(hass, "turn_off", PANEL, transition=0.2)
    assert levels(lan)[-1] == 1 and lan[-1] == ("turn", {"value": 0})


async def test_ring_interrupts_fade(hass, lan, web):
    await setup(hass)
    await hass.services.async_call("light", "turn_on", {"entity_id": PANEL, "color_temp_kelvin": 2700, "transition": 30}, blocking=True)
    await asyncio.sleep(0.2)
    lan.clear()
    await call(hass, "turn_on", RING, rgb_color=[0, 0, 255])
    await asyncio.sleep(0.2)
    assert lan == [BLACK, ("brightness", {"value": 100})] * 2  # nothing left of the fade
    assert states(hass) == ("off", "on")
