"""The "Camera source" setting and the camera it selects on printers running Rinkhals."""
import asyncio
import json
from unittest.mock import patch

import aiohttp
import pytest
from homeassistant.components.camera import CameraEntityFeature, async_get_image
from homeassistant.config_entries import ConfigEntryState
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from multidict import CIMultiDict
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import mock_stream

from custom_components.anycubic import rinkhals_camera as rinkhals, rinkhals_feed as feed_mod
from custom_components.anycubic.anycubic_local.handshake import HandshakeResult
from custom_components.anycubic.const import DOMAIN

HOST = "printer.example"
HS = HandshakeResult("192.168.1.50", 9883, "u", "p", "DEV", "20029", "SER-1")
# A model with no camera of its own: no camera entity at all on the printer's own source.
HS_NO_CAMERA = HandshakeResult("192.168.1.50", 9883, "u", "p", "DEV", "20021", "SER-1")
CAMERA = "camera.anycubic_kobra_s1_max_camera"
JPEG = b"\xff\xd8" + b"j" * 2000 + b"\xff\xd9"
MULTIPART = "multipart/x-mixed-replace;boundary=boundarydonotcross"
FRAMES = (b"--boundarydonotcross\r\nContent-Type: image/jpeg\r\nContent-Length: 2004\r\n\r\n"
          + JPEG + b"\r\n") * 3


class RecordingTransport:
    """Records everything published, so "no capture command" can be asserted outright."""
    published = []

    def __init__(self, hs, on_report, **k): pass
    def connect(self): pass
    def disconnect(self): pass
    def query(self, t): pass

    def publish(self, t, p):
        type(self).published.append((t.rsplit("/", 1)[-1], json.loads(p).get("action")))


def _video_commands():
    return [action for topic, action in RecordingTransport.published if topic == "video"]


class FakeResponse:
    def __init__(self, status=200, content_type="image/jpeg", body=JPEG, headers=None,
                 stream=None):
        self.status = status
        self.headers = CIMultiDict(headers or {})
        if content_type is not None:
            self.headers["Content-Type"] = content_type
        self.content = stream if stream is not None else mock_stream(body)
        self.closed = False

    def close(self):
        self.closed = True

    def release(self):
        self.closed = True


class FakeSession:
    """Stands in for Home Assistant's client session; answers in order, records each GET."""

    def __init__(self):
        self.answers = []
        self.calls = []

    async def get(self, url, **kwargs):
        self.calls.append((str(url), kwargs))
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(answer, BaseException):
            raise answer
        if answer == "hang":
            await asyncio.sleep(3600)
        return answer


@pytest.fixture
def feed():
    session = FakeSession()
    RecordingTransport.published = []
    with patch.object(rinkhals, "async_get_clientsession", lambda hass: session):
        yield session


async def _setup(hass, options=None, hs=HS, host=HOST):
    entry = MockConfigEntry(domain=DOMAIN, unique_id="SER-1", data={"host": host},
                            options=options or {})
    entry.add_to_hass(hass)
    with patch("custom_components.anycubic.do_handshake", return_value=hs), \
         patch("custom_components.anycubic.coordinator.mqtt_mod.AnycubicMqtt",
               RecordingTransport):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    return entry


def _camera_id(hass):
    return er.async_get(hass).async_get_entity_id("camera", DOMAIN, "SER-1_camera")


RINKHALS = {"camera_source": "rinkhals"}


# ------------------------------------------------- the setting


async def test_the_camera_source_defaults_to_the_printer_camera(hass, feed):
    entry = await _setup(hass)
    flow = await hass.config_entries.options.async_init(entry.entry_id)
    assert flow["type"] is FlowResultType.FORM and flow["step_id"] == "init"
    schema = flow["data_schema"]
    assert schema({}) == {"camera_source": "printer", "slicer_api": False}
    assert schema({"camera_source": "rinkhals"})["camera_source"] == "rinkhals"
    with pytest.raises(Exception):  # noqa: B017 - voluptuous's own error; any refusal will do
        schema({"camera_source": "http://192.0.2.9:8080/"})
    state = hass.states.get(CAMERA)
    assert state.attributes["supported_features"] & CameraEntityFeature.STREAM


