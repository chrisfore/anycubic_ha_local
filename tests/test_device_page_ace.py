"""The printer page's ACE card and chamber light: the status route, the three buttons' routes
and the page's own guards."""
# ruff: noqa: F811  (the fixtures imported below are named again as test arguments)
import re
from unittest.mock import AsyncMock

import pytest
from homeassistant.helpers import entity_registry as er
from test_octoprint import BASE, OFF_TEXT, _key, _slicer_api, api  # noqa: F401  (api: fixture)
from test_print_actions import (  # noqa: F401  (env and quick_start are fixtures)
    HS_K3,
    _setup,
    env,
    quick_start,
)

from custom_components.anycubic import octoprint as octo
from custom_components.anycubic.const import DOMAIN

STATUS = "/api/anycubic/status"
LIGHT = "/api/anycubic/light"
DRYING = "/api/anycubic/ace/drying"
FEED = "/api/anycubic/ace/auto_feed"
ADMIN_TEXT = "Only an administrator can control the printer."

# (path, a body that would succeed on the test printer)
POSTS = (
    (LIGHT, {"on": True}),
    (DRYING, {"box": 0, "action": "start", "temp": 50, "hours": 6}),
    (DRYING, {"box": 0, "action": "stop"}),
    (FEED, {"box": 0, "on": False}),
)


def _box(box_id=0, **extra) -> dict:
    box = {"id": box_id, "model_id": 40002, "temp": 31, "humidity": 28, "auto_feed": 1,
           "loaded_slot": 0,
           "drying_status": {"status": 0, "target_temp": 0, "remain_time": 0},
           "slots": [{"index": 0, "type": "PLA", "color": [242, 242, 242], "status": 5,
                      "consumables_percent": 72},
                     {"index": 1, "type": "PETG", "color": [29, 29, 29], "status": 5,
                      "consumables_percent": 40},
                     {"index": 2, "type": "", "color": [], "status": 0}]}
    box.update(extra)
    return box


def _report(api, *boxes) -> None:
    api.coord._apply("multiColorBox", {"multi_color_box": list(boxes)})


async def _status(api, key=None, prefix=""):
    resp = await api.client.get(f"{BASE}{prefix}{STATUS}", headers=key or api.key)
    assert resp.status == 200, await resp.text()
    assert resp.headers["Cache-Control"] == "no-store"
    return await resp.json()


def _sent(api) -> list:
    """What went to the printer, without the parts that change with each message."""
    return [(topic, {k: v for k, v in body.items() if k not in ("timestamp", "msgid")})
            for topic, body in api.coord._transport.published]


def _entity(hass, platform: str, unique_id: str) -> str:
    entity_id = er.async_get(hass).async_get_entity_id(platform, DOMAIN, unique_id)
    assert entity_id is not None, unique_id
    return entity_id


# --- status ----------------------------------------------------------------------------


async def test_the_status_document(api):
    _report(api, _box())
    doc = await _status(api)
    assert doc == {
        "light": {"available": True, "on": False},
        "ace": [{
            "id": 0, "name": "ACE 2", "humidity": 28, "temp": 31,
            "drying": {"active": False, "target": 0, "remaining_minutes": 0},
            "auto_feed": True, "loaded_slot": 0,
            "slots": [
                {"index": 0, "material": "PLA", "color": "#F2F2F2", "remaining": 72,
                 "loaded": True},
                {"index": 1, "material": "PETG", "color": "#1D1D1D", "remaining": 40,
                 "loaded": True},
                {"index": 2, "material": None, "color": None, "remaining": None,
                 "loaded": False}]}]}


async def test_the_status_follows_drying_and_the_light(api):
    _report(api, _box(model_id=40001, auto_feed=0, drying_status={
        "status": 1, "target_temp": 55, "remain_time": 200}))
    api.coord._apply("light", {"lights": [{"type": 2, "status": 1, "brightness": 100}]})
    doc = await _status(api)
    assert doc["light"] == {"available": True, "on": True}
    box = doc["ace"][0]
    assert box["name"] == "ACE Pro"
    assert box["drying"] == {"active": True, "target": 55, "remaining_minutes": 200}
    assert box["auto_feed"] is False


