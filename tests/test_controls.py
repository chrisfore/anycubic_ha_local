import asyncio
import dataclasses
import math
import re
import time
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.exceptions import HomeAssistantError
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.anycubic.anycubic_local.handshake import HandshakeResult
from custom_components.anycubic.anycubic_local.models import PrinterState
from custom_components.anycubic.const import DOMAIN

HS = HandshakeResult("1.2.3.4", 9883, "u", "p", "DEV", "20029", "SER-1")


class FakeTransport:
    def __init__(self, hs, on_report, **k): pass
    def connect(self): pass
    def disconnect(self): pass
    def query(self, t): pass
    def publish(self, t, p): pass


async def _setup(hass):
    """Set up the full integration (all platforms forwarded) and return the coordinator."""
    entry = MockConfigEntry(domain=DOMAIN, unique_id="SER-1", data={"host": "1.2.3.4"})
    entry.add_to_hass(hass)
    with patch("custom_components.anycubic.do_handshake", return_value=HS), \
         patch("custom_components.anycubic.coordinator.mqtt_mod.AnycubicMqtt", FakeTransport):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    return entry.runtime_data


def _live(coord):
    """The printer reported just now, an info report included, so a heater write is not
    refused as unreachable or as not knowing the printer's state."""
    coord._report_at = coord._info_at = time.monotonic()


async def test_print_buttons_gated_on_state(hass):
    coord = await _setup(hass)
    coord.async_send_command = AsyncMock()
    from custom_components.anycubic.button import BUTTONS, AnycubicButton
    btn = {d.key: AnycubicButton(coord, d) for d in BUTTONS}

    coord.data.printer = PrinterState(printing=True)
    assert btn["pause"].available and btn["stop"].available
    assert not btn["resume"].available
    await btn["pause"].async_press()
    coord.async_send_command.assert_awaited_with("pause")
    await btn["stop"].async_press()
    coord.async_send_command.assert_awaited_with("stop")

    coord.data.printer = PrinterState(paused=True, bed_target=60)
    assert btn["resume"].available and btn["stop"].available
    assert not btn["pause"].available
    await btn["resume"].async_press()
    coord.async_send_command.assert_awaited_with("resume")

    # Nothing printing -> all three hidden.
    coord.data.printer = PrinterState()
    assert not any(btn[k].available for k in ("pause", "resume", "stop"))

    # Before the first layer the job can be stopped, not paused.
    for phase in ("preheating", "auto_leveling", "vibrating", "flow_calibrating"):
        coord.data.printer = PrinterState(raw_state="busy", status=phase)
        assert btn["stop"].available, phase
        assert not btn["pause"].available and not btn["resume"].available, phase

    # Busy with no job (drying, loading filament), or the job over: nothing to stop.
    for status in ("busy", "idle", "finished", "stoped"):
        coord.data.printer = PrinterState(raw_state="busy", status=status)
        assert not btn["stop"].available, status


async def test_printer_number_setpoints(hass):
    coord = await _setup(hass)
    coord.async_send_command = AsyncMock()
    from custom_components.anycubic.definitions import PRINTER_NUMBERS
    from custom_components.anycubic.number import AnycubicNumber
    num = {d.key: AnycubicNumber(coord, d) for d in PRINTER_NUMBERS}
    coord.data.printer = PrinterState(printing=True)
    _live(coord)

    await num["nozzle_target"].async_set_native_value(250)
    coord.async_send_command.assert_awaited_with("set_nozzle_temp", value=250)
    assert coord.data.printer.nozzle_target == 250 and num["nozzle_target"].native_value == 250

    await num["box_fan"].async_set_native_value(40)
    coord.async_send_command.assert_awaited_with("set_box_fan", value=40)
    assert coord.data.printer.box_fan_level == 40


