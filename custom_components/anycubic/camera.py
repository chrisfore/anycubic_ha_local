"""Live camera — the printer's on-demand H.264 FLV stream."""
from __future__ import annotations

import asyncio
import logging
import shlex
from time import monotonic
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from aiohttp import web
from homeassistant.components import ffmpeg
from homeassistant.components.camera import (
    Camera,
    CameraEntityFeature,
    async_get_still_stream,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.event import async_call_later

from .const import (
    CAMERA_LIGHT_MODELS,
    CAMERA_MODELS,
    CAMERA_SOURCE_PRINTER_MJPEG,
    CAMERA_SOURCE_RINKHALS,
    CONF_CAMERA_SOURCE,
    DOMAIN,
    ENCLOSED_MODELS,
    MANUFACTURER,
    MODEL_NAMES,
)
from .coordinator import AnycubicCoordinator
from .rinkhals_camera import AnycubicRinkhalsCamera

if TYPE_CHECKING:
    from homeassistant.components.stream import Stream

_LOGGER = logging.getLogger(__name__)

# Capture re-kick (issue #15). Home Assistant asks stream_source() once per camera entity
# and keeps the Stream it builds from the answer, so the kick in stream_source() happens
# once; when the printer stops capturing (a power cycle) the kept Stream's worker retries
# a URL nothing is serving. While that Stream is in use and failing, capture is started
# again — but a printer whose camera service is broken answers every start with a failure
# a quarter of a minute later, so never more often than this, and half as often after each
# kick that did not bring the stream back, down to once per MAX.
CAPTURE_REKICK_MIN_INTERVAL = 30.0
CAPTURE_REKICK_MAX_INTERVAL = 300.0
# Capture lights the chamber, so it is started again by itself only while somebody is
# watching — and the Stream cannot say whether anybody is. An output's idle timer starts
# when a segment arrives, so a worker that cannot open the URL keeps the output a card
# made, and keeps retrying, long after the browser has gone. What is gone by instead is
# how long ago anything last asked for the stream: for this long after, a failing stream
# is kicked; once it has passed, a stream still failing is stopped, and the next request
# starts it, and capture, afresh. "Preload camera stream" is exempt: that is the user
# asking for the stream to be kept alive, and only the MAX interval above holds it back.
CAPTURE_VIEWER_WINDOW = 600.0
# A stream that drops while it is being watched counts as asked for again (a card left
# open on a long print makes only the one request). The evidence is its output: Home
# Assistant removes a playing stream's output 30 s after the last segment request. But a
# NEW output — and every restart here makes one — is kept for a 60 s startup timeout
# whether or not anything is requested, so STREAM_HEALTHY_AFTER proves nothing about
# viewers: a camera that plays for fifty seconds and drops would reopen the window each
# time, for ever. That startup timeout runs from the output's first segment, and the
# time measured here runs from the start of the attempt, before the source is opened,
# which can itself take the worker's 30 s source timeout. So 90 s at the least; only an
# output still there after this long has had a segment requested within the last 30 s.
STREAM_WATCHED_AFTER = 120.0
# Once a Stream has failed, its reporting "available" again says nothing: it does so at
# the start of every attempt to open the URL. An attempt that is going to fail has done
# so within the worker's 30 s source timeout; one still up after this long is playing.
STREAM_HEALTHY_AFTER = 45.0
# Stopping a worker waits for it, and one stuck opening a printer that does not answer
# gives up only at its source timeout. Removing the entity does not wait that long: the
# worker has been told to quit by then and ends on its own.
STREAM_STOP_TIMEOUT = 10.0

# Still images (issue #21). The printer serves no snapshot of its own: a still is one frame
# of the stream, and the stream is only there once capture has been started — which turns
# the light on. So a still is taken by starting capture, reading one frame, stopping capture
# and switching back off a light that had been off (a frame taken in the dark is black; the
# first frame takes about 7 s on a Kobra S1 Max). A card asks again every 10 s, so the frame
# is kept: it is taken again only when the job's state has changed since, or, at most once
# per STILL_REFRESH_INTERVAL, while the light is on anyway or someone is watching the stream.
STILL_REFRESH_INTERVAL = 60.0
STILL_TIMEOUT = 20.0

# Home Assistant's name for the Stream output a recording is written through.
_RECORDER_OUTPUT = "recorder"

# The schemes a reported stream URL may have (see AnycubicCamera._stream_url).
_STREAM_SCHEMES = ("http", "https", "rtsp")

# How FFmpeg opens the printer's HTTP-FLV stream. With its defaults it reads the start of
# the stream for 15 s before it hands out a single packet (measured on a Kobra X: the
# probe waits for more data than the stream carries in that time), which is most of the
# wait before a card shows the camera; the slicer's player starts at once. The stream is
# H.264 alone, announced in its first tags, so a short probe finds all there is: it opens
# in about a second. For Home Assistant's Stream (HLS) and for stills.
_HTTP_OPEN_OPTIONS = {"probesize": "32768", "analyzeduration": "1000000"}

# MJPEG live view (the "printer_mjpeg" camera source). Home Assistant's HLS shows nothing
# until it has a whole segment, six seconds of video, so a card takes seven or eight
# seconds to start even with the short probe. Served as MJPEG, each frame reaches the
# browser as soon as FFmpeg has it: about a second and a half after the card is opened.
# The price is FFmpeg re-encoding the stream as JPEG while it is watched. The printer
# serves one reader at a time, so one FFmpeg reads it and every viewer, and every still
# taken meanwhile, gets its frames.
MJPEG_QUALITY = 5                # FFmpeg -q:v: 2 is best, 31 worst; 5 is about 26 KB a frame
MJPEG_FIRST_FRAME_TIMEOUT = 8.0  # from capture started to the first frame, before a retry
MJPEG_FRAME_TIMEOUT = 10.0       # no frame for this long: the feed is taken as dead
MJPEG_OPEN_ATTEMPTS = 2
MJPEG_RETRY_DELAY = 1.0
# How long capture is kept after the last viewer has gone, or after a still: a card that
# is opened again, or asks for live view right after its still, finds it running.
MJPEG_LINGER = 10.0


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, add: AddEntitiesCallback) -> None:
    # Only models with a local camera (built-in on enclosed and on the Kobra 4 / X, add-on on
    # the Kobra 3 family). Kobra 2 has no camera.
    coord: AnycubicCoordinator = entry.runtime_data
    if entry.options.get(CONF_CAMERA_SOURCE) == CAMERA_SOURCE_RINKHALS:
        # The "Camera source" option. Rinkhals serves its feed on every model it runs on,
        # so this camera exists whatever the model — and under the same unique id as the
        # one below, so the option changes what is behind the entity, not which entity.
        add([AnycubicRinkhalsCamera(coord)])
    elif coord.hs.model_id in CAMERA_MODELS:
        if entry.options.get(CONF_CAMERA_SOURCE) == CAMERA_SOURCE_PRINTER_MJPEG:
            add([AnycubicMjpegCamera(coord)])
        else:
            add([AnycubicCamera(coord)])
    else:
        # A model with no camera of its own, back on the printer's source after having
        # been on the other: its camera entity would stay in the registry for good as one
        # that is never provided again.
        registry = er.async_get(hass)
        stale = registry.async_get_entity_id("camera", DOMAIN, f"{coord.hs.serial}_camera")
        if stale is not None:
            registry.async_remove(stale)


