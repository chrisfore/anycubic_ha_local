import pytest

from custom_components.anycubic.anycubic_local.handshake import HandshakeResult
from custom_components.anycubic.coordinator import AnycubicCoordinator

HS = HandshakeResult("1.2.3.4", 9883, "u", "p", "DEV", "20029", "SER-1")


class FakeTransport:
    def __init__(self, hs, on_report, **k): self.published = []
    def connect(self): pass
    def disconnect(self): pass
    def query(self, t): pass
    def publish(self, topic, payload): self.published.append((topic, payload))


async def test_send_command_publishes_built_payload(hass):
    coord = AnycubicCoordinator(hass, HS, transport_factory=FakeTransport)
    await coord.async_start()
    coord._transport.published.clear()   # drop the connect-time extfilbox probe (issue #12)
    await coord.async_send_command("camera_start")
    topic, payload = coord._transport.published[0]
    assert topic == "anycubic/anycubicCloud/v1/web/printer/20029/DEV/video"
    import json
    assert json.loads(payload)["action"] == "startCapture"

    await coord.async_send_command("light", on=True, brightness=100)
    topic2, payload2 = coord._transport.published[1]
    assert topic2.endswith("/web/printer/20029/DEV/light")
    assert json.loads(payload2)["data"] == {"type": 2, "status": 1, "brightness": 100}


async def test_publish_line_hides_the_file_name_while_the_printer_still_gets_it(hass, caplog):
    # The publish line is the only record of what we put on the wire (issue #10), and it
    # logged the body as sent. A file_details request names the file being printed. The
    # log gets a redacted copy; the printer has to get the real thing or it cannot answer.
    import json
    import logging

    device = "0123456789abcdef0123456789abcdef"          # made up, as long as a real one
    hs = HandshakeResult("192.168.1.50", 9883, "u", "p", device, "20029", "SERIAL-TEST-0001")
    caplog.set_level(logging.DEBUG, logger="custom_components.anycubic.coordinator")
    coord = AnycubicCoordinator(hass, hs, transport_factory=FakeTransport)
    await coord.async_start()
    coord._transport.published.clear()

    await coord.async_send_command("file_details", filename="alice-bracket.gcode")

    line = next(r.getMessage() for r in caplog.records
                if r.getMessage().startswith("publish file_details"))
    assert "alice-bracket" not in line
    assert device not in line
    # Still the record it is there to be: which topic, which action, which arguments.
    assert "anycubic/anycubicCloud/v1/web/printer/20029/**REDACTED**/file" in line
    assert '"action": "fileDetails"' in line
    assert '"root": "local"' in line and '"plate_index": 1' in line

    topic, body = coord._transport.published[0]
    assert topic == f"anycubic/anycubicCloud/v1/web/printer/20029/{device}/file"
    assert json.loads(body)["data"]["filename"] == "alice-bracket.gcode"


async def test_a_publish_line_that_cannot_be_written_does_not_stop_the_command(hass, caplog, monkeypatch):
    # The line is made before the command is published. A redactor that raised while making
    # it took the command with it, and only with debug logging on.
    import json
    import logging

    from custom_components.anycubic import coordinator as coord_mod

    def broken(*args, **kwargs):
        raise RecursionError(f"cannot redact {args!r}")

    caplog.set_level(logging.DEBUG, logger="custom_components.anycubic.coordinator")
    coord = AnycubicCoordinator(hass, HS, transport_factory=FakeTransport)
    await coord.async_start()
    coord._transport.published.clear()
    monkeypatch.setattr(coord_mod, "redacted", broken)

    await coord.async_send_command("file_details", filename="alice-bracket.gcode")

    topic, body = coord._transport.published[0]
    assert json.loads(body)["data"]["filename"] == "alice-bracket.gcode"
    lines = [r.getMessage() for r in caplog.records if "file_details" in r.getMessage()]
    assert lines == ["publish file_details: the line could not be written; sent as usual"]
    assert "alice" not in caplog.text and "DEV" not in "".join(lines)