async def test_speed_mode_select(hass):
    coord = await _setup(hass)
    coord.async_send_command = AsyncMock()
    from custom_components.anycubic.select import AnycubicSpeedSelect
    sel = AnycubicSpeedSelect(coord)

    coord.data.printer = PrinterState(print_speed_mode=2, printing=True)
    assert sel.current_option == "standard"
    await sel.async_select_option("sport")
    coord.async_send_command.assert_awaited_with("set_speed_mode", value=3)
    assert sel.current_option == "sport"


async def test_drying_numbers_feed_the_switch(hass):
    coord = await _setup(hass)
    from custom_components.anycubic.number import AnycubicDryingTempNumber, AnycubicDryingTimeNumber
    from custom_components.anycubic.switch import AnycubicAceDryingSwitch

    temp, dur = AnycubicDryingTempNumber(coord), AnycubicDryingTimeNumber(coord)
    # Setpoints must be available even with no ACE box reported yet (box is idle-gated),
    # so the user can dial them in BEFORE turning drying on.
    assert coord.data.ace == []
    assert temp.available and dur.available
    assert temp.native_value == 45 and dur.native_value == 4
    await temp.async_set_native_value(55)
    await dur.async_set_native_value(6)
    assert coord.drying_temp(0) == 55 and coord.drying_hours(0) == 6

    coord._apply("multiColorBox", {"multi_color_box": [{"id": 0, "temp": 30}]})
    coord.async_send_command = AsyncMock()
    sw = AnycubicAceDryingSwitch(coord)
    await sw.async_turn_on()
    coord.async_send_command.assert_awaited_with(
        "drying_start", target_temp=55, duration=360, box_id=0)


async def test_auto_feed_switch(hass):
    coord = await _setup(hass)
    coord._apply("multiColorBox", {"multi_color_box": [{"id": 0, "auto_feed": 0, "temp": 30}]})
    coord.async_send_command = AsyncMock()
    from custom_components.anycubic.switch import AnycubicAceAutoFeedSwitch
    sw = AnycubicAceAutoFeedSwitch(coord)

    assert sw.is_on is False
    await sw.async_turn_on()
    coord.async_send_command.assert_awaited_with("auto_feed", on=True, box_id=0)
    assert sw.is_on is True
    await sw.async_turn_off()
    coord.async_send_command.assert_awaited_with("auto_feed", on=False, box_id=0)
    assert sw.is_on is False


async def test_setpoints_are_refused_when_no_job_is_running(hass):
    """Idle, the printer discards a print/update settings command without acking it —
    confirmed on a Kobra 3. Refuse loudly instead of pretending it worked (issue #10)."""
    coord = await _setup(hass)
    coord.async_send_command = AsyncMock()
    from custom_components.anycubic.definitions import PRINTER_NUMBERS
    from custom_components.anycubic.number import AnycubicNumber
    from custom_components.anycubic.select import AnycubicSpeedSelect

    coord.data.printer = PrinterState(nozzle_target=0, printing=False, paused=False)
    num = {d.key: AnycubicNumber(coord, d) for d in PRINTER_NUMBERS}

    # The heaters are not refused: idle, they go out as the slicer's preheat.
    for key in ("fan_speed", "aux_fan", "box_fan"):
        with pytest.raises(HomeAssistantError):
            await num[key].async_set_native_value(60)
    with pytest.raises(HomeAssistantError):
        await AnycubicSpeedSelect(coord).async_select_option("sport")

    # Nothing was published, and the displayed target was not moved behind the user's back.
    coord.async_send_command.assert_not_awaited()
    assert coord.data.printer.nozzle_target == 0
    # Still readable while idle — it is the printer's real reported target.
    assert num["nozzle_target"].available


async def test_setpoints_are_writable_while_paused(hass):
    """A paused job still has a task, so the settings update still applies."""
    coord = await _setup(hass)
    coord.async_send_command = AsyncMock()
    from custom_components.anycubic.definitions import PRINTER_NUMBERS
    from custom_components.anycubic.number import AnycubicNumber

    coord.data.printer = PrinterState(printing=False, paused=True)
    _live(coord)
    num = {d.key: AnycubicNumber(coord, d) for d in PRINTER_NUMBERS}
    await num["nozzle_target"].async_set_native_value(210)
    coord.async_send_command.assert_awaited_with("set_nozzle_temp", value=210)


