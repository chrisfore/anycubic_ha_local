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
