"""The printer page OrcaSlicer's Device tab opens at the Host URL, and the camera endpoint it uses."""
# ruff: noqa: F811  (the fixtures imported below are named again as test arguments)
import re

from homeassistant.components.camera.helper import get_camera_from_entity_id
from homeassistant.helpers import entity_registry as er
from test_octoprint import BASE, ON, _key, _slicer_api, api  # noqa: F401  (api: fixture)
from test_print_actions import (  # noqa: F401  (env and quick_start are fixtures)
    HS,
    _setup,
    env,
    quick_start,
)

from custom_components.anycubic import octoprint as octo
from custom_components.anycubic.anycubic_local.handshake import HandshakeResult
from custom_components.anycubic.const import (
    CAMERA_SOURCE_RINKHALS,
    CONF_CAMERA_SOURCE,
    DOMAIN,
)

PAGE_PATHS = (BASE, f"{BASE}/", f"{BASE}/SER-1", f"{BASE}/SER-1/")
CAMERA = "/api/anycubic/camera"
# A model with no camera of its own.
HS_NO_CAMERA = HandshakeResult("192.168.1.52", 9883, "u", "p", "DEVICE-ID-0003", "20021",
                               "SER-K2", model_name="Anycubic Kobra 2 Pro")


def _name(hass, entry, title="Workshop Kobra") -> None:
    hass.config_entries.async_update_entry(entry, title=title)


# --- the page --------------------------------------------------------------------------


async def test_the_page_answers_without_a_token(hass, api):
    _name(hass, api.entry)
    for path in PAGE_PATHS:
        resp = await api.client.get(path)
        assert resp.status == 200, path
        assert resp.headers["Content-Type"] == "text/html; charset=utf-8", path
        body = await resp.text()
        assert "<html" in body
        for secret in ("Workshop Kobra", "SER-1", "printer.example", HS.broker_host, HS.device_id,
                       api.key["X-Api-Key"]):
            assert secret not in body, (path, secret)


async def test_the_page_answers_with_the_option_off(hass, api):
    _slicer_api(hass, api.entry, False)
    await hass.async_block_till_done()
    for path in PAGE_PATHS:
        assert (await api.client.get(path)).status == 200, path


async def test_the_page_headers(api):
    nonces = set()
    for path in PAGE_PATHS:
        resp = await api.client.get(path)
        headers = resp.headers
        assert headers["Cache-Control"] == "no-store"
        assert headers["X-Content-Type-Options"] == "nosniff"
        assert headers["Referrer-Policy"] == "no-referrer"
        csp = headers["Content-Security-Policy"]
        directives = {part.split()[0]: part.split()[1:]
                      for part in (p.strip() for p in csp.split(";")) if part}
        assert directives["default-src"] == ["'none'"]
        for name in ("connect-src", "img-src", "media-src"):
            assert directives[name] == ["'self'"], name
        nonce = re.fullmatch(r"'nonce-([A-Za-z0-9_-]{16,})'", directives["script-src"][0])
        assert nonce and directives["script-src"] == [nonce.group(0)]
        assert directives["style-src"] == [nonce.group(0)]
        assert "unsafe-inline" not in csp and "http" not in csp
        body = await resp.text()
        value = nonce.group(1)
        scripts = re.findall(r"<script\b([^>]*)>", body)
        styles = re.findall(r"<style\b([^>]*)>", body)
        assert scripts and styles
        for attrs in scripts + styles:
            assert f'nonce="{value}"' in attrs, attrs
        nonces.add(value)
    assert len(nonces) == len(PAGE_PATHS), "the nonce is new for each response"


def test_the_page_uses_only_relative_addresses():
    page = octo.DEVICE_PAGE
    assert "http" not in page.lower()
    assert "//" not in re.sub(r"<!--.*?-->", "", page, flags=re.S).replace("://", ""), \
        "no protocol-relative address"
    # Data is put on the page as text only.
    assert "innerHTML" not in page and "outerHTML" not in page
    assert "insertAdjacentHTML" not in page and "document.write" not in page
    # Embedded web views may suppress the browser's own dialog.
    assert "confirm(" not in page and "alert(" not in page