# ------------------------------------------------- a write is not a poll
#
# Every control reflects its change at once, ahead of the printer's own report. It used to
# do that through async_set_updated_data, which is Home Assistant's "a poll has just
# succeeded": it cancels the refresh timer and starts it again, and marks the last update
# good. So an automation writing more often than the poll interval stopped the polls
# altogether, and the session watchdog with them, since recovery runs inside the poll; and a
# write to a printer that could not be reached brought every entity back as available, with
# the values it had when it was lost.


def _writes(coord):
    """Each control's write, as (name, coroutine function)."""
    from custom_components.anycubic.definitions import PRINTER_NUMBERS
    from custom_components.anycubic.light import AnycubicLight
    from custom_components.anycubic.number import (
        AnycubicDryingTempNumber,
        AnycubicDryingTimeNumber,
        AnycubicNumber,
    )
    from custom_components.anycubic.select import AnycubicSpeedSelect
    from custom_components.anycubic.switch import AnycubicAceAutoFeedSwitch, AnycubicAceDryingSwitch

    nozzle = next(d for d in PRINTER_NUMBERS if d.key == "nozzle_target")
    return [
        ("light", lambda: AnycubicLight(coord).async_turn_on()),
        ("speed mode", lambda: AnycubicSpeedSelect(coord).async_select_option("sport")),
        ("setpoint", lambda: AnycubicNumber(coord, nozzle).async_set_native_value(215)),
        ("drying temperature", lambda: AnycubicDryingTempNumber(coord).async_set_native_value(55)),
        ("drying time", lambda: AnycubicDryingTimeNumber(coord).async_set_native_value(6)),
        ("drying", lambda: AnycubicAceDryingSwitch(coord).async_turn_on()),
        ("auto feed", lambda: AnycubicAceAutoFeedSwitch(coord).async_turn_on()),
    ]


async def _setup_for_writes(hass):
    coord = await _setup(hass)
    coord._apply("multiColorBox", {"multi_color_box": [{"id": 0, "auto_feed": 0, "temp": 30}]})
    coord.data.printer = PrinterState(printing=True, print_speed_mode=2)
    coord.async_send_command = AsyncMock()
    _live(coord)
    return coord


async def test_a_write_does_not_push_out_the_next_poll(hass):
    coord = await _setup_for_writes(hass)
    # HA stores the poll timer as TimerHandle.cancel, so __self__ is the handle itself.
    # A reschedule replaces the handle; keeping the same one is the assertion.
    handle = coord._unsub_refresh.__self__
    for name, write in _writes(coord):
        await write()
        assert coord._unsub_refresh.__self__ is handle, f"the {name} write re-armed the poll"
    assert coord.async_send_command.await_count == 5     # the two setpoints send nothing


async def test_a_write_does_not_bring_an_unreachable_printer_back(hass):
    coord = await _setup_for_writes(hass)
    coord.last_update_success = False            # the watchdog has given up on the session
    for name, write in _writes(coord):
        await write()
        assert coord.last_update_success is False, f"the {name} write marked the printer reachable"


async def test_a_write_still_reaches_the_listeners_at_once(hass):
    coord = await _setup_for_writes(hass)
    heard = []
    coord.async_add_listener(lambda: heard.append(1))
    for count, (name, write) in enumerate(_writes(coord), start=1):
        await write()
        assert len(heard) == count, f"the {name} write did not notify the listeners"
    assert coord.data.light.on is True
    assert coord.data.printer.print_speed_mode == 3 and coord.data.printer.nozzle_target == 215
    assert coord.drying_temp(0) == 55 and coord.drying_hours(0) == 6
    assert coord.data.ace[0].drying_active is True and coord.data.ace[0].auto_feed == 1


