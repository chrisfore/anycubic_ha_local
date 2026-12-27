"""An OctoPrint-compatible API, so a slicer can send a file to the printer through Home Assistant.

In OrcaSlicer, PrusaSlicer or Cura (OctoPrint plugin), add a printer with host type "OctoPrint"
(OrcaSlicer: "Octo/Klipper"), the host ``http://<home-assistant>:8123/api/anycubic/octoprint``
and, as the API key, a Home Assistant access token (a long-lived token from the user's
profile). With more than one printer,
put the printer's serial number or its name after it:
``.../api/anycubic/octoprint/<serial>``.

What it answers (the OctoPrint 1.x REST API, the part slicers and dashboards use):

* ``GET  /api/version``, ``/api/server``, ``/api/connection``, ``/api/settings``,
  ``/api/printerprofiles``: so the slicer's "Test" button passes
* ``GET  /api/printer`` and ``/api/job``: state, temperatures, progress
* ``GET  /api/files``: the last file sent from Home Assistant
* ``POST /api/files/local``: multipart ``file`` and ``print``; the file goes through the same
  guards as the ``print_file`` action, and is started if ``print`` is true. Without a start
  it is only stored, while a print runs too (``actions.UPLOAD_WHILE_PRINTING``)
* ``POST /api/printer/tool`` and ``/api/printer/bed``: set a target (with or without a print running)
* ``POST /api/job``: ``start`` (print the last file again), ``cancel``, ``pause``
* ``GET  /api/anycubic/camera``: the address of the printer's camera through Home
  Assistant's camera proxy, for the page below
* ``GET  /api/anycubic/status``: the chamber light, the print speed and the attached ACE
  units, for the page
* ``POST /api/anycubic/light``, ``/api/anycubic/speed``, ``/api/anycubic/ace/drying``,
  ``/api/anycubic/ace/auto_feed``: the page's light, speed, drying and auto-feed buttons,
  sent as the matching entities send them
* ``POST /api/anycubic/look``: which of its looks the page has, kept for the printer

The host itself (``GET`` on the base path, with or without a printer) is a small printer
page: OrcaSlicer's Device tab opens it. The page is static and needs no token; its script
reads the routes above with the key OrcaSlicer adds to each fetch.

Each printer's "Allow slicer uploads" option (off by default) turns this API on for it: while
it is off, every route for that printer answers 404 (after the token is checked).

Access is the same as for the actions: only an administrator's token may change anything.
The camera's addresses in ``/api/settings`` are given to an administrator's token only.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import math
import re
import secrets
import shutil
import tempfile
from collections.abc import Callable
from pathlib import Path
from urllib.parse import quote, urlsplit

from aiohttp import BodyPartReader, ClientPayloadError, MultipartReader, web
from aiohttp.http_exceptions import BadHttpMessage, LineTooLong
from homeassistant.auth.permissions.const import POLICY_READ
from homeassistant.components.http.ban import process_success_login
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.http import KEY_HASS, HomeAssistantView

try:  # moved in newer Home Assistant releases
    from homeassistant.components.http.auth_util import async_user_not_allowed_do_auth
except ImportError:  # pragma: no cover
    from homeassistant.components.http.auth import async_user_not_allowed_do_auth

from .actions import (
    MAX_FILE_BYTES,
    async_precheck,
    async_print_again,
    async_print_path,
    printer_entries,
)
from .anycubic_local.const import JOB_PHASES
from .anycubic_local.models import LightState
from .const import (
    CAMERA_MODELS,
    CAMERA_SOURCE_RINKHALS,
    CONF_CAMERA_SOURCE,
    CONF_SLICER_API,
    DOMAIN,
    ENCLOSED_MODELS,
    MODEL_NAMES,
    SLICER_API_DEFAULT,
    SPEED_MODES,
    SPEED_NEEDS_JOB,
    SPEED_PERCENT,
    ace_device_name,
    box_has_dryer,
    speed_mode,
)
from .coordinator import DRYER_BUSY, AnycubicCoordinator, DryerFault
from .definitions import PRINTER_NUMBERS
from .device_page import DEVICE_PAGE as DEVICE_PAGE, page as device_page, policy as page_policy
from .rinkhals_camera import rinkhals_stream_urls
from .store import PAGE_LOOKS

_LOGGER = logging.getLogger(__name__)

URL_BASE = "/api/anycubic/octoprint"
# What this API says it is: the OctoPrint release whose REST API it follows.
API_VERSION = "0.1"
SERVER_VERSION = "1.10.0"

_CHUNK = 1024 * 1024
_FIELD_CHUNK = 4096
_MAX_FIELD_BYTES = 4096
_MAX_PARTS = 16
_ALLOWED_FIELDS = frozenset({"path", "print", "select"})
_TRUE_VALUES = frozenset({"true", "1", "yes", "y", "on"})
# What one upload request may make us read beyond the file itself: the other parts, all
# counted together with the file against MAX_FILE_BYTES plus this.
_REQUEST_EXTRA_BYTES = 1024 * 1024
# The longest file name most file systems take, in bytes.
_MAX_NAME_BYTES = 255
# Double extensions kept whole when a long name is cut.
_DOUBLE_SUFFIXES = (".gcode.3mf",)

# The printers (entry ids) an upload is being received for: one at a time each.
_RECEIVING: set[str] = set()
# How long, in seconds, an upload may send nothing before it is ended. A client that goes
# away without closing (a laptop asleep mid-upload) would otherwise hold the printer's
# upload slot until the connection is reaped, which can take hours.
RECEIVE_IDLE_TIMEOUT = 60.0
# How long, in seconds, one upload may take in all: a client that trickles a byte now and
# then never trips the idle limit, and would hold the slot for as long as it liked.
RECEIVE_TOTAL_TIMEOUT = 300.0
# What may be read as lines (the preamble, boundaries and part headers) in one request.
# aiohttp keeps every header line of a part in memory at many times its size; a slicer
# sends well under 2 kB of them.
_MAX_LINE_BYTES = 64 * 1024


class _TooLarge(Exception):
    pass


class _Stalled(Exception):
    pass


class _MeteredStream:
    """The request body as the multipart reader reads it.

    Every byte read counts against one budget for the request: the preamble, each part's
    headers, the parts the upload does not use (nested ones included) and the file. A
    read that waits longer than RECEIVE_IDLE_TIMEOUT for data ends the upload. These are
    the only calls aiohttp's multipart reader makes on the stream (3.13 and 3.14 alike):
    read(n), readline() or readline(max_line_length=n), at_eof() and unread_data(data).
    Each takes the arguments aiohttp's own stream takes, so a newer aiohttp that passes
    one more fails a test here, not an upload.
    """

    def __init__(self, stream, budget: int, lines: int = _MAX_LINE_BYTES) -> None:
        self._stream = stream
        self._left = budget
        self._lines_left = lines

    def _charge(self, data: bytes) -> bytes:
        self._left -= len(data)
        if self._left < 0:
            raise _TooLarge
        return data

    async def _within(self, read):
        try:
            async with asyncio.timeout(RECEIVE_IDLE_TIMEOUT):
                return await read
        except TimeoutError:
            raise _Stalled from None

    async def read(self, n: int = -1) -> bytes:
        return self._charge(await self._within(self._stream.read(n)))

    async def readline(self, *, max_line_length: int | None = None) -> bytes:
        # aiohttp 3.14 (Home Assistant 2026.11) reads part headers with
        # readline(max_line_length=...); 3.13 calls readline() with nothing, and its
        # stream takes nothing. Pass it on only when given.
        if max_line_length is None:
            read = self._stream.readline()
        else:
            read = self._stream.readline(max_line_length=max_line_length)
        line = self._charge(await self._within(read))
        self._lines_left -= len(line)
        if self._lines_left < 0:
            raise _TooLarge
        if max_line_length is not None and len(line) > max_line_length:
            # The stream refuses such a line itself; checked here too, as it does.
            raise LineTooLong(line[:100] + b"...", max_line_length)
        return line

    def at_eof(self) -> bool:
        return self._stream.at_eof()

    def unread_data(self, data: bytes) -> None:
        # Given back to be read again: counted again then. aiohttp gives back only what
        # it read with read(), never a line.
        self._left += len(data)
        self._stream.unread_data(data)


def _text(status: int, message: str) -> web.Response:
    """A plain-text answer: slicers show the body as it is in their error dialog."""
    return web.Response(status=status, text=message)


SLICER_API_OFF = ("Slicer uploads are off for this printer. Turn on Allow slicer uploads in "
                  "the integration's Configure dialog.")


def _authorize(hass: HomeAssistant, request: web.Request, selector: str | None, *,
               admin: bool = False, server_wide: bool = False):
    """Accept a Home Assistant access token as the OctoPrint API key.

    In this order: the token (401, counted as a failed login), the printer's "Allow slicer
    uploads" option (404, for every user), then an administrator's rights where asked for
    (403). `server_wide` is for the views that name no printer of their own.
    """
    token = request.headers.get("X-Api-Key", "").strip()
    if not token:
        auth = request.headers.get("Authorization", "")
        if auth.lower().startswith("bearer "):
            token = auth[7:].strip()
    refresh_token = hass.auth.async_validate_access_token(token) if token else None
    if refresh_token is None or not refresh_token.user.is_active:
        # Raised, so that Home Assistant's ban middleware counts the failed login.
        raise web.HTTPUnauthorized(
            text="The API key must be a Home Assistant access token.")
    user = refresh_token.user
    if async_user_not_allowed_do_auth(hass, user, request) is not None:
        raise web.HTTPUnauthorized(text="Access denied from this network location.")
    # A good key clears this address's failed logins, as a login does: a stray refused
    # call (OrcaSlicer switching between printers with other keys) never adds up to a ban.
    process_success_login(request)
    if not _slicer_api_allowed(hass, selector, server_wide=server_wide):
        raise web.HTTPNotFound(text=SLICER_API_OFF)
    if admin and not user.is_admin:
        raise web.HTTPForbidden(text="Only an administrator can control the printer.")
    return user


def _slug(value: str | None) -> str:
    return "".join(ch for ch in (value or "").lower() if ch.isalnum())


def _matching(hass: HomeAssistant, selector: str | None) -> list[ConfigEntry]:
    """The printers a selector names (by serial number or name); all of them without one."""
    entries: list[ConfigEntry] = printer_entries(hass)
    if selector:
        wanted = _slug(selector)
        entries = [entry for entry in entries
                   if wanted in {_slug(entry.unique_id), _slug(entry.title)}]
    return entries


def _slicer_api_on(entry: ConfigEntry) -> bool:
    # Only a real True: a hand-edited value such as "false" or 1 counts as off.
    return entry.options.get(CONF_SLICER_API, SLICER_API_DEFAULT) is True


def _gone(coordinator: AnycubicCoordinator) -> web.Response | None:
    """Checked again just before a request acts, after any wait (a body being read).

    The option may have been turned off meanwhile, or the entry reloaded or unloaded, in
    which case this request holds a coordinator that is no longer the printer's.
    """
    entry = coordinator.config_entry
    if not _slicer_api_on(entry):
        return _text(404, SLICER_API_OFF)
    if (entry.state is not ConfigEntryState.LOADED
            or getattr(entry, "runtime_data", None) is not coordinator):
        return _text(503, "The printer connection restarted. Send it again.")
    return None


def _slicer_api_allowed(hass: HomeAssistant, selector: str | None, *,
                        server_wide: bool) -> bool:
    """May this request reach the API, as far as "Allow slicer uploads" goes?

    A request for one printer is refused only when it names exactly one printer (or there
    is only one) and that printer's option is off. No match, or more than one, is left to
    _printer, which answers it as before; a printer that is off still counts there, so a
    plain URL is never routed to the other printer. The views that name no printer
    (server_wide) follow the printers a selector names; with none named, at least one
    loaded printer must have the option on.
    """
    entries = _matching(hass, selector)
    if server_wide:
        if selector and entries:
            return all(_slicer_api_on(entry) for entry in entries)
        return any(_slicer_api_on(entry) and entry.state is ConfigEntryState.LOADED
                   for entry in printer_entries(hass))
    return len(entries) != 1 or _slicer_api_on(entries[0])


def _printer(hass: HomeAssistant, selector: str | None) -> AnycubicCoordinator:
    """The printer asked for: by serial number or name, or the only one set up."""
    entries = _matching(hass, selector)
    if selector:
        if not entries:
            raise web.HTTPNotFound(text=f"No printer called '{selector}'.")
        if len(entries) > 1:
            # Two printers of one model share their default name: never guess which.
            raise web.HTTPConflict(text=f"More than one printer matches '{selector}'.")
    elif len(entries) > 1:
        raise web.HTTPConflict(
            text="More than one printer is set up: add its serial number or name to the "
                 f"host, as {URL_BASE}/<serial>.")
    if not entries:
        raise web.HTTPServiceUnavailable(text="No Anycubic printer is set up.")
    entry = entries[0]
    if entry.state is not ConfigEntryState.LOADED:
        raise web.HTTPServiceUnavailable(text="The printer is not connected.")
    return entry.runtime_data


def _failure(err: HomeAssistantError) -> web.Response:
    # A refusal (busy, bed not clear, wrong file) is the caller's to fix; the rest failed.
    # So is a refusal with no translation of ours (a heater write the coordinator turns
    # down: not ready, temperatures not reported yet); one of ours that is not a
    # ServiceValidationError says that sending failed.
    ours = getattr(err, "translation_domain", None) == DOMAIN
    status = 409 if isinstance(err, ServiceValidationError) or not ours else 502
    text = str(err)
    if text and getattr(err, "translation_domain", None) == DOMAIN and not text.endswith("."):
        # Home Assistant strips the full stop off a translated message; ours all end with
        # one, and the slicer shows this text as it is.
        text += "."
    return _text(status, text or "The printer did not accept the request.")


# --- state -------------------------------------------------------------------------------


def _temperature(actual, target) -> dict:
    return {"actual": actual, "target": target, "offset": 0}


def state_flags(coordinator: AnycubicCoordinator) -> tuple[str, dict]:
    """OctoPrint's state text and flags, from what the printer reports.

    Never "Error": the printer reports no fault status of its own, and clients take Error
    for a printer that is gone. A kept fault is shown in /api/job's ``error`` only; a job
    paused by one reads "Paused", and the printer after a stop reads "Operational".
    """
    printer = coordinator.data.printer
    status = printer.status
    reachable = coordinator.reachable
    pausing = status == "pausing"
    cancelling = status == "stopping"
    paused = printer.paused or status in ("paused", "pausing")
    printing = (printer.printing or status in JOB_PHASES) and not paused
    operational = reachable
    ready = operational and not printing and not paused and not cancelling
    if not reachable:
        text = "Offline"
    elif cancelling:
        text = "Cancelling"
    elif pausing:
        text = "Pausing"
    elif paused:
        text = "Paused"
    elif printing:
        text = "Printing"
    else:
        text = "Operational"
    flags = {
        "operational": operational,
        "paused": paused,
        "printing": printing,
        "cancelling": cancelling,
        "pausing": pausing,
        "sdReady": False,
        "error": False,
        "ready": ready,
        "closedOrError": not reachable,
    }
    return text, flags


def printer_document(coordinator: AnycubicCoordinator) -> dict:
    printer = coordinator.data.printer
    text, flags = state_flags(coordinator)
    temperature = {
        "tool0": _temperature(printer.nozzle_temp, printer.nozzle_target),
        "bed": _temperature(printer.bed_temp, printer.bed_target),
    }
    if printer.chamber_temp is not None:
        temperature["chamber"] = _temperature(printer.chamber_temp, printer.chamber_target)
    return {"temperature": temperature, "sd": {"ready": False},
            "state": {"text": text, "flags": flags}}


# Above any count a printer really reports (minutes, layers, percent, degrees, a slot).
_COUNT_MAX = 1_000_000


def _count(value) -> int | float | None:
    """A number the printer reports (minutes, layers): None for anything but a finite
    number from 0 to _COUNT_MAX (a misbehaving printer; a huge int would also fail the
    JSON encoder)."""
    if (isinstance(value, bool) or not isinstance(value, (int, float))
            or not math.isfinite(value) or not 0 <= value <= _COUNT_MAX):
        return None
    return value


def _seconds(minutes) -> int | float | None:
    """OctoPrint's times are in seconds; the printer reports minutes."""
    minutes = _count(minutes)
    return None if minutes is None else minutes * 60


