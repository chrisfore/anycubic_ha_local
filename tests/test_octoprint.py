"""The OctoPrint-compatible API: authorization, state documents, upload and job control."""
# ruff: noqa: F811  (the fixtures imported below are named again as test arguments)
from datetime import timedelta
from unittest.mock import AsyncMock, patch

import pytest
from aiohttp import FormData
from test_print_actions import (  # noqa: F401  (env and quick_start are fixtures)
    PLA_GCODE,
    _setup,
    env,
    quick_start,
)

from custom_components.anycubic import octoprint as octo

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
    assert job["state"] == "Error: Retraction abnormal" and job["error"] == "Retraction abnormal"
    printer = await (await api.client.get(f"{BASE}/api/printer", headers=api.key)).json()
    assert printer["state"]["flags"]["error"] is True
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
