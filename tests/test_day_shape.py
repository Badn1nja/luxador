"""The day has a shape: no cliffs at bedtime, learned from the room's own history, and never from a sensor that has died."""

from datetime import datetime, timedelta, timezone

import pytest
from test_history_groundwork import client  # noqa: F401  (fixture)
from test_found import lived_in  # noqa: F401  (fixture)

from lantern import datalab as d
from lantern import main as lux_main
from lantern.charts import Charts
from lantern.ha_bridge import HABridge
from lantern.rhythm import learn_day
from lantern.standard import CurveSettings, brightest, level_at, night_lid

T0 = datetime(2026, 12, 17, 12, tzinfo=timezone.utc)


# ---------------------------------------------------------------- the night, without cliffs

def test_the_night_eases_in_and_out():
    c = CurveSettings()
    lid = [night_lid(m, c) for m in range(1440)]
    assert lid[12 * 60] == 100 and lid[23 * 60] == lid[3 * 60] == lid[5 * 60 + 59] == 35
    assert 60 < lid[22 * 60] < 75 and lid[21 * 60] == 100 and lid[6 * 60 + 45] == 100
    assert max(abs(a - b) for a, b in zip(lid, lid[1:] + lid[:1])) < 2.5  # it used to jump 65 points in one minute
    sharp = CurveSettings(wind_down_min=0, wake_up_min=0)
    assert night_lid(22 * 60 + 59, sharp) == 100 and night_lid(23 * 60, sharp) == 35


def test_a_rooms_own_day_replaces_the_flat_top():
    c, day = CurveSettings(min_pct=10), [100.0] * 17 + [90.0, 80.0, 70.0, 60.0, 50.0, 40.0, 40.0]
    assert brightest(12 * 60, c, day) == 100 and brightest(20 * 60 + 30, c, day) == 60 and brightest(20 * 60, c, day) == 65
    assert level_at(1.0, 19 * 60 + 30, c, day) == 70 and level_at(1.0, 19 * 60 + 30, c) == 100
    assert level_at(0.0, 19 * 60, c, day) == 0
    assert level_at(0.5, 19 * 60 + 30, c, day) < 70


# ---------------------------------------------------------------- learned from the lights

def _slots(level, days=5, by=None, **kw):
    out = []
    for k in range(days * 288):
        t = datetime(2026, 11, 2) + timedelta(minutes=5 * k)
        v = level(t)
        out.append({"slot": t.strftime("%Y-%m-%dT%H:%M"), "minute_of_day": t.hour * 60 + t.minute, "occupied": 1,
                    "sun_elev": 10.0 if 8 <= t.hour < 16 else -20.0, "lights": {"lamp": v, "side": v / 2}, **kw,
                    **({"set_by": {"lamp": by, "side": by}} if by else {})})
    return out


def test_the_shape_of_the_evening_is_learned():
    got = learn_day(_slots(lambda t: {17: 90.0, 18: 90.0, 19: 80.0, 20: 60.0, 21: 40.0, 22: 30.0}.get(t.hour, 0.0)), ["lamp", "side"])
    assert got["ok"] and got["hours"][17] == 90 and got["hours"][22] == 30 and got["hours"][12] is None
    assert got["shape"][18] > got["shape"][20] > got["shape"][22] and len(got["shape"]) == 24
    assert got["shares"] == {"lamp": 1.0, "side": 0.5} and not got["by_machine"]


def test_what_does_not_count_as_a_shape():
    evening = lambda t: 50.0 if t.hour >= 17 else 0.0  # noqa: E731
    assert not learn_day(_slots(evening, by="lantern"), ["lamp"])["ok"]  # it would be learning from itself
    assert not learn_day(_slots(evening, days=2), ["lamp"])["ok"]
    assert not learn_day(_slots(evening, occupied=0), ["lamp"])["ok"]
    assert learn_day(_slots(evening, by="adaptive_lighting"), ["lamp"])["by_machine"]  # said, not hidden
    assert learn_day(_slots(evening), ["lamp"], al_present=True)["by_machine"]


