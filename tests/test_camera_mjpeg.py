"""The "printer_mjpeg" camera source: the printer's stream served as MJPEG, through one FFmpeg."""
import asyncio
import stat
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.anycubic import camera as camera_mod
from custom_components.anycubic.anycubic_local.handshake import HandshakeResult
from custom_components.anycubic.const import DOMAIN

HS = HandshakeResult("1.2.3.4", 9883, "u", "p", "DEV", "20029", "SER-1")
# A capture kick, as the slicer sends it (coordinator.async_start_capture).
KICK = [("camera_stop", {}), ("camera_start", {})]
PUT_BACK = [("camera_stop", {}), ("light", {"on": False})]

# Stands in for FFmpeg: writes frames as its mpjpeg muxer does, then holds the stream
# open as a printer would; or fails at once as FFmpeg does on a printer that refuses.
FAKE_FFMPEG = r'''#!/usr/bin/env python3
import pathlib, sys, time
here = pathlib.Path(__file__).parent
with open(here / "launches", "a") as f:
    f.write(" ".join(sys.argv[1:]) + "\n")
mode = (here / "mode").read_text().strip()
if mode == "fail":
    sys.stderr.write("Server returned 429 Too Many Requests\n")
    sys.exit(1)
out = sys.stdout.buffer
for i in range(int(mode)):
    jpg = b"\xff\xd8frame-%d\xff\xd9" % i
    out.write(b"--ffmpeg\r\nContent-type: image/jpeg\r\nContent-length: %d\r\n\r\n" % len(jpg)
              + jpg + b"\r\n")
    out.flush()
    time.sleep(0.02)
time.sleep(30)
'''


class FakeTransport:
    def __init__(self, hs, on_report, **k): pass
    def connect(self): pass
    def disconnect(self): pass
    def query(self, t): pass
    def publish(self, t, p): pass


@pytest.fixture(autouse=True)
def _fast():
    with patch("custom_components.anycubic.coordinator.VIDEO_KICK_DELAY", 0), \
         patch("custom_components.anycubic.coordinator.VIDEO_REPORT_TIMEOUT", 0.05), \
         patch.object(camera_mod, "MJPEG_LINGER", 0.2), \
         patch.object(camera_mod, "MJPEG_RETRY_DELAY", 0), \
         patch.object(camera_mod, "MJPEG_FIRST_FRAME_TIMEOUT", 3.0):
        yield


@pytest.fixture
def ffmpeg_bin(tmp_path):
    script = tmp_path / "ffmpeg"
    script.write_text(FAKE_FFMPEG)
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    (tmp_path / "mode").write_text("200")
    with patch.object(camera_mod.ffmpeg, "get_ffmpeg_manager",
                      lambda hass: SimpleNamespace(binary=str(script))):
        yield SimpleNamespace(
            mode=lambda m: (tmp_path / "mode").write_text(m),
            launches=lambda: ((tmp_path / "launches").read_text().splitlines()
                              if (tmp_path / "launches").exists() else []))


@pytest.fixture
async def mjpeg(hass, ffmpeg_bin):
    from homeassistant.components.camera import DATA_COMPONENT

    entry = MockConfigEntry(domain=DOMAIN, unique_id="SER-1", data={"host": "1.2.3.4"},
                            options={"camera_source": "printer_mjpeg"})
    entry.add_to_hass(hass)
    with patch("custom_components.anycubic.do_handshake", return_value=HS), \
         patch("custom_components.anycubic.coordinator.mqtt_mod.AnycubicMqtt", FakeTransport):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    coord = entry.runtime_data
    coord.async_send_command = AsyncMock()
    entity_id = er.async_get(hass).async_get_entity_id("camera", DOMAIN, "SER-1_camera")
    cam = hass.data[DATA_COMPONENT].get_entity(entity_id)

    def sent():
        return [(c.args[0], c.kwargs) for c in coord.async_send_command.await_args_list]

    async def linger_lapses():
        await asyncio.sleep(camera_mod.MJPEG_LINGER + 0.1)
        await hass.async_block_till_done()
        if cam._linger_task is not None:
            await cam._linger_task

    yield SimpleNamespace(cam=cam, entity_id=entity_id, coord=coord, sent=sent,
                          ffmpeg=ffmpeg_bin, linger_lapses=linger_lapses)
    if entry.state is ConfigEntryState.LOADED:
        await hass.config_entries.async_unload(entry.entry_id)