async def test_idle_heater_targets_are_sent_as_a_preheat(hass):
    """With no job the settings update is discarded, so the slicer's preheat is sent instead."""
    coord = await _setup(hass)
    coord.async_send_command = AsyncMock()
    from custom_components.anycubic.definitions import PRINTER_NUMBERS
    from custom_components.anycubic.number import AnycubicNumber

    coord.data.printer = PrinterState(raw_state="free", status="idle", nozzle_target=0,
                                      bed_target=0)
    _live(coord)
    num = {d.key: AnycubicNumber(coord, d) for d in PRINTER_NUMBERS}
    await num["nozzle_target"].async_set_native_value(200)
    coord.async_send_command.assert_awaited_with("preheat", nozzle_temp=200, other_bed=0)
    await num["bed_target"].async_set_native_value(60)
    coord.async_send_command.assert_awaited_with("preheat", bed_temp=60, other_nozzle=200)
    assert coord.data.printer.bed_target == 60


# Today's text for an idle write the printer would not act on. It must not change.
IDLE_REFUSAL = ("The printer only accepts setpoint changes while a print is running. "
                "It ignores them when idle, so this would have had no effect.")


def _numbers(coord):
    from custom_components.anycubic.definitions import PRINTER_NUMBERS
    from custom_components.anycubic.number import AnycubicNumber
    return {d.key: AnycubicNumber(coord, d) for d in PRINTER_NUMBERS}


def _published(coord):
    """The payloads that went out, from a mocked _async_publish(command, topic, payload)."""
    return [call.args[2] for call in coord._async_publish.await_args_list]


async def test_heater_write_in_starting_phase_is_job_setting(hass):
    """Heating up before the first layer is part of the job: a settings update, not a preheat."""
    coord = await _setup(hass)
    coord._async_publish = AsyncMock()
    num = _numbers(coord)
    coord.data.printer = PrinterState(raw_state="busy", status="preheating", nozzle_target=0,
                                      bed_target=60)
    _live(coord)
    assert not coord.job_active  # printing and paused are both off in this phase

    await num["nozzle_target"].async_set_native_value(220)
    (payload,) = _published(coord)
    assert (payload["type"], payload["action"]) == ("print", "update")
    assert payload["data"]["settings"] == {"target_nozzle_temp": 220}
    assert coord.data.printer.nozzle_target == 220


async def test_idle_preheat_refused_on_unlisted_model(hass):
    """Idle preheat is only for models where it was seen to work; others keep today's text."""
    coord = await _setup(hass)
    coord.hs = dataclasses.replace(coord.hs, model_id="20024")
    coord._async_publish = AsyncMock()
    num = _numbers(coord)
    coord.data.printer = PrinterState(raw_state="free", status="idle", nozzle_target=0,
                                      bed_target=0)
    _live(coord)

    for key in ("nozzle_target", "bed_target"):
        with pytest.raises(HomeAssistantError, match=f"^{re.escape(IDLE_REFUSAL)}$"):
            await num[key].async_set_native_value(60)
    coord._async_publish.assert_not_awaited()
    assert coord.data.printer.nozzle_target == 0 and coord.data.printer.bed_target == 0
    assert num["nozzle_target"].native_value == 0


async def test_single_heater_preheat_refused_when_other_target_unknown(hass):
    """Status not received yet: a bed preheat would have to guess the nozzle target. Refuse."""
    coord = await _setup(hass)
    coord._async_publish = AsyncMock()
    num = _numbers(coord)
    coord.data.printer = PrinterState(raw_state="free", status="idle", nozzle_target=None,
                                      bed_target=0)
    _live(coord)

    with pytest.raises(HomeAssistantError,
                       match="^The printer has not reported its temperatures yet. "
                             "Try again in a few seconds.$"):
        await num["bed_target"].async_set_native_value(60)
    coord._async_publish.assert_not_awaited()
    assert coord.data.printer.bed_target == 0