async def test_choosing_rinkhals_reloads_the_entry_into_the_other_camera(hass, feed):
    entry = await _setup(hass)
    before = er.async_get(hass).async_get(CAMERA)
    flow = await hass.config_entries.options.async_init(entry.entry_id)
    with patch("custom_components.anycubic.do_handshake", return_value=HS) as handshake, \
         patch("custom_components.anycubic.coordinator.mqtt_mod.AnycubicMqtt",
               RecordingTransport):
        done = await hass.config_entries.options.async_configure(
            flow["flow_id"], {"camera_source": "rinkhals"})
        await hass.async_block_till_done()
    assert done["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options == {"camera_source": "rinkhals"}
    assert handshake.call_count == 1, "the entry was not reloaded, or was reloaded twice"
    assert entry.state is ConfigEntryState.LOADED
    # The same entity, by the same ids: no second camera, none left behind.
    after = er.async_get(hass).async_get(CAMERA)
    assert after.id == before.id and after.unique_id == "SER-1_camera"
    assert len([e for e in er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
                if e.domain == "camera"]) == 1
    assert not hass.states.get(CAMERA).attributes["supported_features"] & CameraEntityFeature.STREAM
    # And the form now opens on what was chosen.
    again = await hass.config_entries.options.async_init(entry.entry_id)
    assert again["data_schema"]({})["camera_source"] == "rinkhals"


async def test_the_entry_has_no_update_listener(hass, feed):
    """Issue #21: from 2025.8 the options flow reloads the entry, and Home Assistant
    deprecates an update listener alongside it (to stop working in 2026.12)."""
    entry = await _setup(hass)
    assert entry.update_listeners == []


async def test_saving_the_same_source_does_not_reload(hass, feed):
    entry = await _setup(hass, RINKHALS)
    flow = await hass.config_entries.options.async_init(entry.entry_id)
    with patch("custom_components.anycubic.do_handshake", return_value=HS) as handshake:
        await hass.config_entries.options.async_configure(
            flow["flow_id"], {"camera_source": "rinkhals"})
        await hass.async_block_till_done()
    assert handshake.call_count == 0


async def test_the_form_strings_exist_in_both_files():
    from pathlib import Path
    base = Path(rinkhals.__file__).parent
    for name in ("strings.json", "translations/en.json"):
        strings = json.loads((base / name).read_text())
        step = strings["options"]["step"]["init"]
        assert step["data"] == {"camera_source": "Camera source",
                                "door_sensor": "Door sensor",
                                "slicer_api": "Allow slicer uploads"}
        # Only the slicer option has a line of help (see test_config_flow.py).
        assert "description" not in step and list(step["data_description"]) == ["slicer_api"]
        assert strings["selector"]["camera_source"]["options"] == {
            "printer": "Printer camera",
            "printer_mjpeg": "Printer camera, quick to start (MJPEG)",
            "rinkhals": "Rinkhals camera"}


# ------------------------------------------------- which camera there is


async def test_a_printer_without_a_camera_has_one_only_on_the_rinkhals_source(hass, feed):
    entry = await _setup(hass, hs=HS_NO_CAMERA)
    assert _camera_id(hass) is None
    with patch("custom_components.anycubic.do_handshake", return_value=HS_NO_CAMERA), \
         patch("custom_components.anycubic.coordinator.mqtt_mod.AnycubicMqtt",
               RecordingTransport):
        await _choose_source(hass, entry, "rinkhals")
        assert _camera_id(hass) is not None
        assert hass.states.get(_camera_id(hass)) is not None
        # Back on the printer's own source there is no camera to show, and the entity is
        # taken away with it, not left behind as one that is never provided again.
        await _choose_source(hass, entry, "printer")
    assert _camera_id(hass) is None


async def _choose_source(hass, entry, source):
    """Through the options flow: it is what reloads the entry (issue #21)."""
    flow = await hass.config_entries.options.async_init(entry.entry_id)
    await hass.config_entries.options.async_configure(flow["flow_id"], {"camera_source": source})
    await hass.async_block_till_done()


async def test_diagnostics_name_the_source_and_not_the_address(hass, feed):
    from custom_components.anycubic.diagnostics import async_get_config_entry_diagnostics

    for options, expected in (({}, "printer"), (RINKHALS, "rinkhals")):
        entry = await _setup(hass, options)
        diag = await async_get_config_entry_diagnostics(hass, entry)
        assert diag["camera_source"] == expected
        assert "8080" not in json.dumps(diag)
        await hass.config_entries.async_remove(entry.entry_id)
        await hass.async_block_till_done()


# ------------------------------------------------- the snapshot


async def test_the_snapshot_is_the_cameras_image(hass, feed):
    await _setup(hass, RINKHALS)
    feed.answers = [FakeResponse()]
    image = await async_get_image(hass, CAMERA)
    assert image.content == JPEG and image.content_type == "image/jpeg"
    url, kwargs = feed.calls[0]
    # Only the path and port are fixed here; the host is always the configured one.
    assert url == "http://printer.example:8080/?action=snapshot"
    assert kwargs["allow_redirects"] is False
    assert feed.answers[0].closed
    assert hass.states.get(CAMERA).state == "idle"


async def test_a_configured_ipv6_address_is_bracketed_in_the_feed_address(hass, feed):
    await _setup(hass, RINKHALS, host="2001:db8::10")
    feed.answers = [FakeResponse()]
    await async_get_image(hass, CAMERA)
    assert feed.calls[0][0] == "http://[2001:db8::10]:8080/?action=snapshot"


@pytest.mark.parametrize(("answer", "why"), [
    (lambda: FakeResponse(content_type="text/html", body=b"<html>not a picture</html>"),
     "what came back is not an image"),
    (lambda: FakeResponse(content_type=None), "what came back does not say what it is"),
    (lambda: FakeResponse(status=404), "the feed answered with an error"),
    (lambda: FakeResponse(status=302, headers={"Location": "http://192.0.2.9/elsewhere"}),
     "the feed answered with a redirect, which is not followed"),
    (lambda: FakeResponse(body=b"j" * (rinkhals.SNAPSHOT_MAX_BYTES + 1)),
     "the image is larger than any snapshot"),
    (lambda: FakeResponse(headers={"Content-Length": str(rinkhals.SNAPSHOT_MAX_BYTES + 1)}),
     "the image says it is larger than any snapshot"),
    (lambda: aiohttp.ClientConnectionError("Cannot connect to host 192.168.1.50:8080"),
     "nothing is listening"),
    (lambda: "hang", "the feed never answers"),
])
async def test_a_snapshot_that_cannot_be_used_is_no_image(hass, feed, caplog, answer, why):
    await _setup(hass, RINKHALS, host="192.168.1.50")
    feed.answers = [answer()]
    with patch.object(rinkhals, "SNAPSHOT_TIMEOUT", 0.05), \
         caplog.at_level("DEBUG", logger=rinkhals.__name__):
        with pytest.raises(HomeAssistantError):
            await async_get_image(hass, CAMERA)
    assert hass.states.get(CAMERA).state == "unavailable", why
    assert len(feed.calls) == 1, "something else was tried"
    assert _video_commands() == [], "the printer's own camera was tried instead"
    assert any(r.name == rinkhals.__name__ for r in caplog.records), "nothing was logged"
    for text in ("192.168.1.50", "192.0.2.9", "8080", "action=", "not a picture", "elsewhere"):
        assert text not in caplog.text


async def test_an_unavailable_camera_is_tried_again_later_without_polling(hass, feed):
    """What says the camera is unavailable is the last time it was asked. Nothing asks it in
    the background, so after a while the entity is offered again, and the next card that
    shows it finds out."""
    from datetime import timedelta

    from homeassistant.util import dt as dt_util
    from pytest_homeassistant_custom_component.common import async_fire_time_changed

    await _setup(hass, RINKHALS)
    feed.answers = [FakeResponse(status=503)]
    with pytest.raises(HomeAssistantError):
        await async_get_image(hass, CAMERA)
    assert hass.states.get(CAMERA).state == "unavailable"

    async_fire_time_changed(
        hass, dt_util.utcnow() + timedelta(seconds=rinkhals.FEED_RETRY_AFTER + 1))
    await hass.async_block_till_done()
    assert hass.states.get(CAMERA).state == "idle"
    assert len(feed.calls) == 1, "the feed was asked with nobody looking"

    feed.answers = [FakeResponse()]
    assert (await async_get_image(hass, CAMERA)).content == JPEG


async def test_an_outage_is_a_warning_once_however_often_it_is_asked(hass, feed, caplog):
    """A card left open on a printer that is off asks again every time the camera is
    offered. One line at the normal level for the outage, and one again for the next."""
    from datetime import timedelta

    from homeassistant.util import dt as dt_util
    from pytest_homeassistant_custom_component.common import async_fire_time_changed

    await _setup(hass, RINKHALS)

    async def ask(answer, later=0):
        feed.answers = [answer]
        if later:
            async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=later))
            await hass.async_block_till_done()
        try:
            await async_get_image(hass, CAMERA)
        except HomeAssistantError:
            pass

    def warnings():
        return [r for r in caplog.records
                if r.name == rinkhals.__name__ and r.levelname == "WARNING"]

    with caplog.at_level("DEBUG", logger=rinkhals.__name__):
        await ask(FakeResponse(status=503))
        await ask(FakeResponse(status=503), later=rinkhals.FEED_RETRY_AFTER + 1)
        await ask(FakeResponse(status=503), later=2 * rinkhals.FEED_RETRY_AFTER + 2)
        assert len(warnings()) == 1 and "status 503" in warnings()[0].getMessage()
        await ask(FakeResponse())
        await ask(FakeResponse(status=500))
        assert len(warnings()) == 2