def _is_http(url: str | None) -> bool:
    return (url or "").lower().startswith(("http://", "https://"))


def _ffmpeg_input(url: str) -> str:
    """The input part of an FFmpeg command for `url` (see _HTTP_OPEN_OPTIONS)."""
    if not _is_http(url):
        return url
    options = " ".join(f"-{key} {value}" for key, value in _HTTP_OPEN_OPTIONS.items())
    return f"{options} -i {shlex.quote(url)}"


async def async_stop_stream(stream: Stream) -> None:
    """Stop a Stream's worker for good.

    The outputs are removed one by one first, rather than left for stop() to drop,
    because removing one is what releases a playlist request still waiting on it.

    Stream.stop() is the rest of it unless "Preload camera stream" is on: then it
    drops the outputs and leaves the worker running, on purpose, and nothing public
    ends it. `_stop` is the method stop() itself calls otherwise; it is looked up
    rather than assumed, so a Home Assistant without it costs only the preload case.
    """
    for output in stream.outputs().values():
        await stream.remove_provider(output)
    await stream.stop()
    if stream.dynamic_stream_settings.preload_stream:
        stop_worker = getattr(stream, "_stop", None)
        if stop_worker is not None:
            await stop_worker()


async def async_restart_stream(stream: Stream, source: str) -> None:
    """Point a Stream that is in use at `source` and restart its worker at once.

    Not Stream.update_source(), which reads as if it did this. It restarts a worker
    that is reading; a failing worker spends nearly all its time waiting to retry, and
    there update_source() ends it instead: the outputs go, the access token the open
    card holds goes with them, and the flag it leaves set makes the next stop()
    restart the worker rather than end it — a stop() that never returns. So the
    worker is stopped the ordinary way and started again, which also drops the retry
    delay it had built up (ten seconds more per failure, with no ceiling).

    The outputs and the token are then put back, so the address a card already
    holds is still served.
    """
    outputs = stream.outputs()
    if _RECORDER_OUTPUT in outputs:
        # Removing the recorder output ends the recording. The worker reads the source
        # afresh on each attempt, so its own next retry picks the new one up.
        stream.source = source
        return
    token = stream.access_token
    await async_stop_stream(stream)
    stream.source = source
    for fmt in outputs:
        stream.add_provider(fmt)
    stream.access_token = token
    await stream.start()