async def _read_frames(resp, count):
    """Read a multipart MJPEG response until `count` distinct frames have come."""
    buf = b""
    while True:
        buf += await asyncio.wait_for(resp.content.read(4096), 5)
        frames = {part[part.index(b"frame-"):part.index(b"\xff\xd9")]
                  for part in buf.split(b"--frameboundary")[1:] if b"\xff\xd9" in part}
        if len(frames) >= count:
            return frames


async def test_the_source_serves_mjpeg_and_offers_no_hls(mjpeg):
    assert isinstance(mjpeg.cam, camera_mod.AnycubicMjpegCamera)
    assert not mjpeg.cam.supported_features
    assert await mjpeg.cam.async_create_stream() is None
    assert mjpeg.sent() == []                     # set up, and nothing started


async def test_a_still_starts_capture_and_everything_is_put_back_after(mjpeg):
    assert await mjpeg.cam.async_camera_image() == b"\xff\xd8frame-0\xff\xd9"
    assert mjpeg.sent() == KICK
    [args] = mjpeg.ffmpeg.launches()
    assert "-probesize 32768 -analyzeduration 1000000" in args
    assert args.endswith("-i http://1.2.3.4:18088/flv -an -c:v mjpeg -q:v 5 -f mpjpeg -")
    await mjpeg.linger_lapses()
    assert mjpeg.sent() == KICK + PUT_BACK
    assert mjpeg.cam._feed is None


async def test_live_view_streams_frames_and_a_still_meanwhile_reuses_them(hass, mjpeg,
                                                                          hass_client):
    client = await hass_client()
    resp = await client.get(f"/api/camera_proxy_stream/{mjpeg.entity_id}")
    assert resp.status == 200
    assert len(await _read_frames(resp, 3)) >= 3
    mjpeg.cam._still_at = None                    # a still is due
    still = await mjpeg.cam.async_camera_image()
    assert still.startswith(b"\xff\xd8frame-")
    assert len(mjpeg.ffmpeg.launches()) == 1
    assert mjpeg.sent() == KICK
    resp.close()


async def test_two_viewers_share_one_reader_and_capture_stops_after_the_last(hass, mjpeg,
                                                                             hass_client):
    client = await hass_client()
    url = f"/api/camera_proxy_stream/{mjpeg.entity_id}"
    first = await client.get(url)
    await _read_frames(first, 2)
    second = await client.get(url)
    await _read_frames(second, 2)
    assert len(mjpeg.ffmpeg.launches()) == 1      # the printer serves one reader
    first.close()
    await asyncio.sleep(0.1)
    assert mjpeg.cam._viewers == 1
    second.close()
    for _ in range(50):
        if not mjpeg.cam._viewers:
            break
        await asyncio.sleep(0.05)
    await mjpeg.linger_lapses()
    assert mjpeg.sent() == KICK + PUT_BACK
    assert mjpeg.cam._feed is None


async def test_a_viewer_back_within_the_linger_finds_capture_running(hass, mjpeg):
    await mjpeg.cam.async_camera_image()
    await asyncio.sleep(camera_mod.MJPEG_LINGER / 2)
    mjpeg.cam._still_at = None
    await mjpeg.cam.async_camera_image()
    assert len(mjpeg.ffmpeg.launches()) == 1
    assert mjpeg.sent() == KICK


async def test_a_printer_that_refuses_gets_one_retry_then_capture_is_stopped(mjpeg):
    mjpeg.ffmpeg.mode("fail")
    assert await mjpeg.cam.async_camera_image() is None
    assert len(mjpeg.ffmpeg.launches()) == camera_mod.MJPEG_OPEN_ATTEMPTS
    assert mjpeg.sent() == KICK * camera_mod.MJPEG_OPEN_ATTEMPTS + PUT_BACK


