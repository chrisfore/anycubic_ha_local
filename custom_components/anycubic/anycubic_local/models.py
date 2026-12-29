"""Typed state models + pure parsers for Anycubic LAN reports (no HA imports)."""
from __future__ import annotations

import base64
import binascii
import logging
from dataclasses import dataclass, field

from .const import (
    JOB_UPDATED,
    LIGHT_TYPE_CHAMBER,
    PAUSE_PAUSED,
    PAUSE_STATE,
    PAUSED_PHASES,
    REASON_TEXT,
    STATE_FREE,
    STOPPED_PHASES,
    USER_REASONS,
)

_LOGGER = logging.getLogger(__name__)


@dataclass
class Slot:
    index: int
    material: str | None = None      # "" -> None
    color_hex: str | None = None
    sku: str | None = None           # "" -> None
    status: int | None = None
    remaining: int | None = None
    loaded: bool = False

    @property
    def left(self) -> int | None:
        """The percent of filament left, or None when the unit does not know it.

        The unit reads it from the tag on an Anycubic spool. For a spool without one, and
        on some units with one (issue #5), it sends 0, as it does for an empty slot.
        """
        known = (self.loaded and isinstance(self.remaining, int)
                 and not isinstance(self.remaining, bool) and 1 <= self.remaining <= 100)
        return self.remaining if known else None


@dataclass
class AceBox:
    id: int
    model_id: int | None = None
    box_status: int | None = None
    auto_feed: int | None = None
    loaded_slot: int | None = None
    feed_current_status: int | None = None
    temp: float | None = None
    humidity: float | None = None
    drying_active: bool | None = None   # None = unknown (report omitted drying_status)
    drying_target: float | None = None
    drying_remaining: int | None = None
    slots: dict[int, Slot] = field(default_factory=dict)


def _rgb_hex(color) -> str | None:
    if not color or len(color) < 3:
        return None
    return f"#{color[0]:02X}{color[1]:02X}{color[2]:02X}"


def _opt(s: str | None) -> str | None:
    return s if s not in ("", None) else None


# What a slot's `status` says: 1 feeding, 2 unloading, 3 changing gear, 4 no spool, 5 ready,
# 6 gear error, 7 preloading, 8 reading the tag. Seen here: 1, 4 and 5.
SLOT_NO_SPOOL = 4
SLOT_READY = 5
# What `edit_status` says of the material: 0 read from the tag, 1 set by hand, 2 not known.
SLOT_DESCRIBED = (0, 1)


def _parse_slot(s: dict) -> Slot:
    if s.get("status") == SLOT_NO_SPOOL and s.get("edit_status") not in SLOT_DESCRIBED:
        # The printer keeps sending the material, color, tag and percent of the spool that was
        # taken out (issue #31). A slot still described by its tag or by hand is left as it
        # is: a Kobra S1 has been seen sending 4 for the slots it was not printing from.
        return Slot(index=s["index"], status=SLOT_NO_SPOOL)
    return Slot(
        index=s["index"],
        material=_opt(s.get("type")),
        color_hex=_rgb_hex(s.get("color")),
        sku=_opt(s.get("sku")),
        status=s.get("status"),
        remaining=s.get("consumables_percent"),
        loaded=s.get("status") == SLOT_READY,
    )


def parse_multicolorbox(data: dict) -> list[AceBox]:
    out = []
    for b in data.get("multi_color_box", []):
        has_dry = b.get("drying_status") is not None
        dry = b.get("drying_status") or {}
        feed = b.get("feed_status") or {}
        humidity = b.get("humidity")
        if humidity is None:
            humidity = dry.get("humidity")
        box = AceBox(
            id=b["id"],
            model_id=b.get("model_id"),
            box_status=b.get("status"),
            auto_feed=b.get("auto_feed"),
            loaded_slot=b.get("loaded_slot"),
            feed_current_status=feed.get("current_status"),
            temp=b.get("temp"),
            humidity=humidity,
            drying_active=(dry.get("status") == 1) if has_dry else None,
            drying_target=dry.get("target_temp"),
            drying_remaining=dry.get("remain_time"),
            slots={s["index"]: _parse_slot(s) for s in b.get("slots", [])},
        )
        out.append(box)
    return out