async def test_the_publish_line_is_scrubbed_of_the_running_job(hass, caplog):
    # A command that names the job under a key the list does not have. The coordinator
    # knows what is printing, so the name goes by its value.
    import logging
    from unittest.mock import patch

    from custom_components.anycubic import coordinator as coord_mod

    job = "0907-2001-Alice desk bracket _plate(01)_PLA_0.2_1h12m.gcode.3mf"
    caplog.set_level(logging.DEBUG, logger="custom_components.anycubic.coordinator")
    coord = AnycubicCoordinator(hass, HS, transport_factory=FakeTransport)
    await coord.async_start()
    coord._apply("print", {"taskid": "-1", "progress": 5, "filename": job})
    await hass.async_block_till_done()
    caplog.clear()

    real_build = coord_mod.build_command

    def build(model_id, device_id, command, **kwargs):
        topic, payload = real_build(model_id, device_id, command, **kwargs)
        payload["data"] = {"taskid": "-1", "target": "Alice_desk_bracket_.stl_id_0_copy_0"}
        return topic, payload

    with patch.object(coord_mod, "build_command", build):
        await coord.async_send_command("pause")
    line = next(r.getMessage() for r in caplog.records if r.getMessage().startswith("publish pause"))
    assert "alice" not in line.lower() and "bracket" not in line.lower()
    assert '"taskid": "-1"' in line


def _job(task_id, state="printing", pause=0, raw="busy"):
    return {"state": raw, "project": {"task_id": task_id, "state": state, "pause": pause,
                                      "progress": 28, "filename": "boat.gcode"}}


async def _sent_task(coord, command="set_speed_mode", **kwargs):
    import json
    coord._transport.published.clear()
    await coord.async_send_command(command, **kwargs)
    # A progress report also makes the coordinator ask for the job's pictures (`file`).
    sent = [json.loads(body) for topic, body in coord._transport.published
            if topic.endswith("/print")]
    assert len(sent) == 1
    return sent[0]["data"]["taskid"]


async def _started(hass):
    coord = AnycubicCoordinator(hass, HS, transport_factory=FakeTransport)
    await coord.async_start()
    return coord


@pytest.mark.parametrize(("command", "kwargs"), [
    ("pause", {}), ("resume", {}), ("stop", {}),
    ("set_speed_mode", {"value": 1}), ("set_nozzle_temp", {"value": 210}),
    ("set_bed_temp", {"value": 60}), ("set_fan_speed", {"value": 50}),
    ("set_aux_fan", {"value": 50}), ("set_box_fan", {"value": 1})])
async def test_a_job_command_names_the_running_job(hass, command, kwargs):
    # An S1 Max ignored a speed change sent with "-1" while a job with a real id ran, and
    # took the same change with the id; a Kobra X did the same with stop (issue #29).
    coord = await _started(hass)
    coord._apply("info", _job(359026))
    assert await _sent_task(coord, command, **kwargs) == "359026"


@pytest.mark.parametrize("task_id", [-1, "-1", 0, "", None, True, "abc", 1.5, [], "1" * 19])
async def test_a_job_with_no_usable_id_is_named_minus_one(hass, task_id):
    coord = await _started(hass)
    coord._apply("info", _job(task_id))
    assert await _sent_task(coord, value=1) == "-1"


async def test_the_id_of_a_job_that_ended_is_not_sent(hass):
    coord = await _started(hass)
    coord._apply("info", _job(359026))
    coord._apply("info", {"state": "free", "last_project": {"task_id": 359026,
                                                            "state": "finished"}})
    assert await _sent_task(coord, value=1) == "-1"


async def test_a_new_job_is_named_from_its_progress_report(hass):
    # `print` is pushed; `info` can be a whole poll away, and a stop must not wait for it.
    coord = await _started(hass)
    coord._apply("info", _job(359026))
    coord._apply("print", {"taskid": "495545", "progress": 0, "filename": "benchy.gcode"})
    assert await _sent_task(coord, "stop") == "495545"


