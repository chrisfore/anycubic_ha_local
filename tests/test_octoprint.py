"""The OctoPrint-compatible API: authorization, state documents, upload and job control."""
# ruff: noqa: F811  (the fixtures imported below are named again as test arguments)
import contextlib
import tempfile
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from aiohttp import FormData
from test_print_actions import (  # noqa: F401  (env and quick_start are fixtures)
    PLA_GCODE,
    _setup,
    env,
    quick_start,
)

from custom_components.anycubic import actions as octo_actions, octoprint as octo

BASE = octo.URL_BASE


@pytest.fixture
async def api(hass, hass_client_no_auth, hass_admin_user, env):
    refresh = await hass.auth.async_create_refresh_token(
        hass_admin_user, client_name="slicer", access_token_expiration=timedelta(days=3650),
        token_type="long_lived_access_token")
    token = hass.auth.async_create_access_token(refresh)
    client = await hass_client_no_auth()
    env.client, env.key = client, {"X-Api-Key": token}
    return env


def _upload(print_=True, name="part.gcode", body=PLA_GCODE):
    form = FormData(quote_fields=False)
    form.add_field("file", body.encode(), filename=name,
                   content_type="application/octet-stream")
    form.add_field("print", "true" if print_ else "false")
    return form


async def test_version_needs_a_token(api):
    assert (await api.client.get(f"{BASE}/api/version")).status == 401
    bad = await api.client.get(f"{BASE}/api/version", headers={"X-Api-Key": "nope"})
    assert bad.status == 401
    ok = await api.client.get(f"{BASE}/api/version", headers=api.key)
    assert ok.status == 200
    assert "OctoPrint" in (await ok.json())["text"]
    # Slicers sometimes join host and path with a second slash.
    assert (await api.client.get(f"{BASE}//api/version", headers=api.key)).status == 200
    # And the bearer form works too.
    bearer = {"Authorization": f"Bearer {api.key['X-Api-Key']}"}
    assert (await api.client.get(f"{BASE}/api/server", headers=bearer)).status == 200


async def test_printer_and_job_documents(api):
    api.coord._apply("info", {"state": "free", "project": None, "temp": {
        "curr_nozzle_temp": 21, "target_nozzle_temp": 0, "curr_hotbed_temp": 22,
        "target_hotbed_temp": 0}})
    printer = await (await api.client.get(f"{BASE}/api/printer", headers=api.key)).json()
    assert printer["state"]["text"] == "Operational"
    assert printer["state"]["flags"]["ready"] is True
    assert printer["temperature"]["tool0"]["actual"] == 21

    api.coord._apply("info", {"state": "busy", "project": {
        "state": "printing", "filename": "benchy.gcode", "progress": 40,
        "remain_time": 30, "print_time": 20}})
    job = await (await api.client.get(f"{BASE}/api/job", headers=api.key)).json()
    assert job["state"] == "Printing"
    assert job["progress"]["completion"] == 40.0
    assert job["job"]["file"]["name"] == "benchy.gcode"
    assert (await (await api.client.get(f"{BASE}/api/printer", headers=api.key)).json()
            )["state"]["flags"]["printing"] is True


async def test_printer_selected_by_serial(api):
    assert (await api.client.get(f"{BASE}/SER-1/api/job", headers=api.key)).status == 200
    assert (await api.client.get(f"{BASE}/other/api/job", headers=api.key)).status == 404


async def test_upload_and_print(api):
    resp = await api.client.post(f"{BASE}/api/files/local", data=_upload(), headers=api.key)
    assert resp.status == 201, await resp.text()
    body = await resp.json()
    assert body["done"] is True and body["files"]["local"]["name"] == "part.gcode"
    api.send.assert_awaited()
    assert api.coord._transport.starts(), "the print was started"


async def test_upload_only_stores_the_file(api):
    resp = await api.client.post(f"{BASE}/api/files/local", data=_upload(False),
                                 headers=api.key)
    assert resp.status == 201, await resp.text()
    api.send.assert_awaited()
    assert not api.coord._transport.starts()
    assert api.coord.last_file is not None and api.coord.last_file.name == "part.gcode"
    listed = await (await api.client.get(f"{BASE}/api/files", headers=api.key)).json()
    assert listed["files"][0]["name"] == "part.gcode"


async def test_upload_refused_when_busy(api):
    api.coord._apply("info", {"state": "busy", "project": {"state": "printing"}})
    resp = await api.client.post(f"{BASE}/api/files/local", data=_upload(), headers=api.key)
    assert resp.status == 409
    assert "busy" in (await resp.text()).lower()
    api.send.assert_not_awaited()


async def test_upload_requires_admin(hass, hass_client_no_auth, api, hass_read_only_user):
    refresh = await hass.auth.async_create_refresh_token(
        hass_read_only_user, client_name="ro", access_token_expiration=timedelta(days=1),
        token_type="long_lived_access_token")
    key = {"X-Api-Key": hass.auth.async_create_access_token(refresh)}
    assert (await api.client.get(f"{BASE}/api/job", headers=key)).status == 200
    resp = await api.client.post(f"{BASE}/api/files/local", data=_upload(), headers=key)
    assert resp.status == 403
    api.send.assert_not_awaited()