class AnycubicCamera(Camera):
    _attr_has_entity_name = True
    _attr_translation_key = "camera"
    _attr_icon = "mdi:camera"
    _attr_supported_features = CameraEntityFeature.STREAM

    def __init__(self, coordinator: AnycubicCoordinator) -> None:
        super().__init__()
        self.coordinator = coordinator
        self._attr_unique_id = f"{coordinator.hs.serial}_camera"
        # One capture kick at a time: they share the coordinator's wait for the answer.
        self._kick_lock = asyncio.Lock()
        # Monotonic time of the last kick, and how long the next automatic one must wait.
        self._last_kick: float | None = None
        self._rekick_interval = CAPTURE_REKICK_MIN_INTERVAL
        # Has the Stream failed since it last played, and the monotonic time its current
        # attempt started (None between attempts). See _stream_healthy.
        self._stream_failing = False
        self._stream_up_since: float | None = None
        self._rekick_task: asyncio.Task | None = None
        # Monotonic time the stream was last asked for (see CAPTURE_VIEWER_WINDOW), the
        # timer that runs the window out, and the task stopping a Stream it ran out on.
        self._last_viewed: float | None = None
        self._viewer_timer = None
        self._unwatched_task: asyncio.Task | None = None
        # The last still, the job state it shows, and the monotonic time of the last
        # attempt at one (None before the first).
        self._still: bytes | None = None
        self._still_at: float | None = None
        self._still_status: str | None = None
        self._still_lock = asyncio.Lock()

    @property
    def available(self) -> bool:
        # Issue #16: Home Assistant's own answer follows stream.available, which a Stream
        # stopped while unwatched leaves False, so the entity stayed unavailable and no card
        # asked for the stream again. A stopped Stream has no outputs and its flag means
        # nothing; only a running one that is failing makes the camera unavailable.
        s = self.stream
        return s is None or s.available or not s.outputs()

    @property
    def device_info(self) -> DeviceInfo:
        return DeviceInfo(
            identifiers={(DOMAIN, self.coordinator.hs.serial)},
            manufacturer=MANUFACTURER,
            name=MODEL_NAMES.get(self.coordinator.hs.model_id) or "Anycubic printer",
        )

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(
            self.coordinator.async_add_session_listener(self._async_session_back))

    async def async_refresh_providers(self, *args, **kwargs) -> None:
        """Opt out of HA's WebRTC-provider probe for this camera.

        The probe calls stream_source() on every entity add (and whenever a provider
        registers), and stream_source() commands camera_start — which makes the printer
        firmware switch the chamber LED on. With go2rtc bundled in HA, that lit the
        chamber on every HA start / entry reload. Skipping the probe costs only WebRTC
        playback; the frontend falls back to HLS, which reaches stream_source() at real
        playback time instead.
        """

    async def stream_source(self) -> str:
        """Kick the printer's capture, then hand HA its stream URL.

        Freshest source wins: the startCapture answer (new-generation firmware
        returns a per-session tokenized URL there — issue #6, Kobra 4), then the
        info report's urls.rtspUrl, then the S1-family :18088/flv. Only the host
        is replaced: the user-entered name must keep winning over the
        printer-reported IP. (See _stream_url for what is taken from a reported URL.)
        """
        async with self._kick_lock:
            return await self._async_kick()

    async def _async_kick(self) -> str:
        """Start capture and return the URL it is served on. Call with _kick_lock held."""
        self._last_kick = monotonic()
        await self.coordinator.async_start_capture()
        return self._stream_url(
            self.coordinator.video_stream_url or self.coordinator.data.printer.camera_url)

    async def async_camera_image(
            self, width: int | None = None, height: int | None = None) -> bytes | None:
        """A still: the kept frame, or a new one when it is due (see STILL_REFRESH_INTERVAL).

        The frame is taken at full size; Home Assistant scales it for the card that asked.
        None only if no frame has been had at all.
        """
        async with self._still_lock:
            if self._still_due():
                status = self.coordinator.data.printer.status
                image = await self._async_take_still()
                # A failed attempt counts too: the next waits the interval, rather than
                # light the chamber again for every request.
                self._still_at = monotonic()
                if image:
                    self._still, self._still_status = image, status
            return self._still

    def _still_due(self) -> bool:
        if self._still_at is None:
            return True
        if monotonic() - self._still_at < STILL_REFRESH_INTERVAL:
            return False
        if self._still is None or self.coordinator.data.printer.status != self._still_status:
            return True
        stream = self.stream
        return (self._light_on() or (stream is not None and bool(stream.outputs())
                                     and self._stream_healthy()))

    def _light_on(self) -> bool:
        """Is a light the capture would switch on already on?"""
        data = self.coordinator.data
        return data.light.on or (data.camera_light is not None and data.camera_light.on)

    async def _async_take_still(self) -> bytes | None:
        stream = self.stream
        if stream is not None and stream.outputs() and self._stream_healthy():
            # Being watched: capture and the light are on already, and the stream has the frame.
            return await stream.async_get_image()
        if not self.coordinator.has_transport:
            return None
        async with self._kick_lock:
            stream = self.stream
            if self._stream_just_started(stream):
                # A card asks for a still and for live view at once, and live view got
                # the lock first: its kick has just started capture. The printer serves
                # one reader at a time, so a kick of our own would stop the capture
                # under that stream, and our reader would then hold it off until FFmpeg
                # gave up. The stream has the frame shortly.
                image = None
            else:
                image = await self._async_take_still_kicked()
        if image is None and self._stream_just_started(stream):
            # Until its first keyframe the stream has no image to give: wait for it.
            try:
                async with asyncio.timeout(STILL_TIMEOUT):
                    return await stream.async_get_image(wait_for_next_keyframe=True)
            except TimeoutError:
                _LOGGER.debug("no keyframe within %ss for a still", STILL_TIMEOUT)
        return image

    def _stream_just_started(self, stream: Stream | None) -> bool:
        """Is `stream` in use, on a capture started moments ago (see STREAM_HEALTHY_AFTER)?"""
        return (stream is not None and bool(stream.outputs()) and self._last_kick is not None
                and monotonic() - self._last_kick < STREAM_HEALTHY_AFTER)

    async def _async_take_still_kicked(self) -> bytes | None:
        """Start capture for one frame, then stop it. Call with _kick_lock held."""
        restore = self._lights_off()
        url = await self._async_kick()
        image = None
        try:
            async with asyncio.timeout(STILL_TIMEOUT):
                image = await ffmpeg.async_get_image(self.hass, _ffmpeg_input(url))
        except TimeoutError:
            _LOGGER.debug("no camera frame within %ss for a still", STILL_TIMEOUT)
        finally:
            # Unless the stream started being watched meanwhile: then it keeps both.
            stream = self.stream
            if stream is None or not stream.outputs():
                await self.coordinator.async_send_command("camera_stop")
                for command in restore:
                    await self.coordinator.async_send_command(command, on=False)
        return image

    def _lights_off(self) -> list[str]:
        """The lights capture will switch on, to be switched off again after it.

        Only lights this model has an entity for, and whose state is known to be off.
        """
        data = self.coordinator.data
        model = self.coordinator.hs.model_id
        restore = []
        if model in ENCLOSED_MODELS and not data.light.on:
            restore.append("light")
        if (model in CAMERA_LIGHT_MODELS and data.camera_light is not None
                and not data.camera_light.on):
            restore.append("camera_light")
        return restore

    def _stream_url(self, reported: str | None) -> str:
        """The address Home Assistant opens, for the URL the printer reported (if any).

        Only the path and port are taken from the printer; the host is always the
        configured one. The address part is built, not edited: the configured host,
        in brackets if it is an IPv6 literal, and the reported port when there is one.
        Path and query go through exactly as reported — on new-generation firmware
        the path is the session token. A reported URL is used only if it is http,
        https or rtsp, which is what a printer serves its stream on, and reads as an
        address with a host and a valid port; otherwise the S1-family default is.
        """
        host = self.coordinator.host
        if ":" in host and not host.startswith("["):
            host = f"[{host}]"
        try:
            parts = urlsplit(reported or "")
            port = parts.port                    # raises for a port that is not one
        except ValueError:
            parts = port = None
        if (parts is None or not parts.hostname
                or parts.scheme.lower() not in _STREAM_SCHEMES):
            return f"http://{host}:18088/flv"
        return parts._replace(netloc=host if port is None else f"{host}:{port}").geturl()

    async def async_create_stream(self) -> Stream | None:
        """Hand out this camera's Stream, with capture running behind it (issue #15).

        Every `camera/stream` request comes through here. Home Assistant calls
        stream_source() only for the first; after that it returns the Stream it kept,
        whatever has happened to the printer since. Three cases for a kept Stream:

        Nobody is using it — its worker stopped when the last viewer left, and the
        caller is about to start it again. Whether the printer is still capturing
        cannot be known (it may have been power cycled, or another client may have
        stopped capture), so it is kicked here as it would be for a first request.

        In use and failing — capture is started again in the background, without
        waiting out the automatic backoff: someone has just opened the card.

        In use and playing — left alone.
        """
        kept = self.stream
        stream = await super().async_create_stream()
        if stream is None:
            return None
        if _is_http(stream.source):
            # Read when the worker starts, which is after this returns.
            stream.pyav_options.update(_HTTP_OPEN_OPTIONS)
        self._async_viewer_seen()
        if kept is None:
            # New, from a stream_source() that has just kicked. Home Assistant set its
            # own state writer as the callback; ours writes the state too, then looks.
            stream.set_update_callback(self._async_stream_state_changed)
        elif not stream.outputs():
            async with self._kick_lock:
                # Looked at again under the lock: a second request that waited here for
                # the first one's kick must not send another.
                if not stream.outputs() and self._kick_due(CAPTURE_REKICK_MIN_INTERVAL):
                    stream.source = await self._async_kick()
                    self._stream_failing = False
        elif not self._stream_healthy():
            self._async_schedule_rekick(
                "the stream was requested while failing", CAPTURE_REKICK_MIN_INTERVAL)
        return stream

    def _kick_due(self, interval: float) -> bool:
        """May capture be started now, `interval` being the least time between kicks?

        Never without a transport: the commands would be dropped (the printer is off,
        or between sessions), and the kick would only sit out its wait for an answer.
        """
        if not self.coordinator.has_transport:
            return False
        return self._last_kick is None or monotonic() - self._last_kick >= interval

    def _stream_healthy(self) -> bool:
        """Is the Stream playing, as far as its reports tell?

        One that has not failed is taken to be: a card opened a second time moments
        after the first must not restart capture under the stream it is watching. One
        that has failed is believed again only once an attempt has stayed up for
        STREAM_HEALTHY_AFTER.
        """
        if not self._stream_failing:
            return True
        return (self._stream_up_since is not None
                and monotonic() - self._stream_up_since >= STREAM_HEALTHY_AFTER)

    @callback
    def _async_stream_state_changed(self) -> None:
        """The Stream's worker started an attempt (available) or failed one (not).

        Installed in place of the state writer Home Assistant gives every camera's
        Stream, so it does that job first.
        """
        stream = self.stream
        if stream is None:
            return  # removed; a worker on its way out can still report
        self.async_write_ha_state()
        if stream.available:
            self._stream_up_since = monotonic()
            return
        if self._stream_healthy():
            # It had been playing, so this is a new failure and not one more in a run
            # of them: the backoff starts over.
            self._rekick_interval = CAPTURE_REKICK_MIN_INTERVAL
        if (self._stream_up_since is not None
                and monotonic() - self._stream_up_since >= STREAM_WATCHED_AFTER):
            # It was being watched just now (see STREAM_WATCHED_AFTER), which counts
            # as asking — or a card left open on a long print would be cut off by the
            # first hiccup after the window.
            self._async_viewer_seen()
        self._stream_failing = True
        self._stream_up_since = None
        if self._unwatched(stream):
            self._async_stop_unwatched(stream)
            return
        self._async_schedule_rekick("the stream stopped", self._rekick_interval)

    @callback
    def _async_viewer_seen(self) -> None:
        """Something asked for the stream: the viewer window starts again from now."""
        self._last_viewed = monotonic()
        if self._viewer_timer is not None:
            self._viewer_timer()
        # A timer, and not the worker's next failure report, is what ends the window:
        # the worker waits ten seconds longer before each retry, with no ceiling, so
        # after a long outage its next report can be most of an hour away.
        self._viewer_timer = async_call_later(
            self.hass, CAPTURE_VIEWER_WINDOW, self._async_viewer_window_lapsed)

    def _unwatched(self, stream: Stream) -> bool:
        """Has the viewer window run out on this Stream (see CAPTURE_VIEWER_WINDOW)?"""
        if stream.dynamic_stream_settings.preload_stream:
            return False
        return (self._last_viewed is None
                or monotonic() - self._last_viewed >= CAPTURE_VIEWER_WINDOW)

    @callback
    def _async_viewer_window_lapsed(self, _now=None) -> None:
        self._viewer_timer = None
        stream = self.stream
        # A Stream that is playing is left to Home Assistant's idle timer, which works
        # once segments arrive. If it fails later, that report either shows it was
        # still being watched, and opens the window again, or finds the window closed
        # and stops it.
        if stream is not None and self._unwatched(stream) and not self._stream_healthy():
            self._async_stop_unwatched(stream)

    @callback
    def _async_stop_unwatched(self, stream: Stream) -> None:
        """Stop a failing Stream nobody has asked for within the viewer window.

        Its worker would otherwise retry, and log an error each time, until Home
        Assistant restarts. Stopped, it has no outputs, so nothing here kicks capture
        for it again, and the next request for the stream starts both.
        """
        if not stream.outputs():
            return
        if self._unwatched_task is not None and not self._unwatched_task.done():
            return
        self._unwatched_task = self.hass.async_create_background_task(
            self._async_stop_unwatched_stream(stream), "anycubic camera stream stop")

    async def _async_stop_unwatched_stream(self, stream: Stream) -> None:
        async with self._kick_lock:
            # Looked at again under the lock: a request may have come in while a kick
            # that was already running finished.
            if self.stream is not stream or not self._unwatched(stream):
                return
            _LOGGER.debug("stopping the camera stream: failing, and nobody has asked for it")
            try:
                async with asyncio.timeout(STREAM_STOP_TIMEOUT):
                    await async_stop_stream(stream)
            except TimeoutError:
                _LOGGER.debug("the stream worker is still closing; it ends on its own")

    @callback
    def _async_session_back(self) -> None:
        """The printer has answered again after a recovery — the reporter's case.

        It was off, or dropped us; either way capture is no longer running, and this is
        the first moment a kick can work, so the backoff built up while it could not is
        forgotten. A Stream that is playing is left alone (a re-handshake also follows
        another client taking the connection for a moment); if it is in fact stuck on
        a dead connection it will fail shortly, and the cleared backoff lets that
        failure kick at once.
        """
        self._last_kick = None
        self._rekick_interval = CAPTURE_REKICK_MIN_INTERVAL
        if not self._stream_healthy():
            self._async_schedule_rekick("the printer session is back", self._rekick_interval)

    @callback
    def _async_schedule_rekick(self, reason: str, interval: float) -> None:
        """Start capture again in the background, if anyone is using the stream.

        Capture switches the chamber LED on, so not for a Stream with no outputs (its
        worker has stopped), and not for one nobody has asked for within the viewer
        window. Nor while a kick is already running.
        """
        stream = self.stream
        if stream is None or not stream.outputs() or self._unwatched(stream):
            return
        if self._kick_lock.locked() or not self._kick_due(interval):
            return
        if self._rekick_task is not None and not self._rekick_task.done():
            return
        self._rekick_task = self.hass.async_create_background_task(
            self._async_rekick(stream, reason), "anycubic camera capture restart")

    async def _async_rekick(self, stream: Stream, reason: str) -> None:
        async with self._kick_lock:
            if self.stream is not stream or not stream.outputs():
                return
            _LOGGER.debug("starting camera capture again: %s", reason)
            source = await self._async_kick()
            self._rekick_interval = min(self._rekick_interval * 2, CAPTURE_REKICK_MAX_INTERVAL)
            if self.stream is stream and stream.outputs():
                await async_restart_stream(stream, source)

    async def async_will_remove_from_hass(self) -> None:
        if self._viewer_timer is not None:
            self._viewer_timer()
            self._viewer_timer = None
        # Home Assistant does not stop a camera's Stream when the entity is removed. A
        # worker that never received data never idles out either, so in the blank state
        # each reload left one more retrying, and logging, until the next restart
        # (issue #15). Stream.stop() is safe to call twice, should core ever do it too.
        stream, self.stream = self.stream, None
        # A restart or a stop of our own may be part-way through the same Stream. It is
        # ended first, and waited for, so it cannot start the worker again behind the
        # stop below.
        for task in (self._rekick_task, self._unwatched_task):
            if task is not None and not task.done():
                task.cancel()
                await asyncio.wait([task])
        if stream is not None:
            try:
                async with asyncio.timeout(STREAM_STOP_TIMEOUT):
                    await async_stop_stream(stream)
            except TimeoutError:
                _LOGGER.debug("the stream worker is still closing; it ends on its own")
        await self.coordinator.async_send_command("camera_stop")
        await super().async_will_remove_from_hass()