async def test_a_progress_report_that_says_minus_one_keeps_the_id_info_gave(hass):
    # After a resume sent with "-1" the print reports say "-1" while info keeps the real id.
    coord = await _started(hass)
    coord._apply("info", _job(359026))
    coord._apply("print", {"taskid": "-1", "progress": 29, "filename": "boat.gcode"})
    assert await _sent_task(coord, "pause") == "359026"


async def test_an_answer_to_a_command_does_not_name_the_job(hass):
    # Answers echo whatever id a client sent, ours or another's.
    coord = await _started(hass)
    coord._apply("info", _job(359026))
    coord._apply("print", {"taskid": "111", "settings": {"print_speed_mode": 1}})
    assert await _sent_task(coord, "pause") == "359026"


async def test_a_job_stays_a_job_after_the_printer_took_a_change(hass):
    # After an accepted change info says "updated" for up to half a minute (S1 Max, #29).
    coord = await _started(hass)
    coord._apply("info", _job(359026, state="updated"))
    assert coord.job_active
    assert not coord.idle


async def test_a_new_job_without_an_id_does_not_get_the_last_one(hass):
    coord = await _started(hass)
    coord._apply("info", _job(359026))
    coord._apply("print", {"taskid": "-1", "progress": 0, "filename": "benchy.gcode"})
    assert await _sent_task(coord, "stop") == "-1"


async def test_the_id_info_gave_is_kept_for_the_same_file(hass):
    # Reports echo the id of the last command (a resume sent with "-1" makes them say "-1").
    coord = await _started(hass)
    coord._apply("info", _job(359026))
    coord._apply("print", {"taskid": "111", "progress": 29, "filename": "boat.gcode"})
    assert await _sent_task(coord, "pause") == "359026"


# --- a stop the printer took and did not act on (Kobra X, issue #29) ----------------------
# After a pause and a resume another app sent with "-1", the printer goes by "-1": a stop
# with the job's own id is answered, and the print goes on.

def _stops(coord):
    import json
    return [json.loads(body)["data"]["taskid"] for topic, body in coord._transport.published
            if topic.endswith("/print") and json.loads(body)["action"] == "stop"]


async def _stopped(hass, monkeypatch, *, reports="-1", after=0.0, until=60.0):
    """A running job a stop was just sent for, its reports naming it `reports`."""
    from custom_components.anycubic import coordinator as coord_mod
    monkeypatch.setattr(coord_mod, "STOP_CHECK_AFTER", after)
    monkeypatch.setattr(coord_mod, "STOP_CHECK_UNTIL", until)
    coord = await _started(hass)
    coord._apply("info", _job(359026))
    coord._apply("print", {"taskid": reports, "progress": 29, "filename": "boat.gcode"})
    await hass.async_block_till_done()
    coord._transport.published.clear()
    await coord.async_send_command("stop")
    assert _stops(coord) == ["359026"]
    return coord


@pytest.mark.parametrize(("state", "pause"), [("printing", 0), ("updated", 0), ("paused", 2)])
@pytest.mark.parametrize("reports", ["-1", -1])
async def test_a_stop_that_did_nothing_is_sent_once_more_with_minus_one(
        hass, monkeypatch, caplog, state, pause, reports):
    coord = await _stopped(hass, monkeypatch, reports=reports)
    for _ in range(3):
        coord._apply("info", _job(359026, state=state, pause=pause))
        await hass.async_block_till_done()
    assert _stops(coord) == ["359026", "-1"]
    told = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
    assert len(told) == 1 and "boat" not in told[0] and "359026" not in told[0]
    await coord.async_shutdown()


async def test_the_reports_after_the_stop_may_name_the_job_again(hass, monkeypatch):
    # Reports can echo the id of the last command, which is now the stop's.
    coord = await _stopped(hass, monkeypatch)
    coord._apply("print", {"taskid": "359026", "progress": 29, "filename": "boat.gcode"})
    coord._apply("info", _job(359026))
    await hass.async_block_till_done()
    assert _stops(coord) == ["359026", "-1"]
    await coord.async_shutdown()