async def test_a_good_answer_brings_the_camera_back_at_once(hass, feed):
    await _setup(hass, RINKHALS)
    feed.answers = [FakeResponse(status=503), FakeResponse()]
    with pytest.raises(HomeAssistantError):
        await async_get_image(hass, CAMERA)
    assert (await async_get_image(hass, CAMERA)).content == JPEG
    assert hass.states.get(CAMERA).state == "idle"


# ------------------------------------------------- the live view


async def test_the_live_view_is_the_printers_frames_under_our_boundary(hass, feed, hass_client):
    """Was "the printer's stream passed through": since the stream is shared, each viewer
    is sent whole frames under our own boundary, and only the newest when it falls behind
    (here the printer's three frames may all arrive before the viewer is ready)."""
    await _setup(hass, RINKHALS)
    feed.answers = [FakeResponse(content_type=MULTIPART, body=FRAMES)]
    client = await hass_client()
    response = await client.get(f"/api/camera_proxy_stream/{CAMERA}")
    assert response.status == 200
    assert response.headers["Content-Type"] == feed_mod.VIEWER_CONTENT_TYPE
    frames = _viewer_frames(await response.read())
    assert 1 <= len(frames) <= 3 and set(frames) == {JPEG}
    url, kwargs = feed.calls[0]
    assert url == "http://printer.example:8080/?action=stream"
    assert kwargs["allow_redirects"] is False
    assert feed.answers[0].closed
    assert _video_commands() == []