def test_the_page_text_is_plain():
    page = octo.DEVICE_PAGE
    for text in ("Open this page from OrcaSlicer's Device tab, with the API key set.",
                 "Stop this print?", "Keep printing", "Idle", "Pause", "Resume", "Stop"):
        assert text in page, text
    assert "n't" not in page.replace("Orca", "")


async def test_the_api_routes_are_not_shadowed(api):
    for path in (f"{BASE}/api/version", f"{BASE}/SER-1/api/job", f"{BASE}//api/printer",
                 f"{BASE}/SER-1/api/anycubic/camera", f"{BASE}{CAMERA}"):
        assert (await api.client.get(path)).status == 401, path
        assert (await api.client.get(path, headers=api.key)).status == 200, path


# --- the job document's own fields -----------------------------------------------------


async def test_the_job_document_names_the_printer(hass, api):
    _name(hass, api.entry)
    api.coord._apply("info", {"state": "busy", "project": {
        "state": "printing", "filename": "benchy.gcode", "progress": 40,
        "remain_time": 30, "print_time": 20, "curr_layer": 61, "total_layers": 145}})
    job = await (await api.client.get(f"{BASE}/api/job", headers=api.key)).json()
    assert job["anycubic"] == {"name": "Workshop Kobra", "layer": 61, "layers": 145,
                               "elapsed_minutes": 20, "left_minutes": 30}
    api.coord._apply("info", {"state": "free", "project": None})
    job = await (await api.client.get(f"{BASE}/api/job", headers=api.key)).json()
    assert job["anycubic"] == {"name": "Workshop Kobra", "layer": None, "layers": None,
                               "elapsed_minutes": None, "left_minutes": None}


# --- the camera endpoint ---------------------------------------------------------------


def _camera_id(hass, serial="SER-1"):
    return er.async_get(hass).async_get_entity_id("camera", DOMAIN, f"{serial}_camera")


def _proxy(hass, entity_id) -> str:
    token = hass.states.get(entity_id).attributes["access_token"]
    return f"/api/camera_proxy_stream/{entity_id}?token={token}"


async def test_the_camera_needs_a_token(api):
    for path in (f"{BASE}{CAMERA}", f"{BASE}/SER-1{CAMERA}", f"{BASE}/{CAMERA}"):
        assert (await api.client.get(path)).status == 401, path
        bad = await api.client.get(path, headers={"X-Api-Key": "nope"})
        assert bad.status == 401, path


async def test_the_camera_is_404_when_the_option_is_off(hass, api, hass_read_only_user):
    _slicer_api(hass, api.entry, False)
    await hass.async_block_till_done()
    read_only = await _key(hass, hass_read_only_user)
    for key in (api.key, read_only):
        for path in (f"{BASE}{CAMERA}", f"{BASE}/SER-1{CAMERA}"):
            resp = await api.client.get(path, headers=key)
            assert resp.status == 404, path
            text = await resp.text()
            assert text == octo.SLICER_API_OFF
            assert "camera_proxy" not in text


async def test_the_camera_url_for_an_admin_and_a_read_only_user(hass, api,
                                                                hass_read_only_user):
    entity_id = _camera_id(hass)
    assert entity_id is not None
    read_only = await _key(hass, hass_read_only_user)
    for key in (api.key, read_only):
        resp = await api.client.get(f"{BASE}{CAMERA}", headers=key)
        assert resp.status == 200
        assert resp.headers["Cache-Control"] == "no-store"
        assert await resp.json() == {"url": _proxy(hass, entity_id),
                                     "source": "Printer camera"}


