"""One light sensor per room, and everything Lantern works out from it. Also: what was removed stays removed."""

from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from lantern.house import lux_summary
from lantern.readings import combine_media, light_word, number, outlook, suggest_points
from lantern.standard import CurveSettings, build_house

CURVE = CurveSettings()  # dark at 15 lx, bright enough at 250 lx


def test_only_real_numbers_count():
    assert number({"state": "12.5"}) == 12.5 and number({"state": "0"}) == 0
    for bad in ("unavailable", "unknown", None, "nan", "inf", "-3", ""):
        assert number({"state": bad}) is None, bad
    assert number(None) is None


def test_summary_sensors_are_recognised():
    assert lux_summary("sensor.bedroom_c3_multisensor_bedroom_illuminance_24h_max") == "peak"
    assert lux_summary("sensor.bedroom_c3_multisensor_bedroom_illuminance_24h_min") == "other"
    for live in ("sensor.bedroom_c3_multisensor_ambient_illuminance", "sensor.iaq_board2_ambient_light", "sensor.maxwell_lux"):
        assert lux_summary(live) is None, live


def test_words_match_what_the_lights_do():
    assert light_word(1.0, 2, CURVE) == "dark" and light_word(0.4, 90, CURVE) == "dim"
    assert light_word(0.0, 300, CURVE) == "bright" and light_word(0.0, 900, CURVE) == "sunny"
    assert light_word(0.0, None, CURVE) == "bright"  # only the sun to go on: never claim sunshine


def test_outlook_says_when_light_is_needed():
    now = datetime(2026, 6, 1, 12, 0)
    sun_at = lambda t: 60 - 8 * (t - now).total_seconds() / 3600  # sinks 8 degrees an hour  # noqa: E731
    model = {"A": 1000.0, "B": 1.0}
    clear = outlook(866, 60, model, CURVE, sun_at, now)
    cloudy = outlook(433, 60, model, CURVE, sun_at, now)
    assert clear["needs_light_from"] and clear["bright_from"] is None and clear["sky"] == "as now"
    assert cloudy["needs_light_from"] < clear["needs_light_from"]  # half the light, so it gets dark sooner
    assert [h["at"] for h in clear["hours"]][:2] == ["13:00", "14:00"]
    assert outlook(866, 60, None, CURVE, sun_at, now) is None  # nothing learned yet: no guess


def test_points_are_only_suggested_when_the_sensor_never_gets_bright():
    assert suggest_points(60, 10, CURVE) == {"bright_lux": 42.0, "dark_lux": 2.5}
    assert suggest_points(400, 10, CURVE) is None and suggest_points(60, 1, CURVE) is None and suggest_points(None, 0, CURVE) is None


def test_several_media_devices_combine_into_one_state():
    st = {"media_player.tv": {"state": "off"}, "media_player.console": {"state": "playing"}, "media_player.dead": {"state": "unavailable"}}
    assert combine_media(st, ["media_player.tv", "media_player.console"]) == "playing"
    assert combine_media(st, ["media_player.tv", "media_player.dead"]) == "off"
    assert combine_media(st, ["media_player.dead"]) == "off" and combine_media(st, []) == "off"


def test_room_with_the_old_single_media_sensor_becomes_a_list(tmp_path):
    from lantern.echo import EchoStore
    from lantern.structure import Structure

    s = Structure(EchoStore(tmp_path / "e.db"))
    s.echo.put_structure("room", "den", {"room": "den", "friendly_name": "Den", "media_sensor": "media_player.old", "bulbs": {}})
    assert s.room_raw("den")["media_sensors"] == ["media_player.old"] and "media_sensor" not in s.room_raw("den")
    cfg = s.update_room("den", media_sensors=["media_player.old", "media_player.new", "media_player.new"])
    assert cfg.media_sensors == ["media_player.old", "media_player.new"] and cfg.media_sensor == "media_player.old"
    assert s.update_room("den", media_sensors=[]).media_sensors == []


MAIN, PEAK = "sensor.bed_lux", "sensor.bed_illuminance_24h_max"


@pytest.fixture()
def bedroom(tmp_path, monkeypatch):
    (tmp_path / "config").mkdir()
    monkeypatch.setenv("LANTERN_DB_PATH", str(tmp_path / "l.db"))
    from lantern import main

    monkeypatch.setattr(main, "CONFIG_DIR", tmp_path / "config")
    with TestClient(main.app) as client:
        rt = main.runtime
        lux = {"device_class": "illuminance"}
        rt.bridge.states.update({
            "light.bed": {"state": "off", "attributes": {}},
            MAIN: {"state": "40", "attributes": {**lux, "friendly_name": "Bed lux"}},
            PEAK: {"state": "900", "attributes": lux},
            "binary_sensor.bed": {"state": "on", "attributes": {"device_class": "occupancy"}},
            "sun.sun": {"state": "above_horizon", "attributes": {"elevation": 20}},
        })
        monkeypatch.setattr(rt.bridge, "connected", True)
        made = client.post("/api/house/rooms", json={"room": "bedroom", "friendly_name": "Bedroom", "lights": {"bed": ["light.bed"]},
                                                     "presence": ["binary_sensor.bed"], "lux_sensor": MAIN})
        assert made.status_code == 200, made.text
        yield client, rt


