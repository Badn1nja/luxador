"""Charts: planned against actual, by day, week and year, with years kept apart."""

from datetime import date, datetime, timedelta, timezone

from test_history_groundwork import client  # noqa: F401  (fixture)

from lantern import main as lux_main
from lantern.charts import Charts, hourly_rows
from lantern.echo import EchoStore


def _slot(t, pct, lux=None, occupied=1, role="overhead", **kw):
    return {"slot": t.strftime("%Y-%m-%dT%H:%M"), "minute_of_day": t.hour * 60 + t.minute, "daytype": "weekday",
            "lights": {role: pct}, "light_max": pct, "lux_in": lux, "occupied": occupied, "zones": [], **kw}


def _fill(day, fn):
    return [_slot(t, *fn(t)) for t in (datetime(day.year, day.month, day.day) + timedelta(minutes=5 * k) for k in range(288))]


def _get(c, path, **q):
    r = c.get(f"/api/rooms/lounge/charts/{path}", params=q)
    assert r.status_code == 200, r.text
    return r.json()


def test_a_december_day(client):  # noqa: F811
    rt = lux_main.runtime
    rt.echo.replace_slots("lounge", _fill(date(2026, 12, 1), lambda t: (40.0, None) if t.hour >= 18 else (0.0, None)))
    rt.echo.record_correction("lounge", "overhead", "light.a", "user", "kim", 100, 40,
                              context={"local": "2026-12-01T18:02"}, ts=datetime(2026, 12, 1, 18, 2, tzinfo=timezone.utc))
    log = rt.echo.log_intention("lounge", "relax", "chosen", {}, datetime(2026, 12, 1, 23, tzinfo=timezone.utc))
    rt.echo.close_intention(log, datetime(2026, 12, 2, 1, tzinfo=timezone.utc))
    rt.echo.log_intention("lounge", "yoga", "rejected", {}, datetime(2026, 12, 1, 19, tzinfo=timezone.utc), closed=True)
    out = _get(client, "days", end="2026-12-01")
    day = out["days"][0]
    at = lambda h: h * 12  # noqa: E731
    assert (day["actual"][at(12)], day["actual"][at(20)]) == (0.0, 40.0)
    assert day["plan"][at(20)] == 100 and day["plan"][at(20)] > day["plan"][at(12)]
    assert day["plan"][at(23) + 6] <= 35  # the night cap: it's the real engine, not a sketch of it
    assert out["stats"]["on_hours"] == 6.0 and out["stats"]["gap"] < 0
    assert day["changes"] == [{"minute": 1082, "role": "overhead", "from": 100, "to": 40, "who": "someone in Home Assistant"}]
    assert day["intentions"] == [{"from": 1380, "to": 1440, "name": "Relax"}]  # cut at midnight; a "no" isn't one
    week = _get(client, "days", end="2026-12-02", days=7)
    assert len(week["days"]) == 7 and week["days"][6]["intentions"] == [{"from": 0, "to": 60, "name": "Relax"}]
    assert week["days"][6]["actual"][0] is None and week["days"][6]["plan"][80] is not None  # a gap stays a gap


def test_the_plan_uses_measured_light_without_our_own_lamps(client):  # noqa: F811
    c, noon = Charts(lux_main.runtime, "lounge"), datetime(2026, 6, 1, 12)
    bright, gloomy = (c.plan(noon, _slot(noon, 0.0, lux)) for lux in (400.0, 20.0))
    assert bright == 0 and gloomy > 50
    lamps = c.plan(noon, _slot(noon, 100.0, 20.0 + 85.0))  # overhead adds 85 lux of its own
    assert lamps == gloomy
    # ...also when only another light is being charted
    shoe = Charts(lux_main.runtime, "lounge", "shoelight")
    assert shoe.plan(noon, _slot(noon, 100.0, 105.0)) == shoe.plan(noon, _slot(noon, 0.0, 20.0))


def test_an_on_off_light_does_not_count_as_the_room(client):  # noqa: F811
    rt, t = lux_main.runtime, datetime(2026, 12, 1, 20)
    room = Charts(rt, "lounge")
    assert "kw_desk_led" not in room.roles
    assert room._actual({"lights": {"kw_desk_led": 100.0, "overhead": 30.0}}) == 30.0
    assert Charts(rt, "lounge", "kw_desk_led").plan(t) == 100  # on its own: as if you're at the desk


def test_years_are_kept_apart(client):  # noqa: F811
    e = lux_main.runtime.echo
    e.merge_hourly("lounge", hourly_rows(_fill(date(2025, 12, 1), lambda t: (80.0 if t.hour >= 12 else 0.0,))))
    e.merge_hourly("lounge", hourly_rows(_fill(date(2026, 12, 1), lambda t: (40.0 if t.hour >= 18 else 0.0,))))
    y = _get(client, "year", year=2026)
    assert (y["months"][11]["hours"], y["last_year_months"][11]["hours"]) == (6.0, 12.0)
    assert y["months"][5]["hours"] is None and y["days_recorded"] == 1 and {2025, 2026} <= set(y["years"])
    week = y["weeks"][(date(2026, 12, 1).timetuple().tm_yday - 1) // 7]
    assert (week["actual"][20], week["actual"][12]) == (40.0, 0.0)
    june, december = y["weeks"][24]["plan"], y["weeks"][50]["plan"]
    assert june[18] == 0 and december[18] > 50 and len(y["weeks"]) == 52


def test_an_hour_is_never_replaced_by_less_of_it(tmp_path):
    s = EchoStore(tmp_path / "t.db")
    day = _fill(date(2026, 12, 1), lambda t: (50.0,))[:12]
    s.merge_hourly("r", hourly_rows(day))
    s.merge_hourly("r", hourly_rows(day[8:]))  # the detail window's edge moves through the hour
    assert s.load_hourly("r", 2026)[0]["n"] == 12
    s.merge_hourly("r", hourly_rows([{**x, "lights": {"overhead": 0.0}} for x in day]))
    assert s.load_hourly("r", 2026)[0]["any_on"] == 0
    assert hourly_rows([{"slot": "2026-12-01T10:00", "lights": {"overhead": None}}]) == []


def test_bad_requests(client):  # noqa: F811
    for path, code in (("days?days=3", 400), ("days?end=soon", 400), ("days?light=nope", 404), ("year?year=9", 400)):
        assert client.get(f"/api/rooms/lounge/charts/{path}").status_code == code
    assert client.get("/api/rooms/nope/charts/days").status_code == 404