def test_offered_used_and_undone(lived_in):  # noqa: F811
    c, rt, url = lived_in, lux_main.runtime, "/api/rooms/lounge/day"
    day = c.get(url).json()
    assert day["learned"]["ok"] and day["rhythm"] is None and c.get("/api/overview").json()["rooms"][0]["shape"]
    before = [p["light"] for p in day["points"]]
    day = c.post(url, json={"learned": True}).json()
    assert day["rhythm"] == day["learned"]["shape"] and c.get("/api/overview").json()["rooms"][0]["shape"] is None
    assert [p["light"] for p in day["points"]] != before and max(p["light"] for p in day["points"]) < 100
    assert Charts(rt, "lounge").plan(datetime(2026, 12, 1, 19, 30)) < 90
    flat = [55.0] * 24
    assert c.post(url, json={"rhythm": flat}).json()["rhythm"] == flat
    for bad in ([5.0] * 23, [0.0] * 24, [200.0] * 24):
        assert c.post(url, json={"rhythm": bad}).status_code == 400
    assert c.post(url, json={"flat": True}).json()["rhythm"] is None
    c.post(url, json={"dismiss": True})
    assert c.get("/api/overview").json()["rooms"][0]["shape"] is None
    night = c.post(url, json={"night": True}).json()["night"]
    assert (night["from"], night["to"]) == (night["learned"]["from"], night["learned"]["to"])


def test_a_room_without_history_offers_nothing(client):  # noqa: F811
    assert client.get("/api/overview").json()["rooms"][0]["shape"] is None
    assert client.post("/api/rooms/lounge/day", json={"learned": True}).status_code == 400
    assert client.post("/api/rooms/lounge/day", json={"night": True}).status_code == 400


# ---------------------------------------------------------------- a sensor that stops talking

def test_a_silent_light_sensor_is_not_believed_for_days():
    s = d.Series([(T0.isoformat(), "144", "{}")])
    at = lambda h: s.lux_at(T0 + timedelta(hours=h))  # noqa: E731
    assert (at(0), at(2.9), at(3.1), at(48)) == (144.0, 144.0, None, None)
    dark = d.Series([(T0.isoformat(), "0", "{}")])  # a dark room really does sit still all night
    assert dark.lux_at(T0 + timedelta(hours=14)) == 0.0 and dark.lux_at(T0 + timedelta(hours=25)) is None
    assert d.Series([(T0.isoformat(), "unavailable", "{}")]).lux_at(T0) is None


def test_what_changed_while_disconnected_is_recorded():
    seen = []
    br = HABridge(on_state_change=lambda e, st: seen.append((e, st["state"])))
    br.states = {"sensor.lux": {"entity_id": "sensor.lux", "state": "144"}, "sensor.old": {"entity_id": "sensor.old", "state": "9"}}
    br.take_snapshot({"sensor.lux": {"entity_id": "sensor.lux", "state": "unavailable"}})
    assert set(seen) == {("sensor.old", "unavailable"), ("sensor.lux", "unavailable")}
    br._handle_state_event({"entity_id": "sensor.lux", "new_state": None})
    assert len(seen) == 2  # it already was
    br.states["sensor.lux"]["state"] = "20"
    br._handle_state_event({"entity_id": "sensor.lux", "new_state": None})  # deleted in Home Assistant
    assert seen[-1] == ("sensor.lux", "unavailable") and br.states["sensor.lux"]["state"] == "unavailable"


def test_the_plan_for_an_empty_spot_is_as_if_you_were_there(client):  # noqa: F811
    rt, t = lux_main.runtime, datetime(2026, 12, 1, 20)
    assert Charts(rt, "lounge", "kwn_desk").plan(t) == pytest.approx(Charts(rt, "lounge").plan(t, {"zones": ["desk_kwn"]}), abs=40)
    assert Charts(rt, "lounge").plan(t, {"zones": []}) == Charts(rt, "lounge").plan(t) > 0
