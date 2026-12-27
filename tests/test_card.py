"""The dashboard card: what it is given, who may have it, the script it is, and the actions it
starts and extends a drying run with."""
# ruff: noqa: F811  (the fixtures imported below are named again as test arguments)
import re
from unittest.mock import AsyncMock, patch

import pytest
import voluptuous as vol
from homeassistant.auth.permissions.const import POLICY_READ
from homeassistant.components import frontend
from homeassistant.exceptions import HomeAssistantError, ServiceNotSupported
from homeassistant.helpers import device_registry as dr, entity_registry as er
from test_print_actions import (  # noqa: F401  (env and quick_start are fixtures)
    HS_K3,
    _setup,
    env,
    quick_start,
)

from custom_components.anycubic import card, coordinator as coordinator_module
from custom_components.anycubic.const import DOMAIN


@pytest.fixture
async def ws(env, hass_ws_client):
    client = await hass_ws_client(env.hass)

    async def ask(**more):
        await client.send_json_auto_id({"type": "anycubic/card", **more})
        return await client.receive_json()
    env.ask = ask
    return env


def _entity(hass, key, platform=None, serial="SER-1"):
    registry = er.async_get(hass)
    for entry in registry.entities.values():
        if entry.unique_id == f"{serial}_{key}" and platform in (None, entry.domain):
            return entry.entity_id
    raise AssertionError(key)


# --- what the card is given --------------------------------------------------------------------


async def test_the_card_gets_what_the_page_gets_in_one_answer(ws):
    ws.coord._apply("tempature", {"curr_nozzle_temp": 25, "curr_hotbed_temp": 24})
    result = (await ws.ask())["result"]
    assert set(result) == {"job", "printer", "status", "camera", "entities", "boxes"}
    assert result["job"]["state"] == "Operational"
    assert result["printer"]["temperature"]["tool0"]["actual"] == ws.coord.data.printer.nozzle_temp
    assert result["status"]["ace"][0]["slots"][0]["material"] == "PLA"


async def test_the_card_gets_the_entities_its_buttons_press(ws):
    result = (await ws.ask())["result"]
    for key, domain in (("pause", "button"), ("resume", "button"), ("stop", "button"),
                        ("print_again", "button"), ("bed_clear", "button"),
                        ("chamber_light", "light"), ("speed_mode", "select"),
                        ("nozzle_target", "number"), ("fan_speed", "number")):
        assert result["entities"][key] == _entity(ws.hass, key, domain), key
    assert result["boxes"]["0"] == {"drying": _entity(ws.hass, "ace0_drying", "switch"),
                                    "auto_feed": _entity(ws.hass, "ace0_auto_feed", "switch")}
    # No more than it uses, and nothing that names the printer.
    assert set(result["entities"]) <= set(card.CONTROLS)
    assert "SER-1" not in str(result) and "192.168" not in str(result)


async def test_a_renamed_entity_is_found_and_a_disabled_one_is_left_out(ws):
    registry = er.async_get(ws.hass)
    registry.async_update_entity(_entity(ws.hass, "pause"), new_entity_id="button.my_pause")
    registry.async_update_entity(_entity(ws.hass, "stop"),
                                 disabled_by=er.RegistryEntryDisabler.USER)
    await ws.hass.async_block_till_done()
    entities = (await ws.ask())["result"]["entities"]
    assert entities["pause"] == "button.my_pause"
    assert "stop" not in entities


async def test_the_numbers_come_with_their_limits(ws):
    numbers = (await ws.ask())["result"]["status"]["more"]["numbers"]
    assert [(n["key"], n["label"]) for n in numbers] == [
        ("nozzle_target", "Nozzle target"), ("bed_target", "Bed target"),
        ("fan_speed", "Part fan"), ("aux_fan", "Aux fan"), ("box_fan", "Chamber fan")]
    nozzle, fan = numbers[0], numbers[2]
    assert (nozzle["min"], nozzle["max"], nozzle["step"], nozzle["unit"]) == (0, 320, 5, "°")
    assert (fan["min"], fan["max"], fan["unit"]) == (0, 100, "%")