async def test_the_status_sanitizes_what_the_printer_reports(api):
    _report(api, _box())
    box = api.coord.data.ace[0]
    for bad in (float("nan"), float("inf"), -3, True, "28", [1]):
        box.humidity = box.temp = box.drying_target = box.drying_remaining = bad
        box.loaded_slot = bad
        box.slots[0].remaining = bad
        doc = (await _status(api))["ace"][0]
        assert doc["humidity"] is None and doc["temp"] is None, bad
        assert doc["drying"]["target"] is None, bad
        assert doc["drying"]["remaining_minutes"] is None, bad
        assert doc["loaded_slot"] is None, bad
        assert doc["slots"][0]["remaining"] is None, bad
    for bad in ("red", "#12345", "#1234567", "#12345g", "#123456;x:url(a)", " #123456",
                "#123456\n", 0xFF0000, None):
        box.slots[0].color_hex = bad
        assert (await _status(api))["ace"][0]["slots"][0]["color"] is None, bad
    box.slots[0].color_hex = "#a0B1c2"
    assert (await _status(api))["ace"][0]["slots"][0]["color"] == "#a0B1c2"
    for bad in ("yes", 2.5, [1]):
        box.auto_feed = bad
        assert (await _status(api))["ace"][0]["auto_feed"] is None, bad
    box.slots[0].material = 5
    assert (await _status(api))["ace"][0]["slots"][0]["material"] is None


async def test_the_status_shows_attached_boxes_only(api):
    _report(api, _box(0), _box(1))
    assert [b["id"] for b in (await _status(api))["ace"]] == [0, 1]
    # Box 1 unplugged: the coordinator keeps it in data.ace, the page does not show it.
    _report(api, _box(0))
    assert len(api.coord.data.ace) == 2
    assert [b["id"] for b in (await _status(api))["ace"]] == [0]
    assert (await _status(api))["ace"][0]["name"] == "ACE 2"


async def test_the_status_without_an_ace(api):
    _report(api)
    assert (await _status(api))["ace"] == []


async def test_the_status_of_a_printer_without_a_chamber_light(hass, api):
    await _setup(hass, hs=HS_K3, options={"slicer_api": True})
    doc = await _status(api, prefix="/SER-K3")
    assert doc["light"] == {"available": False, "on": None}


async def test_the_status_needs_a_token_and_the_option(hass, api, hass_read_only_user):
    for headers in ({}, {"X-Api-Key": "nope"}):
        assert (await api.client.get(f"{BASE}{STATUS}", headers=headers)).status == 401
    read_only = await _key(hass, hass_read_only_user)
    assert (await _status(api, key=read_only))["light"]["available"] is True
    _slicer_api(hass, api.entry, False)
    await hass.async_block_till_done()
    for key in (api.key, read_only):
        resp = await api.client.get(f"{BASE}{STATUS}", headers=key)
        assert resp.status == 404 and await resp.text() == OFF_TEXT


# --- the buttons: who may press them ---------------------------------------------------


@pytest.mark.parametrize(("path", "body"), POSTS)
async def test_a_button_needs_a_token(api, path, body):
    api.coord.async_send_command = AsyncMock(return_value=True)
    _report(api, _box())
    for headers in ({}, {"X-Api-Key": "nope"}):
        resp = await api.client.post(f"{BASE}{path}", json=body, headers=headers)
        assert resp.status == 401, path
    api.coord.async_send_command.assert_not_awaited()


@pytest.mark.parametrize(("path", "body"), POSTS)
async def test_a_button_is_404_when_the_option_is_off(hass, api, path, body):
    api.coord.async_send_command = AsyncMock(return_value=True)
    _report(api, _box())
    _slicer_api(hass, api.entry, False)
    await hass.async_block_till_done()
    for prefix in ("", "/SER-1"):
        resp = await api.client.post(f"{BASE}{prefix}{path}", json=body, headers=api.key)
        assert resp.status == 404 and await resp.text() == OFF_TEXT
    api.coord.async_send_command.assert_not_awaited()