def merge_boxes(prev: list[AceBox], new: list[AceBox]) -> list[AceBox]:
    """Merge new box readings into prev by box id and slot index; never overwrite a known value with None."""
    by_id = {b.id: b for b in prev}
    for nb in new:
        ob = by_id.get(nb.id)
        if ob is None:
            by_id[nb.id] = nb
            continue
        for f in ("model_id", "box_status", "auto_feed", "loaded_slot", "feed_current_status",
                  "temp", "humidity", "drying_target", "drying_remaining"):
            val = getattr(nb, f)
            if val is not None:
                setattr(ob, f, val)
        if nb.drying_active is not None:   # keep last known state if this report omitted drying_status
            ob.drying_active = nb.drying_active
        for idx, slot in nb.slots.items():
            ob.slots[idx] = slot
    return list(by_id.values())


@dataclass
class PrinterState:
    model: str | None = None
    firmware: str | None = None
    ip: str | None = None
    raw_state: str | None = None          # "free" | "busy"
    status: str | None = None             # derived display status
    nozzle_temp: float | None = None
    nozzle_target: float | None = None
    bed_temp: float | None = None
    bed_target: float | None = None
    chamber_temp: float | None = None
    chamber_target: float | None = None
    fan_speed_pct: int | None = None
    aux_fan_speed_pct: int | None = None
    box_fan_level: int | None = None
    print_speed_mode: int | None = None
    progress: int | None = None
    current_layer: int | None = None
    total_layers: int | None = None
    remain_time: int | None = None
    print_time: int | None = None
    filament_used: int | None = None
    filename: str | None = None
    pause_code: int | None = None
    camera_url: str | None = None
    printing: bool = False
    paused: bool = False


@dataclass(frozen=True)
class JobReason:
    """Why the printer paused or stopped the job, from the `print` report that said so."""
    code: int
    reason: str           # English for a catalogued code, else the printer's own msg
    phase: str            # the report's state: pausing / paused / stopping / stoped
    by_user: bool         # paused or stopped from the slicer, app or screen

    @property
    def paused(self) -> bool:
        return self.phase in PAUSED_PHASES


def parse_reason(report: dict) -> JobReason | None:
    """The reason a `print` report gives for a pause or stop, or None if it gives none.

    Reads the whole report, not `data`: the reason is in the envelope (`code`, `msg`,
    `state`). Only a pause or stop phase counts. Everything else on the `print` topic, a
    progress push or a command ack, carries code 200 or a phase that is no reason.
    """
    code, phase = report.get("code"), report.get("state")
    if (phase not in PAUSED_PHASES | STOPPED_PHASES or not isinstance(code, int)
            or isinstance(code, bool) or code == 200):
        return None
    msg = report.get("msg")
    reason = REASON_TEXT.get(code) or (msg if isinstance(msg, str) and msg else f"code {code}")
    return JobReason(code=code, reason=reason, phase=phase, by_user=code in USER_REASONS)


