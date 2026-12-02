"""One MJPEG stream from the printer, shared by everyone watching the Rinkhals camera.

The link between Home Assistant and the printer can be slow, and the printer's CPU is small.
Each viewer (a dashboard card, the phone app, a slicer's device page) used to open its own
copy of the printer's stream, so two viewers split the link and the second one stuttered.
Here the first viewer opens the one stream; a reader splits it into whole JPEG frames, and
every viewer is sent the newest frame whenever one arrives. A viewer that cannot keep up
skips frames: nothing is queued for it, and it never holds up the reader or anyone else.

When the last viewer leaves, the stream is kept for a short grace period, so a page that
reloads its camera address picks the same stream up again instead of opening another.
"""
from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import TYPE_CHECKING

import aiohttp
from aiohttp import web
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.event import async_call_later

if TYPE_CHECKING:
    from homeassistant.core import CALLBACK_TYPE

_LOGGER = logging.getLogger(__name__)

# How long the printer's stream may send nothing before it counts as stalled: what Home
# Assistant's own stream proxy allowed each read when the stream was passed through.
STALL_TIMEOUT = 10.0
# How long the stream is kept after the last viewer leaves (a page reloading its camera
# address comes back well within this).
GRACE_PERIOD = 5.0
# A frame no older than this is served as the camera's snapshot, and sent at once to a
# viewer who joins, instead of a request to the printer or a wait for the next frame.
FRESH_FOR = 2.0
# The header lines of one part are a few dozen bytes; anything past this is not a part.
_MAX_HEADER_BYTES = 8192
_READ_SIZE = 65536
# How long one frame may take to be sent to a viewer. A viewer whose connection is open
# but not read (a phone app suspended, a laptop asleep) is ended after this, so it is not
# counted as watching and the printer's stream can close.
VIEWER_WRITE_TIMEOUT = 10.0
# Our own part boundary for what viewers are sent; nothing the printer sent is passed on
# except the frames themselves.
VIEWER_BOUNDARY = "anycubicframe"
VIEWER_CONTENT_TYPE = f"multipart/x-mixed-replace;boundary={VIEWER_BOUNDARY}"


class FeedError(Exception):
    """The stream cannot be read. The text is fixed, never anything the stream sent."""


class _Ended(Exception):
    """The stream ended."""


def stream_boundary(content_type: str) -> str | None:
    """The part boundary a multipart Content-Type declares; None if it declares none."""
    for param in content_type.split(";")[1:]:
        name, _, value = param.partition("=")
        if name.strip().lower() == "boundary":
            # Some servers declare the boundary with the delimiter's leading dashes; the
            # dashes are dropped here and allowed for when the stream is read.
            value = value.strip().strip('"').removeprefix("--")
            if value and value.isascii() and value.isprintable():
                return value
    return None