def _total(elapsed, left):
    return None if elapsed is None or left is None else elapsed + left


def job_document(coordinator: AnycubicCoordinator) -> dict:
    printer = coordinator.data.printer
    text, flags = state_flags(coordinator)
    active = flags["printing"] or flags["paused"] or flags["cancelling"]
    record = coordinator.last_file
    name = printer.filename if active and printer.filename else (record.name if record else None)
    document = {
        "job": {
            "file": {"name": name, "origin": "local", "display": name,
                     "size": record.size if record and record.name == name else None,
                     "date": None},
            "estimatedPrintTime": _total(_seconds(printer.print_time),
                                         _seconds(printer.remain_time)),
            "averagePrintTime": None,
            "lastPrintTime": None,
            "filament": None,
        },
        "progress": {
            "completion": float(printer.progress) if active and printer.progress is not None
            else None,
            "filepos": None,
            "printTime": _seconds(printer.print_time) if active else None,
            "printTimeLeft": _seconds(printer.remain_time) if active else None,
        },
        "state": text,
        # Ours, for the printer page: OctoPrint has no place for these.
        "anycubic": {
            "name": coordinator.config_entry.title,
            "layer": _count(printer.current_layer) if active else None,
            "layers": _count(printer.total_layers) if active else None,
            "elapsed_minutes": _count(printer.print_time) if active else None,
            "left_minutes": _count(printer.remain_time) if active else None,
        },
    }
    if coordinator.last_error is not None:
        document["error"] = coordinator.last_error.reason
    return document


