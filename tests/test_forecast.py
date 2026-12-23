"""Looking ahead: from the past only, scored against the plain guess, and never touching a light."""

import random
from datetime import date, datetime, timedelta

import pytest
from synth import TZ, household
from test_history_groundwork import client  # noqa: F401  (its app)

from lantern import datalab as d
from lantern import main as lux_main
from lantern.forecast import N, chances, coming, labels, score, weigh

MON = date(2026, 11, 2)


def _day(tv=None, home=68):
    """Asleep until 07:00, out until `home`, then the sofa (0), then TV (1) from `tv`, asleep at 23:00."""
    return ["asleep"] * 28 + ["empty"] * (home - 28) + [("1" if tv and i >= tv else "0") for i in range(home, 92)] + ["asleep"] * 4


def _days(n, make):
    return {(MON + timedelta(days=k)).isoformat(): make(k) for k in range(n)}


def test_a_quarter_hour_is_what_filled_most_of_it_and_unknown_stays_unknown():
    def s(minute, **kw):
        return {"slot": f"2026-11-02T{minute // 60:02d}:{minute % 60:02d}", "minute_of_day": minute, **kw}

    row = labels([s(0, occupied=0, intent="sleep"), s(1200, occupied=1, state=3), s(1205, occupied=1, state=3), s(1210, occupied=0),
                  s(1215, occupied=1, state=8), s(1230, occupied=1, state=9), s(1245, occupied=None)], {3: "0"}, {8: "bright"})["2026-11-02"]
    assert (row[0], row[80], row[81], row[82], row[83], row[50]) == ("asleep", "0", "bright", "few", None, None)


def test_only_days_before_it_count():
    days = _days(10, lambda k: _day(80))
    w = weigh(days, MON + timedelta(days=5), 0, [None] * N, True)
    assert len(w) == 5
    assert score(days, MON + timedelta(days=3)) is None  # nothing to test on yet


def test_weekdays_and_weekends_are_told_apart():
    days = _days(14, lambda k: _day(80) if k % 7 < 5 else _day(None, home=30))
    for alike in (True, False):
        sat = chances(weigh(days, MON + timedelta(days=19), 0, [None] * N, alike), 0)
        tue = chances(weigh(days, MON + timedelta(days=15), 0, [None] * N, alike), 0)
        assert max(sat[40], key=sat[40].get) == "0" and max(tue[40], key=tue[40].get) == "empty"
        assert max(tue[85], key=tue[85].get) == "1"


def test_how_today_has_gone_changes_what_is_expected():
    # Home early means TV that evening, home late means none: knowing when you came in should decide it
    at, day = 72, MON + timedelta(days=28)
    for seed in range(5):
        rnd = random.Random(seed)
        days = _days(28, lambda k: _day(80, home=60) if rnd.random() < 0.5 else _day(None, home=70))  # noqa: B023
        early, late = (chances(weigh(days, day, at, _day(None, home=h), True), at)[12].get("1", 0) for h in (60, 70))
        assert early > 0.65 > 0.35 > late


def test_when_nothing_beats_the_usual_the_usual_is_right():
    sc = score(_days(21, lambda k: _day(80)), MON + timedelta(days=21))
    assert sc["usual"] == 1.0 and sc["alike"] == 1.0 and sc["days"] == 18


def test_what_is_coming_has_a_real_start_and_a_chance():
    days = _days(10, lambda k: _day({0: None, 1: None}.get(k, 78 if k % 2 else 84)))
    got = coming([(1.0, r) for r in days.values()], 70, "0")
    assert got == [{"key": "1", "at": got[0]["at"], "chance": 0.75, "now": False}] and got[0]["at"] in ("19:30", "21:00")
    assert coming([(1.0, r) for r in days.values()], 85, "0")[0]["now"] is True
    assert coming([(1.0, r) for r in days.values()], 93, "asleep") == []


def test_the_page_gets_today_the_forecast_and_the_score(client):  # noqa: F811
    rt = lux_main.runtime
    assert client.get("/api/rooms/lounge/today").json()["ready"] is False
    now = datetime.now(TZ).replace(second=0, microsecond=0)
    rt.echo.store_history(d.normalize_history(household(12, now)))
    client.post("/api/datalab/lounge/rebuild")
    out = client.get("/api/rooms/lounge/today").json()
    assert out["ready"] and out["score"]["days"] >= 5 and out["score"][out["by"]] == max(out["score"]["alike"], out["score"]["usual"])
    assert all(len(r[k]) == 24 for r in out["rows"] for k in ("happened", "ahead", "guess")) and len(out["inside"]) == 96

    noon = rt.forecast.today("lounge", now.replace(hour=12, minute=0))
    assert any("TV" in c["name"] and c["chance"] >= 0.5 for c in noon["coming"])
    names = {s["name"] for s in rt.found.all("lounge")}
    assert {r["name"] for r in noon["rows"] if not r["kind"]} <= names
    assert [sum(r["ahead"][h] or 0 for r in noon["rows"]) for h in (13, 21)] == pytest.approx([1, 1], abs=0.2)


def test_a_state_you_say_is_not_one_is_not_expected(client):  # noqa: F811
    rt = lux_main.runtime
    now = datetime.now(TZ).replace(second=0, microsecond=0)
    rt.echo.store_history(d.normalize_history(household(12, now)))
    client.post("/api/datalab/lounge/rebuild")
    noon = now.replace(hour=12, minute=0)
    first = rt.forecast.today("lounge", noon)["coming"][0]["name"]
    rt.found.hide("lounge", next(s for s in rt.found.all("lounge") if s["name"] == first))
    assert first not in {r["name"] for r in rt.forecast.today("lounge", noon)["rows"]}