@pytest.mark.parametrize("info", [
    _job(359026, state="stopping"), _job(359026, state="stoped"), _job(359026, state="finished"),
    _job(359026, raw="free"), _job(495545), _job(-1), _job(359026, state=None),
    {"state": "busy"}, {"state": "busy", "project": None}, {}])
async def test_a_stop_that_worked_or_another_job_is_left_alone(hass, monkeypatch, info):
    coord = await _stopped(hass, monkeypatch)
    coord._apply("info", info)
    await hass.async_block_till_done()
    # Nor when the same id is seen printing afterwards: the watch has ended.
    coord._apply("info", _job(359026))
    await hass.async_block_till_done()
    assert _stops(coord) == ["359026"]
    await coord.async_shutdown()


async def test_a_job_always_named_by_its_id_gets_one_stop(hass, monkeypatch):
    coord = await _stopped(hass, monkeypatch, reports="359026")
    coord._apply("info", _job(359026))
    await hass.async_block_till_done()
    assert _stops(coord) == ["359026"]
    await coord.async_shutdown()


async def test_minus_one_on_the_last_job_says_nothing_about_this_one(hass, monkeypatch):
    coord = await _started(hass)
    coord._apply("info", _job(111))
    coord._apply("print", {"taskid": "-1", "progress": 29, "filename": "boat.gcode"})
    from custom_components.anycubic import coordinator as coord_mod
    monkeypatch.setattr(coord_mod, "STOP_CHECK_AFTER", 0.0)
    coord._apply("info", _job(359026))      # the same file again, as a new job
    coord._transport.published.clear()
    await coord.async_send_command("stop")
    coord._apply("info", _job(359026))
    await hass.async_block_till_done()
    assert _stops(coord) == ["359026"]
    await coord.async_shutdown()


@pytest.mark.parametrize(("after", "until"), [(5.0, 60.0), (0.0, -1.0)])
async def test_a_stop_is_judged_neither_at_once_nor_much_later(hass, monkeypatch, after, until):
    coord = await _stopped(hass, monkeypatch, after=after, until=until)
    coord._apply("info", _job(359026))
    await hass.async_block_till_done()
    assert _stops(coord) == ["359026"]
    await coord.async_shutdown()


@pytest.mark.parametrize("command", ["pause", "resume"])
async def test_a_later_command_ends_the_watch(hass, monkeypatch, command):
    coord = await _stopped(hass, monkeypatch)
    await coord.async_send_command(command)
    coord._apply("info", _job(359026))
    await hass.async_block_till_done()
    assert _stops(coord) == ["359026"]
    await coord.async_shutdown()


async def test_the_printer_is_asked_how_the_stop_went(hass, monkeypatch):
    # `info` is only polled, and a stop must not wait half a minute to be found out.
    from datetime import timedelta

    from homeassistant.util import dt as dt_util
    from pytest_homeassistant_custom_component.common import async_fire_time_changed
    asked = []
    monkeypatch.setattr(FakeTransport, "query", lambda self, t: asked.append(t))
    coord = await _stopped(hass, monkeypatch, after=5.0)
    asked.clear()
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=6))
    await hass.async_block_till_done(wait_background_tasks=True)
    assert asked == ["info"]
    # And not after the integration was unloaded.
    await coord.async_send_command("stop")
    await coord.async_shutdown()
    asked.clear()
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=20))
    await hass.async_block_till_done(wait_background_tasks=True)
    assert asked == []


async def test_a_stop_that_never_went_out_is_not_watched(hass, monkeypatch):
    from custom_components.anycubic import coordinator as coord_mod
    monkeypatch.setattr(coord_mod, "STOP_CHECK_AFTER", 0.0)
    coord = await _started(hass)
    coord._apply("info", _job(359026))
    coord._apply("print", {"taskid": "-1", "progress": 29, "filename": "boat.gcode"})
    await hass.async_block_till_done()
    sent = []
    monkeypatch.setattr(coord._transport, "publish", lambda t, p: sent.append(p) or False)
    assert await coord.async_send_command("stop") is False
    coord._apply("info", _job(359026))
    await hass.async_block_till_done()
    assert len(sent) == 1
    await coord.async_shutdown()