async def test_idle_preheat_zero_turns_off_named_heater_only(hass):
    """A slicer cooling down sends 0 for the nozzle: the bed keeps its 50."""
    coord = await _setup(hass)
    coord._async_publish = AsyncMock()
    num = _numbers(coord)
    coord.data.printer = PrinterState(raw_state="free", status="idle", nozzle_target=210,
                                      bed_target=50)
    _live(coord)

    await num["nozzle_target"].async_set_native_value(0)
    (payload,) = _published(coord)
    assert (payload["type"], payload["action"]) == ("tempature", "set")
    assert payload["data"] == {"type": 0, "target_hotbed_temp": 50, "target_nozzle_temp": 0}
    assert coord.data.printer.nozzle_target == 0 and coord.data.printer.bed_target == 50


NOT_READY = "^The printer is not ready for a temperature change. Try again in a few seconds.$"
RETRY = "^The printer has not reported its temperatures yet. Try again in a few seconds.$"


def _idle_s1max(coord, nozzle=210, bed=50):
    coord._async_publish = AsyncMock(return_value=True)
    coord.data.printer = PrinterState(raw_state="free", status="idle", nozzle_target=nozzle,
                                      bed_target=bed)
    _live(coord)


async def test_concurrent_heater_writes_never_carry_a_stale_target(hass):
    """Both heaters set to 0 in one service call: the second message must not carry the
    first heater's old target, or a firmware that ignores `type` turns it back on."""
    coord = await _setup(hass)
    num = _numbers(coord)
    _idle_s1max(coord, nozzle=210, bed=60)
    sent = []

    async def publish(command, topic, payload):
        for _ in range(5):            # let the other write run while this one is on the wire
            await asyncio.sleep(0)
        sent.append(payload["data"])
        return True

    coord._async_publish = publish
    await asyncio.gather(num["nozzle_target"].async_set_native_value(0),
                         num["bed_target"].async_set_native_value(0))
    assert len(sent) == 2
    assert sent[-1]["target_nozzle_temp"] == 0 and sent[-1]["target_hotbed_temp"] == 0
    assert coord.data.printer.nozzle_target == 0 and coord.data.printer.bed_target == 0


@pytest.mark.parametrize(("raw", "status"), [
    ("busy", "busy"), ("busy", "stopping"), ("busy", "stopped"), ("busy", "finished"),
    ("busy", "failed"), ("busy", "downloading"), ("busy", None), (None, None),
    ("offline", "offline"), ("free", "stopping")])
async def test_preheat_refused_unless_printer_is_free(hass, raw, status):
    """Only a printer known to be free gets a preheat; anything else is refused, unsent."""
    coord = await _setup(hass)
    num = _numbers(coord)
    _idle_s1max(coord)
    coord.data.printer = PrinterState(raw_state=raw, status=status, nozzle_target=210,
                                      bed_target=50)
    if raw == "free":
        # A free printer with a status no one has seen: still free, so this one is sent.
        await num["nozzle_target"].async_set_native_value(200)
        assert coord._async_publish.await_count == 1
        return
    for key in ("nozzle_target", "bed_target"):
        with pytest.raises(HomeAssistantError, match=NOT_READY):
            await num[key].async_set_native_value(60)
    coord._async_publish.assert_not_awaited()
    assert coord.data.printer.nozzle_target == 210 and coord.data.printer.bed_target == 50


