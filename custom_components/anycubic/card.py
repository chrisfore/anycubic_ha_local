"""The dashboard card "Anycubic Printer": its script, and what it is given.

The script is put together once from the same view as the printer page (device_page.py) and
page_assets/card.js. It holds nothing about any printer, so it is served without a login, as
Home Assistant loads a dashboard's scripts. All data goes over the user's own WebSocket
connection (`anycubic/card`), and every button is a Home Assistant action on an entity, so
Home Assistant decides who may press what.
"""
from __future__ import annotations

import hashlib
import json
import re

import voluptuous as vol
from aiohttp import web
from homeassistant.auth.permissions.const import POLICY_READ
from homeassistant.components import websocket_api
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import STATE_UNAVAILABLE, UnitOfTemperature
from homeassistant.core import HomeAssistant, State, callback
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.http import HomeAssistantView

from .actions import printer_entries
from .const import ace_suffix
from .coordinator import AnycubicCoordinator
from .device_page import asset, font
from .octoprint import camera_document, job_document, printer_document, status_document

URL = "/api/anycubic/card.js"

# --- the script ----------------------------------------------------------------------------

# The view's styles, as they are written for the page, with an element of the card's own for
# the page's body: a tag name, as body is one, so that which rule wins stays the same.
CARD_CSS = (re.sub(r"\bbody\b", "anycubic-view",
                   asset("view.css").replace("html, body", "body").replace(":root", ":host"))
            + asset("card.css"))
CARD_JS = (asset("card.js")
           .replace("__CARD_CSS__", json.dumps(CARD_CSS))
           .replace("__CARD_HTML__", json.dumps(asset("view.html")))
           .replace("__DRAWING_JS__", asset("drawing.js"))
           .replace("__VIEW_JS__", asset("view.js"))
           .replace("__FONT_600__", font("barlow-condensed-600.woff2"))
           .replace("__FONT_800__", font("barlow-condensed-800.woff2"))
           .replace("__MOUNTAIN__", asset("mount-regan.json")))


def address(script: str) -> str:
    """Another script, another address: browsers keep the one they have for good."""
    return f"{URL}?v={hashlib.sha256(script.encode()).hexdigest()[:12]}"


CARD_URL = address(CARD_JS)


class CardScriptView(HomeAssistantView):
    """GET /api/anycubic/card.js: the card itself, the same for everyone."""

    requires_auth = False
    url = URL
    name = "api:anycubic:card"

    async def get(self, request: web.Request) -> web.Response:
        return web.Response(body=CARD_JS.encode(), headers={
            "Content-Type": "text/javascript; charset=utf-8",
            "Cache-Control": "public, max-age=31536000, immutable",
            "X-Content-Type-Options": "nosniff"})


# --- what the card is given ----------------------------------------------------------------

# The printer's entities the card's buttons act on, by the last part of their unique ids.
_ADMIN_ONLY = ("print_again", "bed_clear")
_NUMBERS = {"nozzle_target": "Nozzle target", "bed_target": "Bed target",
            "fan_speed": "Part fan", "aux_fan": "Aux fan", "box_fan": "Chamber fan"}
CONTROLS = ("pause", "resume", "stop", *_ADMIN_ONLY, "chamber_light", "speed_mode", *_NUMBERS)
_COOL_DOWN = {"armed": "starts when the print ends", "ready": "cooling", "pushing": "clearing",
              "done": "cool", "failed": "failed", "expired": "not cooled in time"}


def _number(value) -> float | int | None:
    """A state or an attribute as a number; None for what is not one."""
    try:
        value = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if value != value or abs(value) > 1_000_000:
        return None
    return int(value) if value == int(value) else value


def _usable(state: State | None) -> bool:
    return state is not None and state.state != STATE_UNAVAILABLE


def _unit(state: State) -> str:
    unit = state.attributes.get("unit_of_measurement")
    return unit if isinstance(unit, str) else ""


def _number_document(key: str, label: str, state: State, *, job: bool) -> dict | None:
    low, high, step = (_number(state.attributes.get(name)) for name in ("min", "max", "step"))
    if low is None or high is None or not step:
        return None
    unit = _unit(state)
    return {"key": key, "label": label, "value": _number(state.state),
            "min": low, "max": high, "step": step,
            "unit": {UnitOfTemperature.CELSIUS: "°", UnitOfTemperature.FAHRENHEIT: "°F"}.get(
                unit, unit),
            # The printer takes a fan's setting only during a job.
            "available": _usable(state) and (job or key in ("nozzle_target", "bed_target"))}