async def test_the_next_job_never_gets_the_stop_of_the_last(hass, monkeypatch):
    # Started at once after the stop, and paused and resumed by another client as well.
    coord = await _stopped(hass, monkeypatch)
    for _ in range(2):
        coord._apply("info", _job(495545))
        coord._apply("print", {"taskid": "-1", "progress": 1, "filename": "boat.gcode"})
        await hass.async_block_till_done()
    assert _stops(coord) == ["359026"]
    await coord.async_shutdown()


def _held(coord, monkeypatch):
    """Hold the next publish open, as a slow connection does. Returns what lets it go."""
    import threading
    go, real = threading.Event(), coord._transport.publish

    def publish(topic, payload):
        monkeypatch.setattr(coord._transport, "publish", real)
        go.wait(5)
        return real(topic, payload)
    monkeypatch.setattr(coord._transport, "publish", publish)
    return go


async def test_a_resume_while_the_stop_is_going_out_ends_the_watch(hass, monkeypatch):
    import asyncio
    coord = await _stopped(hass, monkeypatch)
    go = _held(coord, monkeypatch)
    stop = hass.async_create_task(coord.async_send_command("stop"))
    await asyncio.sleep(0.05)
    await coord.async_send_command("resume")
    go.set()
    await stop
    coord._apply("info", _job(359026))
    await hass.async_block_till_done()
    assert _stops(coord) == ["359026", "359026"]
    await coord.async_shutdown()


async def test_nothing_is_left_when_unloaded_while_the_stop_is_going_out(hass, monkeypatch):
    import asyncio
    coord = await _stopped(hass, monkeypatch)
    go = _held(coord, monkeypatch)
    stop = hass.async_create_task(coord.async_send_command("stop"))
    await asyncio.sleep(0.05)
    await coord.async_shutdown()
    go.set()
    await stop
    assert coord._stop_timer is None and coord._stop_sent is None


async def test_minus_one_is_remembered_when_info_names_the_job_later(hass, monkeypatch):
    # Home Assistant started in the middle of the print: a progress report came first.
    from custom_components.anycubic import coordinator as coord_mod
    monkeypatch.setattr(coord_mod, "STOP_CHECK_AFTER", 0.0)
    coord = await _started(hass)
    coord._apply("print", {"taskid": "-1", "progress": 29, "filename": "boat.gcode"})
    coord._apply("info", _job(359026, state="paused", pause=2))
    await hass.async_block_till_done()
    coord._transport.published.clear()
    await coord.async_send_command("stop")
    coord._apply("info", _job(359026, state="paused", pause=2))
    await hass.async_block_till_done()
    assert _stops(coord) == ["359026", "-1"]
    await coord.async_shutdown()


@pytest.mark.parametrize("between", [
    # The job had no id, and ended; the same file was then printed again with one.
    [("info", _job(-1)), ("print", {"taskid": "-1", "progress": 9, "filename": "boat.gcode"}),
     ("info", _job(-1, raw="free")), ("info", _job(359026))],
    # A new file, first named by its own progress report, with its own id.
    [("info", _job(111)), ("print", {"taskid": "-1", "progress": 9, "filename": "boat.gcode"}),
     ("print", {"taskid": "359026", "progress": 0, "filename": "benchy.gcode"})]])
async def test_minus_one_does_not_pass_to_the_next_job(hass, monkeypatch, between):
    from custom_components.anycubic import coordinator as coord_mod
    monkeypatch.setattr(coord_mod, "STOP_CHECK_AFTER", 0.0)
    coord = await _started(hass)
    for kind, data in between:
        coord._apply(kind, data)
    await hass.async_block_till_done()
    coord._transport.published.clear()
    await coord.async_send_command("stop")
    coord._apply("info", _job(359026))
    await hass.async_block_till_done()
    assert _stops(coord) == ["359026"]
    await coord.async_shutdown()