async def test_heater_write_refused_when_not_connected(hass):
    """Silent printer or no session: refused for both callers' path, nothing sent or shown."""
    coord = await _setup(hass)
    num = _numbers(coord)
    for printer in (PrinterState(raw_state="free", status="idle", nozzle_target=210,
                                 bed_target=50),
                    PrinterState(raw_state="busy", status="printing", printing=True,
                                 nozzle_target=210, bed_target=50)):
        _idle_s1max(coord)
        coord.data.printer = printer
        coord._report_at = time.monotonic() - 3600          # silent for an hour
        with pytest.raises(HomeAssistantError) as err:
            await num["bed_target"].async_set_native_value(60)
        assert err.value.translation_key == "printer_not_connected"
        _live(coord)
        saved, coord._transport = coord._transport, None    # no session
        try:
            with pytest.raises(HomeAssistantError) as err:
                await num["bed_target"].async_set_native_value(60)
            assert err.value.translation_key == "printer_not_connected"
        finally:
            coord._transport = saved
        coord._async_publish.assert_not_awaited()
        assert coord.data.printer.bed_target == 50
    # No session is said first, before anything about the printer's state.
    coord.data.printer = PrinterState(raw_state="free", status="idle", nozzle_target=None,
                                      bed_target=50)
    saved, coord._transport = coord._transport, None
    try:
        with pytest.raises(HomeAssistantError) as err:
            await num["bed_target"].async_set_native_value(60)
        assert err.value.translation_key == "printer_not_connected"
    finally:
        coord._transport = saved


async def test_unsent_heater_write_leaves_the_value(hass):
    """A send that raises, or one dropped on the way, must not show the new target."""
    coord = await _setup(hass)
    num = _numbers(coord)
    for printer in (PrinterState(raw_state="free", status="idle", nozzle_target=210,
                                 bed_target=50),
                    PrinterState(raw_state="busy", status="printing", printing=True,
                                 nozzle_target=210, bed_target=50)):
        _idle_s1max(coord)
        coord.data.printer = printer
        coord._async_publish = AsyncMock(side_effect=OSError("socket closed"))
        with pytest.raises(OSError):
            await num["nozzle_target"].async_set_native_value(0)
        assert coord.data.printer.nozzle_target == 210
        coord._async_publish = AsyncMock(return_value=False)   # dropped: no transport by then
        with pytest.raises(HomeAssistantError) as err:
            await num["nozzle_target"].async_set_native_value(0)
        assert err.value.translation_key == "printer_not_connected"
        assert coord.data.printer.nozzle_target == 210


@pytest.mark.parametrize("bed", [-1, 121, 500, True, "60", math.nan, math.inf, [60]])
async def test_other_target_must_be_a_sane_number(hass, bed):
    """A value no heater could have is treated as not reported: refused, nothing sent."""
    coord = await _setup(hass)
    num = _numbers(coord)
    _idle_s1max(coord, bed=bed)
    with pytest.raises(HomeAssistantError, match=RETRY):
        await num["nozzle_target"].async_set_native_value(200)
    coord._async_publish.assert_not_awaited()
    assert coord.data.printer.nozzle_target == 210


async def test_other_target_is_rounded_and_may_be_the_max(hass):
    coord = await _setup(hass)
    num = _numbers(coord)
    _idle_s1max(coord, bed=49.6)
    await num["nozzle_target"].async_set_native_value(200)
    assert coord._async_publish.await_args.args[2]["data"]["target_hotbed_temp"] == 50
    _idle_s1max(coord, nozzle=320)
    await num["bed_target"].async_set_native_value(60)
    assert coord._async_publish.await_args.args[2]["data"]["target_nozzle_temp"] == 320


async def test_heater_target_arguments_are_checked(hass):
    """The coordinator takes only the two heater commands, and only a target in range."""
    coord = await _setup(hass)
    _idle_s1max(coord)
    with pytest.raises(ValueError):
        await coord.async_set_heater_target("set_fan_speed", 70)
    for command, value in (("set_nozzle_temp", -5), ("set_nozzle_temp", 321),
                           ("set_bed_temp", 121), ("set_bed_temp", True),
                           ("set_bed_temp", math.nan), ("set_bed_temp", "60")):
        with pytest.raises(HomeAssistantError):
            await coord.async_set_heater_target(command, value)
    coord._async_publish.assert_not_awaited()
    assert coord.data.printer.nozzle_target == 210 and coord.data.printer.bed_target == 50
    await coord.async_set_heater_target("set_bed_temp", 120)
    assert coord.data.printer.bed_target == 120