def _more_document(hass: HomeAssistant, coordinator: AnycubicCoordinator, ids: dict[str, str],
                   *, admin: bool) -> dict:
    """What the card shows beyond the page: the targets, the fans, the bed, Print again."""
    def state(key: str) -> State | None:
        return hass.states.get(ids[key]) if key in ids else None

    numbers = [_number_document(key, label, found, job=coordinator.job_active)
               for key, label in _NUMBERS.items() if (found := state(key)) is not None]
    fed = state("filament_used")
    grams = _number(fed.state) if fed is not None else None
    cooling = state("bed_clearing")
    words = _COOL_DOWN.get(cooling.state) if cooling is not None else None
    return {
        "numbers": [number for number in numbers if number is not None],
        # Both refuse anyone but an administrator.
        "bed": {"available": _usable(state("bed_clear"))} if admin and "bed_clear" in ids else None,
        "again": admin and _usable(state("print_again")),
        "filament": "" if grams is None else
        f"{grams:.1f} {_unit(fed)}".strip(),
        "note": f"Bed cool-down: {words}" if words else "",
    }


def _entry_for(hass: HomeAssistant, device_id: str | None) -> ConfigEntry | None:
    """The printer a device belongs to (its own or its ACE's); the first one with none named."""
    entries = printer_entries(hass)
    if device_id is None:
        return next((entry for entry in entries if entry.state is ConfigEntryState.LOADED),
                    entries[0] if entries else None)
    device = dr.async_get(hass).async_get(device_id)
    if device is None:
        return None
    return next((entry for entry in entries if entry.entry_id in device.config_entries), None)


@websocket_api.websocket_command({
    vol.Required("type"): "anycubic/card",
    vol.Optional("device_id"): vol.Any(None, str),
})
@callback
def ws_card(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict) -> None:
    """Everything the card shows of one printer, for a user who may read all of it."""
    entry = _entry_for(hass, msg.get("device_id"))
    if entry is None:
        connection.send_error(msg["id"], websocket_api.ERR_NOT_FOUND,
                              "No such Anycubic printer is set up.")
        return
    if entry.state is not ConfigEntryState.LOADED:
        connection.send_error(msg["id"], "not_loaded", "The printer is not connected.")
        return
    coordinator: AnycubicCoordinator = entry.runtime_data
    user = connection.user
    camera_id, camera = camera_document(hass, coordinator)
    prefix = f"{coordinator.hs.serial}_"
    ids: dict[str, str] = {}
    for registered in er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id):
        if registered.disabled or registered.entity_id == camera_id:
            continue
        # The answer tells of the whole printer, so one entity withheld withholds it all.
        if not user.permissions.check_entity(registered.entity_id, POLICY_READ):
            connection.send_error(msg["id"], websocket_api.ERR_UNAUTHORIZED,
                                  "Your user may not view this printer.")
            return
        if registered.unique_id.startswith(prefix):
            ids[registered.unique_id[len(prefix):]] = registered.entity_id
    if not ids and not user.is_admin:
        connection.send_error(msg["id"], websocket_api.ERR_UNAUTHORIZED,
                              "Your user may not view this printer.")
        return
    if camera_id and not user.permissions.check_entity(camera_id, POLICY_READ):
        camera = {"url": None}
    status = status_document(coordinator)
    status["more"] = _more_document(hass, coordinator, ids, admin=user.is_admin)
    controls = [key for key in CONTROLS if user.is_admin or key not in _ADMIN_ONLY]
    boxes = {}
    for box in status["ace"]:
        suffix = ace_suffix(box["id"])
        boxes[str(box["id"])] = {key: ids[f"{suffix}_{key}"] for key in ("drying", "auto_feed")
                                 if f"{suffix}_{key}" in ids}
    connection.send_result(msg["id"], {
        "job": job_document(coordinator),
        "printer": printer_document(coordinator) if coordinator.reachable else None,
        "status": status,
        "camera": camera,
        "entities": {key: ids[key] for key in controls if key in ids},
        "boxes": boxes,
    })


@callback
def async_setup_card(hass: HomeAssistant) -> None:
    """Offer the card, once for all printers: nothing for the user to install or add."""
    websocket_api.async_register_command(hass, ws_card)
    hass.http.register_view(CardScriptView())
    if "frontend" in hass.config.components:
        from homeassistant.components.frontend import add_extra_js_url
        add_extra_js_url(hass, CARD_URL)