class _MjpegFeed:
    """One FFmpeg reading the printer's stream, and the last JPEG frame it made.

    FFmpeg writes the frames as multipart MJPEG, each with its length, so they are cut
    out exactly rather than by looking for JPEG markers.
    """

    def __init__(self, binary: str) -> None:
        self._binary = binary
        self._proc: asyncio.subprocess.Process | None = None
        self._reader: asyncio.Task | None = None
        self._changed = asyncio.Condition()
        self.frame: bytes | None = None
        self.seq = 0
        self._frame_at = monotonic()   # of the last frame, or of the start before the first
        self._ended = False
        self._errors: list[str] = []

    @property
    def running(self) -> bool:
        return self._proc is not None and not self._ended

    @property
    def stalled(self) -> bool:
        """Running, but no frame for MJPEG_FRAME_TIMEOUT: the connection is open and dead."""
        return self.running and monotonic() - self._frame_at > MJPEG_FRAME_TIMEOUT

    async def async_start(self, hass: HomeAssistant, url: str) -> None:
        args = [self._binary, "-hide_banner", "-loglevel", "error", "-nostdin"]
        if _is_http(url):
            for key, value in _HTTP_OPEN_OPTIONS.items():
                args += [f"-{key}", value]
            args += ["-fflags", "nobuffer"]
        args += ["-i", url, "-an", "-c:v", "mjpeg", "-q:v", str(MJPEG_QUALITY),
                 "-f", "mpjpeg", "-"]
        self._frame_at = monotonic()
        self._proc = await asyncio.create_subprocess_exec(
            *args, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE)
        self._reader = hass.async_create_background_task(
            self._async_read(), "anycubic camera mjpeg feed")

    async def _async_read(self) -> None:
        proc = self._proc
        stderr = asyncio.ensure_future(proc.stderr.read())
        try:
            while True:
                head = await proc.stdout.readuntil(b"\r\n\r\n")
                length = None
                for line in head.split(b"\r\n"):
                    name, _, value = line.partition(b":")
                    if name.strip().lower() == b"content-length":
                        length = int(value)
                if length is None:
                    continue  # the boundary line on its own, before the first part
                frame = await proc.stdout.readexactly(length)
                async with self._changed:
                    self.frame, self.seq = frame, self.seq + 1
                    self._frame_at = monotonic()
                    self._changed.notify_all()
        except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, ValueError):
            pass
        finally:
            await proc.wait()
            errors = (await stderr).decode(errors="replace").strip()
            if errors:
                # The URL can carry the printer's session token: kept out of the log.
                _LOGGER.debug("camera feed ended (exit %s): %s",
                              proc.returncode, errors.splitlines()[-1][:300])
            async with self._changed:
                self._ended = True
                self._changed.notify_all()

    async def async_next(self, seq: int, timeout: float) -> tuple[int, bytes] | None:
        """The first frame newer than `seq`, or None if the feed ends or stalls first."""
        try:
            async with asyncio.timeout(timeout), self._changed:
                await self._changed.wait_for(lambda: self.seq > seq or self._ended)
        except TimeoutError:
            return None
        if self.seq > seq:
            return self.seq, self.frame
        return None

    async def async_stop(self) -> None:
        if self._proc is not None and self._proc.returncode is None:
            try:
                self._proc.terminate()
            except ProcessLookupError:
                pass
        if self._reader is not None:
            try:
                async with asyncio.timeout(STREAM_STOP_TIMEOUT):
                    await asyncio.shield(self._reader)
            except TimeoutError:
                self._proc.kill()