async def test_the_camera_url_carries_the_current_token(hass, api):
    entity_id = _camera_id(hass)
    before = (await (await api.client.get(f"{BASE}{CAMERA}", headers=api.key)).json())["url"]
    camera = get_camera_from_entity_id(hass, entity_id)
    camera.async_update_token()
    camera.async_write_ha_state()
    after = (await (await api.client.get(f"{BASE}{CAMERA}", headers=api.key)).json())["url"]
    assert after != before
    assert after == _proxy(hass, entity_id)
    assert after.endswith(camera.access_tokens[-1])


async def test_the_camera_url_opens_the_stream(hass, api):
    """The address given is one Home Assistant's camera proxy accepts with no login."""
    url = (await (await api.client.get(f"{BASE}{CAMERA}", headers=api.key)).json())["url"]
    entity_id = _camera_id(hass)
    camera = get_camera_from_entity_id(hass, entity_id)
    assert url.split("token=")[1] in camera.access_tokens


async def test_the_camera_is_null_without_a_camera(hass, hass_client_no_auth,
                                                  hass_admin_user):
    await _setup(hass, HS_NO_CAMERA, options=ON)
    assert _camera_id(hass, "SER-K2") is None
    client = await hass_client_no_auth()
    key = await _key(hass, hass_admin_user)
    resp = await client.get(f"{BASE}{CAMERA}", headers=key)
    assert resp.status == 200
    assert await resp.json() == {"url": None}


async def test_the_camera_is_null_when_its_entity_is_disabled(hass, api):
    entity_id = _camera_id(hass)
    er.async_get(hass).async_update_entity(entity_id,
                                           disabled_by=er.RegistryEntryDisabler.USER)
    await hass.async_block_till_done()
    resp = await api.client.get(f"{BASE}{CAMERA}", headers=api.key)
    assert resp.status == 200
    assert await resp.json() == {"url": None}


async def test_the_camera_follows_the_printer_and_its_source(hass, hass_client_no_auth,
                                                            hass_admin_user):
    await _setup(hass, options=ON)
    await _setup(hass, HS_NO_CAMERA, options={CONF_CAMERA_SOURCE: CAMERA_SOURCE_RINKHALS, **ON})
    client = await hass_client_no_auth()
    key = await _key(hass, hass_admin_user)
    rinkhals = _camera_id(hass, "SER-K2")
    stock = _camera_id(hass, "SER-1")
    assert rinkhals and stock and rinkhals != stock
    body = await (await client.get(f"{BASE}/SER-K2{CAMERA}", headers=key)).json()
    assert body == {"url": _proxy(hass, rinkhals), "source": "Rinkhals camera"}
    body = await (await client.get(f"{BASE}/SER-1{CAMERA}", headers=key)).json()
    assert body == {"url": _proxy(hass, stock), "source": "Printer camera"}
    # Two printers and none named: the API's own answer.
    resp = await client.get(f"{BASE}{CAMERA}", headers=key)
    assert resp.status == 409


async def test_job_times_are_in_seconds(api):
    """OctoPrint gives times in seconds; the printer reports minutes."""
    api.coord._apply("info", {"state": "busy", "project": {
        "state": "printing", "filename": "benchy.gcode", "progress": 40,
        "remain_time": 30, "print_time": 20}})
    job = await (await api.client.get(f"{BASE}/api/job", headers=api.key)).json()
    assert job["progress"]["printTime"] == 1200
    assert job["progress"]["printTimeLeft"] == 1800
    assert job["job"]["estimatedPrintTime"] == 3000
    api.coord._apply("info", {"state": "free", "project": None})
    job = await (await api.client.get(f"{BASE}/api/job", headers=api.key)).json()
    assert job["progress"]["printTime"] is None and job["progress"]["printTimeLeft"] is None


async def test_the_refusal_text_for_a_user_who_is_not_an_administrator(hass, api,
                                                                       hass_read_only_user):
    key = await _key(hass, hass_read_only_user)
    resp = await api.client.post(f"{BASE}/api/job", json={"command": "cancel"}, headers=key)
    assert resp.status == 403
    assert await resp.text() == "Only an administrator can control the printer."