async def test_upload_without_a_file(api):
    form = FormData()
    form.add_field("print", "true", filename="print.txt")  # a part with a filename: multipart
    resp = await api.client.post(f"{BASE}/api/files/local", data=form, headers=api.key)
    assert resp.status == 400


async def test_upload_name_cannot_escape(api):
    resp = await api.client.post(f"{BASE}/api/files/local", headers=api.key,
                                 data=_upload(False, name="../../etc/evil.gcode"))
    assert resp.status == 201, await resp.text()
    sent = api.send.await_args.args[2]
    assert sent.name == "evil.gcode"


async def test_job_commands(api):
    api.coord.async_send_command = AsyncMock()
    url = f"{BASE}/api/job"
    # Nothing is running: pause and cancel are conflicts.
    assert (await api.client.post(url, json={"command": "cancel"}, headers=api.key)
            ).status == 409
    assert (await api.client.post(url, json={"command": "pause"}, headers=api.key)
            ).status == 409
    assert (await api.client.post(url, json={"command": "bogus"}, headers=api.key)
            ).status == 400

    api.coord._apply("info", {"state": "busy", "project": {"state": "printing"}})
    assert (await api.client.post(url, json={"command": "pause", "action": "pause"},
                                  headers=api.key)).status == 204
    api.coord.async_send_command.assert_awaited_with("pause")
    assert (await api.client.post(url, json={"command": "cancel"}, headers=api.key)
            ).status == 204
    api.coord.async_send_command.assert_awaited_with("stop")


async def test_job_start_prints_again(api):
    await api.client.post(f"{BASE}/api/files/local", data=_upload(False), headers=api.key)
    api.coord._apply("info", {"state": "free", "project": None})
    api.coord.async_mark_bed_clear()
    resp = await api.client.post(f"{BASE}/api/job", json={"command": "start"},
                                 headers=api.key)
    assert resp.status == 204, await resp.text()
    assert api.coord._transport.starts()


async def test_settings_point_the_webcam_at_the_printer(api):
    settings = await (await api.client.get(f"{BASE}/api/settings", headers=api.key)).json()
    assert settings["webcam"]["webcamEnabled"] is True
    assert settings["webcam"]["streamUrl"] == "http://printer.example:18088/flv"



async def test_set_targets(api):
    sent = []

    async def record(command, **kwargs):
        sent.append((command, kwargs))
        return True

    api.coord.async_send_command = record
    api.coord._apply("info", {"state": "free", "project": None, "temp": {
        "target_nozzle_temp": 0, "target_hotbed_temp": 0}})
    # Idle: sent as the slicer's preheat. Running: sent as a settings update.
    tool = await api.client.post(f"{BASE}/api/printer/tool", headers=api.key,
                                 json={"command": "target", "targets": {"tool0": 200}})
    api.coord._apply("info", {"state": "busy", "project": {"state": "printing"}})
    bed = await api.client.post(f"{BASE}/api/printer/bed", headers=api.key,
                                json={"command": "target", "target": 60})
    assert tool.status == bed.status == 204
    assert sent == [("preheat", {"nozzle_temp": 200, "other_bed": 0}),
                    ("set_bed_temp", {"value": 60})]
    assert api.coord.data.printer.bed_target == 60
    for body in ({"command": "target", "target": -5}, {"command": "target", "target": 9999},
                 {"command": "target", "target": "hot"}, {"command": "offset"}):
        assert (await api.client.post(f"{BASE}/api/printer/bed", json=body, headers=api.key)
                ).status == 400
    assert len(sent) == 2


async def test_optimistic_write_in_one_place(api):
    """The coordinator shows the new target; neither the number entity nor the API does it
    on its own, and both end the same way through it."""
    from custom_components.anycubic.definitions import PRINTER_NUMBERS
    from custom_components.anycubic.number import AnycubicNumber

    coord = api.coord
    num = {d.key: AnycubicNumber(coord, d) for d in PRINTER_NUMBERS}
    coord._apply("info", {"state": "free", "project": None, "temp": {
        "target_nozzle_temp": 0, "target_hotbed_temp": 0}})
    bed = {"command": "target", "target": 60}

    # The coordinator's write left out: neither caller moves the value itself.
    coord.async_set_heater_target = AsyncMock()
    resp = await api.client.post(f"{BASE}/api/printer/bed", json=bed, headers=api.key)
    assert resp.status == 204
    await num["bed_target"].async_set_native_value(60)
    assert coord.async_set_heater_target.await_count == 2
    assert coord.data.printer.bed_target == 0

    # Through the coordinator: both end with the value shown.
    del coord.async_set_heater_target
    coord._async_publish = AsyncMock()
    resp = await api.client.post(f"{BASE}/api/printer/bed", json=bed, headers=api.key)
    assert resp.status == 204
    assert coord.data.printer.bed_target == 60
    await num["nozzle_target"].async_set_native_value(200)
    assert coord.data.printer.nozzle_target == 200
    assert coord._async_publish.await_count == 2


async def test_heater_post_refused_when_printer_silent(api):
    """The API answers a silent printer itself (409), and nothing is sent or shown."""
    coord = api.coord
    coord._apply("info", {"state": "free", "project": None, "temp": {
        "target_nozzle_temp": 0, "target_hotbed_temp": 0}})
    coord._async_publish = AsyncMock(return_value=True)
    coord._report_at -= 3600
    resp = await api.client.post(f"{BASE}/api/printer/bed", headers=api.key,
                                 json={"command": "target", "target": 60})
    assert resp.status == 409
    assert await resp.text() == "Printer is not operational"
    coord._async_publish.assert_not_awaited()
    assert coord.data.printer.bed_target == 0


