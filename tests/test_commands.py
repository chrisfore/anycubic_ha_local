# tests/test_commands.py
import pytest

from custom_components.anycubic.anycubic_local import commands

M, D = "20029", "devA"
BASE = "anycubic/anycubicCloud/v1/web/printer/20029/devA"


def test_pause_resume_stop():
    t, p = commands.build(M, D, "pause")
    assert t == f"{BASE}/print"
    assert p["type"] == "print" and p["action"] == "pause" and p["data"] == {"taskid": "-1"}
    assert commands.build(M, D, "resume")[1]["action"] == "resume"
    assert commands.build(M, D, "stop")[1]["action"] == "stop"  # inferred; confirm on first use


def test_set_settings():
    t, p = commands.build(M, D, "set_nozzle_temp", value=210)
    assert t == f"{BASE}/print"
    assert p["action"] == "update"
    assert p["data"] == {"taskid": "-1", "settings": {"target_nozzle_temp": 210}}


def test_preheat_works_without_a_job():
    t, p = commands.build(M, D, "preheat", nozzle_temp=200, other_bed=0)
    assert t == f"{BASE}/tempature"
    assert p["type"] == "tempature" and p["action"] == "set"
    assert p["data"] == {"type": 0, "target_hotbed_temp": 0, "target_nozzle_temp": 200}
    assert commands.build(M, D, "preheat", bed_temp=60, other_nozzle=0)[1]["data"] == {
        "type": 1, "target_hotbed_temp": 60, "target_nozzle_temp": 0}
    assert commands.build(M, D, "preheat", nozzle_temp=200, bed_temp=60)[1]["data"] == {
        "type": 2, "target_hotbed_temp": 60, "target_nozzle_temp": 200}
    with pytest.raises(ValueError):
        commands.build(M, D, "preheat")


def test_preheat_single_heater_carries_other_target():
    """A one-heater preheat sends the other heater's reported target, never a made-up 0."""
    data = commands.build(M, D, "preheat", bed_temp=60, other_nozzle=200)[1]["data"]
    assert data == {"type": 1, "target_hotbed_temp": 60, "target_nozzle_temp": 200}
    data = commands.build(M, D, "preheat", nozzle_temp=0, other_bed=50.0)[1]["data"]
    assert data == {"type": 0, "target_hotbed_temp": 50, "target_nozzle_temp": 0}
    # With the other target unknown there is nothing safe to send.
    for kwargs in ({"bed_temp": 60}, {"nozzle_temp": 200}):
        with pytest.raises(ValueError):
            commands.build(M, D, "preheat", **kwargs)


def test_control_commands_carry_a_real_timestamp():
    """Queries always sent a real clock; control commands sent 0 (issue #10)."""
    for cmd, kw in (("set_nozzle_temp", {"value": 210}), ("pause", {}),
                    ("light", {"on": True}), ("camera_start", {})):
        assert commands.build(M, D, cmd, **kw)[1]["timestamp"] > 1_700_000_000_000, cmd
    # still pinnable, which is the only reason the parameter exists
    assert commands.build(M, D, "pause", ts=123)[1]["timestamp"] == 123


def test_light():
    t, p = commands.build(M, D, "light", on=True, brightness=100)
    assert t == f"{BASE}/light"
    assert p["action"] == "control"
    assert p["data"] == {"type": 2, "status": 1, "brightness": 100}
    _, p_off = commands.build(M, D, "light", on=False)
    assert p_off["data"] == {"type": 2, "status": 0, "brightness": 0}


def test_light_command_names_the_lamp_the_parser_accepts():
    # Issue #14: the printer answers a light command with the same bare light object the
    # command carried. The builder and the parser therefore have to agree on which lamp
    # `type` names: one shared value, not two literals that can drift apart.
    from custom_components.anycubic.anycubic_local.models import LightState, parse_light

    _, p_on = commands.build(M, D, "light", on=True)
    assert parse_light(p_on["data"]) == LightState(on=True, brightness=100)
    _, p_off = commands.build(M, D, "light", on=False)
    assert parse_light(p_off["data"]) == LightState(on=False, brightness=0)


def test_camera_light():
    # Kobra 4 camera light (issue #17): the same command, light type 3.
    t, p = commands.build(M, D, "camera_light", on=True)
    assert t == f"{BASE}/light"
    assert p["action"] == "control"
    assert p["data"] == {"type": 3, "status": 1, "brightness": 100}
    _, p_off = commands.build(M, D, "camera_light", on=False)
    assert p_off["data"] == {"type": 3, "status": 0, "brightness": 0}
    from custom_components.anycubic.anycubic_local.models import LightState, parse_light
    assert parse_light(p["data"], 3) == LightState(on=True, brightness=100)
    assert parse_light(p["data"]) is None


def test_ace_drying_and_autofeed():
    _, p = commands.build(M, D, "drying_start", target_temp=45, duration=240)
    assert p["type"] == "multiColorBox" and p["action"] == "setDry"
    assert p["data"] == {"multi_color_box": [{"id": 0, "drying_status": {"status": 1, "target_temp": 45, "duration": 240}}]}
    _, ps = commands.build(M, D, "drying_stop")
    assert ps["data"] == {"multi_color_box": [{"id": 0, "drying_status": {"status": 0}}]}
    _, pa = commands.build(M, D, "auto_feed", on=False)
    assert pa["action"] == "setAutoFeed"
    assert pa["data"] == {"multi_color_box": [{"id": 0, "auto_feed": 0}]}


def test_camera():
    assert commands.build(M, D, "camera_start")[1]["action"] == "startCapture"
    assert commands.build(M, D, "camera_stop")[1]["action"] == "stopCapture"


def test_all_have_required_envelope():
    t, p = commands.build(M, D, "pause")
    assert set(["type", "action", "timestamp", "msgid", "data"]).issubset(p.keys())


def test_unknown_command_raises():
    with pytest.raises(ValueError):
        commands.build(M, D, "bogus")