# --- views -------------------------------------------------------------------------------


class _OctoView(HomeAssistantView):
    """Base of the views. Each answers at the plain URL, with a doubled slash (as some
    slicers join the host and the path) and with a printer named before ``/api``."""

    requires_auth = False
    path = ""

    def __init__(self) -> None:
        self.url = f"{URL_BASE}{self.path}"
        self.extra_urls = [f"{URL_BASE}/{{printer}}{self.path}", f"{URL_BASE}/{self.path}"]
        # Home Assistant wants one route name per view.
        self.name = "api:anycubic:octoprint:" + (_slug(self.path) or "root")


class VersionView(_OctoView):
    path = "/api/version"

    async def get(self, request: web.Request, printer: str | None = None) -> web.Response:
        _authorize(request.app[KEY_HASS], request, printer, server_wide=True)
        return self.json({"api": API_VERSION, "server": SERVER_VERSION,
                          "text": f"OctoPrint (Anycubic Home Assistant {SERVER_VERSION})"})


class ServerView(_OctoView):
    path = "/api/server"

    async def get(self, request: web.Request, printer: str | None = None) -> web.Response:
        _authorize(request.app[KEY_HASS], request, printer, server_wide=True)
        return self.json({"version": SERVER_VERSION, "safemode": None})


class ConnectionView(_OctoView):
    path = "/api/connection"

    async def get(self, request: web.Request, printer: str | None = None) -> web.Response:
        hass = request.app[KEY_HASS]
        _authorize(hass, request, printer)
        coordinator = _printer(hass, printer)
        text, _ = state_flags(coordinator)
        model = MODEL_NAMES.get(coordinator.hs.model_id, "Anycubic printer")
        return self.json({
            "current": {"state": text, "port": "anycubic-lan", "baudrate": None,
                        "printerProfile": "_default"},
            "options": {"ports": ["anycubic-lan"], "baudrates": [], "printerProfiles": [
                {"id": "_default", "name": model}],
                "portPreference": "anycubic-lan", "baudratePreference": None,
                "printerProfilePreference": "_default", "autoconnect": True}})