def parse_info(data: dict) -> PrinterState:
    """Parse an `info` report `.data` object into PrinterState."""
    temp = data.get("temp") or {}
    proj = data.get("project") or data.get("last_project") or {}
    raw_state = data.get("state")
    proj_state = proj.get("state")
    pause_code = proj.get("pause")
    status = proj_state if raw_state != STATE_FREE and proj_state else (
        "idle" if raw_state == STATE_FREE else raw_state)
    if status == JOB_UPDATED:
        # The job took a settings change, and is named so until the next phase report: up to
        # half a minute on an S1 Max (issue #29). It goes on as it was, which `pause` tells.
        # Left over from the last job, it says nothing about now.
        proj_state = PAUSE_STATE.get(pause_code, "printing") if data.get("project") else None
        status = proj_state or raw_state
    if status == "stoped":  # the firmware's spelling; the Status sensor shows it spelled right
        status = "stopped"
    return PrinterState(
        model=data.get("model"),
        firmware=data.get("version"),
        ip=data.get("ip"),
        raw_state=raw_state,
        status=status,
        nozzle_temp=temp.get("curr_nozzle_temp"),
        nozzle_target=temp.get("target_nozzle_temp"),
        bed_temp=temp.get("curr_hotbed_temp"),
        bed_target=temp.get("target_hotbed_temp"),
        chamber_temp=temp.get("curr_chamber_temp"),
        chamber_target=temp.get("target_chamber_temp"),
        fan_speed_pct=data.get("fan_speed_pct"),
        aux_fan_speed_pct=data.get("aux_fan_speed_pct"),
        box_fan_level=data.get("box_fan_level"),
        print_speed_mode=data.get("print_speed_mode"),
        progress=proj.get("progress"),
        current_layer=proj.get("curr_layer"),
        total_layers=proj.get("total_layers"),
        remain_time=proj.get("remain_time"),
        print_time=proj.get("print_time"),
        filament_used=proj.get("supplies_usage"),
        filename=proj.get("filename"),
        pause_code=pause_code,
        camera_url=(data.get("urls") or {}).get("rtspUrl"),
        printing=raw_state != STATE_FREE and proj_state == "printing",
        # A free printer has no job: a job paused and then cancelled stays as its project,
        # still marked paused (S1 Max, #24), and must not read as paused now.
        paused=raw_state != STATE_FREE and pause_code == PAUSE_PAUSED,
    )


# Maps a `tempature`/`fan` report onto the PrinterState fields it mirrors. Both reports
# carry the same keys as info's `temp` / fan sub-objects, with a `taskid` alongside.
_TEMP_FIELDS = {
    "nozzle_temp": "curr_nozzle_temp",
    "nozzle_target": "target_nozzle_temp",
    "bed_temp": "curr_hotbed_temp",
    "bed_target": "target_hotbed_temp",
    "chamber_temp": "curr_chamber_temp",
    "chamber_target": "target_chamber_temp",
}
_FAN_FIELDS = {
    "fan_speed_pct": "fan_speed_pct",
    "aux_fan_speed_pct": "aux_fan_speed_pct",
    "box_fan_level": "box_fan_level",
}


def _fold(state: PrinterState, data: dict, fields: dict[str, str]) -> None:
    """Copy the fields this report carries onto state; never blank one it omits.

    A Kobra 3 has no chamber and omits those keys entirely, so an absent key means
    "not reported", not "zero" — but a reported 0 (target off) is a real value and
    must land, which is why this tests against None rather than falsiness.
    """
    for attr, key in fields.items():
        value = data.get(key)
        if value is not None:
            setattr(state, attr, value)


def apply_temperature(state: PrinterState, data: dict) -> None:
    """Fold a `tempature` report into the state we already hold.

    The printer pushes `tempature` within a second of a reading changing, while
    `info` — which carries the same numbers — can go minutes between arrivals when
    no other client is talking to the printer. Discarding `tempature` therefore left
    every temperature entity moving only as fast as `info` did (issue #9): closing
    the Slicer made readings lag by minutes, and reopening it made them jump.

    Only the temperature fields are touched. `info` stays the sole source of job and
    identity state, so a temperature push can never blank a print in progress.
    """
    _fold(state, data, _TEMP_FIELDS)


def apply_fan(state: PrinterState, data: dict) -> None:
    """Fold a `fan` report into the state we already hold — same shape, same reason."""
    _fold(state, data, _FAN_FIELDS)