async def test_the_last_error_is_reported_until_the_next_job(api):
    from custom_components.anycubic.anycubic_local.models import JobReason
    api.coord._apply("info", {"state": "busy", "project": {"state": "printing"}})
    api.coord._apply_reason(JobReason(11512, "Retraction abnormal", "stoped", False))
    api.coord._apply("info", {"state": "free", "project": None})
    job = await (await api.client.get(f"{BASE}/api/job", headers=api.key)).json()
    assert job["state"] == "Operational" and job["error"] == "Retraction abnormal"
    assert api.coord.last_error.code == 11512
    # A new job clears it.
    api.coord._apply("info", {"state": "busy", "project": {"state": "printing"}})
    job = await (await api.client.get(f"{BASE}/api/job", headers=api.key)).json()
    assert job["state"] == "Printing" and "error" not in job
    assert api.coord.last_error is None


async def test_an_unconfirmed_start_is_not_an_error(api):
    from homeassistant.exceptions import HomeAssistantError
    err = HomeAssistantError(translation_domain="anycubic", translation_key="start_unconfirmed")
    with patch.object(octo, "async_print_path", AsyncMock(side_effect=err)):
        resp = await api.client.post(f"{BASE}/api/files/local", data=_upload(), headers=api.key)
    assert resp.status == 201
    body = await resp.json()
    assert body["done"] is True and body["effectivePrint"] is False


# --- hardening (unit U3) --------------------------------------------------------------------

GETS = ("/api/version", "/api/server", "/api/connection", "/api/settings",
        "/api/printerprofiles", "/api/printer", "/api/job", "/api/files")


async def _key(hass, user) -> dict:
    refresh = await hass.auth.async_create_refresh_token(
        user, client_name=f"key-{user.id[:6]}", access_token_expiration=timedelta(days=1),
        token_type="long_lived_access_token")
    return {"X-Api-Key": hass.auth.async_create_access_token(refresh)}


@pytest.fixture
def tmpd(tmp_path, monkeypatch):
    """Where the upload's temporary folder is made, so a test can see what is left."""
    folder = tmp_path / "octo-tmp"
    folder.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(folder))
    return folder


def _left(folder) -> list[str]:
    return sorted(p.name for p in folder.iterdir())


@pytest.fixture
def opened(monkeypatch):
    """Every file the upload opened for writing."""
    calls = []
    real = octo._open_for_write

    def spy(path):
        calls.append(path)
        return real(path)

    monkeypatch.setattr(octo, "_open_for_write", spy)
    return calls


def _form(*fields):
    """A multipart body with the parts in the order given: (name, value) or
    (name, value, filename)."""
    form = FormData(quote_fields=False)
    for name, value, *filename in fields:
        data = value.encode() if isinstance(value, str) else value
        if filename:
            form.add_field(name, data, filename=filename[0],
                           content_type="application/octet-stream")
        else:
            form.add_field(name, data)
    return form


def _printing(api):
    api.coord._apply("info", {"state": "busy", "project": {"state": "printing"}})
    assert not api.coord.idle


async def _post_upload(api, data, **headers):
    return await api.client.post(f"{BASE}/api/files/local", data=data,
                                 headers={**api.key, **headers})


async def test_plain_url_ignores_ignored_entries(api):
    from homeassistant.config_entries import SOURCE_IGNORE
    from pytest_homeassistant_custom_component.common import MockConfigEntry

    from custom_components.anycubic.const import DOMAIN
    MockConfigEntry(domain=DOMAIN, unique_id="SER-IGNORED", source=SOURCE_IGNORE,
                    data={}).add_to_hass(api.hass)
    assert (await api.client.get(f"{BASE}/api/version", headers=api.key)).status == 200
    resp = await api.client.get(f"{BASE}/api/job", headers=api.key)
    assert resp.status == 200, await resp.text()