def webcam_urls(coordinator: AnycubicCoordinator) -> tuple[str, str] | None:
    """The camera's own stream and snapshot URLs on the printer, or None without a camera.

    With the entry's Camera source on Rinkhals, the Rinkhals feed's, on any model: Rinkhals
    turns the stock stream off. Built as the Rinkhals camera entity builds them.

    Straight to the printer at the configured host, not through Home Assistant, so whatever
    reads them (printGuard, a dashboard) needs no token. The printer's stock camera serves
    only while a capture is running, which the camera entity starts when it is watched.
    Only the port and path come from what the printer reports,
    as the camera entity does (a new-generation printer's path is a session token).
    """
    if coordinator.config_entry.options.get(CONF_CAMERA_SOURCE) == CAMERA_SOURCE_RINKHALS:
        return rinkhals_stream_urls(coordinator.host)
    if coordinator.hs.model_id not in CAMERA_MODELS:
        return None
    host = coordinator.host
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    stream = f"http://{host}:18088/flv"
    # A reported URL that is not a string (a misbehaving printer) counts as none.
    reported = next((url for url in (coordinator.video_stream_url,
                                     coordinator.data.printer.camera_url)
                     if isinstance(url, str) and url), None)
    try:
        parts = urlsplit(reported or "")
        if parts.hostname and parts.scheme.lower() in ("http", "https"):
            netloc = host if parts.port is None else f"{host}:{parts.port}"
            stream = parts._replace(netloc=netloc).geturl()
    except ValueError:
        pass
    return stream, ""


class SettingsView(_OctoView):
    path = "/api/settings"

    async def get(self, request: web.Request, printer: str | None = None) -> web.Response:
        hass = request.app[KEY_HASS]
        user = _authorize(hass, request, printer)
        coordinator = _printer(hass, printer)
        name = MODEL_NAMES.get(coordinator.hs.model_id, "Anycubic printer")
        # The URLs carry the printer's address and, on newer models, a camera session token
        # that opens the camera with no Home Assistant login: for an administrator only.
        urls = webcam_urls(coordinator) if user.is_admin else None
        webcam = {"webcamEnabled": False}
        if urls is not None:
            webcam = {"webcamEnabled": True, "streamUrl": urls[0], "snapshotUrl": urls[1],
                      "streamRatio": "16:9", "flipH": False, "flipV": False,
                      "rotate90": False}
        return self.json({"api": {"allowCrossOrigin": False}, "appearance": {"name": name},
                          "feature": {"sdSupport": False}, "webcam": webcam})


class ProfilesView(_OctoView):
    path = "/api/printerprofiles"

    async def get(self, request: web.Request, printer: str | None = None) -> web.Response:
        hass = request.app[KEY_HASS]
        _authorize(hass, request, printer)
        coordinator = _printer(hass, printer)
        name = MODEL_NAMES.get(coordinator.hs.model_id, "Anycubic printer")
        return self.json({"profiles": {"_default": {
            "id": "_default", "name": name, "model": name, "color": "default",
            "current": True, "default": True, "resource": None}}})


class PrinterView(_OctoView):
    path = "/api/printer"

    async def get(self, request: web.Request, printer: str | None = None) -> web.Response:
        hass = request.app[KEY_HASS]
        _authorize(hass, request, printer)
        coordinator = _printer(hass, printer)
        if not coordinator.reachable:
            # OctoPrint's own answer for a printer that is not connected.
            return _text(409, "Printer is not operational")
        return self.json(printer_document(coordinator))


class JobView(_OctoView):
    path = "/api/job"

    async def get(self, request: web.Request, printer: str | None = None) -> web.Response:
        hass = request.app[KEY_HASS]
        _authorize(hass, request, printer)
        return self.json(job_document(_printer(hass, printer)))

    async def post(self, request: web.Request, printer: str | None = None) -> web.Response:
        hass = request.app[KEY_HASS]
        _authorize(hass, request, printer, admin=True)
        coordinator = _printer(hass, printer)
        try:
            body = await request.json()
        except ValueError:
            return _text(400, "Expected a JSON body.")
        if (gone := _gone(coordinator)) is not None:
            return gone
        command = body.get("command") if isinstance(body, dict) else None
        action = body.get("action") if isinstance(body, dict) else None
        _, flags = state_flags(coordinator)
        try:
            if command == "start":
                # OctoPrint starts the file that is selected; here, the last one sent.
                await async_print_again(hass, coordinator)
            elif command == "cancel":
                if not (flags["printing"] or flags["paused"]):
                    return _text(409, "Printer is not printing.")
                await coordinator.async_send_command("stop")
            elif command == "pause":
                if action not in (None, "pause", "resume", "toggle"):
                    return _text(400, f"Unknown action '{action}'.")
                resume = action == "resume" or (action in (None, "toggle") and flags["paused"])
                if resume and not flags["paused"]:
                    return _text(409, "Printer is not paused.")
                if not resume and not flags["printing"]:
                    return _text(409, "Printer is not printing.")
                await coordinator.async_send_command("resume" if resume else "pause")
            else:
                return _text(400, f"Unknown command '{command}'.")
        except HomeAssistantError as err:
            return _failure(err)
        return web.Response(status=204)