async def iter_frames(
        stream: aiohttp.StreamReader, boundary: str, max_frame: int) -> AsyncIterator[bytes]:
    """The frames of a multipart stream, each as it completes.

    A part may say its Content-Length or not; without one it runs to the next boundary.
    The boundary may have been declared with or without its delimiter's leading dashes
    (see stream_boundary); either way of sending it is read.
    Raises FeedError for a stream that is not such parts or a frame larger than
    `max_frame`, and TimeoutError when nothing arrives for STALL_TIMEOUT. Ends when the
    stream does.
    """
    delimiter = b"--" + boundary.encode("ascii")
    # A frame without a length ends at a line break followed by the delimiter (with two
    # more dashes from a server whose declared boundary began with them).
    frame_end = re.compile(b"\n(?:--)?" + re.escape(delimiter))
    frame_end_span = len(delimiter) + 3
    buf = bytearray()

    async def more() -> None:
        async with asyncio.timeout(STALL_TIMEOUT):
            data = await stream.read(_READ_SIZE)
        if not data:
            raise _Ended
        buf.extend(data)

    async def line() -> bytes:
        while (end := buf.find(b"\n")) < 0:
            if len(buf) > _MAX_HEADER_BYTES:
                raise FeedError("garbled stream")
            await more()
        if end > _MAX_HEADER_BYTES:
            raise FeedError("garbled stream")
        text = bytes(buf[:end]).rstrip(b"\r")
        del buf[:end + 1]
        return text

    try:
        while True:
            # Whatever comes before a part's delimiter (a preamble, the line break that
            # ends the frame before) is skipped, but not without limit.
            # Each read is searched once: the next search starts where a delimiter split
            # across reads could begin.
            searched = 0
            while (start := buf.find(delimiter, searched)) < 0:
                if len(buf) > max_frame:
                    raise FeedError("garbled stream")
                searched = max(0, len(buf) - len(delimiter) + 1)
                await more()
            del buf[:start + len(delimiter)]
            if (await line()).startswith(b"--"):
                return  # the closing delimiter
            length, header_bytes = None, 0
            while header := await line():
                header_bytes += len(header)
                if header_bytes > _MAX_HEADER_BYTES:
                    raise FeedError("garbled stream")
                name, _, value = header.partition(b":")
                if name.strip().lower() == b"content-length":
                    value = value.strip()
                    if not value.isdigit():
                        raise FeedError("garbled stream")
                    # Nine digits is far past any frame; more is not even turned into
                    # a number.
                    if len(value) > 9:
                        raise FeedError("frame too large")
                    length = int(value)
                    if length > max_frame:
                        raise FeedError("frame too large")
            if length is not None:
                while len(buf) < length:
                    await more()
                frame = bytes(buf[:length])
                del buf[:length]
            else:
                searched = 0
                while (found := frame_end.search(buf, searched)) is None:
                    if len(buf) > max_frame + 1:
                        raise FeedError("frame too large")
                    searched = max(0, len(buf) - frame_end_span + 1)
                    await more()
                end = found.start()
                frame = bytes(buf[:end]).removesuffix(b"\r")
                del buf[:end + 1]
                if len(frame) > max_frame:
                    raise FeedError("frame too large")
            if frame:
                yield frame
    except _Ended:
        return


def viewer_response(request: web.Request) -> web.StreamResponse:
    """A new response for the viewer who sent `request`, under our own boundary."""
    return web.StreamResponse(headers={"Content-Type": VIEWER_CONTENT_TYPE})


def _part(frame: bytes) -> bytes:
    return (b"--" + VIEWER_BOUNDARY.encode() + b"\r\nContent-Type: image/jpeg\r\n"
            + b"Content-Length: " + str(len(frame)).encode() + b"\r\n\r\n" + frame + b"\r\n")


# Opens the printer's stream: its response and part boundary, or None if it cannot be had
# (the opener has already reported why).
StreamOpener = Callable[[], Awaitable[tuple[aiohttp.ClientResponse, str] | None]]