@pytest.mark.parametrize(("path", "body"), POSTS)
async def test_a_button_needs_an_administrator(hass, api, hass_read_only_user, path, body):
    api.coord.async_send_command = AsyncMock(return_value=True)
    _report(api, _box())
    key = await _key(hass, hass_read_only_user)
    resp = await api.client.post(f"{BASE}{path}", json=body, headers=key)
    assert resp.status == 403 and await resp.text() == ADMIN_TEXT
    api.coord.async_send_command.assert_not_awaited()


@pytest.fixture
def off_while_reading(hass, monkeypatch):
    """Turn the option off while the view reads the JSON body."""
    from homeassistant.components.http import HomeAssistantRequest as BaseRequest
    real = BaseRequest.json
    state = {}

    async def json(self, *args, **kwargs):
        _slicer_api(hass, state["entry"], False)
        return await real(self, *args, **kwargs)

    monkeypatch.setattr(BaseRequest, "json", json)
    return state


@pytest.mark.parametrize(("path", "body"), POSTS)
async def test_a_button_is_refused_when_the_api_goes_away_while_reading(
        api, off_while_reading, path, body):
    api.coord.async_send_command = AsyncMock(return_value=True)
    _report(api, _box())
    off_while_reading["entry"] = api.entry
    resp = await api.client.post(f"{BASE}{path}", json=body, headers=api.key)
    assert resp.status == 404 and await resp.text() == OFF_TEXT
    api.coord.async_send_command.assert_not_awaited()


@pytest.mark.parametrize(("path", "body"), POSTS)
async def test_a_button_on_a_silent_printer_is_refused(api, path, body):
    _report(api, _box())
    api.coord.async_send_command = AsyncMock(return_value=True)
    api.coord.report_age = lambda: None
    resp = await api.client.post(f"{BASE}{path}", json=body, headers=api.key)
    assert resp.status == 409 and await resp.text() == "Printer is not operational"
    api.coord.async_send_command.assert_not_awaited()


# --- the buttons: what they send -------------------------------------------------------


async def test_the_light_sends_what_the_light_entity_sends(hass, api):
    entity_id = _entity(hass, "light", "SER-1_chamber_light")
    for on in (True, False):
        api.coord._transport.published.clear()
        await hass.services.async_call("light", "turn_on" if on else "turn_off",
                                       {"entity_id": entity_id}, blocking=True)
        by_entity = _sent(api)
        api.coord._transport.published.clear()
        resp = await api.client.post(f"{BASE}{LIGHT}", json={"on": on}, headers=api.key)
        assert resp.status == 204, await resp.text()
        assert _sent(api) == by_entity and len(by_entity) == 1
        assert api.coord.data.light.on is on
        assert (await _status(api))["light"]["on"] is on


async def test_the_light_on_a_printer_without_one(hass, api):
    await _setup(hass, hs=HS_K3, options={"slicer_api": True})
    resp = await api.client.post(f"{BASE}/SER-K3{LIGHT}", json={"on": True}, headers=api.key)
    assert resp.status == 404
    assert await resp.text() == "This printer has no chamber light."


@pytest.mark.parametrize("body", [{}, {"on": 1}, {"on": "true"}, {"on": None}, [True], "on"])
async def test_the_light_refuses_a_bad_body(api, body):
    api.coord.async_send_command = AsyncMock(return_value=True)
    resp = await api.client.post(f"{BASE}{LIGHT}", json=body, headers=api.key)
    assert resp.status == 400
    assert await resp.text() == ("Expected {\"on\": true} or {\"on\": false}."
                                 if isinstance(body, dict) else "Expected a JSON object.")
    api.coord.async_send_command.assert_not_awaited()