_LIMITS = {d.key: d.native_max_value for d in PRINTER_NUMBERS}


def _target(value, maximum: float) -> int | None:
    """A target temperature: a finite number from 0 to the most the printer allows."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    return int(value) if 0 <= value <= maximum else None


class HeaterView(_OctoView):
    """POST /api/printer/tool and /api/printer/bed: set a target.

    Works idle too on the models that allow it: the coordinator sends a preheat then.
    """

    def __init__(self, heater: str) -> None:
        self.heater = heater
        self.path = f"/api/printer/{heater}"
        super().__init__()
        self.name += ":heater"

    async def post(self, request: web.Request, printer: str | None = None) -> web.Response:
        hass = request.app[KEY_HASS]
        _authorize(hass, request, printer, admin=True)
        coordinator = _printer(hass, printer)
        try:
            body = await request.json()
        except ValueError:
            return _text(400, "Expected a JSON body.")
        if (gone := _gone(coordinator)) is not None:
            return gone
        if not isinstance(body, dict) or body.get("command") != "target":
            return _text(400, "Only the 'target' command is supported.")
        if self.heater == "tool":
            targets = body.get("targets")
            value = targets.get("tool0") if isinstance(targets, dict) else None
            command, ceiling = "set_nozzle_temp", _LIMITS["nozzle_target"]
        else:
            value = body.get("target")
            command, ceiling = "set_bed_temp", _LIMITS["bed_target"]
        target = _target(value, ceiling)
        if target is None:
            return _text(400, f"The target must be a number from 0 to {int(ceiling)}.")
        if not coordinator.reachable:
            return _text(409, "Printer is not operational")
        try:
            await coordinator.async_set_heater_target(command, target)
        except HomeAssistantError as err:
            return _failure(err)
        # The coordinator has already shown the new target.
        return web.Response(status=204)


class FilesView(_OctoView):
    path = "/api/files"

    async def get(self, request: web.Request, printer: str | None = None) -> web.Response:
        hass = request.app[KEY_HASS]
        _authorize(hass, request, printer)
        record = _printer(hass, printer).last_file
        files = [] if record is None else [{
            "name": record.name, "display": record.name, "path": record.name,
            "origin": "local", "type": "machinecode", "typePath": ["machinecode", "gcode"],
            "size": record.size}]
        return self.json({"files": files, "free": None})


class UploadView(_OctoView):
    """POST /api/files/{location}: receive a sliced file and send it to the printer."""

    path = "/api/files/{location}"

    async def post(self, request: web.Request, location: str,
                   printer: str | None = None) -> web.Response:
        hass = request.app[KEY_HASS]
        _authorize(hass, request, printer, admin=True)
        if location not in ("local", "sdcard"):
            return _text(404, f"Unknown location '{location}'.")
        coordinator = _printer(hass, printer)
        if not request.content_type.startswith("multipart/"):
            return _text(415, "Expected multipart/form-data upload.")
        if (request.content_length is not None
                and request.content_length > MAX_FILE_BYTES + _REQUEST_EXTRA_BYTES):
            return _text(413, "The file is too large.")
        # What needs no file is checked before the body is read: a refusal costs no upload.
        try:
            async_precheck(coordinator, start=False)
        except HomeAssistantError as err:
            return _failure(err)
        key = coordinator.config_entry.entry_id
        if key in _RECEIVING:
            return _text(409, "Another upload to this printer is in progress.")
        _RECEIVING.add(key)
        try:
            return await self._receive_and_send(hass, request, coordinator, location)
        finally:
            _RECEIVING.discard(key)

    async def _receive_and_send(self, hass: HomeAssistant, request: web.Request,
                                coordinator: AnycubicCoordinator,
                                location: str) -> web.Response:
        def on_field(name: str, value: str) -> None:
            # A start is checked as soon as it is asked for: before the file, if the slicer
            # sends `print` first.
            if name == "print" and _is_true(value):
                async_precheck(coordinator, start=True)

        directory = Path(await hass.async_add_executor_job(tempfile.mkdtemp, "anycubic-octo-"))
        try:
            try:
                async with asyncio.timeout(RECEIVE_TOTAL_TIMEOUT):
                    fields, path = await _receive(hass, request, directory, on_field)
            except TimeoutError:
                return _text(408, "The upload took too long.")
            except _TooLarge:
                return _text(413, "The file is too large.")
            except _Stalled:
                return _text(408, "The upload stopped sending data.")
            except ValueError as err:
                return _text(400, str(err))
            except (BadHttpMessage, ClientPayloadError) as err:
                return _text(400, f"Malformed upload request: {err}")
            except HomeAssistantError as err:
                return _failure(err)
            if path is None:
                return _text(400, "No file in the upload.")
            if (gone := _gone(coordinator)) is not None:
                return gone
            start = _is_true(fields.get("print", ""))
            started = start
            try:
                await async_print_path(hass, coordinator, path, start=start)
            except HomeAssistantError as err:
                if getattr(err, "translation_key", None) != "start_unconfirmed":
                    _LOGGER.debug("an OctoPrint upload was refused: %s", type(err).__name__)
                    return _failure(err)
                # The file is on the printer; a large 3MF can take longer to unpack than we
                # wait. Not an error: say so in effectivePrint, as OctoPrint does.
                started = False
        finally:
            await asyncio.shield(hass.async_add_executor_job(_remove, directory))

        resource = f"{str(request.url).rstrip('/')}/{quote(path.name, safe='')}"
        return self.json(
            {"done": True, "effectivePrint": started, "files": {location: {
                "name": path.name, "path": path.name, "display": path.name,
                "origin": location, "refs": {"resource": resource}}},
             "anycubic": {"print": start, "confirmed": started}},
            status_code=201, headers={"Location": resource})


class CameraView(_OctoView):
    """GET /api/anycubic/camera: the printer's camera through Home Assistant's camera proxy.

    For any user whose token the API takes, as Home Assistant's own frontend gives a camera's
    access token to every user. The token changes every few minutes; the page asks again.
    """

    path = "/api/anycubic/camera"

    async def get(self, request: web.Request, printer: str | None = None) -> web.Response:
        hass = request.app[KEY_HASS]
        user = _authorize(hass, request, printer)
        coordinator = _printer(hass, printer)
        entry = coordinator.config_entry
        registry = er.async_get(hass)
        entity_id = registry.async_get_entity_id(
            "camera", DOMAIN, f"{coordinator.hs.serial}_camera")
        registered = registry.async_get(entity_id) if entity_id else None
        state = hass.states.get(entity_id) if entity_id else None
        token = state.attributes.get("access_token") if state is not None else None
        headers = {"Cache-Control": "no-store"}
        if entity_id and not user.permissions.check_entity(entity_id, POLICY_READ):
            # Home Assistant itself would not show this user the camera.
            return _text(403, "This user may not view the camera.")
        if (registered is None or registered.config_entry_id != entry.entry_id
                or registered.disabled or not isinstance(token, str) or not token):
            return self.json({"url": None}, headers=headers)
        source = ("Rinkhals camera"
                  if entry.options.get(CONF_CAMERA_SOURCE) == CAMERA_SOURCE_RINKHALS
                  else "Printer camera")
        url = f"/api/camera_proxy_stream/{quote(entity_id)}?token={quote(token, safe='')}"
        return self.json({"url": url, "source": source}, headers=headers)


# --- the page's ACE card and chamber light ------------------------------------------------

DRYING_TEMP_RANGE = (35, 65, 5)     # as the drying temperature entity: min, max, step (°C)
DRYING_HOURS_RANGE = (1, 12)        # as the drying time entity (h)
_COLOR = re.compile(r"#[0-9a-fA-F]{6}")


def _color(value) -> str | None:
    """A slot's color only as exactly #rrggbb: the page puts it in a style."""
    return value if isinstance(value, str) and _COLOR.fullmatch(value) else None