async def test_busy_start_refused_before_body(api, tmpd, opened):
    _printing(api)
    big = b"G1 X1\n" * (5 * 1024 * 1024 // 6)
    resp = await _post_upload(api, _form(("print", "true"), ("file", big, "big.gcode")))
    assert resp.status == 409, await resp.text()
    assert "busy" in (await resp.text()).lower()
    assert opened == [], "the file was written before the refusal"
    assert _left(tmpd) == []
    api.send.assert_not_awaited()
    assert not api.coord._transport.starts()


async def test_busy_start_after_file_part_removes_file(api, tmpd, opened):
    _printing(api)
    resp = await _post_upload(api, _form(("file", PLA_GCODE, "part.gcode"), ("print", "true")))
    assert resp.status == 409, await resp.text()
    assert len(opened) == 1
    assert _left(tmpd) == [], "the received file was left behind"
    api.send.assert_not_awaited()


async def test_upload_only_while_printing(api):
    assert octo_actions.UPLOAD_WHILE_PRINTING is True
    _printing(api)
    resp = await _post_upload(api, _upload(False))
    assert resp.status == 201, await resp.text()
    body = await resp.json()
    assert body["effectivePrint"] is False
    api.send.assert_awaited_once()
    assert not api.coord._transport.starts()
    assert api.coord.last_file is not None and api.coord.last_file.name == "part.gcode"


async def test_upload_only_while_printing_refused_when_not_allowed(api, monkeypatch, tmpd,
                                                                    opened):
    monkeypatch.setattr(octo_actions, "UPLOAD_WHILE_PRINTING", False)
    _printing(api)
    resp = await _post_upload(api, _upload(False))
    assert resp.status == 409
    assert (await resp.text()) == ("The printer accepts files only when it is not printing.")
    assert opened == [] and _left(tmpd) == []
    assert api.coord.last_guard_outcome == "printer_busy_upload"
    api.send.assert_not_awaited()


async def test_upload_only_outcome_is_uploaded(api):
    resp = await _post_upload(api, _upload(False))
    assert resp.status == 201, await resp.text()
    assert api.coord.last_guard_outcome == "uploaded"
    # A start is still "started".
    resp = await _post_upload(api, _upload(True))
    assert resp.status == 201, await resp.text()
    assert api.coord.last_guard_outcome == "started"


async def test_settings_webcam_follows_rinkhals_option(hass, hass_client_no_auth,
                                                      hass_admin_user):
    from custom_components.anycubic.anycubic_local.handshake import HandshakeResult
    from custom_components.anycubic.const import CAMERA_SOURCE_RINKHALS, CONF_CAMERA_SOURCE
    await _setup(hass)
    # Rinkhals' feed is advertised whatever the model, one with no camera of its own included.
    k2 = HandshakeResult("192.168.1.52", 9883, "u", "p", "DEVICE-ID-0003", "20021", "SER-K2",
                         model_name="Anycubic Kobra 2 Pro")
    await _setup(hass, k2, options={CONF_CAMERA_SOURCE: CAMERA_SOURCE_RINKHALS})
    client = await hass_client_no_auth()
    key = await _key(hass, hass_admin_user)
    rinkhals = (await (await client.get(f"{BASE}/SER-K2/api/settings", headers=key)).json()
                )["webcam"]
    assert rinkhals["webcamEnabled"] is True
    assert rinkhals["streamUrl"] == "http://printer.example:8080/?action=stream"
    assert rinkhals["snapshotUrl"] == "http://printer.example:8080/?action=snapshot"
    stock = (await (await client.get(f"{BASE}/SER-1/api/settings", headers=key)).json()
             )["webcam"]
    assert stock["streamUrl"] == "http://printer.example:18088/flv"
    assert stock["snapshotUrl"] == ""


async def test_state_after_fault_is_operational(api):
    from custom_components.anycubic.anycubic_local.models import JobReason
    api.coord._apply("info", {"state": "busy", "project": {"state": "printing"}})
    api.coord._apply_reason(JobReason(11512, "Retraction abnormal", "stoped", False))
    api.coord._apply("info", {"state": "free", "project": None})
    assert api.coord.last_error is not None
    printer = await (await api.client.get(f"{BASE}/api/printer", headers=api.key)).json()
    state = printer["state"]
    assert state["text"] == "Operational"
    assert state["flags"]["error"] is False and state["flags"]["closedOrError"] is False
    assert state["flags"]["operational"] is True and state["flags"]["ready"] is True
    assert "error" not in printer
    job = await (await api.client.get(f"{BASE}/api/job", headers=api.key)).json()
    assert job["state"] == "Operational" and job["error"] == "Retraction abnormal"
    connection = await (await api.client.get(f"{BASE}/api/connection", headers=api.key)).json()
    assert connection["current"]["state"] == "Operational"


async def test_state_of_a_fault_pause_is_paused(api):
    from custom_components.anycubic.anycubic_local.models import JobReason
    api.coord._apply("info", {"state": "busy", "project": {"state": "printing"}})
    api.coord._apply_reason(JobReason(10901, "Filament runout", "paused", False))
    api.coord._apply("info", {"state": "busy", "project": {"state": "paused"}})
    printer = await (await api.client.get(f"{BASE}/api/printer", headers=api.key)).json()
    assert printer["state"]["text"] == "Paused"
    assert printer["state"]["flags"]["paused"] is True
    assert printer["state"]["flags"]["error"] is False
    job = await (await api.client.get(f"{BASE}/api/job", headers=api.key)).json()
    assert job["state"] == "Paused" and job["error"] == "Filament runout"


# F2: the webcam block (the printer's address, a camera session token) is for admins only.
async def test_settings_webcam_only_for_admin(hass, api, hass_read_only_user):
    key = await _key(hass, hass_read_only_user)
    resp = await api.client.get(f"{BASE}/api/settings", headers=key)
    assert resp.status == 200
    body = await resp.json()
    assert body["webcam"] == {"webcamEnabled": False}
    assert "printer.example" not in await resp.text()
    admin = await (await api.client.get(f"{BASE}/api/settings", headers=api.key)).json()
    assert admin["webcam"]["webcamEnabled"] is True


# F3: each security check has a test that goes red without it.
async def test_job_post_requires_admin(hass, api, hass_read_only_user):
    api.coord.async_send_command = AsyncMock()
    _printing(api)
    key = await _key(hass, hass_read_only_user)
    for body in ({"command": "cancel"}, {"command": "pause", "action": "pause"},
                 {"command": "start"}):
        resp = await api.client.post(f"{BASE}/api/job", json=body, headers=key)
        assert resp.status == 403, body
    api.coord.async_send_command.assert_not_awaited()


async def test_heater_post_requires_admin(hass, api, hass_read_only_user):
    api.coord.async_send_command = AsyncMock()
    key = await _key(hass, hass_read_only_user)
    tool = await api.client.post(f"{BASE}/api/printer/tool", headers=key,
                                 json={"command": "target", "targets": {"tool0": 200}})
    bed = await api.client.post(f"{BASE}/api/printer/bed", headers=key,
                                json={"command": "target", "target": 60})
    assert tool.status == bed.status == 403
    api.coord.async_send_command.assert_not_awaited()


@pytest.mark.parametrize("path", GETS)
async def test_every_get_view_needs_a_token(api, path):
    for prefix in ("", "/SER-1"):
        assert (await api.client.get(f"{BASE}{prefix}{path}")).status == 401, prefix + path
        bad = await api.client.get(f"{BASE}{prefix}{path}", headers={"X-Api-Key": "nope"})
        assert bad.status == 401, prefix + path


@pytest.fixture
async def proxied(hass, hass_client_no_auth, hass_admin_user):
    """A client whose address a test can set (X-Forwarded-For), with failed logins counted."""
    import socket

    from homeassistant.setup import async_setup_component
    assert await async_setup_component(hass, "http", {"http": {
        "login_attempts_threshold": 1000, "use_x_forwarded_for": True,
        "trusted_proxies": ["127.0.0.1"]}})
    entry = await _setup(hass)
    with patch("homeassistant.components.http.ban.gethostbyaddr", side_effect=socket.herror):
        client = await hass_client_no_auth()
        yield SimpleNamespace(hass=hass, coord=entry.runtime_data, client=client,
                              key=await _key(hass, hass_admin_user))


def _failed(client, address: str) -> int:
    from homeassistant.components.http.ban import KEY_FAILED_LOGIN_ATTEMPTS
    return {str(k): v for k, v in client.app[KEY_FAILED_LOGIN_ATTEMPTS].items()
            }.get(address, 0)


async def test_local_only_user_refused_from_a_remote_address(hass, proxied):
    from homeassistant.auth.const import GROUP_ID_ADMIN
    user = await hass.auth.async_create_user("local admin", group_ids=[GROUP_ID_ADMIN],
                                             local_only=True)
    key = await _key(hass, user)
    client = proxied.client
    assert (await client.get(f"{BASE}/api/job", headers=key)).status == 200
    for address in ("8.8.8.8", "2001:db8::1"):
        remote = {**key, "X-Forwarded-For": address}
        assert (await client.get(f"{BASE}/api/job", headers=remote)).status == 401
        assert (await client.post(f"{BASE}/api/job", json={"command": "cancel"},
                                  headers=remote)).status == 401


async def test_a_refused_key_counts_as_a_failed_login(hass, proxied, hass_read_only_user):
    client = proxied.client
    for n, headers in enumerate(({}, {"X-Api-Key": "nope"},
                                 {"Authorization": "Bearer nope"}), start=1):
        address = f"9.9.9.{n}"
        resp = await client.get(f"{BASE}/api/job",
                                headers={**headers, "X-Forwarded-For": address})
        assert resp.status == 401
        assert _failed(client, address) == 1, headers
    # A good token refused for its rights is not a failed login.
    key = await _key(hass, hass_read_only_user)
    resp = await client.post(f"{BASE}/api/job", json={"command": "cancel"},
                             headers={**key, "X-Forwarded-For": "9.9.9.9"})
    assert resp.status == 403 and _failed(client, "9.9.9.9") == 0


def _chunked_multipart(boundary: str, parts):
    """An async body (no Content-Length): parts are (headers, iterable of byte chunks)."""
    async def body():
        for disposition, chunks in parts:
            yield f"--{boundary}\r\nContent-Disposition: form-data; {disposition}\r\n\r\n".encode()
            for chunk in chunks:
                yield chunk
            yield b"\r\n"
        yield f"--{boundary}--\r\n".encode()
    return body()


async def test_upload_file_size_cap_while_streaming(api, monkeypatch, tmpd):
    monkeypatch.setattr(octo, "MAX_FILE_BYTES", 5000)
    boundary = "XXBOUNDXX"
    body = _chunked_multipart(boundary, [
        ('name="file"; filename="a.gcode"', [b"G1 X1\n" * 100] * 40)])
    resp = await _post_upload(api, body,
                              **{"Content-Type": f"multipart/form-data; boundary={boundary}"})
    assert resp.status == 413
    assert _left(tmpd) == []
    api.send.assert_not_awaited()


async def test_upload_content_length_cap(api, monkeypatch, tmpd, opened):
    monkeypatch.setattr(octo, "MAX_FILE_BYTES", 1000)
    big = b"G1 X1\n" * (1100 * 1024 // 6)
    resp = await _post_upload(api, _form(("file", big, "big.gcode"), ("print", "false")))
    assert resp.status == 413
    assert opened == [], "the body was read although its declared size is over the cap"
    api.send.assert_not_awaited()


async def test_upload_total_bytes_capped(api, monkeypatch, tmpd):
    """Every byte of the request counts, not only the file's (F4)."""
    monkeypatch.setattr(octo, "MAX_FILE_BYTES", 5000)
    boundary = "XXBOUNDXX"
    junk = [(f'name="junk{i}"', [b"A" * 65536] * 8) for i in range(3)]
    body = _chunked_multipart(boundary, [
        *junk, ('name="file"; filename="a.gcode"', [PLA_GCODE.encode()]),
        ('name="print"', [b"false"])])
    resp = await _post_upload(api, body,
                              **{"Content-Type": f"multipart/form-data; boundary={boundary}"})
    assert resp.status == 413, await resp.text()
    assert _left(tmpd) == []
    api.send.assert_not_awaited()


async def test_upload_part_count_cap(api, tmpd):
    fields = [(f"x{i}", "1") for i in range(17)]
    resp = await _post_upload(api, _form(*fields, ("file", PLA_GCODE, "a.gcode")))
    assert resp.status == 400
    assert _left(tmpd) == []
    api.send.assert_not_awaited()


async def test_upload_field_size_cap(api, tmpd):
    resp = await _post_upload(api, _form(("file", PLA_GCODE, "a.gcode"), ("print", "t" * 5000)))
    assert resp.status == 400
    assert "too large" in (await resp.text())
    assert _left(tmpd) == []
    api.send.assert_not_awaited()


async def test_upload_two_files_refused(api, tmpd):
    resp = await _post_upload(api, _form(("file", PLA_GCODE, "a.gcode"),
                                         ("file", PLA_GCODE, "b.gcode")))
    assert resp.status == 400
    assert _left(tmpd) == []
    api.send.assert_not_awaited()


async def test_upload_hidden_name_refused(api, tmpd, opened):
    for name in (".hidden.gcode", "dir/.hidden.gcode", " .gcode"):
        resp = await _post_upload(api, _form(("file", PLA_GCODE, name), ("print", "false")))
        assert resp.status == 400, name
    assert opened == [] and _left(tmpd) == []
    api.send.assert_not_awaited()


async def test_upload_temp_dir_removed(api, tmpd):
    # After a success,
    assert (await _post_upload(api, _upload(False))).status == 201
    assert _left(tmpd) == []
    # after the printer refused it,
    from homeassistant.exceptions import HomeAssistantError
    with patch.object(octo, "async_print_path", AsyncMock(side_effect=HomeAssistantError("x"))):
        assert (await _post_upload(api, _upload())).status == 502
    assert _left(tmpd) == []
    # and after something unexpected.
    with patch.object(octo, "async_print_path", AsyncMock(side_effect=RuntimeError("boom"))):
        assert (await _post_upload(api, _upload())).status == 500
    assert _left(tmpd) == []


# F5: a name too long for the file system is cut, keeping its extension.
@pytest.mark.parametrize("stem", ["A" * 300, "é" * 200])
async def test_upload_long_name_truncated(api, tmpd, stem):
    resp = await _post_upload(api, _form(("file", PLA_GCODE, stem + ".gcode"),
                                         ("print", "false")))
    assert resp.status == 201, await resp.text()
    sent = api.send.await_args.args[2]
    assert sent.name.endswith(".gcode")
    assert len(sent.name.encode()) <= 255
    assert _left(tmpd) == []


def test_safe_name_keeps_a_double_extension():
    name = octo._safe_name("é" * 200 + ".gcode.3mf")
    assert name.endswith(".gcode.3mf") and len(name.encode()) <= 255
    assert name.startswith("é")
    assert octo._safe_name("part.gcode") == "part.gcode"


# F6: a selector that names two printers is refused, not guessed.
async def test_selector_matching_two_printers_refused(api):
    from test_print_actions import HS_K3
    await _setup(api.hass, HS_K3)
    resp = await api.client.get(f"{BASE}/mocktitle/api/job", headers=api.key)
    assert resp.status == 409
    assert (await resp.text()) == "More than one printer matches 'mocktitle'."
    assert (await api.client.get(f"{BASE}/SER-1/api/job", headers=api.key)).status == 200


# F4b: one upload being received per printer at a time.
async def test_one_upload_received_at_a_time(api, tmpd):
    import asyncio
    entered, go = asyncio.Event(), asyncio.Event()
    real = octo._receive

    calls = 0

    async def slow(*args, **kwargs):
        # Only the first upload waits; a second that got through would not hang the test.
        nonlocal calls
        calls += 1
        if calls == 1:
            entered.set()
            await go.wait()
        return await real(*args, **kwargs)

    with patch.object(octo, "_receive", slow):
        first = asyncio.ensure_future(_post_upload(api, _upload(False)))
        await asyncio.wait_for(entered.wait(), 5)
        second = await asyncio.wait_for(_post_upload(api, _upload(False)), 10)
        assert second.status == 409
        assert (await second.text()) == "Another upload to this printer is in progress."
        go.set()
        assert (await first).status == 201
    # Released after a success, and after each kind of refusal.
    assert (await _post_upload(api, _form(("file", PLA_GCODE, ".hidden.gcode")))).status == 400
    from homeassistant.exceptions import HomeAssistantError
    with patch.object(octo, "async_print_path", AsyncMock(side_effect=RuntimeError("boom"))):
        assert (await _post_upload(api, _upload())).status == 500
    with patch.object(octo, "async_print_path", AsyncMock(side_effect=HomeAssistantError("x"))):
        assert (await _post_upload(api, _upload())).status == 502
    _printing(api)
    assert (await _post_upload(api, _form(("print", "true"),
                                          ("file", PLA_GCODE, "a.gcode")))).status == 409
    api.coord._apply("info", {"state": "free", "project": None})
    api.coord.async_mark_bed_clear()
    assert (await _post_upload(api, _upload(False))).status == 201
    assert _left(tmpd) == []


def test_every_refusal_text_ends_with_a_full_stop():
    """_failure puts back the full stop Home Assistant strips, which assumes every one has one."""
    import json
    from pathlib import Path
    strings = json.loads((Path(octo.__file__).parent / "strings.json").read_text())
    assert all(v["message"].endswith(".") for v in strings["exceptions"].values())


async def test_refusal_text_is_the_translation(api):
    _printing(api)
    resp = await _post_upload(api, _upload())
    assert resp.status == 409
    assert (await resp.text()) == "The printer is busy. Try again when the current job ends."


@pytest.mark.parametrize("reported", [12345, ["http://x:1/a"], {"url": "x"}, b"http://x:1/a"])
async def test_settings_webcam_ignores_a_reported_url_that_is_not_text(api, reported):
    api.coord.video_stream_url = reported
    api.coord.data.printer.camera_url = None
    resp = await api.client.get(f"{BASE}/api/settings", headers=api.key)
    assert resp.status == 200, await resp.text()
    assert (await resp.json())["webcam"]["streamUrl"] == "http://printer.example:18088/flv"
    # A good URL behind a bad one is still used.
    api.coord.data.printer.camera_url = "http://192.168.1.50:18088/live/TOKEN"
    stream = (await (await api.client.get(f"{BASE}/api/settings", headers=api.key)).json()
              )["webcam"]["streamUrl"]
    assert stream == "http://printer.example:18088/live/TOKEN"


# --- security review fixes (U3 review) -----------------------------------------------------


async def _raw_partial_upload(api, body_so_far: bytes, declared: int):
    """Open a raw connection, send the head and part of the body, and keep it open."""
    import asyncio
    server = api.client.server
    reader, writer = await asyncio.open_connection(server.host, server.port)
    head = (f"POST {BASE}/api/files/local HTTP/1.1\r\nHost: x\r\n"
            f"X-Api-Key: {api.key['X-Api-Key']}\r\n"
            "Content-Type: multipart/form-data; boundary=BB\r\n"
            f"Content-Length: {declared}\r\n\r\n")
    writer.write(head.encode() + body_so_far)
    await writer.drain()
    return reader, writer


async def test_a_silent_upload_is_ended_and_frees_the_slot(api, tmpd, monkeypatch):
    import asyncio
    monkeypatch.setattr(octo, "RECEIVE_IDLE_TIMEOUT", 0.3)
    part = (b"--BB\r\nContent-Disposition: form-data; name=\"file\"; filename=\"a.gcode\"\r\n\r\n"
            + b"G1 X1\n" * 100)
    reader, writer = await _raw_partial_upload(api, part, declared=1_000_000)
    try:
        answer = await asyncio.wait_for(reader.read(4096), 10)
    finally:
        writer.close()
    assert answer.startswith(b"HTTP/1.1 408"), answer[:80]
    assert b"The upload stopped sending data." in answer
    assert not octo._RECEIVING
    assert _left(tmpd) == []
    assert (await _post_upload(api, _upload(False))).status == 201


@pytest.mark.parametrize("upload_name", ["part.gcode", "part.3mf", "part.gcode.3mf",
                                         "PART.gcode"])
async def test_upload_only_under_the_running_jobs_name_refused(api, tmpd, upload_name):
    api.coord._apply("info", {"state": "busy", "project": {
        "state": "printing", "filename": "part.gcode", "progress": 40}})
    resp = await _post_upload(api, _form(("file", PLA_GCODE, upload_name), ("print", "false")))
    assert resp.status == 409, await resp.text()
    assert (await resp.text()) == ("That file is printing now. Give the new file another name "
                                   "to send it during this print.")
    assert api.coord.last_guard_outcome == "upload_same_as_printing"
    api.send.assert_not_awaited()
    assert _left(tmpd) == []
    # Another name goes ahead.
    resp = await _post_upload(api, _form(("file", PLA_GCODE, "part v2.gcode"),
                                         ("print", "false")))
    assert resp.status == 201, await resp.text()


def _budget(monkeypatch, file_cap: int, extra: int) -> None:
    monkeypatch.setattr(octo, "MAX_FILE_BYTES", file_cap)
    monkeypatch.setattr(octo_actions, "MAX_FILE_BYTES", file_cap)
    monkeypatch.setattr(octo, "_REQUEST_EXTRA_BYTES", extra)


async def _chunked_upload(api, body):
    return await _post_upload(api, body,
                              **{"Content-Type": "multipart/form-data; boundary=BB"})


_FILE_PART = (b"--BB\r\nContent-Disposition: form-data; name=\"file\"; filename=\"a.gcode\""
              b"\r\n\r\n" + PLA_GCODE.encode() + b"\r\n--BB--\r\n")


async def test_preamble_counts_against_the_budget(api, monkeypatch, tmpd):
    _budget(monkeypatch, 5000, 1000)

    async def body():
        for _ in range(3 * 1024):
            yield b"p" * 1022 + b"\r\n"
        yield _FILE_PART

    assert (await _chunked_upload(api, body())).status == 413
    assert _left(tmpd) == [] and not octo._RECEIVING
    api.send.assert_not_awaited()


async def test_part_headers_count_against_the_budget(api, monkeypatch, tmpd):
    _budget(monkeypatch, 5000, 1000)

    async def body():
        yield b"--BB\r\nContent-Disposition: form-data; name=\"file\"; filename=\"a.gcode\"\r\n"
        for i in range(3 * 1024):
            yield f"X-H{i}: ".encode() + b"h" * 1000 + b"\r\n"
        yield b"\r\n" + PLA_GCODE.encode() + b"\r\n--BB--\r\n"

    resp = await _chunked_upload(api, body())
    assert resp.status == 413, await resp.text()
    assert _left(tmpd) == [] and not octo._RECEIVING
    api.send.assert_not_awaited()


async def test_nested_multipart_counts_against_the_budget(api, monkeypatch, tmpd):
    _budget(monkeypatch, 5000, 1000)

    async def body():
        yield (b"--BB\r\nContent-Type: multipart/mixed; boundary=NN\r\n\r\n"
               b"--NN\r\nContent-Disposition: form-data; name=\"x\"\r\n\r\n")
        for _ in range(3 * 1024):
            yield b"n" * 1024
        yield b"\r\n--NN--\r\n\r\n" + _FILE_PART

    assert (await _chunked_upload(api, body())).status == 413
    assert _left(tmpd) == [] and not octo._RECEIVING
    api.send.assert_not_awaited()


def _gcode_of(size: int) -> bytes:
    base = PLA_GCODE.encode()
    return base + b";" + b"x" * (size - len(base) - 2) + b"\n"


async def test_file_bytes_count_against_the_request_budget(api, monkeypatch, tmpd):
    cap = len(PLA_GCODE.encode()) + 3000
    _budget(monkeypatch, cap, 1000)

    def body(file_size: int, junk: int):
        return _chunked_multipart("BB", [
            ('name="junk"', [b"A" * junk]),
            ('name="file"; filename="a.gcode"', [_gcode_of(file_size)]),
            ('name="print"', [b"false"])])

    # A file at the cap with little else fits.
    assert (await _chunked_upload(api, body(cap, 0))).status == 201
    # Other parts over the extra fit beside a small file, the total being under the budget,
    assert (await _chunked_upload(api, body(cap - 2000, 1100))).status == 201
    # but not beside a file at the cap: its bytes count too.
    assert (await _chunked_upload(api, body(cap, 1100))).status == 413
    assert _left(tmpd) == []


@pytest.mark.parametrize("where", ["mkdtemp", "receive", "print_path", "open"])
async def test_slot_released_on_cancellation(api, tmpd, where, monkeypatch):
    """A cancelled upload (the client went away) gives the slot back, wherever it stopped."""
    import asyncio

    async def cancelled(*args, **kwargs):
        raise asyncio.CancelledError

    if where == "receive":
        monkeypatch.setattr(octo, "_receive", cancelled)
    elif where == "print_path":
        monkeypatch.setattr(octo, "async_print_path", cancelled)
    elif where == "open":
        def refuse(path):
            raise asyncio.CancelledError
        monkeypatch.setattr(octo, "_open_for_write", refuse)
    else:
        real = tempfile.mkdtemp

        def make(*args, **kwargs):
            real(*args, **kwargs)
            raise asyncio.CancelledError
        monkeypatch.setattr(tempfile, "mkdtemp", make)
    with contextlib.suppress(Exception):  # the server drops the connection
        await asyncio.wait_for(_post_upload(api, _upload(False)), 10)
    assert not octo._RECEIVING, f"the slot was kept after a cancel at {where}"


async def test_temp_folder_removed_when_cancelled_during_cleanup(api, tmpd, monkeypatch):
    """A cancel that lands while the folder is being removed does not stop the removal."""
    import asyncio
    hass = api.hass
    handler = None
    real_add = hass.async_add_executor_job

    async def record(*args, **kwargs):
        nonlocal handler
        handler = asyncio.current_task()

    def add(target, *args):
        if target is octo._remove:
            async def later():
                await asyncio.sleep(0.2)
                return await real_add(target, *args)
            job = asyncio.ensure_future(later())
            hass.loop.call_soon(handler.cancel)
            return job
        return real_add(target, *args)

    monkeypatch.setattr(octo, "async_print_path", record)
    monkeypatch.setattr(hass, "async_add_executor_job", add)
    with contextlib.suppress(Exception):
        await asyncio.wait_for(_post_upload(api, _upload(False)), 10)
    monkeypatch.undo()
    for _ in range(100):
        if not _left(tmpd):
            break
        await asyncio.sleep(0.02)
    assert _left(tmpd) == [], "the cancel stopped the removal"
    assert not octo._RECEIVING


async def test_the_last_print_value_wins(api, tmpd):
    _printing(api)
    resp = await _post_upload(api, _form(("print", "false"), ("file", PLA_GCODE, "a.gcode"),
                                         ("print", "true")))
    assert resp.status == 409
    assert _left(tmpd) == [] and not api.coord._transport.starts()
    api.send.assert_not_awaited()
