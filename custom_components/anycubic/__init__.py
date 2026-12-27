"""Anycubic 3D Printer (local) integration setup."""
from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.device_registry import DeviceEntry
from homeassistant.helpers.typing import ConfigType

from .actions import async_setup_actions
from .anycubic_local.const import redacted_error
from .anycubic_local.exceptions import CloudModeError, HandshakeError
from .anycubic_local.handshake import do_handshake
from .card import async_setup_card
from .config_flow import OPTIONS_FLOW_RELOADS
from .const import DOMAIN, PLATFORMS, ace_suffix
from .coordinator import AnycubicCoordinator
from .octoprint import async_setup_octoprint
from .setup_failure import describe_failure
from .store import PrintStore

type AnycubicConfigEntry = ConfigEntry[AnycubicCoordinator]

# Set up from the UI only; nothing is read from configuration.yaml.
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register the actions, the OctoPrint-compatible API and the dashboard card, once for all
    printers."""
    async_setup_actions(hass)
    async_setup_octoprint(hass)
    async_setup_card(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: AnycubicConfigEntry) -> bool:
    # Home Assistant logs both of these messages at its normal level. They say which step
    # failed and why, in words built by describe_failure: never the exception's own text,
    # and nothing that names the address or the printer.
    try:
        hs = await hass.async_add_executor_job(do_handshake, entry.data[CONF_HOST])
    except CloudModeError as err:
        # LAN Mode was turned off on the printer — guide the user to re-enable it via reauth.
        raise ConfigEntryAuthFailed(describe_failure(err)[1]) from err
    except (HandshakeError, OSError) as err:
        raise ConfigEntryNotReady(describe_failure(err)[1]) from err
    coordinator = AnycubicCoordinator(hass, hs, host=entry.data[CONF_HOST])
    # Before the session starts, so the last file on record is there for the first report,
    # and the bed needs clearing from the start.
    await coordinator.async_load_print_state(PrintStore(hass, entry.entry_id))
    try:
        await coordinator.async_start()
    except OSError as err:
        # The handshake is HTTP and the session is MQTT, and a printer that has just been
        # switched on answers the first before its broker accepts the second — Home
        # Assistant and the printer starting together is enough. Every way the connect
        # fails then is an OSError (refused, timed out, a TLS handshake cut short, a name
        # that does not resolve), and all of them pass with waiting, so setup is retried.
        # Outside this, it was a setup error that stayed until a reload by hand. The
        # handshake has succeeded here, so the redactor is given everything it reported
        # as well as the entered address.
        raise ConfigEntryNotReady(
            "the printer's broker is not accepting connections yet: "
            + redacted_error(err, (*coordinator.redaction_identifiers, entry.data[CONF_HOST]))
        ) from err
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    # The options (the camera source) are read when the platforms are set up, so a change
    # takes effect by setting the entry up again. Home Assistant 2025.8 and newer do that
    # from the options flow, and an update listener alongside is deprecated there (issue
    # #21). Before that, a listener does it — for a change to the options only: it also
    # hears the address being changed, and that flow reloads the entry itself.
    if not OPTIONS_FLOW_RELOADS:
        loaded_with = dict(entry.options)

        async def _async_reload_on_new_options(hass: HomeAssistant, entry: ConfigEntry) -> None:
            if dict(entry.options) != loaded_with:
                await hass.config_entries.async_reload(entry.entry_id)

        entry.async_on_unload(entry.add_update_listener(_async_reload_on_new_options))
    return True


async def async_unload_entry(hass: HomeAssistant, entry: AnycubicConfigEntry) -> bool:
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        # Written now rather than after the usual short delay: an entry that is reloaded
        # reads it straight back.
        await entry.runtime_data.async_save_print_state()
    return unloaded


async def async_remove_entry(hass: HomeAssistant, entry: AnycubicConfigEntry) -> None:
    """A printer that is removed takes what was remembered about it along."""
    await PrintStore(hass, entry.entry_id).async_remove()


async def async_remove_config_entry_device(
    hass: HomeAssistant, entry: AnycubicConfigEntry, device: DeviceEntry
) -> bool:
    """Allow deleting a multi-material box the printer no longer reports.

    Boxes come and go (a second ACE unplugged, or the phantom box-0 device an older
    install left on printers with a built-in changer — issue #8). Without this hook Home
    Assistant offers no Delete button at all, so those devices are stuck forever. The
    printer itself and every currently reported box stay protected.
    """
    coordinator = entry.runtime_data
    serial = coordinator.hs.serial
    live = {(DOMAIN, serial)} | {
        (DOMAIN, f"{serial}_{ace_suffix(box.id)}") for box in coordinator.data.ace
    }
    return not (device.identifiers & live)