async def test_fans_are_offered_only_during_a_job(ws):
    """The printer discards a fan setting with no job; the entity refuses it."""
    async def available():
        numbers = (await ws.ask())["result"]["status"]["more"]["numbers"]
        return {n["key"]: n["available"] for n in numbers}
    ws.coord.data.printer.fan_speed = 40
    ws.coord.data.printer.nozzle_target = 0
    ws.coord.async_notify_write()
    await ws.hass.async_block_till_done()
    idle = await available()
    assert idle["nozzle_target"] is True and idle["fan_speed"] is False
    ws.coord.data.printer.printing = True
    assert (await available())["fan_speed"] is True


async def test_the_bed_and_print_again_follow_their_buttons(ws):
    more = (await ws.ask())["result"]["status"]["more"]
    assert more["again"] is False and more["bed"] == {"available": False}
    ws.coord._raise_bed_flag("test")
    await ws.hass.async_block_till_done()
    more = (await ws.ask())["result"]["status"]["more"]
    assert more["bed"] == {"available": True}


async def test_filament_and_the_cool_down_are_said_in_words(ws):
    more = (await ws.ask())["result"]["status"]["more"]
    assert more["filament"] == "" and more["note"] == ""
    ws.hass.states.async_set(_entity(ws.hass, "filament_used"), "12.34",
                             {"unit_of_measurement": "g"})
    ws.hass.states.async_set(_entity(ws.hass, "bed_clearing"), "ready")
    more = (await ws.ask())["result"]["status"]["more"]
    assert more["filament"] == "12.3 g"
    assert more["note"] == "Bed cool-down: cooling"


async def test_the_camera_address_goes_through_home_assistant(ws):
    camera = (await ws.ask())["result"]["camera"]
    entity_id = _entity(ws.hass, "camera", "camera")
    token = ws.hass.states.get(entity_id).attributes["access_token"]
    assert camera == {"url": f"/api/camera_proxy_stream/{entity_id}?token={token}",
                      "source": "Printer camera"}


async def test_an_offline_printer_has_no_temperatures(ws):
    with patch.object(type(ws.coord), "reachable", False):
        result = (await ws.ask())["result"]
    assert result["printer"] is None
    assert result["job"]["state"] == "Offline"


# --- which printer, and for whom ---------------------------------------------------------------


async def test_the_printer_is_chosen_by_its_device_or_its_ace(ws):
    await _setup(ws.hass, HS_K3)
    devices = dr.async_get(ws.hass)
    k3 = devices.async_get_device(identifiers={(DOMAIN, "SER-K3")}).id
    ace = devices.async_get_device(identifiers={(DOMAIN, "SER-1_ace0")}).id
    entities = (await ws.ask(device_id=k3))["result"]["entities"]
    assert entities["pause"] == _entity(ws.hass, "pause", serial="SER-K3")
    assert "chamber_light" not in entities
    assert (await ws.ask(device_id=ace))["result"]["entities"]["pause"] == _entity(ws.hass, "pause")
    # None named: the first one set up.
    assert (await ws.ask())["result"]["entities"]["pause"] == _entity(ws.hass, "pause")


async def test_an_unknown_device_and_an_unloaded_printer_say_so(ws):
    answer = await ws.ask(device_id="nope")
    assert answer["success"] is False and answer["error"]["code"] == "not_found"
    await ws.hass.config_entries.async_unload(ws.entry.entry_id)
    for more in ({}, {"device_id": ws.device}):
        answer = await ws.ask(**more)
        assert answer["success"] is False
        assert answer["error"] == {"code": "not_loaded",
                                   "message": "The printer is not connected."}


@pytest.fixture
async def someone(env, hass_ws_client, hass_read_only_access_token):
    client = await hass_ws_client(env.hass, hass_read_only_access_token)

    async def ask(**more):
        await client.send_json_auto_id({"type": "anycubic/card", **more})
        return await client.receive_json()
    env.ask = ask
    return env


async def test_a_user_who_may_only_look_gets_the_view_without_admin_buttons(someone):
    """Print again and Bed is clear refuse anyone but an administrator."""
    result = (await someone.ask())["result"]
    assert result["job"]["state"] == "Operational"
    assert result["status"]["more"]["bed"] is None and result["status"]["more"]["again"] is False
    assert "print_again" not in result["entities"] and "bed_clear" not in result["entities"]