class AnycubicMjpegCamera(AnycubicCamera):
    """The printer camera served as MJPEG (see MJPEG_QUALITY), not through HLS.

    No STREAM feature, so cards show it as MJPEG; recordings, which need a Stream,
    are not offered. Capture is started for the first viewer or still, and stopped,
    switching back off the lights it switched on, MJPEG_LINGER after the last.
    """

    _attr_supported_features = CameraEntityFeature(0)

    def __init__(self, coordinator: AnycubicCoordinator) -> None:
        super().__init__(coordinator)
        self._feed: _MjpegFeed | None = None
        self._viewers = 0
        self._restore: list[str] = []
        self._linger: CALLBACK_TYPE | None = None
        self._linger_task: asyncio.Task | None = None

    async def stream_source(self) -> str | None:
        return None

    async def async_create_stream(self) -> Stream | None:
        return None

    async def handle_async_mjpeg_stream(self, request: web.Request) -> web.StreamResponse:
        self._viewers += 1
        self._cancel_linger()
        try:
            feed = await self._async_open_feed()
            if feed is None:
                return web.Response(status=503, reason="Camera not available")
            seq = 0

            async def next_frame() -> bytes | None:
                nonlocal feed, seq
                got = await feed.async_next(seq, MJPEG_FRAME_TIMEOUT)
                if got is None:
                    # Ended or stalled (the printer stopped capture, or was switched
                    # off): opened again once, and the card goes on where it was.
                    feed = await self._async_open_feed(dead=feed)
                    if feed is None:
                        return None
                    seq = 0
                    got = await feed.async_next(seq, MJPEG_FRAME_TIMEOUT)
                    if got is None:
                        return None
                seq, image = got
                return image

            return await async_get_still_stream(request, next_frame, "image/jpeg", 0)
        finally:
            self._viewers -= 1
            if not self._viewers:
                self._schedule_linger()

    async def _async_take_still(self) -> bytes | None:
        feed = self._feed
        if feed is not None and feed.running and not feed.stalled and feed.frame is not None:
            return feed.frame
        if not self.coordinator.has_transport:
            return None
        feed = await self._async_open_feed(dead=feed)
        if not self._viewers:
            self._schedule_linger()
        return None if feed is None else feed.frame

    async def _async_open_feed(self, dead: _MjpegFeed | None = None) -> _MjpegFeed | None:
        """The running feed, started with capture if there is none.

        `dead` is a feed the caller saw end or stall: it is replaced even if its FFmpeg is
        still running, unless another caller has replaced it already.
        """
        async with self._kick_lock:
            current = self._feed
            if (current is not None and current.running and not current.stalled
                    and current is not dead):
                return current
            if current is None:
                # Capture is not ours yet: the lights it switches on are noted now.
                self._restore = self._lights_off()
            else:
                await current.async_stop()
                self._feed = None
            feed = None
            try:
                binary = ffmpeg.get_ffmpeg_manager(self.hass).binary
                for attempt in range(MJPEG_OPEN_ATTEMPTS):
                    if not self.coordinator.has_transport:
                        break
                    if attempt:
                        await asyncio.sleep(MJPEG_RETRY_DELAY)
                    url = await self._async_kick()
                    feed = _MjpegFeed(binary)
                    await feed.async_start(self.hass, url)
                    if await feed.async_next(0, MJPEG_FIRST_FRAME_TIMEOUT) is not None:
                        self._feed = feed
                        return feed
                    _LOGGER.debug("no camera frame within %ss (attempt %s)",
                                  MJPEG_FIRST_FRAME_TIMEOUT, attempt + 1)
                    await feed.async_stop()
                    feed = None
            except asyncio.CancelledError:
                # The viewer left (or the still timed out) before the first frame:
                # FFmpeg and capture are not left running for nobody.
                if feed is not None:
                    await feed.async_stop()
                await self._async_capture_off()
                raise
            await self._async_capture_off()
            return None

    async def _async_capture_off(self) -> None:
        """Stop capture and switch back off the lights it switched on. With the lock held."""
        if self._feed is not None:
            await self._feed.async_stop()
            self._feed = None
        await self.coordinator.async_send_command("camera_stop")
        for command in self._restore:
            await self.coordinator.async_send_command(command, on=False)
        self._restore = []

    @callback
    def _cancel_linger(self) -> None:
        if self._linger is not None:
            self._linger()
            self._linger = None

    @callback
    def _schedule_linger(self) -> None:
        self._cancel_linger()
        self._linger = async_call_later(self.hass, MJPEG_LINGER, self._async_linger_lapsed)

    @callback
    def _async_linger_lapsed(self, _now=None) -> None:
        self._linger = None
        if self._viewers or self._feed is None:
            return
        self._linger_task = self.hass.async_create_background_task(
            self._async_stop_unwatched_feed(), "anycubic camera mjpeg stop")

    async def _async_stop_unwatched_feed(self) -> None:
        async with self._kick_lock:
            if self._viewers or self._feed is None:
                return
            await self._async_capture_off()

    async def async_will_remove_from_hass(self) -> None:
        self._cancel_linger()
        if self._linger_task is not None and not self._linger_task.done():
            self._linger_task.cancel()
            await asyncio.wait([self._linger_task])
        if self._feed is not None:
            await self._feed.async_stop()
            self._feed = None
        await super().async_will_remove_from_hass()
