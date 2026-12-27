"""Diagnostics — a redacted snapshot of the entry + coordinator state for bug reports."""
from __future__ import annotations

from dataclasses import asdict
from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from .anycubic_local.const import SENSITIVE_KEYS, redacted
from .clearing import MOTOR_WINDOW
from .const import (
    CAMERA_SOURCE_PRINTER,
    CONF_CAMERA_SOURCE,
    CONF_DOOR_SENSOR,
    DOOR_SENSOR_OPTION_ENABLED,
    PRINT_MODELS,
)
from .coordinator import AnycubicCoordinator

# Shared with the inbound-report debug log, so a key only has to be classified once.
TO_REDACT = SENSITIVE_KEYS


def _print_from_ha(hass: HomeAssistant, entry: ConfigEntry,
                   coordinator: AnycubicCoordinator) -> dict[str, Any]:
    """Printing from Home Assistant, as far as a bug report needs it. No file names, and
    not which sensor watches the door: an entity id is named by the user.

    While the door option is not offered (DOOR_SENSOR_OPTION_ENABLED), a sensor left in the
    options from before is not read: the two door fields say none is configured."""
    door = entry.options.get(CONF_DOOR_SENSOR) if DOOR_SENSOR_OPTION_ENABLED else None
    state = hass.states.get(door) if door else None
    age = None if state is None else (dt_util.utcnow() - state.last_reported).total_seconds()
    return {
        "enabled": coordinator.hs.model_id in PRINT_MODELS,
        "bed_needs_clearing": coordinator.bed_needs_clearing,
        "last_guard_outcome": coordinator.last_guard_outcome,
        "has_last_file": coordinator.last_file is not None,
        "door_sensor_configured": bool(door),
        "door_reading_age_s": None if age is None else round(age, 1),
        "clearing": {
            "state": coordinator.clearing.state,
            "reason": coordinator.clearing.reason,
            "armed": coordinator.print_state.armed is not None,
            "press_possible": coordinator.clearing.press_possible,
            "motor_window_s": MOTOR_WINDOW,
        },
    }


async def async_get_config_entry_diagnostics(hass: HomeAssistant, entry: ConfigEntry) -> dict[str, Any]:
    coordinator: AnycubicCoordinator = entry.runtime_data
    data = coordinator.data
    # The whole dict goes through the SAME redactor as the debug log, not through a key list
    # alone. features, peripherie and raw_multicolorbox are passed on verbatim so that a key
    # this integration does not know can be triaged from the attachment, and a key nobody
    # has seen is exactly the one a key list cannot cover: a new firmware putting a URL or
    # an id under one would have gone straight out. That same function is what keeps
    # camera_url's scheme, port and path (how an unvalidated model's camera gets debugged —
    # issue #6) while masking its host. Home Assistant's own key redaction stays on top.
    #
    # The running job's name is scrubbed by value too, out of those same verbatim blocks.
    # The redactor finds it for itself, under `printer` below.
    return async_redact_data(redacted(
        {
            "entry_data": dict(entry.data),
            "model_id": coordinator.hs.model_id,
            "host": coordinator.host,
            # Which camera the entry is set to show — the choice, not an address.
            "camera_source": entry.options.get(CONF_CAMERA_SOURCE, CAMERA_SOURCE_PRINTER),
            "update_success": coordinator.last_update_success,
            # Capability snapshot for adding a new printer model — everything the maintainer needs to
            # support it, and nothing sensitive (model IDs, the printer's own feature/peripheral
            # inventory, whether a chamber sensor / ACE box is present). See docs/GUIDE.md "My printer isn't
            # listed". Attach the whole diagnostics file to a "Request support for my printer" issue.
            "capabilities": {
                "model_id": coordinator.hs.model_id,
                "model_name": coordinator.hs.model_name,
                "device_type": coordinator.hs.device_type,
                "firmware": data.printer.firmware,
                "has_chamber_temp": data.printer.chamber_temp is not None,
                "ace_attached": bool(data.ace),
                "features": coordinator.raw_features,
                "peripherie": coordinator.peripherie,
                "report_types_seen": sorted(coordinator.seen_report_types),
            },
            "printer": asdict(data.printer),
            "ace": [asdict(box) for box in data.ace],
            # Verbatim last multiColorBox payload — carries wire keys the parser may not
            # know about (e.g. model-specific slot fields), for protocol triage from a
            # diagnostics attachment alone.
            "raw_multicolorbox": coordinator.raw_multicolorbox,
            "light": asdict(data.light),
            "drying_setpoints": {
                str(box_id): {"temp_c": coordinator.drying_temp(box_id),
                              "hours": coordinator.drying_hours(box_id)}
                for box_id in sorted({0, *(box.id for box in data.ace)})
            },
            "print_from_ha": _print_from_ha(hass, entry, coordinator),
        },
        coordinator.redaction_identifiers,
    ), TO_REDACT)