async def test_drying_sends_what_the_drying_switch_sends(hass, api):
    _report(api, _box())
    switch = _entity(hass, "switch", "SER-1_ace0_drying")
    temp = _entity(hass, "number", "SER-1_ace0_drying_temp")
    hours = _entity(hass, "number", "SER-1_ace0_drying_duration")
    await hass.services.async_call("number", "set_value", {"entity_id": temp, "value": 50},
                                   blocking=True)
    await hass.services.async_call("number", "set_value", {"entity_id": hours, "value": 6},
                                   blocking=True)
    for service in ("turn_on", "turn_off"):
        api.coord._transport.published.clear()
        await hass.services.async_call("switch", service, {"entity_id": switch}, blocking=True)
        by_entity = _sent(api)
        body = ({"box": 0, "action": "start", "temp": 50, "hours": 6} if service == "turn_on"
                else {"box": 0, "action": "stop"})
        api.coord._transport.published.clear()
        resp = await api.client.post(f"{BASE}{DRYING}", json=body, headers=api.key)
        assert resp.status == 204, await resp.text()
        assert _sent(api) == by_entity and len(by_entity) == 1
        assert (await _status(api))["ace"][0]["drying"]["active"] is (service == "turn_on")


async def test_drying_from_the_page_keeps_the_setpoints(hass, api):
    """The page's choice becomes the drying entities' setpoints, as if set there."""
    _report(api, _box())
    api.coord.async_send_command = AsyncMock(return_value=True)
    resp = await api.client.post(f"{BASE}{DRYING}", headers=api.key,
                                 json={"box": 0, "action": "start", "temp": 65, "hours": 12})
    assert resp.status == 204
    api.coord.async_send_command.assert_awaited_once_with(
        "drying_start", target_temp=65, duration=720, box_id=0)
    assert api.coord.drying_temp(0) == 65 and api.coord.drying_hours(0) == 12


async def test_auto_feed_sends_what_the_auto_feed_switch_sends(hass, api):
    _report(api, _box())
    switch = _entity(hass, "switch", "SER-1_ace0_auto_feed")
    for on in (False, True):
        api.coord._transport.published.clear()
        await hass.services.async_call("switch", "turn_on" if on else "turn_off",
                                       {"entity_id": switch}, blocking=True)
        by_entity = _sent(api)
        api.coord._transport.published.clear()
        resp = await api.client.post(f"{BASE}{FEED}", json={"box": 0, "on": on},
                                     headers=api.key)
        assert resp.status == 204, await resp.text()
        assert _sent(api) == by_entity and len(by_entity) == 1
        assert (await _status(api))["ace"][0]["auto_feed"] is on


async def test_a_second_box_is_addressed_by_its_id(api):
    _report(api, _box(0), _box(1))
    api.coord.async_send_command = AsyncMock(return_value=True)
    assert (await api.client.post(f"{BASE}{FEED}", json={"box": 1, "on": True},
                                  headers=api.key)).status == 204
    api.coord.async_send_command.assert_awaited_once_with("auto_feed", on=True, box_id=1)


BAD_DRYING = [
    ({"box": 0, "action": "start", "temp": 30, "hours": 4}, "temperature"),
    ({"box": 0, "action": "start", "temp": 70, "hours": 4}, "temperature"),
    ({"box": 0, "action": "start", "temp": 52, "hours": 4}, "temperature"),
    ({"box": 0, "action": "start", "temp": 55.5, "hours": 4}, "temperature"),
    ({"box": 0, "action": "start", "temp": True, "hours": 4}, "temperature"),
    ({"box": 0, "action": "start", "temp": "55", "hours": 4}, "temperature"),
    ({"box": 0, "action": "start", "hours": 4}, "temperature"),
    ({"box": 0, "action": "start", "temp": 55, "hours": 0}, "time"),
    ({"box": 0, "action": "start", "temp": 55, "hours": 13}, "time"),
    ({"box": 0, "action": "start", "temp": 55, "hours": 2.5}, "time"),
    ({"box": 0, "action": "start", "temp": 55, "hours": None}, "time"),
    ({"box": 0, "action": "start", "temp": 55}, "time"),
    ({"box": 0, "action": "dry", "temp": 55, "hours": 4}, "action"),
    ({"box": 0}, "action"),
    ({"box": 5, "action": "stop"}, "box"),
    ({"box": "0", "action": "stop"}, "box"),
    ({"box": False, "action": "stop"}, "box"),
    ({"action": "stop"}, "box"),
    ([], "body"),
]