@pytest.mark.parametrize("answer", [
    lambda: FakeResponse(content_type="image/jpeg"),
    lambda: FakeResponse(content_type="text/html", body=b"<html></html>"),
    lambda: FakeResponse(status=500, content_type=MULTIPART),
    lambda: FakeResponse(status=301, content_type=MULTIPART,
                         headers={"Location": "http://192.0.2.9/elsewhere"}),
    lambda: aiohttp.ClientConnectionError("Cannot connect to host 192.168.1.50:8080"),
    lambda: "hang",
])
async def test_a_stream_that_is_not_one_is_refused(hass, feed, hass_client, answer):
    await _setup(hass, RINKHALS)
    feed.answers = [answer()]
    client = await hass_client()
    with patch.object(rinkhals, "CONNECT_TIMEOUT", 0.05):
        response = await client.get(f"/api/camera_proxy_stream/{CAMERA}")
    assert response.status == 502
    assert hass.states.get(CAMERA).state == "unavailable"
    assert len(feed.calls) == 1 and _video_commands() == []
    if isinstance(feed.answers[0], FakeResponse):
        assert feed.answers[0].closed


# ------------------------------------------------- nothing is asked of the printer's own camera


async def test_no_capture_command_is_ever_published_on_the_rinkhals_source(
        hass, feed, hass_client, hass_ws_client):
    """Capture commands start the printer's own camera service and light the chamber. On
    this source the integration sends none: not for a picture, not for the live view, not
    when the printer comes back from a recovery, not when the entity is removed."""
    entry = await _setup(hass, RINKHALS)
    coord = entry.runtime_data
    # The websocket client first: it sets up websocket_api, whose route can't be added
    # once hass_client() has started the HTTP app and frozen its router.
    ws = await hass_ws_client(hass)
    feed.answers = [FakeResponse()]
    await async_get_image(hass, CAMERA)
    feed.answers = [FakeResponse(content_type=MULTIPART, body=FRAMES)]
    client = await hass_client()
    await (await client.get(f"/api/camera_proxy_stream/{CAMERA}")).read()
    # What the frontend asks a camera with a stream; this one has none to give.
    await ws.send_json({"id": 1, "type": "camera/stream", "entity_id": CAMERA})
    assert (await ws.receive_json())["success"] is False
    coord._recoveries = 2
    coord._apply("info", {"state": "free"})
    await hass.async_block_till_done()
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert _video_commands() == []


async def test_the_printer_camera_still_sends_its_capture_commands(hass, feed):
    """The other half of the same statement: the default source is as it was."""
    entry = await _setup(hass)
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert _video_commands() == ["stopCapture"]
    assert feed.calls == []


# ------------------------------------------------- one stream from the printer, shared


SMALL = b"\xff\xd8" + b"s" * 40 + b"\xff\xd9"
VIEW_URL = f"/api/camera_proxy_stream/{CAMERA}"


def _jpeg(n):
    return b"\xff\xd8" + bytes([n]) * 100 + b"\xff\xd9"


def _part(jpeg, length=True, boundary=b"boundarydonotcross"):
    head = b"--" + boundary + b"\r\nContent-Type: image/jpeg\r\n"
    if length:
        head += b"Content-Length: " + str(len(jpeg)).encode() + b"\r\n"
    return head + b"\r\n" + jpeg + b"\r\n"


def _viewer_frames(body):
    """The frames in what a viewer was sent, checking each part's framing."""
    frames = []
    marker = b"--" + feed_mod.VIEWER_BOUNDARY.encode() + b"\r\n"
    for chunk in body.split(marker)[1:]:
        head, _, rest = chunk.partition(b"\r\n\r\n")
        length = int(dict(line.split(b": ", 1) for line in head.split(b"\r\n"))
                      [b"Content-Length"])
        assert rest[length:] == b"\r\n"
        frames.append(rest[:length])
    return frames


def _live():
    """A printer stream the test sends by hand."""
    from unittest.mock import Mock
    return aiohttp.StreamReader(Mock(_reading_paused=False), limit=2**16)


def _live_upstream():
    stream = _live()
    return stream, FakeResponse(content_type=MULTIPART, stream=stream)


async def _settle():
    for _ in range(30):
        await asyncio.sleep(0)


class FakeViewer:
    """A viewer's request and response in one; `hold` makes each write wait until the test
    lets it go, `gone` makes each write fail as for a closed connection."""

    def __init__(self, hold=False):
        self.frames = []
        self.hold = asyncio.Event() if hold else None
        self.writing = False
        self.gone = False
        self.aborted = False
        self.transport = self

    def abort(self):
        self.aborted = True

    async def prepare(self, request):
        pass

    async def write(self, data):
        if self.gone:
            raise ConnectionResetError("Cannot write to closing transport")
        self.writing = True
        if self.hold is not None:
            await self.hold.wait()
        self.writing = False
        self.frames.extend(_viewer_frames(data))