async def test_a_refused_live_view_answers_unavailable(mjpeg, hass_client):
    mjpeg.ffmpeg.mode("fail")
    client = await hass_client()
    resp = await client.get(f"/api/camera_proxy_stream/{mjpeg.entity_id}")
    assert resp.status == 503


async def test_a_feed_that_ends_is_opened_again_for_the_viewer(hass, mjpeg, hass_client):
    mjpeg.ffmpeg.mode("200")
    client = await hass_client()
    resp = await client.get(f"/api/camera_proxy_stream/{mjpeg.entity_id}")
    await _read_frames(resp, 2)
    mjpeg.cam._feed._proc.kill()                  # the printer stopped serving
    for _ in range(100):
        if len(mjpeg.ffmpeg.launches()) == 2:
            break
        await asyncio.sleep(0.05)
    assert len(mjpeg.ffmpeg.launches()) == 2
    resp.close()


async def test_a_viewer_gone_before_the_first_frame_leaves_nothing_running(hass, mjpeg):
    """Cancelled while waiting for the first frame (the card closed, or camera_proxy's
    timeout): FFmpeg is ended and capture stopped, lights put back, not left for nobody."""
    mjpeg.ffmpeg.mode("0")                        # connects, never gives a frame
    feeds = []
    start = camera_mod._MjpegFeed.async_start

    async def recording_start(feed, hass_, url):
        feeds.append(feed)
        await start(feed, hass_, url)

    with patch.object(camera_mod._MjpegFeed, "async_start", recording_start):
        still = hass.async_create_task(mjpeg.cam._async_take_still())
        for _ in range(100):
            if mjpeg.ffmpeg.launches():
                break
            await asyncio.sleep(0.05)
        still.cancel()
        with pytest.raises(asyncio.CancelledError):
            await still
    [feed] = feeds
    assert feed._proc.returncode is not None
    assert mjpeg.cam._feed is None
    assert mjpeg.sent() == KICK + PUT_BACK


async def test_a_stalled_feed_is_opened_again_for_the_viewer(hass, mjpeg, hass_client):
    """The connection stays open but frames stop: FFmpeg still runs, and the feed is
    replaced anyway."""
    mjpeg.ffmpeg.mode("2")                        # two frames, then silence
    with patch.object(camera_mod, "MJPEG_FRAME_TIMEOUT", 0.5):
        client = await hass_client()
        resp = await client.get(f"/api/camera_proxy_stream/{mjpeg.entity_id}")
        await _read_frames(resp, 2)
        for _ in range(100):
            if len(mjpeg.ffmpeg.launches()) >= 2:
                break
            await asyncio.sleep(0.05)
        assert len(mjpeg.ffmpeg.launches()) >= 2
        resp.close()


async def test_a_still_does_not_hand_out_the_frame_of_a_stalled_feed(hass, mjpeg):
    mjpeg.ffmpeg.mode("1")                        # one frame, then silence
    with patch.object(camera_mod, "MJPEG_FRAME_TIMEOUT", 0.3), \
         patch.object(camera_mod, "MJPEG_LINGER", 5):
        assert await mjpeg.cam._async_take_still() == b"\xff\xd8frame-0\xff\xd9"
        stalled = mjpeg.cam._feed
        await asyncio.sleep(0.4)
        assert stalled.running and stalled.stalled
        await mjpeg.cam._async_take_still()
    assert len(mjpeg.ffmpeg.launches()) == 2
    assert mjpeg.cam._feed is not stalled
    assert stalled._proc.returncode is not None


async def test_removing_the_entity_ends_ffmpeg_and_capture(hass, mjpeg):
    await mjpeg.cam.async_camera_image()
    proc = mjpeg.cam._feed._proc
    await hass.config_entries.async_unload(mjpeg.cam.coordinator.config_entry.entry_id)
    await hass.async_block_till_done()
    assert proc.returncode is not None
    assert ("camera_stop", {}) in mjpeg.sent()