# A `print` report mirrors info's `project` sub-object. Same keys, un-nested.
_PROGRESS_FIELDS = {
    "progress": "progress",
    "current_layer": "curr_layer",
    "total_layers": "total_layers",
    "remain_time": "remain_time",
    "print_time": "print_time",
    "filament_used": "supplies_usage",
    "filename": "filename",
}


def apply_settings(state: PrinterState, data: dict) -> None:
    """Fold the speed mode out of the answer to a settings change into `state`, in place.

    The answer to a `print`/`update` command names the mode the printer is in now, whatever
    was changed, about a quarter of a second later. `info` says so only at the next poll.
    """
    settings = data.get("settings")
    mode = settings.get("print_speed_mode") if isinstance(settings, dict) else None
    if type(mode) is int and 1 <= mode <= 3:
        state.print_speed_mode = mode


def apply_progress(state: PrinterState, data: dict) -> bool:
    """Fold a `print` progress report into the state we already hold.

    `print` is pushed on every change during a job, while the same numbers reach us via
    `info` only as fast as `info` arrives — the identical staleness that froze
    temperatures in issue #9, applied to progress, layer and remaining time.

    Three different payloads share the `print` topic: a command ack (`taskid` alone), a
    settings snapshot (`settings` + current temps), and this progress shape. Only the
    progress one carries `progress`, so that key is the discriminator; the others are
    left to the ack logging in mqtt.py. Returns whether this was a progress report.

    Lifecycle (printing/paused/status) is deliberately NOT folded: no pushed report
    carries it, so `info` remains its only source.
    """
    if "progress" not in data:
        return False
    _fold(state, data, _PROGRESS_FIELDS)
    return True


def display_filename(name: str | None) -> str | None:
    """The job name as a user should read it.

    A print started from the printer's own screen arrives as ".3mf_temp/<name>.gcode";
    the same job sent from the Slicer is just "<name>.gcode" (issue #12). The prefix is
    the printer's staging directory, not part of what the user named the file. Only the
    DISPLAY is tidied — the raw value is what a fileDetails request has to quote back.
    """
    return name.rsplit("/", 1)[-1] if name else name


@dataclass
class LightState:
    on: bool = False
    brightness: int = 0


def parse_light(data: dict, light_type: int = LIGHT_TYPE_CHAMBER) -> LightState | None:
    """Parse a `light` report `.data` object; None if it does not say how that light is.

    `light_type` picks the lamp: the chamber light (2) by default, or the Kobra 4's camera
    light (3, issue #17). Two shapes carry the state. A query is answered with a `lights`
    list, from which the entry of that type is read; the Kobra 4 lists both lamps, so the
    first entry is not necessarily the one asked for, and an entry with no type is not
    taken for any lamp. A control command is answered with
    the bare light object, holding the state the light took. Report topics are shared between
    clients, so that answer also arrives for commands the Slicer or the phone app sent. Only
    the list used to be understood, so every control answer parsed as the default and a light
    just switched on read as off until the next poll (issue #14).

    Anything else is unknown, which is not the same as off: the rule parse_extfilbox applies
    to a partial answer. A bare object counts only when it names the chamber light, since
    nothing else in it says which lamp it describes. In either shape a light with no
    `status`, or a null one, has not said how it is, and neither has a list with no light
    in it. Both used to read as off.
    """
    if not isinstance(data, dict):
        return None
    lights = data.get("lights")
    if isinstance(lights, list):
        light = next((x for x in lights if isinstance(x, dict) and x.get("type") == light_type),
                     None)
    elif data.get("type") == light_type:
        light = data
    else:
        return None
    # No `status`, no reading: defaulting it would turn an unknown back into "off".
    if not isinstance(light, dict) or light.get("status") is None:
        return None
    return LightState(on=light["status"] == 1, brightness=light.get("brightness") or 0)


@dataclass
class ExternalSpool:
    """The bare spool holder, used when no ACE unit is attached (issue #12).

    The printer reports this on its own `extfilbox` topic and stops sending it entirely
    once an ACE is connected, so absence — not a field inside it — is what says "not in use".
    """
    material: str | None = None       # "" -> None
    color_hex: str | None = None
    loaded: bool | None = None        # None = the printer did not say
    status_type: int | None = None
    current_status: int | None = None