def test_one_sensor_gives_the_rest(bedroom):
    client, rt = bedroom
    now = datetime.now(timezone.utc)
    rt.echo.store_history([(MAIN, (now - timedelta(hours=h)).isoformat(), v, "{}")
                           for h, v in ((30, "5000"), (20, "3"), (10, "320"), (5, "unavailable"))], source="live")
    r = client.get("/api/rooms/bedroom/readings").json()
    lt = r["light"]
    assert lt["ok"] and lt["lux"] == 40 and lt["word"] == "dim" and lt["sensor"]["name"] == "Bed lux"
    assert lt["last_day"]["low"] == 3 and lt["last_day"]["high_from"] == "history"
    assert lt["last_day"]["high"] == 5000  # it still read 5000 when the 24 hours began
    assert r["people"]["occupied"] is True and r["people"]["sensors"][0]["ok"] and r["sun"]["height"] == 20


def test_your_own_peak_sensor_is_used_until_it_drops_out(bedroom):
    client, rt = bedroom
    assert client.patch("/api/house/rooms/bedroom", json={"lux_peak_sensor": PEAK}).status_code == 200
    day = client.get("/api/rooms/bedroom/readings").json()["light"]["last_day"]
    assert day["high"] == 900 and day["high_from"] == "your sensor"
    rt.bridge.states[PEAK]["state"] = "unavailable"
    day = client.get("/api/rooms/bedroom/readings").json()["light"]["last_day"]
    assert day["high"] == 40 and day["high_from"] == "history"
    client.patch("/api/house/rooms/bedroom", json={"lux_peak_sensor": ""})
    assert rt.rooms["bedroom"].lux_peak_sensor is None and rt.rooms["bedroom"].lux_sensor == MAIN


def test_a_dead_sensor_falls_back_to_the_sun_and_says_so(bedroom):
    client, rt = bedroom
    rt.bridge.states[MAIN]["state"] = "unavailable"
    lt = client.get("/api/rooms/bedroom/readings").json()["light"]
    assert not lt["ok"] and lt["lux"] is None and lt["from"] == "sun" and lt["word"] == "bright"
    card = client.get("/api/overview").json()["rooms"][0]
    assert card["warnings"] == ["Bed lux isn't reporting, so darkness comes from the sun for now"]


def test_a_room_can_have_its_own_points(bedroom):
    client, rt = bedroom
    ok = client.post("/api/house/model", json={"patch": {"rooms": {"bedroom": {"dark_lux": 2, "bright_lux": 30}}}})
    assert ok.status_code == 200, ok.text
    lt = client.get("/api/rooms/bedroom/readings").json()["light"]
    assert lt["word"] == "bright" and lt["points"] == {"dark_lux": 2, "bright_lux": 30, "own": True}
    assert rt.house_model().curve.bright_lux == 250  # the house curve is untouched
    bad = client.post("/api/house/model", json={"patch": {"rooms": {"bedroom": {"dark_lux": 50, "bright_lux": 30}}}})
    assert bad.status_code == 400
    back = client.post("/api/house/model", json={"reset_paths": ["rooms.bedroom.dark_lux", "rooms.bedroom.bright_lux"]})
    assert back.status_code == 200 and rt.house_model().room_curve("bedroom").bright_lux == 250


def test_own_points_are_checked_against_the_house_curve():
    from lantern.models import RoomConfig

    _, errors = build_house({}, {"den": RoomConfig(room="den")}, {"rooms": {"den": {"bright_lux": 10}}})
    assert errors == ["rooms.den.bright_lux: must be greater than dark_lux (15)"]


def test_removed_parts_are_gone(bedroom):
    client, rt = bedroom
    for path in ("/api/net/hosts", "/api/learn/bedroom/devices", "/api/house/sensors", "/api/house/home/entities"):
        assert client.get(path).status_code == 404, path
    assert not hasattr(rt, "net") and "opnsense" not in rt.settings
    lux = client.get("/api/house/entities").json()["lux"]
    assert {x["entity_id"]: x["summary"] for x in lux} == {MAIN: None, PEAK: "peak"}


def test_log_times_are_one_clock(tmp_path):
    from lantern.echo import EchoStore

    echo = EchoStore(tmp_path / "e.db")
    echo.log_causal_event("den", "lamp", 0, 50, "flint", "engine", ts=datetime.now())  # the engine's local clock
    echo.log_causal_event("den", "(structure)", 0, 0, "you", "setup")
    a, b = (datetime.fromisoformat(r["ts"]) for r in echo.get_causal_logs("den"))
    assert abs((a - b).total_seconds()) < 5