async def test_a_user_who_may_not_read_the_printer_gets_nothing(someone, hass_read_only_user):
    """One entity withheld is enough: the answer is about the whole printer."""
    hidden = _entity(someone.hass, "status")

    real = type(hass_read_only_user.permissions).check_entity

    def check(self, entity_id, key):
        return entity_id != hidden and real(self, entity_id, key)
    with patch.object(type(hass_read_only_user.permissions), "check_entity", check):
        answer = await someone.ask()
    assert answer["success"] is False and answer["error"]["code"] == "unauthorized"
    assert "result" not in answer


async def test_a_camera_the_user_may_not_see_is_left_out(someone, hass_read_only_user):
    hidden = _entity(someone.hass, "camera", "camera")
    real = type(hass_read_only_user.permissions).check_entity

    def check(self, entity_id, key):
        assert key == POLICY_READ
        return entity_id != hidden and real(self, entity_id, key)
    with patch.object(type(hass_read_only_user.permissions), "check_entity", check):
        answer = await someone.ask()
    assert answer["success"] is True and answer["result"]["camera"]["url"] is None


async def test_with_every_entity_gone_only_an_administrator_gets_an_answer(ws, someone):
    registry = er.async_get(ws.hass)
    for entry in list(registry.entities.values()):
        registry.async_remove(entry.entity_id)
    answer = await someone.ask()
    assert answer["success"] is False and answer["error"]["code"] == "unauthorized"


@pytest.mark.parametrize("junk", [
    {"min": 10 ** 400, "max": 320, "step": 5}, {"min": 0, "max": "x", "step": 5}, {},
    {"min": 0, "max": 320, "step": 5, "unit_of_measurement": ["a"]},
    {"min": float("nan"), "max": 320, "step": 5}])
async def test_junk_attributes_are_not_an_error(ws, junk):
    ws.hass.states.async_set(_entity(ws.hass, "nozzle_target"), "220", junk)
    ws.hass.states.async_set(_entity(ws.hass, "filament_used"), "1.5",
                             {"unit_of_measurement": ["g"]})
    more = (await ws.ask())["result"]["status"]["more"]
    assert all(isinstance(number["unit"], str) for number in more["numbers"])
    assert more["filament"] == "1.5"


# --- the script --------------------------------------------------------------------------------


async def test_the_script_is_served_without_a_login_and_says_nothing_of_the_printer(
        env, hass_client_no_auth):
    client = await hass_client_no_auth()
    answer = await client.get(card.CARD_URL)
    assert answer.status == 200
    assert answer.headers["Content-Type"].startswith("text/javascript")
    assert "immutable" in answer.headers["Cache-Control"]
    assert answer.headers["X-Content-Type-Options"] == "nosniff"
    body = await answer.text()
    assert body == card.CARD_JS
    assert "SER-1" not in body and "192.168" not in body


def test_the_script_is_whole():
    js = card.CARD_JS
    assert not re.search(r"__[A-Z0-9_]+__", js)
    assert 'customElements.define("anycubic-printer-card"' in js
    # The shared view, its drawing and its styles, not copies of them.
    assert card.asset("view.js") in js
    assert card.asset("drawing.js").replace("__MOUNTAIN__", card.asset("mount-regan.json")) in js
    assert len(js) < 200_000
    assert "n't" not in js


def test_the_styles_stay_inside_the_card():
    """In a shadow root there is no body and no :root, and @font-face does nothing."""
    css = re.sub(r"/\*.*?\*/", "", card.CARD_CSS, flags=re.S)
    assert not re.search(r"\bbody\b|\bhtml\b|:root|@font-face", css)
    assert "anycubic-view.dials" in css
    assert css.count("{") == css.count("}")


def test_a_new_script_has_a_new_address():
    assert re.fullmatch(r"/api/anycubic/card\.js\?v=[0-9a-f]{12}", card.CARD_URL)
    assert card.address("a") != card.address("b")