@pytest.fixture
def viewers():
    """Viewers that are tasks calling the camera directly, each with a FakeViewer."""
    made = []

    def make(hass, hold=False, viewer=None):
        from homeassistant.components.camera.helper import get_camera_from_entity_id
        viewer = viewer or FakeViewer(hold)
        camera = get_camera_from_entity_id(hass, CAMERA)
        # The "request" is the viewer itself; its response is the same object.
        viewer.task = asyncio.ensure_future(camera.handle_async_mjpeg_stream(viewer))
        made.append(viewer)
        return viewer

    with patch.object(feed_mod, "viewer_response", lambda request: request):
        yield make
    for viewer in made:
        viewer.task.cancel()


async def _leave(viewer):
    """The viewer goes away: Home Assistant cancels the handler of a closed connection."""
    viewer.task.cancel()
    await asyncio.wait([viewer.task])


async def test_two_viewers_share_one_printer_stream(hass, feed, hass_client):
    await _setup(hass, RINKHALS)
    stream, upstream = _live_upstream()
    feed.answers = [upstream]
    client = await hass_client()
    first = await client.get(VIEW_URL)
    second = await client.get(VIEW_URL)
    assert first.status == second.status == 200
    assert first.headers["Content-Type"] == feed_mod.VIEWER_CONTENT_TYPE

    async def frame(response):
        async with asyncio.timeout(5):
            assert await response.content.readline() == b"--anycubicframe\r\n"
            headers = {}
            while (line := await response.content.readline()) != b"\r\n":
                name, value = line.decode().split(":", 1)
                headers[name.strip().lower()] = value.strip()
            assert headers["content-type"] == "image/jpeg"
            body = await response.content.readexactly(int(headers["content-length"]))
            assert await response.content.readexactly(2) == b"\r\n"
            return body

    for n in (1, 2):
        stream.feed_data(_part(_jpeg(n)))
        assert await frame(first) == _jpeg(n)
        assert await frame(second) == _jpeg(n)
    assert len(feed.calls) == 1, "each viewer opened its own stream from the printer"
    stream.feed_eof()
    await first.read()
    await second.read()
    assert upstream.closed


async def test_viewers_arriving_together_share_one_attempt_to_open(hass, feed, viewers):
    await _setup(hass, RINKHALS)
    feed.answers = ["hang"]
    with patch.object(rinkhals, "CONNECT_TIMEOUT", 0.05):
        a, b = viewers(hass), viewers(hass)
        await asyncio.wait([a.task, b.task])
    assert a.task.result() is None and b.task.result() is None
    assert len(feed.calls) == 1


async def test_a_slow_viewer_skips_frames_and_holds_up_nobody(hass, feed, viewers):
    await _setup(hass, RINKHALS)
    stream, _upstream = _live_upstream()
    feed.answers = [_upstream]
    fast, slow = viewers(hass), viewers(hass, hold=True)
    await _settle()
    stream.feed_data(_part(_jpeg(1)))
    await _settle()
    assert slow.writing, "the slow viewer was not sent the first frame"
    for n in (2, 3, 4):
        stream.feed_data(_part(_jpeg(n)))
        await _settle()
    assert fast.frames == [_jpeg(n) for n in (1, 2, 3, 4)]
    slow.hold.set()
    await _settle()
    # The frame it was stuck on, then the newest: 2 and 3 were never queued for it.
    assert slow.frames == [_jpeg(1), _jpeg(4)]
    stream.feed_data(_part(_jpeg(5)))
    await _settle()
    assert fast.frames[-1] == slow.frames[-1] == _jpeg(5)
    stream.feed_eof()
    await asyncio.wait([fast.task, slow.task])


async def test_a_new_viewer_is_sent_a_fresh_frame_at_once(hass, feed, viewers):
    await _setup(hass, RINKHALS)
    stream, upstream = _live_upstream()
    feed.answers = [upstream]
    first = viewers(hass)
    await _settle()
    stream.feed_data(_part(_jpeg(7)))
    await _settle()
    late = viewers(hass)
    await _settle()
    assert late.frames == [_jpeg(7)]
    assert len(feed.calls) == 1
    stream.feed_eof()
    await asyncio.wait([first.task, late.task])