# --- security review fixes -------------------------------------------------------------


def test_the_page_never_calls_the_api_without_the_key():
    """A keyless call is a failed login to Home Assistant (and can ban the PC): the page
    waits for OrcaSlicer's fetch wrapper, and stops for good on a 401."""
    page = octo.DEVICE_PAGE
    # The native fetch is told apart from OrcaSlicer's wrapper, whichever loads first.
    assert "var nativeFetch = window.fetch;" in page
    assert "[native code]" in page
    assert "waitForKey(start);" in page
    assert "KEY_WAIT_TRIES = 20" in page and "KEY_WAIT_MS = 250" in page
    # Nothing calls the API but call(), and call() refuses once stopped or with no key.
    assert page.count("window.fetch(") == 1
    assert "if (stopped || !keyed()) {" in page
    # A 401 anywhere stops polling and camera refreshes for good.
    # (the job and printer polls, the camera and the buttons)
    assert page.count("status === 401) { stop(); return null; }") == 4
    assert "function stop()" in page and "stopped = true;" in page
    assert "window.clearInterval(" in page


def test_the_page_takes_only_a_camera_proxy_address():
    page = octo.DEVICE_PAGE
    assert 'url.indexOf("/api/camera_proxy_stream/") !== 0' in page
    assert "Camera unavailable" in page


async def test_the_page_csp_closes_framing_base_and_forms(api):
    csp = (await api.client.get(BASE)).headers["Content-Security-Policy"]
    directives = {p.split()[0]: p.split()[1:] for p in (x.strip() for x in csp.split(";")) if p}
    assert directives["frame-ancestors"] == ["'self'"]
    assert directives["base-uri"] == ["'none'"]
    assert directives["form-action"] == ["'none'"]


async def test_the_camera_needs_read_permission_on_the_entity(hass, api):
    user = await hass.auth.async_create_user("nobody", group_ids=[])
    entity_id = _camera_id(hass)
    assert not user.permissions.check_entity(entity_id, "read")
    key = await _key(hass, user)
    resp = await api.client.get(f"{BASE}{CAMERA}", headers=key)
    assert resp.status == 403
    text = await resp.text()
    assert "camera_proxy" not in text and "token" not in text


async def test_the_camera_of_another_entry_is_not_given(hass, api):
    from pytest_homeassistant_custom_component.common import MockConfigEntry
    other = MockConfigEntry(domain=DOMAIN, unique_id="OTHER")
    other.add_to_hass(hass)
    entity_id = _camera_id(hass)
    er.async_get(hass).async_update_entity(entity_id, config_entry_id=other.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get(entity_id) is not None
    # Two entries now: this printer by its serial number.
    resp = await api.client.get(f"{BASE}/SER-1{CAMERA}", headers=api.key)
    assert await resp.json() == {"url": None}


async def test_the_camera_token_is_quoted(hass, api):
    entity_id = _camera_id(hass)
    camera = get_camera_from_entity_id(hass, entity_id)
    camera.access_tokens.append("a b&c=d#e")
    camera.async_write_ha_state()
    url = (await (await api.client.get(f"{BASE}{CAMERA}", headers=api.key)).json())["url"]
    assert url == f"/api/camera_proxy_stream/{entity_id}?token=a%20b%26c%3Dd%23e"


async def test_job_times_from_a_misbehaving_printer_are_none(api):
    api.coord._apply("info", {"state": "busy", "project": {
        "state": "printing", "filename": "benchy.gcode", "progress": 40}})
    printer = api.coord.data.printer
    for elapsed, left in (("20", -5), (True, float("nan")), ([1], float("inf"))):
        printer.print_time, printer.remain_time = elapsed, left
        job = await (await api.client.get(f"{BASE}/api/job", headers=api.key)).json()
        assert job["progress"]["printTime"] is None, elapsed
        assert job["progress"]["printTimeLeft"] is None, left
        assert job["job"]["estimatedPrintTime"] is None
