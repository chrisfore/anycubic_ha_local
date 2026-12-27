"""ACE 2 switches: drying on/off and auto-feed."""
from __future__ import annotations

from enum import IntFlag
from typing import Any

import voluptuous as vol
from homeassistant.components.switch import SwitchDeviceClass, SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback, async_get_current_platform

from .const import box_has_dryer
from .coordinator import (
    COMMAND_NOT_SENT,
    DRYER_LONGEST,
    DRYER_TEMPS,
    AnycubicCoordinator,
    DryerRunsError,
)
from .entity import AnycubicAceEntity, async_setup_ace_entities


class AceSwitchFeature(IntFlag):
    """What the actions below need: a switch that is a dryer's."""

    DRYER = 1


def _whole(value: Any) -> int:
    """A whole number, as the dryer takes them."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value % 1 != 0:
        raise vol.Invalid("expected a whole number")
    return int(value)


def _in_fives(value: int) -> int:
    if value % 5:
        raise vol.Invalid("expected a step of 5")
    return value


_MINUTES = {vol.Required("minutes"): vol.All(_whole, vol.Range(min=1, max=DRYER_LONGEST))}
_START = {vol.Required("temperature"): vol.All(
    _whole, vol.Range(min=DRYER_TEMPS[0], max=DRYER_TEMPS[1]), _in_fives), **_MINUTES}


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, add: AddEntitiesCallback) -> None:
    coord: AnycubicCoordinator = entry.runtime_data
    async_setup_ace_entities(
        entry, coord, add,
        lambda box_id: ([AnycubicAceDryingSwitch(coord, box_id)] if box_has_dryer(box_id) else [])
        + [AnycubicAceAutoFeedSwitch(coord, box_id)])
    platform = async_get_current_platform()
    # Only for a dryer: aimed at a whole ACE, its auto-feed switch is passed over.
    platform.async_register_entity_service(
        "start_drying", _START, "async_start_drying", [AceSwitchFeature.DRYER])
    platform.async_register_entity_service(
        "add_drying_time", _MINUTES, "async_add_drying_time", [AceSwitchFeature.DRYER])


class AnycubicAceDryingSwitch(AnycubicAceEntity, SwitchEntity):
    """Turn the box dryer on/off using the drying temperature/time setpoints."""

    _attr_translation_key = "ace_drying"
    _attr_device_class = SwitchDeviceClass.SWITCH
    _attr_icon = "mdi:weather-sunny"
    _attr_supported_features = AceSwitchFeature.DRYER

    def __init__(self, coordinator: AnycubicCoordinator, box_id: int = 0) -> None:
        super().__init__(coordinator, "drying", box_id)

    @property
    def is_on(self) -> bool:
        return bool(self._box and self._box.drying_active)

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Nothing is sent to a dryer that runs already: a start would turn it off. Whether it
        does is asked in its turn, as a stop may be on its way."""
        try:
            sent = await self.coordinator.async_start_dryer(
                self._box_id, self.coordinator.drying_temp(self._box_id),
                self.coordinator.drying_hours(self._box_id) * 60)
        except DryerRunsError:
            return
        if not sent:
            raise HomeAssistantError(COMMAND_NOT_SENT)
        self._set_optimistic(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        if not await self.coordinator.async_stop_dryer(self._box_id):
            raise HomeAssistantError(COMMAND_NOT_SENT)
        self._set_optimistic(False)

    async def async_start_drying(self, temperature: int, minutes: int) -> None:
        """The anycubic.start_drying action. Unlike the switch, it refuses for a dryer that
        runs already: the run would not be the one asked for."""
        if not await self.coordinator.async_start_dryer(self._box_id, temperature, minutes):
            raise HomeAssistantError(COMMAND_NOT_SENT)
        self.coordinator.keep_drying_setpoints(self._box_id, temperature, minutes)
        self._set_optimistic(True)

    async def async_add_drying_time(self, minutes: int) -> None:
        """The anycubic.add_drying_time action."""
        await self.coordinator.async_add_drying_time(self._box_id, minutes)

    def _set_optimistic(self, on: bool) -> None:
        """drying_status is activity-gated and only echoed on the next poll; reflect the
        change now so the switch holds, then let polls reconcile to real state."""
        if self._box is not None:
            self._box.drying_active = on
            self.coordinator.async_notify_write()


class AnycubicAceAutoFeedSwitch(AnycubicAceEntity, SwitchEntity):
    """Automatic filament feed for the loaded slot."""

    _attr_translation_key = "ace_auto_feed"
    _attr_device_class = SwitchDeviceClass.SWITCH
    _attr_icon = "mdi:autorenew"

    def __init__(self, coordinator: AnycubicCoordinator, box_id: int = 0) -> None:
        super().__init__(coordinator, "auto_feed", box_id)

    @property
    def is_on(self) -> bool:
        return bool(self._box and self._box.auto_feed)

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self.coordinator.async_send_command("auto_feed", on=True, box_id=self._box_id)
        self._set_optimistic(1)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.coordinator.async_send_command("auto_feed", on=False, box_id=self._box_id)
        self._set_optimistic(0)

    def _set_optimistic(self, value: int) -> None:
        if self._box is not None:
            self._box.auto_feed = value
            self.coordinator.async_notify_write()