# The printer's "I am not telling you" value, same convention as the ACE feed_status.
_UNKNOWN = -1


def parse_extfilbox(data: dict) -> ExternalSpool:
    """Parse an `extfilbox` report `.data` object.

    A pushed report is complete. The answer to a query is PARTIAL: the same spool that
    pushes loaded=1/status_type=3/current_status=10 answers a query with loaded=0 and
    -1 in both status fields (issue #12). Reading that 0 as "no filament" would blank a
    loaded spool every time Home Assistant restarted, so when the statuses say unknown,
    `loaded` is unknown too.
    """
    status_type = data.get("status_type")
    current_status = data.get("current_status")
    partial = status_type == _UNKNOWN and current_status == _UNKNOWN
    return ExternalSpool(
        material=_opt(data.get("type")),
        color_hex=_rgb_hex(data.get("color")),
        loaded=None if partial else bool(data.get("loaded")),
        status_type=None if status_type == _UNKNOWN else status_type,
        current_status=None if current_status == _UNKNOWN else current_status,
    )


def merge_external_spool(prev: ExternalSpool | None, new: ExternalSpool) -> ExternalSpool:
    """Fold a new reading in without letting an unknown overwrite something known.

    Same rule as merge_boxes: a field the printer declined to report must not erase the
    answer it gave us earlier.
    """
    if prev is None:
        return new
    for field_name in ("material", "color_hex", "loaded", "status_type", "current_status"):
        value = getattr(new, field_name)
        if value is not None:
            setattr(prev, field_name, value)
    return prev


# Ceiling on a single decoded render. The payload comes from a device we do not control,
# and these are held in memory for the life of a job; a 512x512 PNG is a small fraction
# of this, so anything larger is a malfunction rather than a detailed picture.
MAX_IMAGE_BYTES = 2 * 1024 * 1024


@dataclass
class ObjectImages:
    """The printer's own renders of the job it is running (issue #13)."""
    filename: str | None = None       # which job these belong to
    thumbnail: bytes | None = None    # slicer preview
    top_view: bytes | None = None     # 512x512 plate render
    paint_infos: list = field(default_factory=list)
    skip_parts: list = field(default_factory=list)


def _decode_image(value, label: str) -> bytes | None:
    """base64 -> bytes, or None if it is absent, malformed or absurd."""
    if not isinstance(value, str) or not value:
        return None
    try:
        raw = base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError):
        _LOGGER.debug("file report: %s is not valid base64", label)
        return None
    if len(raw) > MAX_IMAGE_BYTES:
        _LOGGER.warning("file report: ignoring %s, %s bytes exceeds the %s byte limit",
                        label, len(raw), MAX_IMAGE_BYTES)
        return None
    return raw


def parse_file_details(data: dict) -> ObjectImages | None:
    """Parse a `file` report carrying fileDetails; None if it is a different `file` report.

    The `file` topic also carries listLocal, deleteLocal, listUdisk and
    cloudRecommendList. Those have no renders in them, so the presence of `file_details`
    is the discriminator — the same shape test `apply_progress` uses to tell the three
    `print` payloads apart, and the only one available here because the report `action`
    is not passed through to the coordinator.

    `svg_image` is deliberately not read: it does not render, and serving SVG from an
    image entity buys a third view of something two working PNGs already cover.
    """
    details = data.get("file_details")
    if not isinstance(details, dict):
        return None
    return ObjectImages(
        filename=data.get("filename"),
        thumbnail=_decode_image(details.get("thumbnail"), "thumbnail"),
        top_view=_decode_image(details.get("png_image"), "png_image"),
        paint_infos=details.get("paint_infos") or [],
        skip_parts=details.get("objects_skip_parts") or [],
    )