def _flag(value) -> bool | None:
    """A 0/1 the printer reports (auto-feed) as a bool; anything else is unknown."""
    if isinstance(value, bool):
        return value
    return bool(value) if isinstance(value, int) and value in (0, 1) else None


def _attached(coordinator: AnycubicCoordinator) -> list:
    """The boxes attached right now. data.ace keeps every box ever seen."""
    if coordinator.ace_present is False:
        return []
    ids = coordinator.attached_box_ids
    return sorted((box for box in coordinator.data.ace if box.id in ids),
                  key=lambda box: box.id)


def _has_light(coordinator: AnycubicCoordinator) -> bool:
    return coordinator.hs.model_id in ENCLOSED_MODELS


def _box_document(coordinator: AnycubicCoordinator, box) -> dict:
    dryer = box_has_dryer(box.id)
    return {
        "id": box.id,
        "name": ace_device_name(box.id, box.model_id),
        # A feed-only unit reports a constant 0 for these: shown as unknown.
        "humidity": _count(box.humidity) if dryer else None,
        "temp": _count(box.temp) if dryer else None,
        "drying": {
            "active": box.drying_active if isinstance(box.drying_active, bool) else None,
            "target": _count(box.drying_target),
            "remaining_minutes": _count(box.drying_remaining),
            # The setpoints the drying entities show and the switch uses: the page's
            # steppers start here.
            "set_temp": coordinator.drying_temp(box.id),
            "set_hours": coordinator.drying_hours(box.id),
        } if dryer else None,
        "auto_feed": _flag(box.auto_feed),
        "loaded_slot": _count(box.loaded_slot),
        "slots": [{
            "index": _count(slot.index),
            "material": slot.material if isinstance(slot.material, str) and slot.material
            else None,
            "color": _color(slot.color_hex),
            "remaining": _count(slot.remaining),
            "loaded": slot.loaded is True,
        } for slot in sorted(box.slots.values(), key=lambda slot: _count(slot.index) or 0)],
    }


def _speed_document(coordinator: AnycubicCoordinator) -> dict:
    return {"mode": speed_mode(coordinator.data.printer.print_speed_mode),
            "available": coordinator.job_active,
            "percent": SPEED_PERCENT.get(coordinator.hs.model_id)}


def status_document(coordinator: AnycubicCoordinator) -> dict:
    light = _has_light(coordinator)
    on = coordinator.data.light.on if light else None
    return {"look": coordinator.print_state.look,
            "light": {"available": light, "on": on if isinstance(on, bool) else None},
            "speed": _speed_document(coordinator),
            "ace": [_box_document(coordinator, box) for box in _attached(coordinator)]}