@pytest.mark.parametrize(("body", "what"), BAD_DRYING)
async def test_drying_refuses_bad_input(api, body, what):
    _report(api, _box())
    api.coord.async_send_command = AsyncMock(return_value=True)
    resp = await api.client.post(f"{BASE}{DRYING}", json=body, headers=api.key)
    assert resp.status == 400, body
    text = await resp.text()
    expected = {
        "temperature": "The drying temperature must be 35 to 65 °C, in steps of 5.",
        "time": "The drying time must be a whole number of hours from 1 to 12.",
        "action": "The action must be start or stop.",
        "box": "No ACE with that id is attached.",
        "body": "Expected a JSON object.",
    }[what]
    assert text == expected, body
    api.coord.async_send_command.assert_not_awaited()


async def test_drying_refuses_a_detached_box(api):
    _report(api, _box(0), _box(1))
    _report(api, _box(0))
    api.coord.async_send_command = AsyncMock(return_value=True)
    for path, body in ((DRYING, {"box": 1, "action": "stop"}), (FEED, {"box": 1, "on": True})):
        resp = await api.client.post(f"{BASE}{path}", json=body, headers=api.key)
        assert resp.status == 400 and await resp.text() == "No ACE with that id is attached."
    api.coord.async_send_command.assert_not_awaited()


@pytest.mark.parametrize("body", [{"box": 0}, {"box": 0, "on": 1}, {"box": 0, "on": "no"},
                                  {"box": 9, "on": True}, {"on": True}, "x"])
async def test_auto_feed_refuses_bad_input(api, body):
    _report(api, _box())
    api.coord.async_send_command = AsyncMock(return_value=True)
    resp = await api.client.post(f"{BASE}{FEED}", json=body, headers=api.key)
    assert resp.status == 400, body
    api.coord.async_send_command.assert_not_awaited()


async def test_a_bad_json_body_is_refused(api):
    _report(api, _box())
    for path, _ in POSTS:
        resp = await api.client.post(f"{BASE}{path}", data=b"{not json",
                                     headers={**api.key, "Content-Type": "application/json"})
        assert resp.status == 400 and await resp.text() == "Expected a JSON body."


async def test_routes_answer_with_a_printer_in_the_path(api):
    _report(api, _box())
    api.coord.async_send_command = AsyncMock(return_value=True)
    for prefix in ("/SER-1", "/"):
        assert (await api.client.get(f"{BASE}{prefix}{STATUS}", headers=api.key)).status == 200
        resp = await api.client.post(f"{BASE}{prefix}{FEED}", json={"box": 0, "on": True},
                                     headers=api.key)
        assert resp.status == 204, prefix


# --- the page --------------------------------------------------------------------------


def test_the_page_guards_slot_colors():
    page = octo.DEVICE_PAGE
    assert "/^#[0-9a-fA-F]{6}$/.test(value)" in page
    # A color reaches the page only through style.backgroundColor, after the guard.
    assert page.count(".style.backgroundColor = ") == 1
    assert "setAttribute(\"style\"" not in page and ".style.cssText" not in page


def test_the_page_reaches_the_new_routes_only_through_call():
    page = octo.DEVICE_PAGE
    assert page.count("window.fetch(") == 1
    for route in ("api/anycubic/status", "api/anycubic/light", "api/anycubic/ace/drying",
                  "api/anycubic/ace/auto_feed"):
        assert route in page, route
        for line in page.splitlines():
            if route in line:
                assert "call(" in line or "post(" in line, line
    # Every POST goes through post(), which goes through call().
    assert len(re.findall(r'method: "POST"', page)) == 1


def test_the_page_text_for_the_ace_and_the_light():
    page = octo.DEVICE_PAGE
    for text in ("Light on", "Light off", "Start drying", "Stop drying", "Auto-feed",
                 "LOADED", "Empty", "not drying", "humidity", "aria-pressed"):
        assert text in page, text
    assert "n't" not in page.replace("Orca", "")
    # The stepper ranges match the drying entities'.
    for text in ("TEMP_MIN = 35", "TEMP_MAX = 65", "TEMP_STEP = 5", "HOURS_MIN = 1",
                 "HOURS_MAX = 12", "TEMP_DEFAULT = 55", "HOURS_DEFAULT = 4"):
        assert text in page, text