async def test_the_stream_is_kept_a_moment_after_the_last_viewer_leaves(hass, feed, viewers):
    from datetime import timedelta

    from homeassistant.util import dt as dt_util
    from pytest_homeassistant_custom_component.common import async_fire_time_changed

    await _setup(hass, RINKHALS)
    stream, upstream = _live_upstream()
    feed.answers = [upstream]
    first = viewers(hass)
    await _settle()
    stream.feed_data(_part(_jpeg(1)))
    await _settle()
    await _leave(first)
    async_fire_time_changed(
        hass, dt_util.utcnow() + timedelta(seconds=feed_mod.GRACE_PERIOD - 2))
    await _settle()
    assert not upstream.closed, "closed with no grace period"

    # A page reloading its camera address comes back within it, to the same stream.
    again = viewers(hass)
    await _settle()
    stream.feed_data(_part(_jpeg(2)))
    await _settle()
    assert again.frames[-1] == _jpeg(2)
    assert len(feed.calls) == 1
    # The grace period that was running no longer applies.
    async_fire_time_changed(
        hass, dt_util.utcnow() + timedelta(seconds=feed_mod.GRACE_PERIOD + 1))
    await _settle()
    assert not upstream.closed

    await _leave(again)
    async_fire_time_changed(
        hass, dt_util.utcnow() + timedelta(seconds=2 * feed_mod.GRACE_PERIOD + 2))
    await _settle()
    assert upstream.closed, "the printer's stream was left open with nobody watching"

    # The next viewer opens a fresh one.
    stream2, upstream2 = _live_upstream()
    feed.answers = [upstream2]
    last = viewers(hass)
    await _settle()
    assert len(feed.calls) == 2
    stream2.feed_eof()
    await asyncio.wait([last.task])
    assert upstream2.closed


@pytest.mark.parametrize(("answer", "problem"), [
    (lambda: FakeResponse(status=500, content_type=MULTIPART), "status 500"),
    (lambda: FakeResponse(content_type="image/jpeg"), "not a multipart stream"),
    (lambda: FakeResponse(content_type="multipart/x-mixed-replace"), "not a multipart stream"),
    (lambda: aiohttp.ClientConnectionError("x"), "ClientConnectionError"),
    (lambda: "hang", "timed out"),
])
async def test_a_stream_that_cannot_be_opened_is_reported_as_before(
        hass, feed, viewers, caplog, answer, problem):
    await _setup(hass, RINKHALS)
    feed.answers = [answer()]
    with patch.object(rinkhals, "CONNECT_TIMEOUT", 0.05), \
         caplog.at_level("DEBUG", logger=rinkhals.__name__):
        viewer = viewers(hass)
        await asyncio.wait([viewer.task])
    assert viewer.task.result() is None
    warnings = [r.getMessage() for r in caplog.records
                if r.name == rinkhals.__name__ and r.levelname == "WARNING"]
    assert warnings == [f"the Rinkhals camera feed could not be read ({problem})"]
    assert hass.states.get(CAMERA).state == "unavailable"
    if isinstance(feed.answers[0], FakeResponse):
        assert feed.answers[0].closed


@pytest.mark.parametrize("failure", [
    "ends", "stalls", "oversize", "garbled", "client error"])
async def test_a_stream_that_fails_ends_every_viewer_and_is_opened_afresh(
        hass, feed, viewers, failure):
    await _setup(hass, RINKHALS)
    stream, upstream = _live_upstream()
    feed.answers = [upstream]
    with patch.object(feed_mod, "STALL_TIMEOUT", 0.05):
        a, b = viewers(hass), viewers(hass)
        await _settle()
        stream.feed_data(_part(_jpeg(1)))
        await _settle()
        if failure == "ends":
            stream.feed_eof()
        elif failure == "oversize":
            stream.feed_data(b"--boundarydonotcross\r\nContent-Length: "
                             + str(rinkhals.SNAPSHOT_MAX_BYTES + 1).encode() + b"\r\n\r\n")
        elif failure == "garbled":
            stream.feed_data(b"x" * (rinkhals.SNAPSHOT_MAX_BYTES + 70000))
        elif failure == "client error":
            stream.set_exception(aiohttp.ClientPayloadError("x"))
        async with asyncio.timeout(5):
            await asyncio.wait([a.task, b.task])
    assert a.frames == b.frames == [_jpeg(1)]
    assert upstream.closed
    # What the printer's stream did after it had been opened was never reported (as
    # before): the camera stays offered, and the next viewer opens a fresh stream.
    assert hass.states.get(CAMERA).state == "idle"
    stream2, upstream2 = _live_upstream()
    feed.answers = [upstream2]
    c = viewers(hass)
    await _settle()
    assert len(feed.calls) == 2
    stream2.feed_data(_part(_jpeg(2)))
    await _settle()
    assert c.frames == [_jpeg(2)]
    stream2.feed_eof()
    await asyncio.wait([c.task])


async def test_unloading_stops_the_stream_and_ends_every_viewer(hass, feed, viewers):
    entry = await _setup(hass, RINKHALS)
    stream, upstream = _live_upstream()
    feed.answers = [upstream]
    viewer = viewers(hass)
    await _settle()
    stream.feed_data(_part(_jpeg(1)))
    await _settle()
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    async with asyncio.timeout(5):
        await asyncio.wait([viewer.task])
    assert upstream.closed


async def test_unloading_in_the_grace_period_stops_the_stream(hass, feed, viewers):
    entry = await _setup(hass, RINKHALS)
    stream, upstream = _live_upstream()
    feed.answers = [upstream]
    viewer = viewers(hass)
    await _settle()
    await _leave(viewer)
    assert not upstream.closed
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert upstream.closed