class SharedFeed:
    """The one stream from the printer and the viewers it is sent to."""

    def __init__(self, hass: HomeAssistant, open_stream: StreamOpener, max_frame: int) -> None:
        self._hass = hass
        self._open_stream = open_stream
        self._max_frame = max_frame
        self._viewers = 0
        self._starting: asyncio.Task[asyncio.Task[None] | None] | None = None
        self._reader: asyncio.Task[None] | None = None
        self._grace: CALLBACK_TYPE | None = None
        self._closed = False
        # The newest frame, when it came, which reader it came from, and a count of
        # frames, so each viewer can tell whether there is one it has not been sent.
        self._frame: bytes | None = None
        self._frame_at = 0.0
        self._frame_from: asyncio.Task[None] | None = None
        self._count = 0
        # Set, and replaced, at every frame and when a reader ends: what viewers wait on.
        self._changed = asyncio.Event()

    def fresh_frame(self) -> bytes | None:
        """The newest frame if it is no older than FRESH_FOR, else None.

        A stopped stream's last frame is not fresh: it is not a snapshot, and not what a
        viewer of the next stream is sent.
        """
        if (self._frame is not None and self._frame_from is not None
                and not self._frame_from.done()
                and self._hass.loop.time() - self._frame_at <= FRESH_FOR):
            return self._frame
        return None

    @property
    def _running(self) -> bool:
        return self._reader is not None and not self._reader.done()

    async def async_serve(self, request: web.Request) -> web.StreamResponse | None:
        """Send this viewer the shared frames until the stream or the viewer ends.

        None if the printer's stream cannot be opened.
        """
        self._viewers += 1
        self._cancel_grace()
        try:
            reader = await self._async_reader()
            if reader is None:
                return None
            return await self._async_send(request, reader)
        finally:
            self._viewers -= 1
            if not self._viewers:
                self._start_grace()

    async def _async_reader(self) -> asyncio.Task[None] | None:
        """The running reader, opening the printer's stream if there is none.

        Viewers who arrive while it is being opened wait for the same attempt.
        """
        if self._running:
            return self._reader
        if self._closed:
            return None
        if self._starting is None or self._starting.done():
            self._starting = self._hass.async_create_task(
                self._async_start(), "anycubic rinkhals camera stream open")
        return await asyncio.shield(self._starting)

    async def _async_start(self) -> asyncio.Task[None] | None:
        opened = await self._open_stream()
        if opened is None:
            return None
        response, boundary = opened
        if self._closed:
            response.close()
            return None
        self._reader = self._hass.async_create_background_task(
            self._async_read(response, boundary), "anycubic rinkhals camera stream")
        if not self._viewers:  # everyone who asked has gone already
            self._start_grace()
        return self._reader

    async def _async_read(self, response: aiohttp.ClientResponse, boundary: str) -> None:
        reader = asyncio.current_task()
        why = "ended"
        try:
            async for frame in iter_frames(response.content, boundary, self._max_frame):
                self._frame, self._frame_at = frame, self._hass.loop.time()
                self._frame_from = reader
                self._count += 1
                self._wake()
        except FeedError as err:
            why = str(err)
        except TimeoutError:
            why = "stalled"
        except aiohttp.ClientError as err:
            why = type(err).__name__
        except asyncio.CancelledError:
            why = "closed"
            raise
        finally:
            response.close()
            _LOGGER.debug("the Rinkhals camera stream stopped (%s)", why)
            self._wake()

    @callback
    def _wake(self) -> None:
        changed, self._changed = self._changed, asyncio.Event()
        changed.set()

    async def _async_send(
            self, request: web.Request, reader: asyncio.Task[None]) -> web.StreamResponse:
        # The count of the last frame this viewer was sent. One joining while the
        # newest frame is fresh is sent it at once (and so is one whose stream has already
        # ended: its last frame); otherwise it waits for the next.
        if self._frame_from is reader and (reader.done() or self.fresh_frame() is not None):
            sent = -1
        else:
            sent = self._count
        response = viewer_response(request)
        await response.prepare(request)
        try:
            # Only ever the newest frame: one that arrives while this viewer is still
            # being sent the last is replaced by the next, never queued behind it.
            while True:
                if self._count != sent and self._frame_from is reader:
                    sent = self._count
                    async with asyncio.timeout(VIEWER_WRITE_TIMEOUT):
                        await response.write(_part(self._frame))
                    continue
                if reader.done():
                    break
                await self._changed.wait()
        except ConnectionResetError:
            pass  # the viewer went away
        except TimeoutError:
            # The viewer stopped reading. Its connection is dropped, not finished: what
            # is still buffered for it would only wait again.
            if (transport := getattr(request, "transport", None)) is not None:
                transport.abort()
        return response

    @callback
    def _start_grace(self) -> None:
        if self._grace is None and self._running:
            self._grace = async_call_later(self._hass, GRACE_PERIOD, self._grace_over)

    @callback
    def _cancel_grace(self) -> None:
        if self._grace is not None:
            self._grace()
            self._grace = None

    @callback
    def _grace_over(self, _now=None) -> None:
        self._grace = None
        if not self._viewers and self._reader is not None:
            self._reader.cancel()

    async def async_close(self) -> None:
        """Stop the stream and end every viewer; nothing is opened again after this."""
        self._closed = True
        self._cancel_grace()
        for task in (self._starting, self._reader):
            if task is not None and not task.done():
                task.cancel()
                await asyncio.wait([task])
