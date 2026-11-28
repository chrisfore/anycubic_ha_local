"""Printer setpoints (nozzle/bed target, fans) + ACE drying temperature/time setpoints."""
from __future__ import annotations

import math

from homeassistant.components.number import NumberDeviceClass, NumberEntity, RestoreNumber
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import UnitOfTemperature, UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import ENCLOSED_MODELS, box_has_dryer
from .coordinator import AnycubicCoordinator
from .definitions import PRINTER_NUMBERS, AnycubicNumberEntityDescription
from .entity import AnycubicAceEntity, AnycubicEntity, async_setup_ace_entities


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, add: AddEntitiesCallback) -> None:
    coord: AnycubicCoordinator = entry.runtime_data
    enclosed = coord.hs.model_id in ENCLOSED_MODELS
    add([AnycubicNumber(coord, d) for d in PRINTER_NUMBERS if enclosed or not d.enclosed_only])
    async_setup_ace_entities(
        entry, coord, add,
        lambda box_id: [AnycubicDryingTempNumber(coord, box_id),
                        AnycubicDryingTimeNumber(coord, box_id)] if box_has_dryer(box_id) else [])


class AnycubicNumber(AnycubicEntity, NumberEntity):
    """A live printer setpoint — reads the reported target, writes it to the printer.

    The nozzle and bed targets work with or without a job: a running job takes a settings
    update, and an idle printer takes the slicer's preheat (see build "preheat"). The fans
    are *print-job* settings: the firmware applies them to the current task and silently
    discards them when there is none, so an idle write used to look like it worked and then
    revert on the next poll (issue #10). Those are refused when idle, with an explanation,
    rather than sent into a void. The value stays readable when idle — it is the printer's
    real reported target. min=0 turns a heater off.
    """

    entity_description: AnycubicNumberEntityDescription

    def __init__(self, coordinator: AnycubicCoordinator, description: AnycubicNumberEntityDescription) -> None:
        super().__init__(coordinator, description.key)
        self.entity_description = description

    @property
    def native_value(self) -> float | None:
        return getattr(self.coordinator.data.printer, self.entity_description.attr)

    async def async_set_native_value(self, value: float) -> None:
        command = self.entity_description.command
        heater = command in ("set_nozzle_temp", "set_bed_temp")
        if not heater and not self.coordinator.job_active:
            raise HomeAssistantError(
                "The printer only accepts setpoint changes while a print is running. "
                "It ignores them when idle, so this would have had no effect.")
        if heater:
            await self.coordinator.async_set_heater_target(command, int(value))
        else:
            await self.coordinator.async_send_command(command, value=int(value))
        # Reflect immediately; the printer echoes the new target within a second. Safe now
        # that the command is only sent when the firmware will actually act on it.
        setattr(self.coordinator.data.printer, self.entity_description.attr, int(value))
        self.coordinator.async_notify_write()


class _AnycubicDryingSetpoint(AnycubicAceEntity, RestoreNumber):
    """Drying setpoint shown on the ACE device but NOT gated on box presence: the box is
    activity-gated (idle reports nothing), and these must be set BEFORE drying is turned on.

    The setpoint is ours, not the printer's — it is told one only when drying is switched
    on — so nothing reports it back after a restart. It was held in the coordinator's
    memory alone, and a restart or reload put it back to the default, which the next
    "drying on" then used. The last value is restored when the entity is added, which for
    a further box is when a report first names it.
    """

    @property
    def available(self) -> bool:
        return self.coordinator.last_update_success

    def _store(self, value: int) -> None:
        """Keep `value` where the drying switch reads it."""
        raise NotImplementedError

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_number_data()
        value = last.native_value if last is not None else None
        # What was stored is read back from a file, so it is checked for being a number
        # before it is compared as one: a text or a list there has no order against the
        # range, and the comparison raising stopped the entity being added at all. (bool
        # is an int to Python, and not a setpoint; NaN is a float, and inside no range.)
        # Then against the range there is now, not the one it was stored under: the dryer
        # must never be sent a value this entity would itself refuse. Anything that fails
        # leaves the default in place.
        if (isinstance(value, bool) or not isinstance(value, (int, float))
                or not math.isfinite(value)
                or not self.native_min_value <= value <= self.native_max_value):
            return
        self._store(int(value))
        self.coordinator.async_notify_write()


class AnycubicDryingTempNumber(_AnycubicDryingSetpoint):
    """Drying target temperature the drying switch uses when turned on."""

    _attr_translation_key = "drying_temp"
    _attr_device_class = NumberDeviceClass.TEMPERATURE
    _attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS
    _attr_native_min_value = 35
    _attr_native_max_value = 65
    _attr_native_step = 5
    _attr_icon = "mdi:thermometer"

    def __init__(self, coordinator: AnycubicCoordinator, box_id: int = 0) -> None:
        super().__init__(coordinator, "drying_temp", box_id)

    @property
    def native_value(self) -> float:
        return self.coordinator.drying_temp(self._box_id)

    def _store(self, value: int) -> None:
        self.coordinator.set_drying_temp(self._box_id, value)

    async def async_set_native_value(self, value: float) -> None:
        self._store(int(value))
        self.coordinator.async_notify_write()


class AnycubicDryingTimeNumber(_AnycubicDryingSetpoint):
    """Drying duration (hours) the drying switch uses when turned on."""

    _attr_translation_key = "drying_duration"
    _attr_device_class = NumberDeviceClass.DURATION
    _attr_native_unit_of_measurement = UnitOfTime.HOURS
    _attr_native_min_value = 1
    _attr_native_max_value = 12
    _attr_native_step = 1
    _attr_icon = "mdi:timer-sand"

    def __init__(self, coordinator: AnycubicCoordinator, box_id: int = 0) -> None:
        super().__init__(coordinator, "drying_duration", box_id)

    @property
    def native_value(self) -> float:
        return self.coordinator.drying_hours(self._box_id)

    def _store(self, value: int) -> None:
        self.coordinator.set_drying_hours(self._box_id, value)

    async def async_set_native_value(self, value: float) -> None:
        self._store(int(value))
        self.coordinator.async_notify_write()