async def test_the_snapshot_is_a_fresh_frame_from_the_stream(hass, feed, viewers):
    await _setup(hass, RINKHALS)
    stream, upstream = _live_upstream()
    feed.answers = [upstream]
    viewer = viewers(hass)
    await _settle()
    stream.feed_data(_part(_jpeg(3)))
    await _settle()
    image = await async_get_image(hass, CAMERA)
    assert image.content == _jpeg(3)
    assert [url for url, _ in feed.calls] == ["http://printer.example:8080/?action=stream"]

    # One too old for that is not used: the printer is asked for a snapshot.
    feed.answers = [FakeResponse()]
    with patch.object(feed_mod, "FRESH_FOR", -1.0):
        assert (await async_get_image(hass, CAMERA)).content == JPEG
    assert feed.calls[-1][0] == "http://printer.example:8080/?action=snapshot"
    stream.feed_eof()
    await asyncio.wait([viewer.task])


# ------------------------------------------------- reading the printer's parts


class Chunks:
    """A stream that hands its data over in the given pieces."""

    def __init__(self, chunks):
        self.chunks = list(chunks)

    async def read(self, n):
        return self.chunks.pop(0) if self.chunks else b""


async def _frames(chunks, boundary="boundarydonotcross", max_frame=1000):
    return [f async for f in feed_mod.iter_frames(Chunks(chunks), boundary, max_frame)]


@pytest.mark.parametrize("length", [True, False], ids=["content-length", "no-length"])
async def test_parts_are_read_however_the_stream_is_split(length):
    # Without a length, a frame is whole only once the next delimiter comes: here the
    # closing one ends the last.
    data = (b"preamble\r\n" + _part(SMALL, length) + _part(_jpeg(9)[:60], length)
            + _part(SMALL, length) + b"--boundarydonotcross--\r\n")
    expected = [SMALL, _jpeg(9)[:60], SMALL]
    assert await _frames([data]) == expected
    assert await _frames([bytes([c]) for c in data]) == expected
    for cut in range(1, len(data)):
        assert await _frames([data[:cut], data[cut:]]) == expected, cut


async def test_a_part_without_a_length_ends_at_the_next_boundary_only():
    # A frame holding the boundary's text, but not after a line break, is not cut there.
    jpeg = b"\xff\xd8 --boundarydonotcross \xff\xd9"
    data = _part(jpeg, length=False) + _part(SMALL, length=False)
    assert await _frames([data]) == [jpeg]


async def test_the_closing_boundary_ends_the_frames():
    data = _part(SMALL) + b"--boundarydonotcross--\r\n" + _part(_jpeg(1))
    assert await _frames([data]) == [SMALL]


@pytest.mark.parametrize(("data", "why"), [
    (_part(b"j" * 1001), "frame too large"),
    (_part(b"j" * 1001, length=False) + _part(SMALL), "frame too large"),
    (b"--boundarydonotcross\r\nContent-Length: 99999999999\r\n\r\n", "frame too large"),
    (b"--boundarydonotcross\r\nContent-Length: lots\r\n\r\n", "garbled stream"),
    (b"y" * 1100, "garbled stream"),
    (b"--boundarydonotcross\r\nX: " + b"h" * 9000 + b"\r\n\r\n", "garbled stream"),
])
async def test_an_oversize_or_garbled_stream_is_a_failure(data, why):
    with pytest.raises(feed_mod.FeedError, match=why):
        await _frames([data[i:i + 300] for i in range(0, len(data), 300)])


async def test_a_frame_without_a_length_is_capped_while_it_is_read():
    """Nothing is held past the cap waiting for a boundary that does not come."""
    pieces = [b"--boundarydonotcross\r\n\r\n"] + [b"j" * 300] * 100
    stream = Chunks(pieces)
    with pytest.raises(feed_mod.FeedError, match="frame too large"):
        [f async for f in feed_mod.iter_frames(stream, "boundarydonotcross", 1000)]
    assert len(stream.chunks) > 90


@pytest.mark.parametrize(("content_type", "boundary"), [
    (MULTIPART, "boundarydonotcross"),
    ('multipart/x-mixed-replace; charset=x; BOUNDARY="frame"', "frame"),
    ("multipart/x-mixed-replace", None),
    ("multipart/x-mixed-replace;boundary=", None),
])
def test_the_boundary_is_taken_from_the_content_type(content_type, boundary):
    assert feed_mod.stream_boundary(content_type) == boundary


# ------------------------------------------------- review round: viewers that stop, and guards


def _feed_of(hass):
    from homeassistant.components.camera.helper import get_camera_from_entity_id
    return get_camera_from_entity_id(hass, CAMERA)._feed


