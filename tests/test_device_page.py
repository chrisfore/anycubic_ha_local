"""The printer page OrcaSlicer's Device tab opens at the Host URL, and the camera endpoint it uses."""
# ruff: noqa: F811  (the fixtures imported below are named again as test arguments)
import re
from ipaddress import ip_address
from types import SimpleNamespace

import pytest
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
from custom_components.anycubic.device_page import asset

NO_KEY = ("Open this page from OrcaSlicer's Device tab, with the API key set, or add #key= and"
          " a Home Assistant token to the Device UI address.")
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
    # (XMLHttpRequest is the browser's name for a request, not an address.)
    assert "http" not in page.lower().replace("xmlhttprequest", "")
    assert "//" not in re.sub(r"<!--.*?-->", "", page, flags=re.S).replace("://", ""), \
        "no protocol-relative address"
    # Data is put on the page as text only.
    assert "innerHTML" not in page and "outerHTML" not in page
    assert "insertAdjacentHTML" not in page and "document.write" not in page
    # Embedded web views may suppress the browser's own dialog.
    assert "confirm(" not in page and "alert(" not in page


def test_the_page_text_is_plain():
    page = octo.DEVICE_PAGE
    for text in (NO_KEY,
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
    assert 'if (stopped) { return Promise.reject(new Error("stopped")); }' in page
    assert 'if (!keyed()) { return Promise.reject(new Error("no key")); }' in page
    # A 401 anywhere stops polling and camera refreshes for good.
    # (the job, printer and status polls, the camera and the buttons)
    assert page.count("status === 401) { stop(); return null; }") == 5
    assert "function stop()" in page and "stopped = true;" in page
    assert "window.clearInterval(" in page


def test_the_page_takes_only_a_camera_proxy_address():
    page = octo.DEVICE_PAGE
    assert 'url.indexOf("/api/camera_proxy_stream/") === 0' in page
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


# --- closing check fixes ---------------------------------------------------------------


def test_the_page_waits_for_the_load_event_before_the_key():
    """OrcaSlicer reloads the page on its loaded event, after it swaps its fetch wrapper:
    one left from another printer must not be used before that."""
    page = octo.DEVICE_PAGE
    assert "SETTLE_MS = 1500" in page
    assert 'window.addEventListener("load", settled);' in page
    assert "window.setTimeout(function () { waitForKey(start); }, SETTLE_MS);" in page
    assert page.count("waitForKey(start)") == 1


def _camera_guard() -> str:
    page = octo.DEVICE_PAGE
    begin = page.index("  function cameraAddress(url) {")
    return page[begin:page.index("\n  }\n", begin) + 4]


BAD_CAMERA = ["/api/camera_proxy_stream/camera.x?token=a\tb",
              "/api/camera_proxy_stream/camera.x?token=a\nb",
              "/api/camera_proxy_stream/camera.x?token=a b",
              "/api/camera_proxy_stream/camera.x?token=a b",
              "/api/camera_proxy_stream/camera.x?token=a\u0000b",
              "/api/camera_proxy_stream/camera.x?token=a\u007fb",
              "/api/camera_proxy_stream/../states",
              "/api/camera_proxy_stream/%2e%2e/states",
              "/api/camera_proxy_stream/%2E%2e/states",
              "/api/camera_proxy_stream/camera.x\\..\\states",
              "/api/camera_proxy_stream/a\\b",
              "//evil.example/api/camera_proxy_stream/x",
              "/api/states",
              "javascript:alert(1)",
              "", None, 5]
GOOD_CAMERA = ["/api/camera_proxy_stream/camera.anycubic_kobra_s1_max_camera?token=0a1b2c",
               "/api/camera_proxy_stream/camera.x?token=a%20b%26c"]


def test_the_camera_guard_text():
    guard = _camera_guard()
    assert 'url.indexOf("/api/camera_proxy_stream/") === 0' in guard
    assert r"/[\s\u0000-\u001f\u007f]/.test(url)" in guard
    assert 'url.indexOf("..") < 0' in guard
    assert "/%2e/i.test(url)" in guard
    assert 'url.indexOf("\\\\") < 0' in guard


def test_the_camera_guard_runs(tmp_path):
    """The page's own guard function, run by Node when it is installed."""
    import json
    import shutil
    import subprocess
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node.js is not installed")
    script = tmp_path / "guard.js"
    script.write_text(_camera_guard() + "\nconst cases = " + json.dumps(
        {"bad": BAD_CAMERA, "good": GOOD_CAMERA}) + ";\n"
        "process.stdout.write(JSON.stringify({bad: cases.bad.map(cameraAddress),"
        " good: cases.good.map(cameraAddress)}));\n")
    result = json.loads(subprocess.run([node, str(script)], capture_output=True, text=True,
                                       check=True, timeout=30).stdout)
    assert result["bad"] == [False] * len(BAD_CAMERA), list(zip(BAD_CAMERA, result["bad"], strict=False))
    assert result["good"] == [True] * len(GOOD_CAMERA)


async def test_the_minute_fields_from_a_misbehaving_printer_are_none(api):
    api.coord._apply("info", {"state": "busy", "project": {
        "state": "printing", "filename": "benchy.gcode", "progress": 40}})
    printer = api.coord.data.printer
    for bad in ("20", -5, True, [1], float("nan"), float("inf")):
        printer.print_time = printer.remain_time = bad
        printer.current_layer = printer.total_layers = bad
        own = (await (await api.client.get(f"{BASE}/api/job", headers=api.key)).json()
               )["anycubic"]
        assert own["elapsed_minutes"] is None and own["left_minutes"] is None, bad
        assert own["layer"] is None and own["layers"] is None, bad


@pytest.fixture
async def counted(hass, hass_client_no_auth, hass_admin_user):
    """Home Assistant's failed-login counting on, as with login_attempts_threshold. The
    http setup comes before the printer's, which would set http up with no options."""
    import socket
    from unittest.mock import patch

    from homeassistant.setup import async_setup_component
    assert await async_setup_component(hass, "http", {"http": {
        "login_attempts_threshold": 5, "use_x_forwarded_for": True,
        "trusted_proxies": ["127.0.0.1"]}})
    await _setup(hass, options=ON)
    with patch("homeassistant.components.http.ban.gethostbyaddr", side_effect=socket.herror), \
         patch("homeassistant.components.http.ban.IpBanManager.async_add_ban") as ban:
        client = await hass_client_no_auth()
        yield SimpleNamespace(client=client, ban=ban, key=await _key(hass, hass_admin_user))


def _failed(client, address):
    from homeassistant.components.http.ban import KEY_FAILED_LOGIN_ATTEMPTS
    return client.app[KEY_FAILED_LOGIN_ATTEMPTS].get(ip_address(address), 0)


async def test_a_good_key_clears_the_failed_login_count(counted):
    pc = {"X-Forwarded-For": "192.168.1.88"}
    other = {"X-Forwarded-For": "192.168.1.89"}
    for headers in (pc, pc, other):
        resp = await counted.client.get(f"{BASE}/api/job",
                                        headers={**headers, "X-API-Key": "old-printer-key"})
        assert resp.status == 401
    assert _failed(counted.client, "192.168.1.88") == 2
    resp = await counted.client.get(f"{BASE}/api/job", headers={**pc, **counted.key})
    assert resp.status == 200
    assert _failed(counted.client, "192.168.1.88") == 0
    # Only that address.
    assert _failed(counted.client, "192.168.1.89") == 1
    assert not counted.ban.called


# --- a token in the address's fragment (#key=), for OrcaSlicer with Moonraker -----------


def _page_function(name: str) -> str:
    page = octo.DEVICE_PAGE
    begin = page.index(f"  function {name}(")
    return page[begin:page.index("\n  }\n", begin) + 4]


def _node(tmp_path, source: str):
    import json
    import shutil
    import subprocess
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node.js is not installed")
    script = tmp_path / "probe.js"
    script.write_text(source)
    return json.loads(subprocess.run([node, str(script)], capture_output=True, text=True,
                                     check=True, timeout=30).stdout)


GOOD_TOKEN = "eyJhbGciOiJIUzI1NiJ9.eyJpc3MiOiJhYmMifQ.Zx-9_q"
FRAGMENTS = [
    # (hash, token taken, address cleared)
    ("#key=" + GOOD_TOKEN, GOOD_TOKEN, False),
    ("#key=" + "a" * 20, "a" * 20, False),
    ("#key=" + "a" * 2048, "a" * 2048, False),
    ("#key=" + "a" * 19, None, True),
    ("#key=" + "a" * 2049, None, True),
    ("#key=", None, True),
    ("#key=<script>alert(1)</script>", None, True),
    ("#key=" + GOOD_TOKEN + "&x=1", None, True),
    ("#key=" + GOOD_TOKEN + "%20", None, True),
    ("#key=" + GOOD_TOKEN + "\n", None, True),
    ("#other=x", None, False),
    ("#x#key=" + GOOD_TOKEN, None, False),
    ("#KEY=" + GOOD_TOKEN, None, False),
    ("", None, False),
]


def test_the_fragment_key_is_taken_and_cleared(tmp_path):
    """The page's own function, run by Node: only an exact #key=<token> is taken, and it
    stays in the address (OrcaSlicer's reload keeps it); a #key= that is not a token is
    removed at once."""
    import json
    source = _page_function("takeFragmentKey") + (
        "\nconst out = [];\nfor (const hash of " + json.dumps([f[0] for f in FRAGMENTS]) + ") {\n"
        "  const calls = [];\n"
        "  var window = {location: {hash: hash, pathname: '/api/anycubic/octoprint/SER-1',"
        " search: '?a=1'}, history: {replaceState: function (s, t, u) {"
        " calls.push([s, t, u]); }}};\n"
        "  globalThis.window = window;\n"
        "  out.push([takeFragmentKey(), calls]);\n}\n"
        "process.stdout.write(JSON.stringify(out));\n")
    result = _node(tmp_path, source)
    for (hash, token, cleared), (taken, calls) in zip(FRAGMENTS, result, strict=True):
        assert taken == token, hash[:40]
        assert calls == ([[None, "", "/api/anycubic/octoprint/SER-1?a=1"]] if cleared else []), \
            hash[:40]


def test_the_fragment_key_text():
    guard = _page_function("takeFragmentKey")
    assert "/^#key=([A-Za-z0-9._-]{20,2048})$/" in guard
    assert 'if (!found && hash.indexOf("#key=") === 0) {' in guard
    assert ('window.history.replaceState(null, "", window.location.pathname'
            ' + window.location.search);') in guard
    page = octo.DEVICE_PAGE
    # Taken when the script starts, before anything else can read the address.
    assert page.index("var fragmentKey = takeFragmentKey();") < page.index("function keyed()")


def test_the_fragment_key_goes_only_into_the_header():
    """Never to the page, the console, storage or cookies: one header on our own API."""
    page = octo.DEVICE_PAGE
    for name in ("localStorage", "sessionStorage", "cookie", "console.", "indexedDB",
                "postMessage", "setAttribute(\"data", "location.hash ="):
        assert name not in page, name
    uses = [line.strip() for line in page.splitlines() if "fragmentKey" in line]
    assert uses == [
        "var fragmentKey = takeFragmentKey();",
        "if (fragmentKey !== null) {",
        "return request(url, options, fragmentKey, signal);",
        "if (fragmentKey !== null) { start(); }",
    ], uses
    # The token itself lives in takeFragmentKey only as the match it returns.
    guard = _page_function("takeFragmentKey")
    assert "return found ? found[1] : null;" in guard


def test_call_prefers_the_fragment_and_sends_it_only_to_our_api():
    """A valid fragment wins over any fetch wrapper (one left from another printer holds the
    wrong key, and with an empty API key OrcaSlicer never replaces it). The token goes by
    XMLHttpRequest, which a fetch wrapper cannot touch, and only to the page's own API."""
    body = _page_function("call")
    stopped = body.index('if (stopped) { return Promise.reject(new Error("stopped")); }')
    fragment = body.index("if (fragmentKey !== null) {")
    guard = body.index("var url = ownAddress(rel);")
    xhr = body.index("return request(url, options, fragmentKey, signal);")
    wrapper = body.index('if (!keyed()) { return Promise.reject(new Error("no key")); }')
    fetch = body.index("return window.fetch(base + rel, init)")
    assert stopped < fragment < guard < xhr < wrapper < fetch
    assert 'if (url === null) { return Promise.reject(new Error("not our address")); }' in body
    sender = _page_function("request")
    assert "fetch" not in sender
    assert "var xhr = new NativeRequest();" in sender
    assert sender.count("token") == 2, "the parameter, and one header"
    assert 'xhr.setRequestHeader("X-API-Key", token);' in sender
    page = octo.DEVICE_PAGE
    # Taken when the script starts, as the native fetch is.
    assert page.index("var NativeRequest = window.XMLHttpRequest;") < page.index(
        "var fragmentKey = takeFragmentKey();")


def test_every_request_has_a_time_limit_and_no_picture_is_left_streaming():
    """A request without an end keeps the buttons off for good. WebKit keeps the stream of a
    picture that got another address, and six of those are all its connections: the video is
    in a frame that is taken out (scripts/webkit_check.sh proves it, on a Mac)."""
    view = asset("view.js")
    assert view.count(" call(rel, options, control") == 1 and "call(\"api/" not in view
    assert 'reject(LATE);' in view and "control.abort();" in view
    assert "<img" not in asset("view.html")
    assert view.count('createElement("img")') == 1
    assert "if (shown) { shown.remove(); }" in view and "if (old !== shown) { old.remove(); }" in view


def test_the_token_request_answers_like_fetch(tmp_path):
    """The page's request() and answer(), run by Node with a stand-in XMLHttpRequest: the
    callers read status, ok, headers.get, text() and json() as from fetch."""
    source = (
        "const sent = [];\n"
        "let reply = null;\n"
        "function NativeRequest() { this.headers = {}; sent.push(this); }\n"
        "NativeRequest.prototype.open = function (m, u) { this.method = m; this.url = u; };\n"
        "NativeRequest.prototype.setRequestHeader = function (k, v) { this.headers[k] = v; };\n"
        "NativeRequest.prototype.getResponseHeader = function (k) {"
        " return k.toLowerCase() === 'content-type' ? reply.type : null; };\n"
        "NativeRequest.prototype.send = function (body) { this.body = body;"
        " const x = this; setTimeout(function () { if (reply.fail) { x.onerror(); return; }"
        " x.status = reply.status; x.responseText = reply.text; x.onload(); }, 0); };\n"
        + _page_function("answer") + _page_function("request") + "\n"
        "(async function () {\n"
        "  const out = {};\n"
        "  reply = {status: 200, text: '{\"state\": \"Printing\"}', type: 'application/json'};\n"
        "  let r = await request('/b/api/job', undefined, 'tok-1');\n"
        "  out.get = [r.status, r.ok, await r.json(), sent[0].method, sent[0].url,"
        " sent[0].headers, sent[0].body];\n"
        "  reply = {status: 403, text: 'Only an administrator.', type: 'text/plain; charset=utf-8'};\n"
        "  r = await request('/b/api/anycubic/light', {method: 'POST', body: {on: true}}, 'tok-1');\n"
        "  out.post = [r.status, r.ok, r.headers.get('Content-Type'), await r.text(),"
        " sent[1].method, sent[1].headers, sent[1].body];\n"
        "  reply = {status: 204, text: '', type: null};\n"
        "  r = await request('/b/api/job', {method: 'POST', body: {command: 'pause'}}, 'tok-1');\n"
        "  out.empty = [r.status, r.ok];\n"
        "  reply = {fail: true};\n"
        "  out.fail = await request('/b/api/job', undefined, 'tok-1').then(() => 'answered',"
        " () => 'rejected');\n"
        "  process.stdout.write(JSON.stringify(out));\n"
        "}());\n")
    out = _node(tmp_path, source)
    assert out["get"] == [200, True, {"state": "Printing"}, "GET", "/b/api/job",
                          {"X-API-Key": "tok-1", "Cache-Control": "no-store"}, None]
    assert out["post"] == [403, False, "text/plain; charset=utf-8", "Only an administrator.",
                           "POST", {"X-API-Key": "tok-1", "Cache-Control": "no-store",
                                    "Content-Type": "application/json"}, '{"on":true}']
    assert out["empty"] == [204, True]
    assert out["fail"] == "rejected"


OWN_GOOD = ["api/job", "api/printer", "api/anycubic/status", "api/anycubic/camera",
            "api/anycubic/light", "api/anycubic/ace/drying", "api/anycubic/ace/auto_feed"]
OWN_BAD = ["/api/job", "//evil.example/api/job", "https://evil.example/api/job",
           "http:api/job", "api/../x", "api/./job", "api//job", "api/job/", "api/job?x=1",
           "api/job#x", "API/job", "../api/job", "api", "", None, 5,
           "api/job\nx", "api/jo b", "api/job\\x"]


def test_the_own_address_guard_runs(tmp_path):
    """The page's own guard, run by Node: only relative paths under the page's base, on this
    origin. A base that would leave the origin gives nothing."""
    import json
    href = "https://ha.example:8123/api/anycubic/octoprint/SER-1"
    source = (
        "var window = {location: {href: " + json.dumps(href)
        + ", origin: 'https://ha.example:8123'}};\n"
        "var base = '/api/anycubic/octoprint/SER-1/';\n"
        + _page_function("ownAddress") + "\n"
        "const good = " + json.dumps(OWN_GOOD) + ".map(ownAddress);\n"
        "const bad = " + json.dumps(OWN_BAD) + ".map(ownAddress);\n"
        "base = '//evil.example/';\n"
        "const away = ownAddress('api/job');\n"
        "process.stdout.write(JSON.stringify({good, bad, away}));\n")
    result = _node(tmp_path, source)
    assert result["good"] == ["/api/anycubic/octoprint/SER-1/" + r for r in OWN_GOOD]
    assert result["bad"] == [None] * len(OWN_BAD), list(zip(OWN_BAD, result["bad"], strict=True))
    assert result["away"] is None


def test_the_fragment_key_skips_the_settle_wait():
    """With a fragment key the wrapper does not matter, so the page starts at once; a 401
    still stops it for good."""
    page = octo.DEVICE_PAGE
    end = page[page.index("  function settled() {"):]
    assert "if (fragmentKey !== null) { start(); }" in end
    assert 'else if (document.readyState === "complete") { settled(); }' in end
    assert "var NO_KEY = " + '"' + NO_KEY + '";' in page


def test_an_answer_that_lands_after_a_stop_is_not_shown():
    """A poll already in flight when a button gets a 401 must not put the job, the
    temperatures, the ACE cards, a refusal or the camera back over the notice."""
    page = octo.DEVICE_PAGE
    assert "function live(show) { return function (doc) { if (!stopped) { show(doc); } }; }" in page
    body = _page_function("poll")
    assert "return refusal(resp).then(live(trouble));" in body
    assert "return resp.json().then(function (job) {\n        if (stopped) { return null; }\n" \
        "        showJob(job);" in body
    assert "return printer.json().then(live(showTemperatures));" in body
    assert "return extra.json().then(live(showStatus));" in body
    camera = _page_function("camera")
    assert "return resp.json().then(function (doc) {\n        if (stopped) { return; }" in camera
