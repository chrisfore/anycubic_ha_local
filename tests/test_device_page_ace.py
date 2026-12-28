"""The printer page's ACE card and chamber light: the status route, the three buttons' routes
and the page's own guards."""
# ruff: noqa: F811  (the fixtures imported below are named again as test arguments)
import asyncio
import re
from unittest.mock import AsyncMock

import pytest
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from test_octoprint import BASE, OFF_TEXT, _key, _slicer_api, api  # noqa: F401  (api: fixture)
from test_print_actions import (  # noqa: F401  (env and quick_start are fixtures)
    HS_K3,
    _setup,
    env,
    quick_start,
)

from custom_components.anycubic import coordinator as coordinator_module, octoprint as octo
from custom_components.anycubic.anycubic_local.handshake import HandshakeResult
from custom_components.anycubic.const import DOMAIN

# A Kobra X: its changer is built into the toolhead (box -1) and has no dryer.
HS_KX = HandshakeResult("192.168.1.53", 9883, "u", "p", "DEVICE-ID-0004", "20030", "SER-KX",
                        model_name="Anycubic Kobra X")
NOT_SENT = "The printer did not receive the command. Try again."

STATUS = "/api/anycubic/status"
LIGHT = "/api/anycubic/light"
DRYING = "/api/anycubic/ace/drying"
FEED = "/api/anycubic/ace/auto_feed"
SPEED = "/api/anycubic/speed"
ADMIN_TEXT = "Only an administrator can control the printer."