async def test_a_viewer_that_stops_reading_is_ended_and_does_not_keep_the_stream(
        hass, feed, viewers):
    """A phone app suspended or a laptop asleep: the connection stays open but nothing
    reads it. The viewer is ended after the write limit and no longer counted, so the
    printer's stream closes after the grace period."""
    from datetime import timedelta

    from homeassistant.util import dt as dt_util
    from pytest_homeassistant_custom_component.common import async_fire_time_changed

    await _setup(hass, RINKHALS)
    stream, upstream = _live_upstream()
    feed.answers = [upstream]
    with patch.object(feed_mod, "VIEWER_WRITE_TIMEOUT", 0.05):
        fast, stuck = viewers(hass), viewers(hass, hold=True)
        await _settle()
        stream.feed_data(_part(_jpeg(1)))
        await _settle()
        assert stuck.writing
        async with asyncio.timeout(5):
            await asyncio.wait([stuck.task])
    assert stuck.aborted, "the stuck viewer's connection was left open"
    stream.feed_data(_part(_jpeg(2)))
    await _settle()
    assert fast.frames == [_jpeg(1), _jpeg(2)]
    await _leave(fast)
    assert _feed_of(hass)._grace is not None, "a stuck viewer is still counted as watching"
    async_fire_time_changed(
        hass, dt_util.utcnow() + timedelta(seconds=feed_mod.GRACE_PERIOD + 1))
    await _settle()
    assert upstream.closed


async def test_a_viewer_whose_connection_is_gone_ends_alone(hass, feed, viewers):
    await _setup(hass, RINKHALS)
    stream, upstream = _live_upstream()
    feed.answers = [upstream]
    stays, goes = viewers(hass), viewers(hass)
    await _settle()
    stream.feed_data(_part(_jpeg(1)))
    await _settle()
    goes.gone = True
    stream.feed_data(_part(_jpeg(2)))
    await _settle()
    assert goes.task.done() and goes.task.exception() is None
    assert not stays.task.done()
    stream.feed_data(_part(_jpeg(3)))
    await _settle()
    assert stays.frames == [_jpeg(1), _jpeg(2), _jpeg(3)]
    assert not upstream.closed and len(feed.calls) == 1
    stream.feed_eof()
    await asyncio.wait([stays.task])


async def test_a_stopped_streams_frame_is_never_served(hass, feed, viewers):
    await _setup(hass, RINKHALS)
    stream, upstream = _live_upstream()
    feed.answers = [upstream]
    first = viewers(hass)
    await _settle()
    stream.feed_data(_part(_jpeg(3)))
    await _settle()
    stream.feed_eof()
    await asyncio.wait([first.task])
    # Well within FRESH_FOR, but the stream has stopped: the printer is asked.
    feed.answers = [FakeResponse()]
    assert (await async_get_image(hass, CAMERA)).content == JPEG
    assert feed.calls[-1][0] == "http://printer.example:8080/?action=snapshot"
    # Nor is it the first thing the next stream's viewer is sent.
    stream2, upstream2 = _live_upstream()
    feed.answers = [upstream2]
    second = viewers(hass)
    await _settle()
    assert second.frames == []
    stream2.feed_eof()
    await asyncio.wait([second.task])


async def test_everyone_leaving_while_the_stream_opens_still_closes_it(hass, feed, viewers):
    from datetime import timedelta

    from homeassistant.util import dt as dt_util
    from pytest_homeassistant_custom_component.common import async_fire_time_changed

    await _setup(hass, RINKHALS)
    stream, upstream = _live_upstream()
    opened = asyncio.Event()

    async def slow_get(url, **kwargs):
        feed.calls.append((url, kwargs))
        await opened.wait()
        return upstream

    feed.get = slow_get
    viewer = viewers(hass)
    await _settle()
    await _leave(viewer)
    opened.set()
    await _settle()
    assert not upstream.closed
    async_fire_time_changed(
        hass, dt_util.utcnow() + timedelta(seconds=feed_mod.GRACE_PERIOD + 1))
    await _settle()
    assert upstream.closed, "the stream was left open with nobody watching and no timer"


async def test_nothing_is_opened_after_unload(hass, feed):
    from homeassistant.components.camera.helper import get_camera_from_entity_id

    entry = await _setup(hass, RINKHALS)
    camera = get_camera_from_entity_id(hass, CAMERA)
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    _stream, upstream = _live_upstream()
    feed.answers = [upstream]
    viewer = FakeViewer()
    with patch.object(feed_mod, "viewer_response", lambda request: request):
        assert await camera.handle_async_mjpeg_stream(viewer) is None
    assert feed.calls == []


async def test_a_content_length_of_any_size_is_refused_without_error():
    data = b"--boundarydonotcross\r\nContent-Length: " + b"9" * 5000 + b"\r\n\r\n"
    with pytest.raises(feed_mod.FeedError, match="frame too large"):
        await _frames([data])


@pytest.mark.parametrize("sent_dashes", [b"--", b"----"], ids=["as-declared", "rfc"])
@pytest.mark.parametrize("length", [True, False], ids=["content-length", "no-length"])
async def test_a_boundary_declared_with_its_dashes_is_read(sent_dashes, length):
    """`boundary=--frame`: some servers then send `--frame`, some `----frame`."""
    boundary = feed_mod.stream_boundary("multipart/x-mixed-replace;boundary=--frame")
    assert boundary == "frame"
    sent = sent_dashes[2:] + b"frame"
    data = (_part(SMALL, length, sent) + _part(_jpeg(2)[:50], length, sent)
            + sent_dashes + b"frame--\r\n")
    assert await _frames([data], boundary) == [SMALL, _jpeg(2)[:50]]