async def test_the_script_is_loaded_with_the_dashboards(hass, quick_start):
    hass.config.components.add("frontend")
    hass.data[frontend.DATA_EXTRA_MODULE_URL] = urls = set()
    await _setup(hass)
    assert urls == {card.CARD_URL}


async def test_without_dashboards_nothing_is_registered(hass, quick_start):
    await _setup(hass)
    assert frontend.DATA_EXTRA_MODULE_URL not in hass.data


# --- the dryer's actions -----------------------------------------------------------------------


@pytest.fixture
def dryer(env):
    env.start = AsyncMock(return_value=True)
    env.add = AsyncMock()
    with patch.object(env.coord, "async_start_dryer", env.start), \
         patch.object(env.coord, "async_add_drying_time", env.add):
        yield env


async def _act(env, action, data, entity="ace0_drying"):
    await env.hass.services.async_call(
        DOMAIN, action, data, target={"entity_id": _entity(env.hass, entity, "switch")},
        blocking=True)


async def test_start_drying_sends_the_temperature_and_the_minutes(dryer):
    await _act(dryer, "start_drying", {"temperature": 55, "minutes": 120})
    dryer.start.assert_awaited_once_with(0, 55, 120)
    # Kept as the setpoints, as a start from the page is.
    assert dryer.coord.drying_temp(0) == 55 and dryer.coord.drying_hours(0) == 2


async def test_a_time_with_minutes_leaves_the_hours_setpoint(dryer):
    before = dryer.coord.drying_hours(0)
    await _act(dryer, "start_drying", {"temperature": 45, "minutes": 90})
    dryer.start.assert_awaited_once_with(0, 45, 90)
    assert dryer.coord.drying_temp(0) == 45 and dryer.coord.drying_hours(0) == before


@pytest.mark.parametrize("data", [
    {"temperature": 30, "minutes": 60}, {"temperature": 70, "minutes": 60},
    {"temperature": 47, "minutes": 60}, {"temperature": 45, "minutes": 0},
    {"temperature": 45, "minutes": 721}, {"temperature": 45}, {"minutes": 60},
    {"temperature": "hot", "minutes": 60}, {"temperature": 45, "minutes": 1.5},
    {"temperature": True, "minutes": 60}, {"temperature": float("nan"), "minutes": 60}])
async def test_a_start_out_of_range_is_refused(dryer, data):
    with pytest.raises(vol.Invalid):
        await _act(dryer, "start_drying", data)
    dryer.start.assert_not_awaited()


async def test_a_start_that_was_not_sent_says_so_and_keeps_no_setpoint(dryer):
    dryer.start.return_value = False
    before = dryer.coord.drying_temp(0)
    with pytest.raises(HomeAssistantError, match="did not receive"):
        await _act(dryer, "start_drying", {"temperature": 65, "minutes": 60})
    assert dryer.coord.drying_temp(0) == before


async def test_a_dryer_that_runs_refuses_a_start_in_its_own_words(dryer):
    dryer.start.side_effect = coordinator_module.DryerRunsError("The dryer is already running.")
    with pytest.raises(HomeAssistantError, match="already running"):
        await _act(dryer, "start_drying", {"temperature": 45, "minutes": 60})


async def test_add_drying_time(dryer):
    await _act(dryer, "add_drying_time", {"minutes": 30})
    dryer.add.assert_awaited_once_with(0, 30)
    with pytest.raises(vol.Invalid):
        await _act(dryer, "add_drying_time", {"minutes": 0})


async def test_the_auto_feed_switch_is_not_a_dryer(dryer):
    with pytest.raises((HomeAssistantError, ServiceNotSupported)):
        await _act(dryer, "start_drying", {"temperature": 45, "minutes": 60}, "ace0_auto_feed")
    dryer.start.assert_not_awaited()


async def test_the_whole_ace_can_be_named(dryer):
    """Its dryer starts; its auto-feed switch, of the same device, is passed over."""
    ace = dr.async_get(dryer.hass).async_get_device(identifiers={(DOMAIN, "SER-1_ace0")}).id
    await dryer.hass.services.async_call(
        DOMAIN, "start_drying", {"temperature": 45, "minutes": 60}, target={"device_id": ace},
        blocking=True)
    dryer.start.assert_awaited_once_with(0, 45, 60)