def _whole(value, low: int, high: int, step: int = 1) -> int | None:
    """An int (or a float with no fraction) from low to high on the step; else None."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if not math.isfinite(value) or value != int(value):
        return None
    value = int(value)
    return value if low <= value <= high and (value - low) % step == 0 else None


class StatusView(_OctoView):
    """GET /api/anycubic/status: the chamber light, the print speed and the attached ACE
    units, for the page."""

    path = "/api/anycubic/status"

    async def get(self, request: web.Request, printer: str | None = None) -> web.Response:
        hass = request.app[KEY_HASS]
        _authorize(hass, request, printer)
        coordinator = _printer(hass, printer)
        return self.json(status_document(coordinator), headers={"Cache-Control": "no-store"})


class _ButtonView(_OctoView):
    """A page button: an administrator only, and checked again after the body is read."""

    async def post(self, request: web.Request, printer: str | None = None) -> web.Response:
        hass = request.app[KEY_HASS]
        _authorize(hass, request, printer, admin=True)
        coordinator = _printer(hass, printer)
        try:
            body = await request.json()
        except ValueError:
            return _text(400, "Expected a JSON body.")
        if (gone := _gone(coordinator)) is not None:
            return gone
        if not isinstance(body, dict):
            return _text(400, "Expected a JSON object.")
        try:
            return await self.act(coordinator, body)
        except HomeAssistantError as err:
            return _failure(err)

    async def act(self, coordinator: AnycubicCoordinator, body: dict) -> web.Response:
        raise NotImplementedError

    @staticmethod
    def box(coordinator: AnycubicCoordinator, body: dict):
        wanted = body.get("box")
        if type(wanted) is not int:
            return None
        return next((box for box in _attached(coordinator) if box.id == wanted), None)


_NO_BOX = "No ACE with that id is attached."
_SILENT = "Printer is not operational"
_NOT_SENT = "The printer did not receive the command. Try again."


class LightView(_ButtonView):
    """POST /api/anycubic/light {"on": bool}: the chamber light, as the light entity does."""

    path = "/api/anycubic/light"

    async def act(self, coordinator: AnycubicCoordinator, body: dict) -> web.Response:
        if not _has_light(coordinator):
            return _text(404, "This printer has no chamber light.")
        on = body.get("on")
        if not isinstance(on, bool):
            return _text(400, "Expected {\"on\": true} or {\"on\": false}.")
        if not coordinator.reachable:
            return _text(409, _SILENT)
        if not await coordinator.async_send_command("light", on=on):
            return _text(502, _NOT_SENT)
        # As the entity: shown at once; the printer's own light report replaces it.
        coordinator.data.light = LightState(on=on)
        coordinator.async_notify_write()
        return web.Response(status=204)


class SpeedView(_ButtonView):
    """POST /api/anycubic/speed {"mode": "silent", "standard" or "sport"}, as the speed
    entity sends it. Not shown as done here: the printer's answer says which mode it is in,
    and a printer that ignored the change must not read as changed (issue #29)."""

    path = "/api/anycubic/speed"

    async def act(self, coordinator: AnycubicCoordinator, body: dict) -> web.Response:
        wanted = body.get("mode")
        value = next((wire for wire, mode in SPEED_MODES.items() if mode == wanted), None)
        if value is None:
            return _text(400, "The speed must be silent, standard or sport.")
        if not coordinator.reachable:
            return _text(409, _SILENT)
        if not coordinator.job_active:
            return _text(409, SPEED_NEEDS_JOB)
        if not await coordinator.async_send_command("set_speed_mode", value=value):
            return _text(502, _NOT_SENT)
        return web.Response(status=204)


class LookView(_ButtonView):
    """POST /api/anycubic/look {"look": "mountain", "dials" or "basic"}: how the page looks,
    kept for this printer. Nothing goes to the printer, so it may be off."""

    path = "/api/anycubic/look"

    async def act(self, coordinator: AnycubicCoordinator, body: dict) -> web.Response:
        look = body.get("look")
        if look not in PAGE_LOOKS:
            return _text(400, "The look must be mountain, dials or basic.")
        coordinator.async_set_page_look(look)
        return web.Response(status=204)


class DryingView(_ButtonView):
    """POST /api/anycubic/ace/drying: start a box's dryer (a temperature, and a time in hours
    or minutes), stop it, or add minutes to a run."""

    path = "/api/anycubic/ace/drying"

    async def act(self, coordinator: AnycubicCoordinator, body: dict) -> web.Response:
        box = self.box(coordinator, body)
        if box is None:
            return _text(400, _NO_BOX)
        if not box_has_dryer(box.id):
            return _text(400, "This unit has no dryer.")
        action = body.get("action")
        if action not in ("start", "add", "stop"):
            return _text(400, "The action must be start, add or stop.")
        if action == "start":
            temp = _whole(body.get("temp"), *DRYING_TEMP_RANGE)
            if temp is None:
                return _text(400, "The drying temperature must be 35 to 65 °C, in steps of 5.")
        if action == "add" or (action == "start" and "minutes" in body):
            minutes = _whole(body.get("minutes"), 1, DRYING_HOURS_RANGE[1] * 60)
            if minutes is None:
                return _text(400, "The drying time must be from 1 minute to 12 hours.")
        elif action == "start":
            hours = _whole(body.get("hours"), *DRYING_HOURS_RANGE)
            if hours is None:
                return _text(400, "The drying time must be a whole number of hours from 1 to 12.")
            minutes = hours * 60
        if not coordinator.reachable:
            return _text(409, _SILENT)
        if coordinator.dryer_busy(box.id):
            return _text(409, DRYER_BUSY)
        if action == "add":
            return await self.add(coordinator, box, minutes)
        if action == "start":
            if box.drying_active is True:
                # A start would turn it off (see async_add_drying_time).
                return _text(409, "The dryer is already running. Add time to it instead.")
            sent = await coordinator.async_send_command(
                "drying_start", target_temp=temp, duration=minutes, box_id=box.id)
        else:
            sent = await coordinator.async_send_command("drying_stop", box_id=box.id)
        if not sent:
            return _text(502, _NOT_SENT)
        if action == "start":
            # Kept as the setpoints the drying entities show and the switch uses.
            coordinator.set_drying_temp(box.id, temp)
            if minutes % 60 == 0:
                coordinator.set_drying_hours(box.id, minutes // 60)
            box.drying_target, box.drying_remaining = temp, minutes
        # As the switch: shown at once, then polls reconcile.
        box.drying_active = action == "start"
        coordinator.async_notify_write()
        return web.Response(status=204)

    @staticmethod
    async def add(coordinator: AnycubicCoordinator, box, minutes: int) -> web.Response:
        """Nothing is sent unless the box says how long it still runs and at what
        temperature: adding time stops the dryer first."""
        if box.drying_active is not True:
            return _text(409, "The dryer is not running.")
        longest = DRYING_HOURS_RANGE[1] * 60
        left = _whole(box.drying_remaining, 0, longest)
        if left is None or _whole(box.drying_target, *DRYING_TEMP_RANGE[:2]) is None:
            return _text(409, "The dryer did not say how long it still runs. Try again.")
        if left + minutes > longest:
            return _text(400, "The dryer can run for 12 hours at most: "
                              f"{longest - left} min can be added.")
        try:
            await coordinator.async_add_drying_time(box, minutes)
        except DryerFault as err:
            return _text(502, str(err))
        return web.Response(status=204)


class AutoFeedView(_ButtonView):
    """POST /api/anycubic/ace/auto_feed {"box": id, "on": bool}, as the auto-feed switch."""

    path = "/api/anycubic/ace/auto_feed"

    async def act(self, coordinator: AnycubicCoordinator, body: dict) -> web.Response:
        box = self.box(coordinator, body)
        if box is None:
            return _text(400, _NO_BOX)
        on = body.get("on")
        if not isinstance(on, bool):
            return _text(400, "Expected {\"box\": id, \"on\": true or false}.")
        if not coordinator.reachable:
            return _text(409, _SILENT)
        if not await coordinator.async_send_command("auto_feed", on=on, box_id=box.id):
            return _text(502, _NOT_SENT)
        box.auto_feed = 1 if on else 0
        coordinator.async_notify_write()
        return web.Response(status=204)


class PageView(HomeAssistantView):
    """GET on the host itself: the printer page OrcaSlicer's Device tab shows.

    No token: the Device tab loads it without the key, and adds the key only to the
    page's own fetch calls. The page holds nothing about any printer.
    """

    requires_auth = False
    url = URL_BASE
    extra_urls = [f"{URL_BASE}/", f"{URL_BASE}/{{printer}}", f"{URL_BASE}/{{printer}}/"]
    name = "api:anycubic:octoprint:page"

    async def get(self, request: web.Request, printer: str | None = None) -> web.Response:
        nonce = secrets.token_urlsafe(18)
        return web.Response(
            body=device_page(nonce).encode(),
            headers={"Content-Type": "text/html; charset=utf-8",
                     "Cache-Control": "no-store",
                     "X-Content-Type-Options": "nosniff",
                     "Referrer-Policy": "no-referrer",
                     "Content-Security-Policy": page_policy(nonce)})


VIEWS = (VersionView, ServerView, ConnectionView, SettingsView, ProfilesView, PrinterView,
         JobView, FilesView, UploadView, CameraView, StatusView, LightView, SpeedView,
         LookView, DryingView, AutoFeedView, PageView)


def async_setup_octoprint(hass: HomeAssistant) -> None:
    """Register the OctoPrint-compatible views, once for all printers."""
    for view in VIEWS:
        hass.http.register_view(view())
    for heater in ("tool", "bed"):
        hass.http.register_view(HeaterView(heater))


# --- upload ------------------------------------------------------------------------------


def _remove(directory: Path) -> None:
    with contextlib.suppress(OSError):
        shutil.rmtree(directory)


def _is_true(value: str) -> bool:
    return value.strip().lower() in _TRUE_VALUES


def _open_for_write(path: Path):
    """Open the received file for writing. Executor."""
    return path.open("wb")


def _cut_utf8(text: str, room: int) -> str:
    """`text` cut to at most `room` bytes of UTF-8, never inside a character."""
    return text.encode()[:max(room, 0)].decode("utf-8", "ignore")


def _safe_name(raw: str) -> str:
    """The file's own name: no directories, no control characters, never hidden or empty,
    and no longer than a file system takes (the stem is cut, the extension kept)."""
    name = Path(raw.replace("\\", "/")).name.strip()
    name = "".join(ch for ch in name if ch.isprintable())
    if not name or name.startswith("."):
        raise ValueError("The file's name is not usable.")
    if len(name.encode()) > _MAX_NAME_BYTES:
        lowered = name.lower()
        suffix = next((s for s in _DOUBLE_SUFFIXES if lowered.endswith(s)), Path(name).suffix)
        if len(suffix.encode()) >= _MAX_NAME_BYTES // 2:
            suffix = ""
        stem = name[:len(name) - len(suffix)]
        name = _cut_utf8(stem, _MAX_NAME_BYTES - len(suffix.encode())).rstrip() + suffix
        if not name or name.startswith("."):
            raise ValueError("The file's name is not usable.")
    return name


async def _receive(hass: HomeAssistant, request: web.Request, directory: Path,
                   on_field: Callable[[str, str], None] | None = None,
                   ) -> tuple[dict[str, str], Path | None]:
    """Stream the multipart body: small fields into a dict, the file to disk.

    `on_field(name, value)` is called as each known field is read, and may raise to end
    the upload there. Every byte of the body counts against one budget for the request
    (the file's cap and a little more), and a body that stops coming is ended (see
    _MeteredStream).
    """
    reader = MultipartReader(request.headers, _MeteredStream(
        request.content, MAX_FILE_BYTES + _REQUEST_EXTRA_BYTES))
    fields: dict[str, str] = {}
    saved: Path | None = None
    parts = 0
    while (part := await reader.next()) is not None:
        parts += 1
        if parts > _MAX_PARTS:
            raise ValueError("Too many fields in the upload.")
        if not isinstance(part, BodyPartReader):
            # A nested multipart: no slicer sends one, and aiohttp would skip it by
            # recursion, one level per nesting.
            raise ValueError("Nested multipart parts are not supported.")
        if part.name == "file":
            if saved is not None:
                raise ValueError("More than one file in one upload is not supported.")
            saved = directory / _safe_name(part.filename or "upload.gcode")
            handle = await hass.async_add_executor_job(_open_for_write, saved)
            size = 0
            try:
                while chunk := await part.read_chunk(_CHUNK):
                    size += len(chunk)
                    if size > MAX_FILE_BYTES:
                        raise _TooLarge
                    await hass.async_add_executor_job(handle.write, chunk)
            finally:
                await asyncio.shield(hass.async_add_executor_job(handle.close))
        elif part.name in _ALLOWED_FIELDS:
            buffer = bytearray()
            while chunk := await part.read_chunk(_FIELD_CHUNK):
                buffer.extend(chunk)
                if len(buffer) > _MAX_FIELD_BYTES:
                    raise ValueError(f"The field '{part.name}' is too large.")
            fields[part.name] = buffer.decode("utf-8", "replace")
            if on_field is not None:
                on_field(part.name, fields[part.name])
        else:
            # Read through the metered stream, so it counts and can stall out.
            await part.release()
    return fields, saved