async def test_preheat_models_are_exactly_the_proven_ones(hass):
    from custom_components.anycubic.const import PREHEAT_MODELS
    assert frozenset({"20025", "20029"}) == PREHEAT_MODELS
    coord = await _setup(hass)
    num = _numbers(coord)
    for model, allowed in (("20025", True), ("20029", True), ("20021", False),
                           ("20024", False)):
        coord.hs = dataclasses.replace(coord.hs, model_id=model)
        _idle_s1max(coord)
        if allowed:
            await num["bed_target"].async_set_native_value(60)
            assert coord._async_publish.await_count == 1, model
        else:
            with pytest.raises(HomeAssistantError, match=f"^{re.escape(IDLE_REFUSAL)}$"):
                await num["bed_target"].async_set_native_value(60)
            coord._async_publish.assert_not_awaited()


class _RcTransport(FakeTransport):
    """A session whose paho publish reports `ok` (the real transport returns a bool)."""
    ok = True

    def __init__(self, *a, **k):
        self.published = []

    def publish(self, t, p):
        self.published.append((t, p))
        return type(self).ok


async def test_heater_write_through_the_real_publish(hass):
    """No stubbed send: a publish the session made shows the target; one paho refused does
    not, for any command."""
    coord = await _setup(hass)
    num = _numbers(coord)
    coord._transport = transport = _RcTransport()
    coord.data.printer = PrinterState(raw_state="free", status="idle", nozzle_target=210,
                                      bed_target=50)
    _live(coord)
    _RcTransport.ok = True
    await num["bed_target"].async_set_native_value(60)
    assert len(transport.published) == 1 and coord.data.printer.bed_target == 60

    _RcTransport.ok = False
    with pytest.raises(HomeAssistantError) as err:
        await num["bed_target"].async_set_native_value(70)
    assert err.value.translation_key == "printer_not_connected"
    assert coord.data.printer.bed_target == 60
    assert await coord.async_send_command("pause") is False
    _RcTransport.ok = True
    assert await coord.async_send_command("pause") is True


async def test_preheat_needs_a_fresh_info_report(hass):
    """Temperatures alone keep the session reachable; only an info report says the
    printer is free. Without a recent one, no preheat."""
    coord = await _setup(hass)
    num = _numbers(coord)
    for info_at in (None, time.monotonic() - 3600):
        _idle_s1max(coord)
        coord._info_at = info_at
        with pytest.raises(HomeAssistantError, match=NOT_READY):
            await num["bed_target"].async_set_native_value(60)
        coord._async_publish.assert_not_awaited()
        assert coord.data.printer.bed_target == 50
    # A job write does not depend on it.
    _idle_s1max(coord)
    coord.data.printer = PrinterState(raw_state="busy", status="printing", printing=True,
                                      nozzle_target=210, bed_target=50)
    coord._info_at = None
    await num["bed_target"].async_set_native_value(60)
    assert coord.data.printer.bed_target == 60
    # The real info path keeps it fresh.
    _idle_s1max(coord)
    coord._info_at = None
    coord._apply("info", {"state": "free", "project": None, "temp": {
        "target_nozzle_temp": 210, "target_hotbed_temp": 50}})
    await num["bed_target"].async_set_native_value(60)
    assert coord.data.printer.bed_target == 60


async def test_preheat_refused_while_a_print_is_being_submitted(hass):
    coord = await _setup(hass)
    num = _numbers(coord)
    _idle_s1max(coord)
    async with coord.submit_lock:
        with pytest.raises(HomeAssistantError, match=NOT_READY):
            await num["bed_target"].async_set_native_value(60)
    coord._async_publish.assert_not_awaited()
    await num["bed_target"].async_set_native_value(60)
    assert coord.data.printer.bed_target == 60
