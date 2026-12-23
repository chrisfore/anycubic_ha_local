"""Config flow: collect the printer IP, validate via the LAN handshake."""
from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.const import CONF_HOST
from homeassistant.core import callback
from homeassistant.helpers.selector import (
    EntitySelector,
    EntitySelectorConfig,
    SelectSelector,
    SelectSelectorConfig,
)

try:
    # Home Assistant 2025.8 and newer reload the entry themselves after the options
    # change, and refuse an entry that has an update listener as well (issue #21).
    from homeassistant.config_entries import OptionsFlowWithReload as _OptionsFlowBase
except ImportError:
    _OptionsFlowBase = OptionsFlow

from .anycubic_local.exceptions import HandshakeError
from .anycubic_local.handshake import HandshakeResult, do_handshake
from .const import (
    CAMERA_SOURCE_PRINTER,
    CAMERA_SOURCE_PRINTER_MJPEG,
    CAMERA_SOURCE_RINKHALS,
    CONF_CAMERA_SOURCE,
    CONF_DOOR_SENSOR,
    CONF_SLICER_API,
    DOMAIN,
    DOOR_SENSOR_OPTION_ENABLED,
    ENCLOSED_MODELS,
    MODEL_NAMES,
    SLICER_API_DEFAULT,
)
from .setup_failure import (
    ERROR_CANNOT_CONNECT,
    ERROR_INVALID_HOST,
    ERROR_UNSUPPORTED_PRINTER,
    describe_failure,
)

_LOGGER = logging.getLogger(__name__)

# Characters that are never part of a bare address and that would change what the handshake
# URL means: the address is interpolated into "http://{host}:18910/info" exactly as typed.
# The brackets and the percent sign are the same kind: brackets mark an IP literal to a URL
# parser, and "%" starts an escape or an IPv6 zone id. Neither is in an IPv4 address or a
# hostname, which are the two things this field takes.
_NOT_IN_AN_ADDRESS = frozenset("/:@?#[]%")

# Does the options flow reload the entry itself? If not, async_setup_entry does it with
# an update listener.
OPTIONS_FLOW_RELOADS = _OptionsFlowBase is not OptionsFlow


def _clean_host(typed: str) -> str | None:
    """The address as typed, trimmed; None if it cannot be a bare IP address or hostname.

    "a.b/c", "user@a.b", "a.b:81", "a.b?x" and "[a.b]" would each send the handshake somewhere,
    or ask it for something, other than the address the user believes they entered. Those are
    refused before any request is made and before anything is stored. Whitespace round the
    outside is only ever a paste artefact, so it is trimmed rather than refused; anywhere
    else, like any other unprintable character, it cannot be part of an address.
    """
    host = typed.strip()
    if not host or any(c in _NOT_IN_AN_ADDRESS or not c.isprintable() or c.isspace()
                       for c in host):
        return None
    return host


class AnycubicConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        """Having this is what makes Home Assistant offer "Configure" on the entry."""
        return AnycubicOptionsFlow()

    async def _async_handshake(self, host: str) -> HandshakeResult | str:
        """Ask the printer at `host` who it is: its answer, or the form error for why not.

        Every failure is logged here, once, as a warning: the form can only say which kind
        of failure it was, and the line is what a bug report needs. A warning, because that
        is the level Home Assistant's log shows with nothing switched on, and it is one line
        for one press of Submit. The line names neither the address nor anything else that
        identifies the printer (see describe_failure), and has no traceback.
        """
        # These two are everything a device can do to fail the handshake: do_handshake turns
        # an answer that is not a printer's into a HandshakeError itself. Nothing wider is
        # caught here, so a mistake in this integration is not shown as a network problem.
        try:
            return await self.hass.async_add_executor_job(do_handshake, host)
        except (HandshakeError, OSError) as err:
            key, line = describe_failure(err)
            _LOGGER.warning("%s", line)
            return key

    async def _async_identify(self, typed: str) -> tuple[str, HandshakeResult] | str:
        """Check an address and ask the printer there who it is; the form error if it cannot
        be used.

        One path for every step that takes an address, so adding a printer and moving one
        run the same checks and the same handshake. A printer that gives no serial counts
        as unusable here: with nothing to tell it apart by, it can neither become an entry
        nor be matched to one, and every caller relies on the serial being real.
        """
        host = _clean_host(typed)
        if host is None:
            return ERROR_INVALID_HOST
        hs = await self._async_handshake(host)
        if isinstance(hs, str):
            return hs
        if not hs.serial:
            _LOGGER.warning("Printer setup failed at step serial: the printer gave no serial number")
            return ERROR_UNSUPPORTED_PRINTER
        return host, hs

    async def async_step_user(self, user_input=None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            found = await self._async_identify(user_input[CONF_HOST])
            if isinstance(found, str):
                errors["base"] = found
            else:
                host, hs = found
                await self.async_set_unique_id(hs.serial)
                # Adding a printer that is already here, at a different address, is what
                # people try when the printer has moved: so move the entry, rather than
                # answer "already configured" and leave it pointing at the dead address.
                # Safe only because _async_identify never returns an empty serial, which
                # would otherwise match any entry that has no unique id of its own.
                #
                # And say that it moved. "Already configured" is only the whole truth when
                # the address is the one the entry has; then the helper finds nothing to
                # write and does not reload. Which of the two it is, is worked out here: the
                # helper takes the reason to give (`error`, there since before 2024.9) but
                # does not say whether it changed anything.
                known = self.hass.config_entries.async_entry_for_domain_unique_id(
                    self.handler, hs.serial)
                moved = known is not None and known.data.get(CONF_HOST) != host
                self._abort_if_unique_id_configured(
                    updates={CONF_HOST: host},
                    error="reconfigure_successful" if moved else "already_configured")
                title = MODEL_NAMES.get(hs.model_id, "Anycubic printer")
                return self.async_create_entry(title=title, data={CONF_HOST: host})
        return self.async_show_form(
            step_id="user", data_schema=vol.Schema({vol.Required(CONF_HOST): str}), errors=errors)

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        """Triggered when LAN Mode was turned off on the printer (handshake hit cloud mode)."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(self, user_input=None) -> ConfigFlowResult:
        # async_get_entry by context entry_id (not _get_reauth_entry, which only exists since
        # HA 2024.11) keeps the reauth flow working down to our declared 2024.9 minimum.
        entry = self.hass.config_entries.async_get_entry(self.context["entry_id"])
        errors: dict[str, str] = {}
        if user_input is not None:
            hs = await self._async_handshake(entry.data[CONF_HOST])
            if isinstance(hs, str):
                errors["base"] = hs
            else:
                return self.async_update_reload_and_abort(entry, data=entry.data)
        return self.async_show_form(
            step_id="reauth_confirm", errors=errors,
            description_placeholders={"host": entry.data[CONF_HOST]})

    async def async_step_reconfigure(
            self, entry_data: Mapping[str, Any] | None = None) -> ConfigFlowResult:
        """Change the printer's address without deleting the entry.

        A printer given a new address by DHCP left its entry in setup-retry for good: reauth
        only re-checks the address it already has. Having this step is also what makes Home
        Assistant offer "Reconfigure" on the entry.

        It only hands over to the form. The frontend starts this flow with no data, but
        Home Assistant 2024.9 and 2024.10 could also start it with a copy of the entry's
        data, and that must not be taken for something the user typed.
        """
        return await self.async_step_reconfigure_confirm()

    async def async_step_reconfigure_confirm(self, user_input=None) -> ConfigFlowResult:
        # Everything here is spelled the 2024.9 way, like reauth above: _get_reconfigure_entry,
        # _abort_if_unique_id_mismatch, data_updates= and the automatic abort reason all
        # arrived in HA 2024.11.
        entry = self.hass.config_entries.async_get_entry(self.context["entry_id"])
        errors: dict[str, str] = {}
        if user_input is not None:
            found = await self._async_identify(user_input[CONF_HOST])
            # The entry's unique id is the only thing that says which printer this is. The
            # entry is normally NOT loaded when someone needs this step, so there is no
            # coordinator to ask. With no unique id nothing can be confirmed, so nothing
            # is accepted.
            if isinstance(found, str):
                errors["base"] = found
            elif not entry.unique_id:
                errors["base"] = ERROR_CANNOT_CONNECT
            elif found[1].serial != entry.unique_id:
                # Deliberately not _abort_if_unique_id_configured(updates=...): if the printer
                # that answered is configured as well, that helper would re-point ITS entry
                # at the address typed here.
                errors["base"] = "wrong_printer"
            else:
                return self.async_update_reload_and_abort(
                    entry, data={**entry.data, CONF_HOST: found[0]},
                    reason="reconfigure_successful")
        # Pre-filled with the current address, or with what was just typed so a typo can be
        # corrected rather than retyped.
        shown = entry.data[CONF_HOST] if user_input is None else user_input[CONF_HOST]
        return self.async_show_form(
            step_id="reconfigure_confirm",
            data_schema=vol.Schema({vol.Required(CONF_HOST, default=shown): str}), errors=errors)


class AnycubicOptionsFlow(_OptionsFlowBase):
    """The entry's "Configure" dialog: which camera the camera entity shows, whether a
    slicer may send files through Home Assistant ("Allow slicer uploads"), and, once
    DOOR_SENSOR_OPTION_ENABLED is on, which sensor watches an enclosed printer's door.

    Spelled so that it runs on every Home Assistant since 2024.9, like the steps above.
    The entry is looked up by `self.handler`, which for an options flow has always been
    the entry's id: handing the entry to the flow is how 2024.9 did it and is refused by
    current versions, and the `config_entry` property that replaced it arrived in 2024.11.
    The reload that makes a new choice take effect is OptionsFlowWithReload's where Home
    Assistant has it (2025.8 on), and the entry's update listener before that (see
    async_setup_entry).
    """

    async def async_step_init(self, user_input=None) -> ConfigFlowResult:
        entry = self.hass.config_entries.async_get_entry(self.handler)
        # Not offered until push-off reads it (see DOOR_SENSOR_OPTION_ENABLED).
        door_field = DOOR_SENSOR_OPTION_ENABLED and _has_a_door(entry)
        if user_input is not None:
            options = dict(user_input)
            # A door sensor chosen while the field was offered is kept when it is not, so
            # changing the camera on an entry that is not loaded does not lose it.
            if not door_field and CONF_DOOR_SENSOR in entry.options:
                options[CONF_DOOR_SENSOR] = entry.options[CONF_DOOR_SENSOR]
            # An entry from before the option, saved with it still off, is left as it
            # was: storing the default would count as a change and reload the entry.
            if CONF_SLICER_API not in entry.options and not options.get(CONF_SLICER_API):
                options.pop(CONF_SLICER_API, None)
            return self.async_create_entry(title="", data=options)
        current = entry.options.get(CONF_CAMERA_SOURCE, CAMERA_SOURCE_PRINTER)
        # A choice of three, named in strings.json. Nothing is typed here: the feed's
        # address is built from the printer's own (see rinkhals_camera.py).
        fields = {
            vol.Required(CONF_CAMERA_SOURCE, default=current): SelectSelector(
                SelectSelectorConfig(
                    options=[CAMERA_SOURCE_PRINTER, CAMERA_SOURCE_PRINTER_MJPEG,
                             CAMERA_SOURCE_RINKHALS],
                    translation_key=CONF_CAMERA_SOURCE)),
            # The OctoPrint-compatible API for this printer (octoprint.py): off unless
            # turned on, so a printer never used with a slicer exposes nothing new.
            vol.Required(CONF_SLICER_API, default=entry.options.get(
                CONF_SLICER_API, SLICER_API_DEFAULT) is True): bool,
        }
        if door_field:
            # The door sensor push-off will read (a later phase). Any binary sensor that
            # says door or opening; offered as a suggestion, so it can also be cleared.
            fields[vol.Optional(CONF_DOOR_SENSOR, description={
                "suggested_value": entry.options.get(CONF_DOOR_SENSOR)})] = EntitySelector(
                    EntitySelectorConfig(domain="binary_sensor",
                                         device_class=["door", "opening"]))
        return self.async_show_form(step_id="init", data_schema=vol.Schema(fields))


def _has_a_door(entry: ConfigEntry) -> bool:
    """Is the entry's printer an enclosed one? Known only while the entry is loaded."""
    coordinator = getattr(entry, "runtime_data", None)
    hs = getattr(coordinator, "hs", None)
    return getattr(hs, "model_id", None) in ENCLOSED_MODELS