# (path, a body that would succeed on the test printer)
POSTS = (
    (LIGHT, {"on": True}),
    (DRYING, {"box": 0, "action": "start", "temp": 50, "hours": 6}),
    (DRYING, {"box": 0, "action": "stop"}),
    (DRYING, {"box": 0, "action": "start", "temp": 50, "minutes": 95}),
    (FEED, {"box": 0, "on": False}),
    (SPEED, {"mode": "sport"}),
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


def _print(api, mode=2, state="printing") -> None:
    """A running job (the speed can only be changed in one)."""
    api.coord._apply("info", {"state": "busy", "print_speed_mode": mode, "project": {
        "state": state, "task_id": 359026, "pause": 0, "progress": 40,
        "filename": "benchy.gcode"}})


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
        "look": "mountain",
        "light": {"available": True, "on": False},
        "speed": {"mode": None, "available": False,
                  "percent": {"silent": 50, "standard": 100, "sport": 130}},
        "ace": [{
            "id": 0, "name": "ACE 2", "humidity": 28, "temp": 31,
            "drying": {"active": False, "target": 0, "remaining_minutes": 0,
                       "set_temp": 45, "set_hours": 4},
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
    assert box["drying"] == {"active": True, "target": 55, "remaining_minutes": 200,
                             "set_temp": 45, "set_hours": 4}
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
        # The printer's own word between the two: it did that, and then was in the state before
        # it again. A start is only for a dryer known to be off.
        for status in ((1, 0) if service == "turn_on" else (0, 1)):
            _report(api, _box(drying_status={"status": status}))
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


async def test_drying_starts_for_any_time_in_minutes(api):
    """The page's box takes any time. The drying entity counts whole hours, so only a whole
    number of hours becomes its setpoint."""
    _report(api, _box())
    api.coord.async_send_command = AsyncMock(return_value=True)
    for minutes, hours in ((95, 4), (1, 4), (720, 12), (120, 2)):
        for status in (1, 0):
            _report(api, _box(drying_status={"status": status}))
        resp = await api.client.post(f"{BASE}{DRYING}", headers=api.key, json={
            "box": 0, "action": "start", "temp": 50, "minutes": minutes})
        assert resp.status == 204, await resp.text()
        api.coord.async_send_command.assert_awaited_with(
            "drying_start", target_temp=50, duration=minutes, box_id=0)
        assert api.coord.drying_hours(0) == hours
        drying = (await _status(api))["ace"][0]["drying"]
        assert drying["active"] is True and drying["remaining_minutes"] == minutes


@pytest.mark.parametrize("action", ["start", "add"])
@pytest.mark.parametrize("minutes", [0, -5, 721, 1.5, True, "90", None, [30], 2**70])
async def test_drying_refuses_a_bad_number_of_minutes(api, action, minutes):
    _report(api, _box(drying_status={"status": int(action == "add"), "target_temp": 50,
                                     "remain_time": 30}))
    api.coord.async_send_command = AsyncMock(return_value=True)
    resp = await api.client.post(f"{BASE}{DRYING}", headers=api.key, json={
        "box": 0, "action": action, "temp": 50, "minutes": minutes})
    assert resp.status == 400, minutes
    assert await resp.text() == "The drying time must be from 1 minute to 12 hours."
    api.coord.async_send_command.assert_not_awaited()


async def test_a_start_is_not_sent_to_a_dryer_that_runs(hass, api):
    """Seen on an ACE 2: a start sent while it dries turns the dryer off."""
    _report(api, _box(drying_status={"status": 1, "target_temp": 60, "remain_time": 24}))
    api.coord.async_send_command = AsyncMock(return_value=True)
    resp = await api.client.post(f"{BASE}{DRYING}", headers=api.key, json={
        "box": 0, "action": "start", "temp": 60, "hours": 1})
    assert resp.status == 409
    assert await resp.text() == "The dryer is already running. Add time to it instead."
    await hass.services.async_call("switch", "turn_on", {
        "entity_id": _entity(hass, "switch", "SER-1_ace0_drying")}, blocking=True)
    api.coord.async_send_command.assert_not_awaited()
    assert (await _status(api))["ace"][0]["drying"]["active"] is True


class _Dryer:
    """An ACE as the bench showed it (S1 Max, ACE 2, 2026-12-27). It answers a command soon
    with the state asked for, a second or more before it is in it: for `lag` more full reports
    it is still drying after a stop, and for `late` more still off after a start. A start while
    it dries turns it off. `deaf` names a command it does not act on; `unsent` maps one to the
    number of times it does not go out."""

    def __init__(self, api, *, on=True, left=24, temp=60, lag=1, late=1, deaf=(), unsent=None):
        self.api, self.on, self.left, self.temp = api, on, left, temp
        self.lag, self.late, self.deaf, self.unsent = lag, late, deaf, dict(unsent or {})
        self.sent, self.silent = [], False
        self._stopping = self._starting = 0
        self.tell()
        api.coord.async_send_command = self.command
        api.coord._transport.query = self.asked

    def tell(self):
        if self.silent:
            return
        # In the order it happens: a start sent just before a stop shows first.
        on = not self._starting and (self.on or self._stopping > 0)
        if self._starting:
            self._starting -= 1
        elif self._stopping:
            self._stopping -= 1
        _report(self.api, _box(drying_status={
            "status": int(on), "target_temp": self.temp if on else 0,
            "remain_time": self.left if on else 0}))

    def asked(self, msg_type):
        if msg_type == "multiColorBox":
            self.api.coord.hass.loop.call_soon_threadsafe(self.tell)

    async def command(self, name, *, box_id, target_temp=None, duration=None):
        if self.unsent.get(name, 0) > 0:
            self.unsent[name] -= 1
            return False
        self.sent.append((name, target_temp, duration))
        if self.silent:
            return True
        echo = {"status": 0} if name == "drying_stop" else {
            "status": 1, "target_temp": target_temp, "duration": duration, "remain_time": duration}
        # After the first full report asked for, as on the bench.
        self.api.coord.hass.loop.call_later(0.005, _report, self.api, {
            "id": box_id, "drying_status": {**echo, "humidity": 12}})
        if name in self.deaf:
            return True
        if name == "drying_stop" or self.on or self._stopping:
            self.on, self._stopping = False, self.lag if self.on else 0
        else:
            self.on, self.temp, self.left, self._starting = True, target_temp, duration, self.late
        return True


@pytest.fixture
def quick_dryer(monkeypatch):
    monkeypatch.setattr(coordinator_module, "DRYER_ASK_SECONDS", 0.01)
    monkeypatch.setattr(coordinator_module, "DRYER_WAIT_SECONDS", 0.3)


async def _until(done):
    for _ in range(200):
        if done():
            return
        await asyncio.sleep(0.005)
    raise AssertionError("it did not happen in a second")


async def _add(api, minutes=60, **more):
    resp = await api.client.post(f"{BASE}{DRYING}", headers=api.key, json={
        "box": 0, "action": "add", "minutes": minutes, **more})
    return resp.status, await resp.text()


@pytest.mark.parametrize("lag", [0, 1, 4])
async def test_adding_time_stops_the_dryer_then_starts_it_for_longer(api, quick_dryer, lag):
    """Stopped, seen to be off, then started with what was left and what was added, at the
    temperature it had."""
    dryer = _Dryer(api, left=24, temp=60, lag=lag)
    api.coord.set_drying_temp(0, 45)
    assert await _add(api, 90) == (204, "")
    assert dryer.sent == [("drying_stop", None, None), ("drying_start", 60, 114)]
    assert dryer.on and dryer.left == 114
    drying = (await _status(api))["ace"][0]["drying"]
    assert drying["active"] is True and drying["remaining_minutes"] == 114
    # The saved setpoints are for the next start, not for this one.
    assert api.coord.drying_temp(0) == 45 and api.coord.drying_hours(0) == 4


async def test_adding_time_stays_within_twelve_hours(api, quick_dryer):
    dryer = _Dryer(api, left=700)
    status, text = await _add(api, 21)
    assert (status, text) == (400, "The dryer can run for 12 hours at most: 20 min can be added.")
    assert dryer.sent == [] and dryer.on
    assert (await _add(api, 20))[0] == 204 and dryer.left == 720


@pytest.mark.parametrize("report", [
    {"status": 0, "target_temp": 0, "remain_time": 0},
    {"status": 1, "target_temp": 60},
    {"status": 1, "target_temp": 60, "remain_time": 2**70},
    {"status": 1, "remain_time": 24},
    {"status": 1, "target_temp": 400, "remain_time": 24},
    {"status": 1, "target_temp": "60", "remain_time": 24}])
async def test_adding_time_needs_a_dryer_that_says_how_it_runs(api, quick_dryer, report):
    """Nothing is stopped when the time left or the temperature to go on with is not known."""
    _report(api, _box(drying_status=report))
    api.coord.async_send_command = AsyncMock(return_value=True)
    status, text = await _add(api)
    assert status == 409
    assert text == ("The dryer is not running." if report["status"] == 0 else
                    "The dryer did not say how it runs. Try again.")
    api.coord.async_send_command.assert_not_awaited()


async def test_adding_time_to_a_dryer_that_does_not_stop(api, quick_dryer, caplog):
    """Never a start to a dryer not seen to be off; and it was told to stop, so say that."""
    dryer = _Dryer(api, deaf=("drying_stop",))
    assert await _add(api) == (502, "The dryer was told to stop to add the time, and did not "
                                    "answer. It may be off: check it.")
    assert dryer.sent == [("drying_stop", None, None)] and dryer.on
    assert "may be off" in caplog.text


@pytest.mark.parametrize("fault", [{"deaf": ("drying_start",)}, {"unsent": {"drying_start": 999}}])
async def test_adding_time_says_so_when_the_dryer_stays_off(api, quick_dryer, fault, caplog):
    dryer = _Dryer(api, **fault)
    assert await _add(api) == (
        502, "The dryer stopped and did not start again. Press Start drying.")
    assert not dryer.on and "did not start again" in caplog.text
    assert (await _status(api))["ace"][0]["drying"]["active"] is False


async def test_adding_time_tries_the_start_again_when_it_is_not_sent(api, quick_dryer):
    dryer = _Dryer(api, unsent={"drying_start": 3})
    assert await _add(api) == (204, "")
    assert dryer.on and dryer.left == 84


async def test_adding_time_when_the_stop_is_not_sent(api, quick_dryer):
    dryer = _Dryer(api, unsent={"drying_stop": 1})
    assert await _add(api) == (502, NOT_SENT)
    assert dryer.on and dryer.sent == []


async def test_adding_time_goes_on_when_asking_fails(api, quick_dryer):
    """A question that raises between the stop and the start must not leave the dryer off."""
    dryer = _Dryer(api)
    asked, count = dryer.asked, []

    def query(msg_type):
        count.append(1)
        if len(count) % 2:
            raise OSError("no route")
        asked(msg_type)

    api.coord._transport.query = query
    assert (await _add(api))[0] == 204 and dryer.on


async def _dry(api, action, **more):
    resp = await api.client.post(f"{BASE}{DRYING}", headers=api.key,
                                 json={"box": 0, "action": action, **more})
    return resp.status, await resp.text()


@pytest.mark.parametrize("late", [0, 1, 3, 6])
async def test_time_added_right_after_a_start(api, quick_dryer, late):
    """The box still says off for a while after a start. That off is not the stop's."""
    dryer = _Dryer(api, on=False, late=late, lag=2)
    assert (await _dry(api, "start", temp=50, minutes=240))[0] == 204
    assert await _add(api, 60) == (204, "")
    assert dryer.sent == [("drying_start", 50, 240), ("drying_stop", None, None),
                          ("drying_start", 50, 300)]
    assert dryer.on and dryer.left == 300


@pytest.mark.parametrize("lag", [0, 1, 4])
async def test_a_start_right_after_a_stop_waits_until_the_dryer_is_off(hass, api, quick_dryer, lag):
    dryer = _Dryer(api, lag=lag)
    assert (await _dry(api, "stop"))[0] == 204
    assert (await _dry(api, "start", temp=50, hours=2))[0] == 204
    assert dryer.on and dryer.left == 120
    # The same from Home Assistant's switch.
    switch = {"entity_id": _entity(hass, "switch", "SER-1_ace0_drying")}
    for service in ("turn_off", "turn_on"):
        await hass.services.async_call("switch", service, switch, blocking=True)
    assert dryer.on and dryer.left == 120 and len(dryer.sent) == 4


async def test_a_stop_right_after_a_start_ends_with_the_dryer_off(api, quick_dryer):
    dryer = _Dryer(api, on=False, late=3)
    assert (await _dry(api, "start", temp=50, hours=2))[0] == 204
    assert (await _dry(api, "stop"))[0] == 204
    assert not dryer.on
    assert (await _dry(api, "start", temp=50, hours=3))[0] == 204
    assert dryer.on and dryer.left == 180


async def test_a_stop_is_sent_to_a_dryer_that_does_not_answer(api, quick_dryer):
    dryer = _Dryer(api, on=False)
    dryer.silent = True
    assert (await _dry(api, "start", temp=50, hours=2))[0] == 204
    assert (await _dry(api, "stop"))[0] == 204
    assert [name for name, *_ in dryer.sent] == ["drying_start", "drying_stop"]
    # A start is not: the dryer may still be running.
    assert await _dry(api, "start", temp=50, hours=2) == (
        409, "The dryer did not say how it runs. Try again.")
    assert len(dryer.sent) == 2


async def test_dryer_commands_go_one_at_a_time(api, quick_dryer):
    """Two pages, or a page and an automation, at once: each waits for the one before it."""
    dryer = _Dryer(api, lag=3)
    assert [status for status, _ in await asyncio.gather(_add(api), _add(api))] == [204, 204]
    assert dryer.on and dryer.left == 24 + 60 + 60
    adding = asyncio.ensure_future(_add(api))
    await asyncio.sleep(0.02)
    assert (await _dry(api, "stop"))[0] == 204
    assert (await adding)[0] == 204 and not dryer.on
    both = await asyncio.gather(_dry(api, "start", temp=50, hours=2),
                                _dry(api, "start", temp=50, hours=2))
    assert sorted(status for status, _ in both) == [204, 409] and dryer.on


async def test_a_slicer_that_hangs_up_does_not_leave_the_dryer_off(api, quick_dryer):
    """The page closed between the stop and the start: the start still goes out."""
    dryer = _Dryer(api, lag=5)
    task = api.coord.hass.async_create_task(api.coord.async_add_drying_time(0, 60))
    await _until(lambda: dryer.sent)
    assert dryer.sent == [("drying_stop", None, None)]
    task.cancel()
    await asyncio.sleep(0.3)
    assert dryer.on and dryer.left == 84


async def test_unloading_waits_for_a_dryer_that_is_off_to_add_time(api, quick_dryer):
    dryer = _Dryer(api, lag=5)
    adding = asyncio.ensure_future(_add(api))
    await _until(lambda: dryer.sent)
    assert dryer.sent == [("drying_stop", None, None)]
    await api.coord.async_shutdown()
    assert dryer.on and dryer.left == 84
    assert (await adding)[0] == 204


async def test_the_switch_turned_on_while_its_stop_waits_ends_on(hass, api, quick_dryer):
    """On, off and on again: the last word counts, though the switch still shows on."""
    dryer = _Dryer(api, on=False, late=5)
    switch = {"entity_id": _entity(hass, "switch", "SER-1_ace0_drying")}
    await hass.services.async_call("switch", "turn_on", switch, blocking=True)
    off = asyncio.ensure_future(hass.services.async_call("switch", "turn_off", switch, blocking=True))
    await asyncio.sleep(0.01)
    await hass.services.async_call("switch", "turn_on", switch, blocking=True)
    await off
    assert dryer.on and [name for name, *_ in dryer.sent] == [
        "drying_start", "drying_stop", "drying_start"]


async def test_the_switch_turned_on_after_a_late_report_still_starts(hass, api, quick_dryer):
    """A poll answered just after a stop still says on, and the switch shows that."""
    dryer = _Dryer(api, lag=3)
    switch = {"entity_id": _entity(hass, "switch", "SER-1_ace0_drying")}
    await hass.services.async_call("switch", "turn_off", switch, blocking=True)
    dryer.tell()
    assert hass.states.get(switch["entity_id"]) and api.coord.data.ace[0].drying_active is True
    await hass.services.async_call("switch", "turn_on", switch, blocking=True)
    assert dryer.on and [name for name, *_ in dryer.sent] == ["drying_stop", "drying_start"]


@pytest.mark.parametrize("service", ["turn_on", "turn_off"])
async def test_the_switch_says_so_when_the_command_is_not_sent(hass, api, quick_dryer, service):
    dryer = _Dryer(api, on=service == "turn_off", unsent={"drying_start": 1, "drying_stop": 1})
    switch = {"entity_id": _entity(hass, "switch", "SER-1_ace0_drying")}
    with pytest.raises(HomeAssistantError, match="did not receive the command"):
        await hass.services.async_call("switch", service, switch, blocking=True)
    assert api.coord.data.ace[0].drying_active is dryer.on is (service == "turn_off")


async def test_no_start_is_sent_blind_however_often_it_is_asked(api, quick_dryer):
    """A stop that got lost, and a box that says nothing: it may still run, so a start could
    turn it off. Once it reports again, how it reports itself is how it is."""
    dryer = _Dryer(api, deaf=("drying_stop",))
    dryer.silent = True
    assert (await _dry(api, "stop"))[0] == 204
    for _ in range(3):
        assert await _dry(api, "start", temp=50, hours=2) == (
            409, "The dryer did not say how it runs. Try again.")
    dryer.silent = False
    assert await _dry(api, "start", temp=50, hours=2) == (
        409, "The dryer is already running. Add time to it instead.")
    assert [name for name, *_ in dryer.sent] == ["drying_stop"] and dryer.on


async def test_adding_time_does_not_say_off_when_the_box_goes_silent(api, quick_dryer, caplog):
    """The start was sent and may have worked: Start drying could then turn the dryer off."""
    dryer = _Dryer(api)
    command = dryer.command

    async def then_silent(name, **more):
        sent = await command(name, **more)
        dryer.silent = name == "drying_start"
        return sent

    api.coord.async_send_command = then_silent
    assert await _add(api) == (502, "The dryer was started again for the longer time, and did "
                                    "not answer. It may be off: check it.")
    assert "may be off" in caplog.text
    assert (await _dry(api, "start", temp=50, hours=2))[0] == 409
    assert dryer.on and len(dryer.sent) == 2


async def test_a_start_the_dryer_ignored_can_be_sent_again(api, quick_dryer):
    dryer = _Dryer(api, on=False, deaf=("drying_start",))
    assert (await _dry(api, "start", temp=50, hours=2))[0] == 204
    dryer.deaf = ()
    assert await _dry(api, "start", temp=50, hours=3) == (204, "")
    assert dryer.on and dryer.left == 180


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
    ({"box": 0, "action": "start", "temp": 55, "hours": True}, "time"),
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
        "action": "The action must be start, add or stop.",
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


# --- the print speed -------------------------------------------------------------------


@pytest.mark.parametrize(("wire", "mode"), [(1, "silent"), (2, "standard"), (3, "sport"),
                                            (0, None), (9, None), (None, None), ("2", None),
                                            (True, None), ([1], None)])
async def test_the_status_names_the_speed(api, wire, mode):
    _print(api, mode=wire)
    speed = (await _status(api))["speed"]
    assert speed["mode"] == mode and speed["available"] is True


async def test_the_speed_percents_are_only_given_where_they_were_measured(hass, api):
    assert (await _status(api))["speed"]["percent"] == {"silent": 50, "standard": 100,
                                                        "sport": 130}
    await _setup(hass, hs=HS_K3, options={"slicer_api": True})
    assert (await _status(api, prefix="/SER-K3"))["speed"]["percent"] is None


async def test_the_speed_sends_what_the_speed_entity_sends(hass, api):
    entity_id = _entity(hass, "select", "SER-1_speed_mode")
    for mode in ("silent", "standard", "sport"):
        _print(api)
        api.coord._transport.published.clear()
        await hass.services.async_call("select", "select_option",
                                       {"entity_id": entity_id, "option": mode}, blocking=True)
        by_entity = _sent(api)
        _print(api)
        api.coord._transport.published.clear()
        resp = await api.client.post(f"{BASE}{SPEED}", json={"mode": mode}, headers=api.key)
        assert resp.status == 204, await resp.text()
        assert _sent(api) == by_entity and len(by_entity) == 1
        assert by_entity[0][1]["data"]["taskid"] == "359026"


async def test_the_speed_changes_only_when_the_printer_says_so(api):
    """A printer that ignores the change must not read as changed (issue #29)."""
    _print(api)
    resp = await api.client.post(f"{BASE}{SPEED}", json={"mode": "sport"}, headers=api.key)
    assert resp.status == 204
    assert (await _status(api))["speed"]["mode"] == "standard"
    # The printer's answer, as captured on an S1 Max.
    api.coord._apply("print", {"taskid": "359026", "settings": {"print_speed_mode": 3}})
    assert (await _status(api))["speed"]["mode"] == "sport"


async def test_the_speed_is_refused_with_no_print(api):
    api.coord._apply("info", {"state": "free", "project": None})
    api.coord.async_send_command = AsyncMock(return_value=True)
    resp = await api.client.post(f"{BASE}{SPEED}", json={"mode": "sport"}, headers=api.key)
    assert resp.status == 409
    assert await resp.text() == ("The printer only accepts speed changes while a print is"
                                 " running.")
    api.coord.async_send_command.assert_not_awaited()


@pytest.mark.parametrize("body", [{}, {"mode": 3}, {"mode": "SPORT"}, {"mode": "fast"},
                                  {"mode": None}, {"mode": ["sport"]}, ["sport"], "sport"])
async def test_the_speed_refuses_a_bad_body(api, body):
    _print(api)
    api.coord.async_send_command = AsyncMock(return_value=True)
    resp = await api.client.post(f"{BASE}{SPEED}", json=body, headers=api.key)
    assert resp.status == 400
    assert await resp.text() == ("The speed must be silent, standard or sport."
                                 if isinstance(body, dict) else "Expected a JSON object.")
    api.coord.async_send_command.assert_not_awaited()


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
                  "api/anycubic/ace/auto_feed", "api/anycubic/speed",
                  "api/anycubic/look"):
        assert route in page, route
        for line in page.splitlines():
            if route in line:
                assert "ask(" in line or "post(" in line, line
    # Every POST goes through post(), which goes through call().
    assert len(re.findall(r'method: "POST"', page)) == 1


def test_the_page_text_for_the_ace_and_the_light():
    page = octo.DEVICE_PAGE
    for text in ("Start drying", "Stop drying", "Auto Feed", "What Auto Feed does",
                 "LOADED", "Empty", "not drying", "humidity", "aria-pressed"):
        assert text in page, text
    assert "n't" not in page.replace("Orca", "")
    # The stepper ranges match the drying entities'.
    for text in ("TEMP_MIN = 35", "TEMP_MAX = 65", "TEMP_STEP = 5", "HOURS_MIN = 1",
                 "HOURS_MAX = 12", "TEMP_DEFAULT = 45", "HOURS_DEFAULT = 4"):
        assert text in page, text


def test_the_light_is_a_switch_like_auto_feed():
    """U7: the word Light and a switch; the switch's position and color show the state, and
    no On or Off text is on the button."""
    page = octo.DEVICE_PAGE
    tag = re.search(r'<button[^>]*id="light"[^>]*>(.*?)</button>', page)
    assert tag, "no light button"
    opening = tag.group(0)[:tag.group(0).index(">") + 1]
    for attr in ('type="button"', 'class="lightctl"', 'aria-pressed="false"',
                 'aria-label="Light"', "hidden"):
        assert attr in opening, attr
    assert tag.group(1) == '<span>Light</span><span class="switch"></span>'
    for text in ("Light on", "Light off", ">On<", ">Off<", '"On"', '"Off"'):
        assert text not in page, text
    # The state is set on aria-pressed from the status, as Auto Feed's is.
    begin = page.index("  function showStatus(doc) {")
    body = page[begin:page.index("\n  }\n", begin)]
    assert 'lamp.setAttribute("aria-pressed", lightOn ? "true" : "false");' in body
    assert "lamp.textContent" not in body and "lamp.className" not in body
    # It reuses the Auto Feed switch's look: no new colors, the old yellow is gone.
    assert '.lightctl[aria-pressed="true"] .switch' in page
    assert "button.light.on" not in page and "#fff3c4" not in page
    # A click still asks for the opposite state through post().
    assert 'post("api/anycubic/light", { on: lightOn !== true });' in page


# --- fix round (security review) ------------------------------------------------------


async def test_the_status_carries_the_stored_drying_setpoints(hass, api):
    """The page's steppers start where the drying number entities are, so a Start that
    nobody adjusted leaves the saved setpoints as they are."""
    _report(api, _box(0), _box(1))
    temp = _entity(hass, "number", "SER-1_ace0_drying_temp")
    hours = _entity(hass, "number", "SER-1_ace0_drying_duration")
    await hass.services.async_call("number", "set_value", {"entity_id": temp, "value": 60},
                                   blocking=True)
    await hass.services.async_call("number", "set_value", {"entity_id": hours, "value": 7},
                                   blocking=True)
    boxes = (await _status(api))["ace"]
    assert (boxes[0]["drying"]["set_temp"], boxes[0]["drying"]["set_hours"]) == (60, 7)
    assert (boxes[1]["drying"]["set_temp"], boxes[1]["drying"]["set_hours"]) == (45, 4)


@pytest.mark.parametrize(("path", "body"), POSTS)
async def test_a_command_that_was_not_sent_is_502_and_changes_nothing(api, path, body):
    _report(api, _box(drying_status={"status": 0}))
    api.coord._apply("light", {"lights": [{"type": 2, "status": 0, "brightness": 0}]})
    _print(api)
    api.coord.async_send_command = AsyncMock(return_value=False)
    before = await _status(api)
    setpoints = (api.coord.drying_temp(0), api.coord.drying_hours(0))
    if body.get("action") == "stop":
        api.coord.data.ace[0].drying_active = True
        before = await _status(api)
    resp = await api.client.post(f"{BASE}{path}", json=body, headers=api.key)
    assert resp.status == 502 and await resp.text() == NOT_SENT
    api.coord.async_send_command.assert_awaited_once()
    assert await _status(api) == before
    assert (api.coord.drying_temp(0), api.coord.drying_hours(0)) == setpoints


async def test_a_command_with_no_transport_is_502(api):
    _report(api, _box())
    api.coord._transport = None
    resp = await api.client.post(f"{BASE}{LIGHT}", json={"on": True}, headers=api.key)
    assert resp.status == 502 and await resp.text() == NOT_SENT
    assert api.coord.data.light.on is False


async def test_huge_numbers_from_the_printer_are_null(api):
    _report(api, _box())
    box = api.coord.data.ace[0]
    for big in (2**70, 10**6 + 1, 2**64):
        box.humidity = box.temp = box.drying_target = box.drying_remaining = big
        box.loaded_slot = big
        box.slots[0].remaining = big
        box.slots[0].index = big
        doc = (await _status(api))["ace"][0]
        assert doc["humidity"] is None and doc["temp"] is None, big
        assert doc["drying"]["target"] is None and doc["drying"]["remaining_minutes"] is None
        assert doc["loaded_slot"] is None
        assert None in [slot["index"] for slot in doc["slots"]]
    api.coord._apply("info", {"state": "busy", "project": {
        "state": "printing", "filename": "benchy.gcode", "progress": 40,
        "remain_time": 2**70, "print_time": 2**70, "curr_layer": 2**70,
        "total_layers": 2**70}})
    resp = await api.client.get(f"{BASE}/api/job", headers=api.key)
    assert resp.status == 200
    own = (await resp.json())["anycubic"]
    assert own["layer"] is None and own["left_minutes"] is None


async def test_drying_on_a_unit_with_no_dryer_is_refused(hass, api):
    await _setup(hass, hs=HS_KX, options={"slicer_api": True})
    coord = next(entry.runtime_data for entry in hass.config_entries.async_entries(DOMAIN)
                 if entry.unique_id == "SER-KX")
    coord._apply("info", {"state": "free", "project": None})
    coord._apply("multiColorBox", {"multi_color_box": [_box(-1)]})
    coord.async_send_command = AsyncMock(return_value=True)
    doc = await _status(api, prefix="/SER-KX")
    assert doc["ace"][0]["drying"] is None and doc["ace"][0]["humidity"] is None
    for body in ({"box": -1, "action": "start", "temp": 50, "hours": 2},
                 {"box": -1, "action": "stop"}):
        resp = await api.client.post(f"{BASE}/SER-KX{DRYING}", json=body, headers=api.key)
        assert resp.status == 400 and await resp.text() == "This unit has no dryer."
    coord.async_send_command.assert_not_awaited()
    resp = await api.client.post(f"{BASE}/SER-KX{FEED}", json={"box": -1, "on": False},
                                 headers=api.key)
    assert resp.status == 204
    coord.async_send_command.assert_awaited_once_with("auto_feed", on=False, box_id=-1)


async def test_drying_changes_only_the_named_box(api):
    _report(api, _box(0), _box(1))
    api.coord.async_send_command = AsyncMock(return_value=True)
    resp = await api.client.post(f"{BASE}{DRYING}", headers=api.key,
                                 json={"box": 1, "action": "start", "temp": 50, "hours": 2})
    assert resp.status == 204
    boxes = {box.id: box for box in api.coord.data.ace}
    assert boxes[1].drying_active is True and boxes[0].drying_active is False
    assert (api.coord.drying_temp(0), api.coord.drying_hours(0)) == (45, 4)
    assert (api.coord.drying_temp(1), api.coord.drying_hours(1)) == (50, 2)


def test_the_page_sends_one_request_at_a_time():
    page = octo.DEVICE_PAGE
    begin = page.index("  function post(rel, body, limit) {")
    body = page[begin:page.index("\n  }\n", begin)]
    assert "if (inFlight || stopped) { return; }" in body
    assert "inFlight = true;" in body and "inFlight = false;" in body


def test_the_page_keeps_a_refusal_on_screen():
    page = octo.DEVICE_PAGE
    assert "ACTION_MESSAGE_MS = 8000" in page
    # A poll clears only a message that is not a button's answer, or one that is old.
    assert "Date.now() - actionAt >= ACTION_MESSAGE_MS" in page
